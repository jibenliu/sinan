"""Session-aware workspace provider: planner + Git worktree + copy fallback."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.core.ports.workspace import WorkspaceHandle
from node.workspace.copy import CopyWorkspaceProvider
from node.delivery_profiles import DeliveryProfileCatalog
from node.workspace.git_worktree import GitWorktreeProvider, SessionError
from node.workspace.local import LocalWorkspaceManager
from node.workspace.planner import (
    ExecutionPlan,
    GitFacts,
    git_facts,
    plan_execution,
    task_delivery_type,
)

LOGGER = logging.getLogger("agentconsistency.node")


class DevelopmentWorkspaceProvider:
    """Choose copy vs Git worktree per task, and advance sessions on DONE."""

    def __init__(
        self,
        *,
        store: Any,
        workspace_manager: LocalWorkspaceManager,
        project_id: str,
        source: str | os.PathLike[str],
        workspace_root: str | os.PathLike[str],
        node_mode: str = "auto",
        allowed_modes: Sequence[str] | None = None,
        worktree_root: str | os.PathLike[str] | None = None,
        base_ref: str = "HEAD",
        facts: GitFacts | None = None,
        delivery_catalog: DeliveryProfileCatalog | None = None,
    ) -> None:
        self.store = store
        self.workspace_manager = workspace_manager
        self.project_id = project_id
        self.source = Path(source).expanduser().resolve()
        self.workspace_root = Path(workspace_root).expanduser().resolve()
        if Path(workspace_manager.root).expanduser().resolve() != self.workspace_root:
            raise SessionError(
                "workspace manager root must match the provider workspace root"
            )
        self.node_mode = node_mode
        self.allowed_modes = tuple(
            allowed_modes
            if allowed_modes is not None
            else ("isolated_copy", "git_worktree")
        )
        if (
            not self.allowed_modes
            or any(
                mode not in ("isolated_copy", "git_worktree")
                for mode in self.allowed_modes
            )
            or len(set(self.allowed_modes)) != len(self.allowed_modes)
        ):
            raise SessionError(
                "allowed workspace modes must be isolated_copy/git_worktree"
            )
        if node_mode != "auto" and node_mode not in self.allowed_modes:
            raise SessionError(
                f"node workspace mode {node_mode} is not allowed by project policy"
            )
        self.base_ref = base_ref
        self.delivery_catalog = delivery_catalog
        self.facts = facts if facts is not None else git_facts(self.source)
        self.copy_provider = CopyWorkspaceProvider(
            workspace_manager=workspace_manager,
            source=self.source,
        )
        self._git: GitWorktreeProvider | None = None
        if self.facts.available and self.facts.is_repo_root:
            self._git = GitWorktreeProvider(
                store=store,
                workspace_manager=workspace_manager,
                project_id=project_id,
                repo_root=self.source,
                workspace_root=self.workspace_root,
                worktree_root=worktree_root,
                base_ref=base_ref,
            )
        elif node_mode == "git_worktree":
            raise SessionError(
                "node policy forces git_worktree but the project source is not a Git repository root"
            )

    def plan_for(self, task: Mapping[str, Any]) -> ExecutionPlan:
        return plan_execution(
            task,
            facts=self.facts,
            node_mode=self.node_mode,
            allowed_modes=self.allowed_modes,
            base_ref=self.base_ref,
            delivery_catalog=self.delivery_catalog,
        )

    def prepare_task(
        self,
        *,
        task: Mapping[str, Any],
        task_id: str,
        run_id: str,
        now_text: str,
    ) -> WorkspaceHandle:
        plan = self.plan_for(task)
        for warning in plan.warnings:
            LOGGER.warning(
                "workspace plan for task %s: %s",
                task_id,
                warning,
            )
        if plan.mode == "isolated_copy":
            if task.get("expectedSessionVersion") is not None:
                raise SessionError("selected Git version requires its original worktree")
            return self.copy_provider.prepare_task(
                task=task,
                task_id=task_id,
                run_id=run_id,
                now_text=now_text,
            )
        if self._git is None:
            raise SessionError(
                "git_worktree plan requires a Git repository project root"
            )
        return self._git.prepare_task(
            task=task,
            task_id=task_id,
            run_id=run_id,
            session_id=plan.session_id or "",
            branch=plan.branch or "",
            base_ref=plan.base_ref,
            now_text=now_text,
        )

    def finalize_task(
        self,
        *,
        task: Mapping[str, Any],
        run_id: str,
        phase: str,
        now_text: str,
    ) -> dict[str, Any]:
        if self._git is None:
            return self.copy_provider.finalize_task(
                task=task,
                run_id=run_id,
                phase=phase,
                now_text=now_text,
            )
        return self._git.finalize_task(
            task=task,
            run_id=run_id,
            phase=phase,
            now_text=now_text,
        )

    def task_summary(self, task: Mapping[str, Any]) -> dict[str, Any]:
        """Read-only plan preview for logs/planner tests (never executes)."""
        plan = self.plan_for(task)
        return {
            "mode": plan.mode,
            "deliveryType": plan.delivery_type,
            "sessionId": plan.session_id,
            "branch": plan.branch,
            "baseRef": plan.base_ref,
            "reason": plan.reason,
            "warnings": list(plan.warnings),
            "gitRepoRoot": self.facts.repo_root,
            "gitDirty": self.facts.dirty,
            "delivery": task_delivery_type(task, catalog=self.delivery_catalog),
        }
