"""Artifact targets and output policy for accepted task outputs.

``OutputPolicy`` owns the output root safety checks and path layout so callers
do not repeat overlap validation or hard-code ``.artifacts/output``. Per-task
directories remain the primary artifact target. Tasks that belong to a
development session additionally get a per-session index and ``latest``
pointer under ``<root>/sessions/<sessionId>/`` so parallel sessions do not
share a single latest pointer.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

OUTPUT_SCHEMA_VERSION = "1"
DEFAULT_OUTPUT_REL = ".artifacts/output"
SESSIONS_DIR_NAME = "sessions"
SESSION_INDEX_NAME = "index.json"
SESSION_LATEST_NAME = "latest.json"
SESSIONS_INDEX_NAME = "index.json"
MAX_SESSION_TASKS = 256

TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class ArtifactPolicyError(ValueError):
    """The output directory or artifact target is unsafe."""


def paths_overlap(first: Path, second: Path) -> bool:
    return (
        first == second
        or first.is_relative_to(second)
        or second.is_relative_to(first)
    )


def _resolved(value: str | os.PathLike[str], label: str) -> Path:
    raw = Path(value).expanduser()
    if not str(raw).strip():
        raise ArtifactPolicyError(f"{label} must not be empty")
    return raw.resolve()


@dataclass(frozen=True)
class OutputPolicy:
    root: Path
    session_index: bool = True
    sessions_dir: str = SESSIONS_DIR_NAME

    @classmethod
    def resolve(
        cls,
        output_dir: str | os.PathLike[str],
        *,
        source_path: str | os.PathLike[str] | None = None,
        workspace_root: str | os.PathLike[str] | None = None,
        session_index: bool = True,
    ) -> "OutputPolicy":
        root = _resolved(output_dir, "output directory")
        if root == Path(root.anchor):
            raise ArtifactPolicyError("refusing to use the filesystem root")
        for label, protected in (
            ("baseline source", source_path),
            ("workspace root", workspace_root),
        ):
            if protected is None:
                continue
            protected_path = _resolved(protected, label)
            if paths_overlap(root, protected_path):
                raise ArtifactPolicyError(
                    f"output directory must not overlap the {label}: {root}"
                )
        if root.exists() and not root.is_dir():
            raise ArtifactPolicyError(f"output path is not a directory: {root}")
        return cls(root=root, session_index=session_index)

    def task_directory(self, task_id: str) -> Path:
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
            raise ArtifactPolicyError("task id is invalid for output export")
        return self.root / task_id

    def session_directory(self, session_id: str) -> Path:
        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
            raise ArtifactPolicyError("session id is invalid for session output index")
        return self.root / self.sessions_dir / session_id

    def session_index_path(self, session_id: str) -> Path:
        return self.session_directory(session_id) / SESSION_INDEX_NAME

    def session_latest_path(self, session_id: str) -> Path:
        return self.session_directory(session_id) / SESSION_LATEST_NAME

    def sessions_directory(self) -> Path:
        return self.root / self.sessions_dir

    def sessions_index_path(self) -> Path:
        return self.sessions_directory() / SESSIONS_INDEX_NAME


@dataclass(frozen=True)
class ArtifactTarget:
    kind: str
    policy: OutputPolicy
    key: str

    @property
    def directory(self) -> Path:
        if self.kind == "task":
            return self.policy.task_directory(self.key)
        if self.kind == "session":
            return self.policy.session_directory(self.key)
        raise ArtifactPolicyError(f"unsupported artifact target kind: {self.kind}")

    def to_dict(self) -> dict[str, Any]:
        kind = self.kind
        key = self.key
        return {
            "kind": kind,
            "key": key,
            "directory": str(self.directory),
            "relativeDirectory": (
                key
                if kind == "task"
                else f"{self.policy.sessions_dir}/{key}"
            ),
        }


def task_artifact_target(policy: OutputPolicy, task_id: str) -> ArtifactTarget:
    target = ArtifactTarget(kind="task", policy=policy, key=task_id)
    # Validate eagerly so callers fail before writing files.
    target.directory
    return target


def session_artifact_target(policy: OutputPolicy, session_id: str) -> ArtifactTarget:
    target = ArtifactTarget(kind="session", policy=policy, key=session_id)
    target.directory
    return target
