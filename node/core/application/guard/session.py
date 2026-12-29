"""State captured by one execution-guard pre/post-turn boundary check."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from node.core.application.guard.policy import WritePolicy
from node.core.ports.harness import HarnessGuardProfile
from node.core.ports.workspace import WorkspaceHandle


@dataclass
class GuardSession:
    command_id: str
    command_kind: str
    handle: WorkspaceHandle
    policy: WritePolicy
    profile: HarnessGuardProfile
    workspace_dir: Path
    work_dir: Path
    allowed_dir_rules: frozenset[str]
    pre_files: dict[str, dict[str, Any]]
    pre_dirs: dict[str, int]
    dir_writable: dict[str, bool]
    root_writable: bool
    pre_rev: str
    pre_manifest_digest: str
    protected_paths: tuple[str, ...]
    denied_paths: tuple[str, ...]
    writable_files: tuple[str, ...]
    writable_directories: tuple[str, ...]
    evidence: dict[str, Any]
    evidence_path: Path | None
    started_at: str
    evidence_file: str


@dataclass(frozen=True)
class GuardOutcome:
    passed: bool
    reason: str | None
    changed_paths: tuple[str, ...]
    violations: tuple[dict[str, Any], ...]
    evidence: dict[str, Any]
    evidence_path: str | None
    quarantined: bool = False
