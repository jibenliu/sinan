"""Deterministic execution planning for task workspaces.

The planner is intentionally policy-driven: the model proposes task intent
(delivery type / optional workspace request), while the node policy and
repository facts decide which workspace provider is safe to use.
"""

from __future__ import annotations

import os
import re
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.delivery_profiles import (
    DeliveryProfileCatalog,
    known_delivery_types,
    load_delivery_profiles,
    profile_for_legacy_source_ref,
    profile_for_source_ref,
)

WORKSPACE_MODES = ("auto", "isolated_copy", "git_worktree")
TASK_WORKSPACE_MODES = ("auto", "isolated_copy", "git_worktree", "direct")
DELIVERY_TYPES = known_delivery_types()
_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class WorkspacePlanningError(ValueError):
    """The requested execution plan cannot be honored by this node."""


@dataclass(frozen=True)
class GitFacts:
    available: bool
    is_repo_root: bool
    repo_root: str | None
    dirty: bool


@dataclass(frozen=True)
class ExecutionPlan:
    mode: str
    delivery_type: str
    session_id: str | None
    branch: str | None
    base_ref: str
    reason: str
    warnings: tuple[str, ...] = ()


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def git_facts(source: str | os.PathLike[str]) -> GitFacts:
    """Detect whether ``source`` is itself the root of a Git worktree."""
    path = Path(source).expanduser().resolve()
    try:
        root = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
            env=_git_env(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return GitFacts(False, False, None, False)
    if root.returncode != 0 or not root.stdout.strip():
        return GitFacts(True, False, None, False)
    try:
        top = Path(root.stdout.strip()).resolve()
    except OSError:
        return GitFacts(True, False, None, False)
    if top != path:
        return GitFacts(True, False, str(top), False)
    dirty = False
    try:
        status = subprocess.run(
            ["git", "-C", str(path), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            env=_git_env(),
            check=False,
        )
        dirty = status.returncode == 0 and bool(status.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        dirty = True
    return GitFacts(True, True, str(top), dirty)


def workspace_capability(
    *,
    facts: GitFacts,
    node_mode: str,
    allowed_modes: Sequence[str],
    project_profile: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Describe the workspace providers this node can actually honor.

    The coordinator uses this only for preflight validation and display; the
    node planner remains authoritative at execution time.
    """
    if node_mode not in WORKSPACE_MODES:
        raise WorkspacePlanningError(f"unsupported node workspace mode: {node_mode}")
    allowed = tuple(allowed_modes)
    if (
        not allowed
        or any(mode not in ("isolated_copy", "git_worktree") for mode in allowed)
        or len(set(allowed)) != len(allowed)
    ):
        raise WorkspacePlanningError(
            "allowed workspace modes must be a non-empty unique subset of "
            "isolated_copy/git_worktree"
        )
    effective_allowed = (
        ("isolated_copy",) if node_mode == "isolated_copy" else allowed
    )
    git_root = facts.available and facts.is_repo_root
    supports_worktree = (
        git_root and "git_worktree" in effective_allowed
    )
    providers: list[str] = []
    if "isolated_copy" in effective_allowed:
        providers.append("isolated_copy")
    if supports_worktree:
        providers.append("git_worktree")
    capability: dict[str, Any] = {
        "type": "workspace",
        "mode": node_mode,
        "allowedModes": list(effective_allowed),
        "providers": providers,
        "gitAvailable": facts.available,
        "gitRoot": git_root,
        "gitDirty": facts.dirty,
        "supportsDevelopmentSessions": supports_worktree,
        "supportsSessionVersion": supports_worktree,
        "supportsDirect": False,
    }
    if project_profile:
        capability["projectProfile"] = dict(project_profile)
    return capability


def task_delivery_type(
    task: Mapping[str, Any],
    *,
    catalog: DeliveryProfileCatalog | None = None,
) -> str:
    """Resolve the delivery type from explicit intent, then legacy Goal refs.

    Precedence:

    1. explicit task ``deliveryType`` (``code``/``analysis``);
    2. explicit delivery profile id convention on the task or Goal
       (``deliveryProfileId``, ``deliveryProfile`` or ``deliveryProfileRef``;
       ``id`` or ``id@v1``);
    3. legacy tasks whose Goal allow clause ``sourceRef`` ends with a
       DeliveryProfile registry ``legacySourceRefSuffix``.

    Unknown or disabled profile ids are ignored and fall through. The default
    remains ``code``; no analysis-specific suffix is hardcoded here.
    """

    explicit = task.get("deliveryType")
    if isinstance(explicit, str) and explicit in DELIVERY_TYPES:
        return explicit
    active = catalog if catalog is not None else load_delivery_profiles()
    goal = task.get("goal")
    for source in (task, goal if isinstance(goal, Mapping) else None):
        if not isinstance(source, Mapping):
            continue
        for key in ("deliveryProfileId", "deliveryProfile", "deliveryProfileRef"):
            raw = source.get(key)
            if not isinstance(raw, str) or not raw.strip():
                continue
            profile = active.get(raw.strip())
            if profile is not None:
                return profile.delivery_type
    if isinstance(goal, Mapping):
        for clause in goal.get("allow") or []:
            if not isinstance(clause, Mapping):
                continue
            source_ref = clause.get("sourceRef")
            if not isinstance(source_ref, str):
                continue
            profile = profile_for_legacy_source_ref(source_ref, catalog=active)
            if profile is None:
                profile = profile_for_source_ref(source_ref, catalog=active)
            if profile is not None:
                return profile.delivery_type
        for item in goal.get("sourceRefs") or []:
            raw_ref = item.get("ref") if isinstance(item, Mapping) else item
            if not isinstance(raw_ref, str):
                continue
            profile = profile_for_source_ref(raw_ref, catalog=active)
            if profile is not None:
                return profile.delivery_type
    return "code"


def _session_id(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _SESSION_RE.fullmatch(value):
        raise WorkspacePlanningError(
            "developmentSession must be a short identifier (letters, digits, '.', '_', '-')"
        )
    return value


def plan_execution(
    task: Mapping[str, Any],
    *,
    facts: GitFacts,
    node_mode: str = "auto",
    allowed_modes: Sequence[str] | None = None,
    base_ref: str = "HEAD",
    session_override: str | None = None,
    delivery_catalog: DeliveryProfileCatalog | None = None,
) -> ExecutionPlan:
    """Choose the workspace mode/provider. Never let free-form task text grant modes."""
    allowed = tuple(
        allowed_modes if allowed_modes is not None else ("isolated_copy", "git_worktree")
    )
    if (
        not allowed
        or any(mode not in ("isolated_copy", "git_worktree") for mode in allowed)
        or len(set(allowed)) != len(allowed)
    ):
        raise WorkspacePlanningError(
            "allowed workspace modes must be a non-empty unique subset of "
            "isolated_copy/git_worktree"
        )
    if node_mode not in WORKSPACE_MODES:
        raise WorkspacePlanningError(f"unsupported node workspace mode: {node_mode}")
    if node_mode != "auto" and node_mode not in allowed:
        raise WorkspacePlanningError(
            f"node policy does not allow workspace mode {node_mode}"
        )
    if not isinstance(base_ref, str) or not base_ref.strip():
        raise WorkspacePlanningError("baseRef must not be empty")
    delivery = task_delivery_type(task, catalog=delivery_catalog)
    warnings: list[str] = []
    if delivery == "code" and facts.available and not facts.is_repo_root:
        warnings.append(
            "project source is a subdirectory of a Git repository; use the "
            "repository root as source to enable development-session worktrees"
        )
    requested = task.get("workspaceMode") or "auto"
    if not isinstance(requested, str) or requested not in TASK_WORKSPACE_MODES:
        raise WorkspacePlanningError("workspaceMode is invalid")
    if requested == "direct":
        raise WorkspacePlanningError(
            "direct project workspaces are not enabled by this node"
        )
    requested_session = _session_id(
        task.get("developmentSession")
        if task.get("developmentSession") not in (None, "")
        else session_override
    )
    if "expectedSessionVersion" in task and not task.get("developmentSession"):
        raise WorkspacePlanningError("a selected version requires an explicit developmentSession")
    acceptance_mode = task.get("acceptanceMode")
    if acceptance_mode and acceptance_mode != "LEGACY":
        if requested == "git_worktree" or node_mode == "git_worktree":
            raise WorkspacePlanningError(
                "git_worktree is not enabled for ACCEPTANCE_V1 candidate archiving yet"
            )
        if requested_session is not None:
            raise WorkspacePlanningError(
                "developmentSession is not enabled for ACCEPTANCE_V1 tasks yet"
            )
        if "isolated_copy" not in allowed:
            raise WorkspacePlanningError(
                "ACCEPTANCE_V1 requires isolated_copy, which node policy forbids"
            )
        return ExecutionPlan(
            mode="isolated_copy",
            delivery_type=delivery,
            session_id=None,
            branch=None,
            base_ref=base_ref.strip(),
            reason="ACCEPTANCE_V1 keeps isolated candidate archives",
            warnings=tuple(warnings),
        )

    if delivery == "analysis":
        if requested == "git_worktree":
            raise WorkspacePlanningError(
                "analysis delivery must use isolated_copy, not a development branch"
            )
        if requested_session is not None:
            raise WorkspacePlanningError(
                "developmentSession requires a code delivery"
            )
        if "isolated_copy" not in allowed:
            raise WorkspacePlanningError(
                "analysis delivery requires isolated_copy, which node policy forbids"
            )
        return ExecutionPlan(
            mode="isolated_copy",
            delivery_type=delivery,
            session_id=None,
            branch=None,
            base_ref=base_ref.strip(),
            reason="analysis delivery uses an isolated sandbox",
            warnings=tuple(warnings),
        )
    if requested == "isolated_copy":
        if requested_session is not None:
            raise WorkspacePlanningError(
                "developmentSession cannot be combined with isolated_copy"
            )
        if "isolated_copy" not in allowed:
            raise WorkspacePlanningError(
                "node policy forbids isolated_copy workspaces"
            )
        return ExecutionPlan(
            mode="isolated_copy",
            delivery_type=delivery,
            session_id=None,
            branch=None,
            base_ref=base_ref.strip(),
            reason="task requested isolated_copy",
            warnings=tuple(warnings),
        )
    if node_mode == "isolated_copy":
        if requested == "git_worktree":
            raise WorkspacePlanningError(
                "node policy forbids git_worktree workspaces"
            )
        if requested_session is not None:
            raise WorkspacePlanningError(
                "node policy forbids developmentSession/git_worktree"
            )
        if "isolated_copy" not in allowed:
            raise WorkspacePlanningError(
                "node policy forbids isolated_copy workspaces"
            )
        return ExecutionPlan(
            mode="isolated_copy",
            delivery_type=delivery,
            session_id=None,
            branch=None,
            base_ref=base_ref.strip(),
            reason="node policy forces isolated_copy",
            warnings=tuple(warnings),
        )
    wants_worktree = requested == "git_worktree" or node_mode == "git_worktree"
    if wants_worktree and "git_worktree" not in allowed:
        raise WorkspacePlanningError(
            "node policy does not allow git_worktree workspaces"
        )
    if wants_worktree and (not facts.available or not facts.is_repo_root):
        raise WorkspacePlanningError(
            "git_worktree requires the project source to be the root of a Git repository"
        )
    if wants_worktree or (
        facts.available
        and facts.is_repo_root
        and "git_worktree" in allowed
    ):
        session_id = requested_session or f"sess-{uuid.uuid4().hex[:12]}"
        if facts.dirty:
            warnings.append(
                "project main worktree has uncommitted changes; they are not "
                "included in the development session"
            )
        return ExecutionPlan(
            mode="git_worktree",
            delivery_type=delivery,
            session_id=session_id,
            branch=f"sinan/{session_id}",
            base_ref=base_ref.strip(),
            reason=(
                "node policy forces git_worktree"
                if node_mode == "git_worktree"
                else "task requested git_worktree"
                if requested == "git_worktree"
                else "Git project code iteration uses a development session worktree"
            ),
            warnings=tuple(warnings),
        )
    if requested_session is not None:
        raise WorkspacePlanningError(
            "developmentSession requires git_worktree, but the project source is not a Git repository root"
        )
    if "isolated_copy" not in allowed:
        raise WorkspacePlanningError(
            "no allowed workspace provider can run this task"
        )
    return ExecutionPlan(
        mode="isolated_copy",
        delivery_type=delivery,
        session_id=None,
        branch=None,
        base_ref=base_ref.strip(),
        reason=(
            "git_worktree is not allowed by policy; using isolated_copy"
            if facts.available and facts.is_repo_root
            else "non-Git project uses an isolated copy"
        ),
        warnings=tuple(warnings),
    )
