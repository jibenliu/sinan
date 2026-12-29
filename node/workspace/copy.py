"""Isolated-copy workspace provider.

This is the safe default provider: every task gets a fresh copy of the project
source and no development session. It implements the same task-level
``WorkspaceProvider`` port as the Git worktree provider so callers do not need
to special-case the copy path.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from node.core.ports.workspace import WorkspaceHandle
from node.workspace.local import LocalWorkspaceManager

NO_SESSION_SUMMARY: dict[str, Any] = {
    "state": "NO_SESSION",
    "sessionId": None,
    "branch": None,
}


class CopyWorkspaceProvider:
    """Prepare and finalize isolated-copy tasks."""

    def __init__(
        self,
        *,
        workspace_manager: LocalWorkspaceManager,
        source: str | os.PathLike[str],
    ) -> None:
        self.workspace_manager = workspace_manager
        self.source = Path(source).expanduser().resolve()

    def prepare_task(
        self,
        *,
        task: Mapping[str, Any],
        task_id: str,
        run_id: str,
        now_text: str,
    ) -> WorkspaceHandle:
        return self.workspace_manager.prepare(str(self.source))

    def finalize_task(
        self,
        *,
        task: Mapping[str, Any],
        run_id: str,
        phase: str,
        now_text: str,
    ) -> dict[str, Any]:
        return dict(NO_SESSION_SUMMARY)

    def task_summary(self, task: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "mode": "isolated_copy",
            "deliveryType": task.get("deliveryType"),
            "sessionId": None,
            "branch": None,
            "reason": "isolated copy provider",
        }
