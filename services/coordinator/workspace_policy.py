"""Workspace capability projection and task-creation preflight.

Nodes advertise a ``{"type": "workspace", ...}`` capability on heartbeat. The
coordinator uses it to reject impossible workspace requests *before* creating a
task that would otherwise fail later at ``START_RUN``. Older nodes without the
capability keep their historical behavior (no preflight), and the node planner
remains authoritative at execution time.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping

from .service.types import Conflict

_WORKSPACE_MODES = ("auto", "isolated_copy", "git_worktree")
_PROVIDER_MODES = ("isolated_copy", "git_worktree")
_PROFILE_FIELDS = (
    "schemaVersion",
    "projectId",
    "allowedModes",
    "defaultMode",
    "deliveryProfiles",
    "hasSource",
    "hasBaseRef",
    "hasWorktreeRoot",
    "hasOutputDir",
    "outputSessionIndex",
    "applyToSource",
    "assertionPackCount",
    "hasAssertionMapping",
    "hasTestRunnerConfig",
)
_DELIVERY_PROFILE_TYPES: dict[str, str] | None = None


def _delivery_profile_types() -> dict[str, str]:
    """Known delivery profile id -> deliveryType from the shared contract.

    Falls back to the built-in analysis profile id when the contract file is
    not present in a minimal deployment image.
    """
    global _DELIVERY_PROFILE_TYPES
    if _DELIVERY_PROFILE_TYPES is not None:
        return _DELIVERY_PROFILE_TYPES
    result: dict[str, str] = {}
    path = (
        Path(__file__).resolve().parents[2]
        / "contracts"
        / "delivery_profiles"
        / "v1.json"
    )
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        profiles = document.get("profiles") if isinstance(document, Mapping) else None
        if isinstance(profiles, list):
            for item in profiles:
                if not isinstance(item, Mapping):
                    continue
                profile_id = item.get("id")
                delivery_type = item.get("deliveryType")
                if (
                    isinstance(profile_id, str)
                    and profile_id
                    and delivery_type in ("code", "analysis")
                ):
                    result[profile_id] = delivery_type
    except (OSError, ValueError):
        result = {}
    if not result:
        result = {"code": "code", "analysis-doc": "analysis"}
    _DELIVERY_PROFILE_TYPES = result
    return result


def _delivery_profile_from_source_ref(source_ref: str) -> str | None:
    prefix = "delivery-profile:"
    if not source_ref.startswith(prefix):
        return None
    ref = source_ref[len(prefix):].strip()
    profile_id = ref.split("@", 1)[0].strip()
    if not profile_id:
        return None
    return _delivery_profile_types().get(profile_id)


def _bounded_str(value: Any, limit: int = 64) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:limit]


def _project_profile_summary(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    summary: dict[str, Any] = {}
    for key in _PROFILE_FIELDS:
        if key not in raw:
            continue
        value = raw[key]
        if key in ("schemaVersion", "projectId", "defaultMode"):
            text = _bounded_str(value)
            if text is not None:
                summary[key] = text
        elif key == "allowedModes":
            if isinstance(value, list):
                summary[key] = [
                    mode for mode in value if mode in _PROVIDER_MODES
                ][:2]
        elif key == "deliveryProfiles":
            if isinstance(value, list):
                summary[key] = [
                    item[:64]
                    for item in value[:32]
                    if isinstance(item, str) and item.strip()
                ]
        elif key in ("assertionPackCount",):
            if isinstance(value, int) and value >= 0:
                summary[key] = min(value, 64)
        else:
            if isinstance(value, bool):
                summary[key] = value
    return summary or None


def workspace_capability(capabilities: Any) -> dict[str, Any] | None:
    """Read and sanitize the optional workspace capability from a heartbeat."""
    if not isinstance(capabilities, list):
        return None
    for capability in capabilities:
        if not isinstance(capability, Mapping):
            continue
        if capability.get("type") != "workspace":
            continue
        mode = capability.get("mode")
        if mode not in _WORKSPACE_MODES:
            return None
        allowed_raw = capability.get("allowedModes")
        allowed: list[str] = []
        if isinstance(allowed_raw, list):
            for item in allowed_raw:
                if item in _PROVIDER_MODES and item not in allowed:
                    allowed.append(item)
        providers_raw = capability.get("providers")
        providers: list[str] = []
        if isinstance(providers_raw, list):
            for item in providers_raw:
                if item in _PROVIDER_MODES and item not in providers:
                    providers.append(item)
        git_root = bool(capability.get("gitRoot"))
        supports_sessions = bool(capability.get("supportsDevelopmentSessions"))
        result: dict[str, Any] = {
            "mode": mode,
            "allowedModes": allowed,
            "providers": providers,
            "gitRoot": git_root,
            "gitDirty": bool(capability.get("gitDirty")),
            "supportsDevelopmentSessions": supports_sessions and git_root,
            "supportsDirect": False,
        }
        if (
            capability.get("supportsSessionVersion") is True
            and capability.get("supportsDevelopmentSessions") is True
            and capability.get("gitRoot") is True
            and mode != "isolated_copy"
            and "git_worktree" in allowed
            and "git_worktree" in providers
        ):
            result["supportsSessionVersion"] = True
        profile = _project_profile_summary(capability.get("projectProfile"))
        if profile is not None:
            result["projectProfile"] = profile
        return result
    return None


def node_workspace_capability(
    conn: Any,
    *,
    project_id: str,
    node_id: str,
) -> dict[str, Any] | None:
    """Return the sanitized workspace capability for one node, if advertised."""
    if not isinstance(node_id, str) or not node_id:
        return None
    try:
        row = conn.execute(
            "SELECT capabilities_json FROM nodes WHERE node_id = ? AND project_id = ?",
            (node_id, project_id),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    try:
        capabilities = json.loads(row["capabilities_json"] or "[]")
    except (TypeError, ValueError):
        return None
    return workspace_capability(capabilities)


def validate_task_workspace(
    conn: Any,
    *,
    project_id: str,
    node_id: str,
    delivery_type: str | None,
    workspace_mode: str | None,
    development_session: str | None,
) -> dict[str, Any] | None:
    """Raise a 409 Conflict when the node cannot honor the workspace request.

    Returns the advertised capability when preflight ran, else ``None``.
    """
    workspace = node_workspace_capability(
        conn, project_id=project_id, node_id=node_id
    )
    if workspace is None:
        return None
    allowed = set(workspace["allowedModes"])
    delivery = delivery_type or "code"
    requested = workspace_mode or "auto"
    git_root = bool(workspace["gitRoot"])
    supports_sessions = bool(workspace["supportsDevelopmentSessions"])

    def unavailable(message: str) -> Conflict:
        return Conflict(
            "WORKSPACE_MODE_UNAVAILABLE",
            f"node {node_id}: {message}",
        )

    if requested == "git_worktree":
        if "git_worktree" not in allowed:
            raise unavailable(
                "workspaceMode git_worktree is not allowed by the node workspace policy"
            )
        if not git_root:
            raise unavailable(
                "workspaceMode git_worktree requires the project source to be a Git repository root"
            )
        if delivery == "analysis":
            raise unavailable(
                "analysis delivery must use isolated_copy, not a development branch"
            )
    elif requested == "isolated_copy":
        if "isolated_copy" not in allowed:
            raise unavailable(
                "workspaceMode isolated_copy is not allowed by the node workspace policy"
            )
    else:
        if delivery == "analysis" and "isolated_copy" not in allowed:
            raise unavailable(
                "analysis delivery requires isolated_copy, which the node workspace policy forbids"
            )
        if delivery == "code" and not (allowed & set(_PROVIDER_MODES)):
            raise unavailable("no allowed workspace provider can run this task")

    if development_session is not None:
        if delivery == "analysis":
            raise unavailable(
                "developmentSession requires a code delivery"
            )
        if requested == "isolated_copy":
            raise unavailable(
                "developmentSession cannot be combined with isolated_copy"
            )
        if not supports_sessions:
            raise Conflict(
                "WORKSPACE_SESSION_UNAVAILABLE",
                f"node {node_id}: developmentSession requires a Git project root "
                "with git_worktree allowed by the node workspace policy",
            )
    return workspace


def effective_delivery_type(delivery_type: str | None, goal: Any) -> str:
    """Resolve explicit deliveryType from Goal delivery-profile provenance.

    Mirrors the node planner's ``task_delivery_type``: an explicit delivery
    type wins; otherwise a Goal allow clause / sourceRef carrying either the
    current ``delivery-profile:<id>@v<version>`` convention or the legacy
    ``#analysis-doc-profile`` suffix selects the profile's delivery type.
    """
    if delivery_type in ("code", "analysis"):
        return delivery_type
    if isinstance(goal, Mapping):
        allow = goal.get("allow")
        if isinstance(allow, list):
            for clause in allow:
                if not isinstance(clause, Mapping):
                    continue
                source_ref = clause.get("sourceRef")
                if not isinstance(source_ref, str):
                    continue
                if source_ref.endswith("#analysis-doc-profile"):
                    return "analysis"
                profile_type = _delivery_profile_from_source_ref(source_ref)
                if profile_type is not None:
                    return profile_type
        source_refs = goal.get("sourceRefs")
        if isinstance(source_refs, list):
            for item in source_refs:
                raw_ref = item.get("ref") if isinstance(item, Mapping) else item
                if not isinstance(raw_ref, str):
                    continue
                profile_type = _delivery_profile_from_source_ref(raw_ref)
                if profile_type is not None:
                    return profile_type
    return "code"


def should_allocate_development_session(
    workspace: Mapping[str, Any] | None,
    *,
    delivery_type: str | None,
    workspace_mode: str | None,
    goal: Any,
) -> bool:
    """Whether the coordinator should assign a stable session id at creation.

    Only code delivery on a node that advertises Git-worktree development
    sessions gets a server-assigned session. Analysis delivery, copy-only
    nodes and legacy nodes without the workspace capability never allocate.
    """
    if not isinstance(workspace, Mapping):
        return False
    if not workspace.get("supportsDevelopmentSessions"):
        return False
    allowed = workspace.get("allowedModes")
    if not isinstance(allowed, list) or "git_worktree" not in allowed:
        return False
    if effective_delivery_type(delivery_type, goal) != "code":
        return False
    if workspace_mode not in (None, "", "auto", "git_worktree"):
        return False
    return True
