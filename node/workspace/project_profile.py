"""Declarative, versioned project profile for a node runner.

A profile replaces scattered per-feature flags with one trusted local file.
Relative paths in the profile resolve relative to the profile file directory.
CLI flags still override the profile for one run.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

SCHEMA_VERSION = "1"
WORKSPACE_MODES = ("auto", "isolated_copy", "git_worktree")
PROVIDER_MODES = ("isolated_copy", "git_worktree")
SYMLINK_POLICIES = ("reject", "skip")
MAX_EXCLUDE_NAMES = 64
MAX_EXCLUDE_NAME_CHARS = 128
_PROJECT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,63}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_TOP_FIELDS = {
    "schemaVersion",
    "projectId",
    "source",
    "baseRef",
    "workspace",
    "outputDir",
    "outputPolicy",
    "assertionPacks",
    "assertionMapping",
    "testRunnerConfig",
    "deliveryProfiles",
}
_WORKSPACE_FIELDS = {
    "defaultMode", "allowedModes", "worktreeRoot", "exclude", "symlinkPolicy",
}
_OUTPUT_POLICY_FIELDS = {"sessionIndex", "applyToSource"}


class ProjectProfileError(ValueError):
    """The project profile is missing, invalid or unsafe."""


def _duplicate_key_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProjectProfileError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _relative_path(base: Path, raw: Any, label: str) -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ProjectProfileError(f"{label} must be a non-empty path string")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    return candidate.resolve()


@dataclass(frozen=True)
class ProjectProfile:
    path: Path
    project_id: str | None = None
    source: Path | None = None
    base_ref: str | None = None
    default_workspace_mode: str | None = None
    allowed_workspace_modes: tuple[str, ...] = PROVIDER_MODES
    worktree_root: Path | None = None
    workspace_exclude: tuple[str, ...] = ()
    workspace_symlink_policy: str = "reject"
    output_dir: Path | None = None
    output_session_index: bool = True
    apply_to_source: bool = False
    assertion_packs: tuple[Path, ...] = ()
    assertion_mapping: Path | None = None
    test_runner_config: Path | None = None
    delivery_profiles: tuple[str, ...] = ()

    def summary(self) -> dict[str, Any]:
        """Safe heartbeat metadata: no local paths or profile contents."""
        result: dict[str, Any] = {
            "schemaVersion": SCHEMA_VERSION,
            "allowedModes": list(self.allowed_workspace_modes),
            "defaultMode": self.default_workspace_mode or "auto",
            "deliveryProfiles": list(self.delivery_profiles),
            "hasSource": self.source is not None,
            "hasBaseRef": self.base_ref is not None,
            "hasWorktreeRoot": self.worktree_root is not None,
            "hasOutputDir": self.output_dir is not None,
            "outputSessionIndex": self.output_session_index,
            "applyToSource": self.apply_to_source,
            "assertionPackCount": len(self.assertion_packs),
            "hasAssertionMapping": self.assertion_mapping is not None,
            "hasTestRunnerConfig": self.test_runner_config is not None,
        }
        if self.project_id is not None:
            result["projectId"] = self.project_id
        return result


def load_project_profile(path: str | Path) -> ProjectProfile:
    profile_path = Path(path).expanduser()
    if not profile_path.is_file():
        raise ProjectProfileError(f"project profile does not exist: {profile_path}")
    profile_path = profile_path.resolve()
    try:
        raw = profile_path.read_text(encoding="utf-8")
        document = json.loads(raw, object_pairs_hook=_duplicate_key_hook)
    except ProjectProfileError:
        raise
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ProjectProfileError(f"cannot read project profile: {error}") from error
    if not isinstance(document, Mapping):
        raise ProjectProfileError("project profile must be a JSON object")
    unknown = sorted(set(document) - _TOP_FIELDS)
    if unknown:
        raise ProjectProfileError(
            "unknown project profile field(s): " + ", ".join(unknown)
        )
    if document.get("schemaVersion") != SCHEMA_VERSION:
        raise ProjectProfileError(
            f"project profile schemaVersion must be {SCHEMA_VERSION!r}"
        )
    base = profile_path.parent
    project_id = document.get("projectId")
    if project_id is not None:
        if not isinstance(project_id, str) or not _PROJECT_RE.fullmatch(project_id):
            raise ProjectProfileError("projectId must be a short project identifier")
    source = None
    if "source" in document:
        source = _relative_path(base, document["source"], "source")
    base_ref = document.get("baseRef")
    if base_ref is not None and (not isinstance(base_ref, str) or not base_ref.strip()):
        raise ProjectProfileError("baseRef must be a non-empty string")
    workspace = document.get("workspace", {})
    if not isinstance(workspace, Mapping):
        raise ProjectProfileError("workspace must be an object")
    unknown_ws = sorted(set(workspace) - _WORKSPACE_FIELDS)
    if unknown_ws:
        raise ProjectProfileError(
            "unknown workspace field(s): " + ", ".join(unknown_ws)
        )
    default_mode = workspace.get("defaultMode")
    if default_mode is not None and default_mode not in WORKSPACE_MODES:
        raise ProjectProfileError(
            "workspace.defaultMode must be auto, isolated_copy or git_worktree"
        )
    allowed_raw = workspace.get("allowedModes", list(PROVIDER_MODES))
    if (
        not isinstance(allowed_raw, list)
        or not allowed_raw
        or any(mode not in PROVIDER_MODES for mode in allowed_raw)
        or len(set(allowed_raw)) != len(allowed_raw)
    ):
        raise ProjectProfileError(
            "workspace.allowedModes must be a non-empty unique list of "
            "isolated_copy/git_worktree"
        )
    allowed = tuple(allowed_raw)
    if default_mode not in (None, "auto") and default_mode not in allowed:
        raise ProjectProfileError(
            "workspace.defaultMode must be included in workspace.allowedModes"
        )
    if default_mode == "git_worktree" and "git_worktree" not in allowed:
        raise ProjectProfileError("workspace.defaultMode git_worktree is not allowed")
    worktree_root = None
    if "worktreeRoot" in workspace:
        worktree_root = _relative_path(
            base, workspace["worktreeRoot"], "workspace.worktreeRoot"
        )
    exclude_raw = workspace.get("exclude", [])
    if not isinstance(exclude_raw, list) or len(exclude_raw) > MAX_EXCLUDE_NAMES:
        raise ProjectProfileError(
            f"workspace.exclude must be a list of at most {MAX_EXCLUDE_NAMES} names"
        )
    workspace_exclude: list[str] = []
    for index, item in enumerate(exclude_raw):
        if (
            not isinstance(item, str)
            or not item
            or len(item) > MAX_EXCLUDE_NAME_CHARS
            or item in (".", "..")
            or "/" in item
            or "\\" in item
            or "\x00" in item
        ):
            raise ProjectProfileError(
                f"workspace.exclude[{index}] must be a plain name, not a path"
            )
        if item in workspace_exclude:
            raise ProjectProfileError(
                f"workspace.exclude has duplicate name: {item}"
            )
        workspace_exclude.append(item)
    symlink_policy = workspace.get("symlinkPolicy", "reject")
    if symlink_policy not in SYMLINK_POLICIES:
        raise ProjectProfileError(
            "workspace.symlinkPolicy must be reject or skip"
        )
    output_dir = None
    if "outputDir" in document:
        output_dir = _relative_path(base, document["outputDir"], "outputDir")
    output_session_index = True
    apply_to_source = False
    output_policy = document.get("outputPolicy", {})
    if not isinstance(output_policy, Mapping):
        raise ProjectProfileError("outputPolicy must be an object")
    unknown_output = sorted(set(output_policy) - _OUTPUT_POLICY_FIELDS)
    if unknown_output:
        raise ProjectProfileError(
            "unknown outputPolicy field(s): " + ", ".join(unknown_output)
        )
    if "sessionIndex" in output_policy:
        output_session_index = output_policy["sessionIndex"]
        if not isinstance(output_session_index, bool):
            raise ProjectProfileError("outputPolicy.sessionIndex must be a boolean")
    if "applyToSource" in output_policy:
        apply_to_source = output_policy["applyToSource"]
        if not isinstance(apply_to_source, bool):
            raise ProjectProfileError("outputPolicy.applyToSource must be a boolean")
    if apply_to_source and allowed != ("isolated_copy",):
        raise ProjectProfileError(
            "outputPolicy.applyToSource requires allowedModes to be exactly "
            "['isolated_copy']"
        )
    assertion_packs: list[Path] = []
    packs_raw = document.get("assertionPacks")
    if packs_raw is not None:
        if not isinstance(packs_raw, list) or not 1 <= len(packs_raw) <= 32:
            raise ProjectProfileError(
                "assertionPacks must contain 1 to 32 pack paths"
            )
        assertion_packs = [
            _relative_path(base, item, f"assertionPacks[{index}]")
            for index, item in enumerate(packs_raw)
        ]
    assertion_mapping = None
    if "assertionMapping" in document:
        assertion_mapping = _relative_path(
            base, document["assertionMapping"], "assertionMapping"
        )
    test_runner = None
    if "testRunnerConfig" in document:
        test_runner = _relative_path(
            base, document["testRunnerConfig"], "testRunnerConfig"
        )
    delivery_profiles_raw = document.get("deliveryProfiles", {})
    if not isinstance(delivery_profiles_raw, Mapping):
        raise ProjectProfileError("deliveryProfiles must be an object")
    delivery_profiles: list[str] = []
    for key, value in delivery_profiles_raw.items():
        if not isinstance(key, str) or not _ID_RE.fullmatch(key):
            raise ProjectProfileError("delivery profile ids must be short identifiers")
        if not isinstance(value, Mapping):
            raise ProjectProfileError("each deliveryProfiles entry must be an object")
        delivery_profiles.append(key)
    return ProjectProfile(
        path=profile_path,
        project_id=project_id,
        source=source,
        base_ref=base_ref.strip() if isinstance(base_ref, str) else None,
        default_workspace_mode=default_mode,
        allowed_workspace_modes=allowed,
        worktree_root=worktree_root,
        workspace_exclude=tuple(workspace_exclude),
        workspace_symlink_policy=symlink_policy,
        output_dir=output_dir,
        output_session_index=output_session_index,
        apply_to_source=apply_to_source,
        assertion_packs=tuple(assertion_packs),
        assertion_mapping=assertion_mapping,
        test_runner_config=test_runner,
        delivery_profiles=tuple(sorted(delivery_profiles)),
    )
