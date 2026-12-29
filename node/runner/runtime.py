"""NodeRunner construction, main loop, heartbeat and shutdown."""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from node.adapters.sync.http import CoordinatorHttpClient
from node.core.application.context import ContextPolicy
from node.core.application.runtime import (
    NATIVE_CANCEL_REQUESTED_KEY,
    STEER_CLOCK_TOLERANCE_SECONDS,
    NodeRuntime,
)
from node.core.application.verifier import AssertionSpec, DeterministicVerifier
from node.core.ports.harness import HarnessPort
from node.delivery_profiles import DeliveryProfileCatalog
from node.exploration import ProjectExplorer
from node.output_export import validate_output_dir
from node.runner import code_recheck
from node.runner.outputs import flush_one, flush_source_apply
from node.runner.acceptance import acceptance_catalog_for_specs
from node.runner.common import logger
from node.storage.sqlite.store import LocalNodeStore
from node.test_runs import TestSuiteRunner
from node.workspace import LocalWorkspaceManager
from node.workspace.development import DevelopmentWorkspaceProvider
from node.workspace.planner import git_facts, workspace_capability


class RunnerRuntimeMixin:
    """Lifecycle methods for ``NodeRunner`` (init, step, run, close)."""

    def __init__(
        self,
        *,
        coordinator: CoordinatorHttpClient,
        node_id: str,
        capability_ref: str,
        workspace_source: str,
        workspace_root: str,
        store: LocalNodeStore,
        harness: HarnessPort,
        assertion_specs: list[AssertionSpec],
        project_explorer: ProjectExplorer | None = None,
        clock: Callable[[], datetime] | None = None,
        poll_seconds: int = 2,
        plan_ref: str = "S1",
        decision_ref: str = "D1",
        original_action_digest: str = "sha256:original-action",
        replacement_plan_digest: str = "sha256:replacement-plan",
        approval_ttl_seconds: int = 900,
        heartbeat_interval: float | None = 15.0,
        capabilities: list[dict[str, Any]] | None = None,
        project_id: str | None = None,
        harness_name: str | None = None,
        context_policy: ContextPolicy | None = None,
        test_runner: TestSuiteRunner | None = None,
        output_dir: str | os.PathLike[str] | None = None,
        output_session_index: bool = True,
        apply_to_source: bool = False,
        workspace_mode: str = "isolated_copy",
        allowed_workspace_modes: Sequence[str] | None = None,
        worktree_root: str | os.PathLike[str] | None = None,
        workspace_exclude: Sequence[str] | None = None,
        workspace_symlink_policy: str = "reject",
        base_ref: str = "HEAD",
        project_profile: Mapping[str, Any] | None = None,
        delivery_profile_catalog: DeliveryProfileCatalog | None = None,
        cancel_poll_seconds: float = 0.05,
        cancel_remote_poll_seconds: float | None = None,
        steer_clock_tolerance_seconds: float = STEER_CLOCK_TOLERANCE_SECONDS,
        takeover_bundle_max_bytes: int | None = None,
        takeover_bundle_max_files: int | None = None,
        takeover_bundle_max_uncompressed_bytes: int | None = None,
    ) -> None:
        self.coordinator = coordinator
        self.node_id = node_id
        self.capability_ref = capability_ref
        self.workspace_source = workspace_source
        self.workspace_root = workspace_root
        self.store = store
        self.harness = harness
        self.project_id = project_id
        self.harness_name = harness_name
        self.assertion_specs = assertion_specs
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.poll_seconds = max(0, min(int(poll_seconds), 20))
        self.plan_ref = plan_ref
        self.decision_ref = decision_ref
        self.original_action_digest = original_action_digest
        self.replacement_plan_digest = replacement_plan_digest
        self.approval_ttl_seconds = approval_ttl_seconds
        self.heartbeat_interval = heartbeat_interval
        self.cancel_poll_seconds = max(0.01, float(cancel_poll_seconds))
        # Local inbox checks stay fast (cancel_poll_seconds), but the remote
        # coordinator pull used to detect stop/steer while a turn is active is
        # throttled: polling D2 every 50ms produced tens of empty requests per
        # second.  Default: at least one remote poll per second (or the local
        # poll interval if that is larger); tests may pass a shorter value.
        if cancel_remote_poll_seconds is None:
            cancel_remote_poll_seconds = max(self.cancel_poll_seconds, 1.0)
        self.cancel_remote_poll_seconds = max(
            self.cancel_poll_seconds, float(cancel_remote_poll_seconds)
        )
        self.steer_clock_tolerance_seconds = max(
            0.0,
            float(steer_clock_tolerance_seconds),
        )
        self._heartbeat_stop = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None
        if workspace_symlink_policy not in ("reject", "skip"):
            raise ValueError("workspace symlink policy must be reject or skip")
        self.workspace_exclude = tuple(workspace_exclude or ())
        self.workspace_symlink_policy = workspace_symlink_policy
        self.workspace_manager = LocalWorkspaceManager(
            workspace_root,
            default_exclude=(".git", *self.workspace_exclude),
            symlink_policy=workspace_symlink_policy,
        )
        self.workspace_mode = workspace_mode
        self.output_session_index = bool(output_session_index)
        self.apply_to_source = bool(apply_to_source)
        self.allowed_workspace_modes = tuple(
            allowed_workspace_modes
            if allowed_workspace_modes is not None
            else ("isolated_copy", "git_worktree")
        )
        if (
            not self.allowed_workspace_modes
            or any(
                mode not in ("isolated_copy", "git_worktree")
                for mode in self.allowed_workspace_modes
            )
            or len(set(self.allowed_workspace_modes))
            != len(self.allowed_workspace_modes)
        ):
            raise ValueError(
                "allowed workspace modes must be isolated_copy/git_worktree"
            )
        if workspace_mode not in ("auto", "isolated_copy", "git_worktree"):
            raise ValueError("workspace_mode is invalid")
        if (
            workspace_mode != "auto"
            and workspace_mode not in self.allowed_workspace_modes
        ):
            raise ValueError(
                f"workspace mode {workspace_mode} is not allowed by project policy"
            )
        self.project_profile = dict(project_profile) if project_profile else None
        self.delivery_profile_catalog = delivery_profile_catalog
        self.workspace_facts = git_facts(workspace_source)
        self.workspace_provider: DevelopmentWorkspaceProvider | None = None
        if workspace_mode != "isolated_copy":
            self.workspace_provider = DevelopmentWorkspaceProvider(
                store=store,
                workspace_manager=self.workspace_manager,
                project_id=project_id or "",
                source=workspace_source,
                workspace_root=workspace_root,
                node_mode=workspace_mode,
                allowed_modes=self.allowed_workspace_modes,
                worktree_root=worktree_root,
                base_ref=base_ref,
                facts=self.workspace_facts,
                delivery_catalog=self.delivery_profile_catalog,
            )
        self.output_dir: Path | None = None
        if output_dir is not None:
            self.output_dir = validate_output_dir(
                output_dir,
                source_path=workspace_source,
                workspace_root=workspace_root,
            )
        runtime_capabilities = list(
            capabilities
            or [
                {
                    "action": "write",
                    "mode": "MANAGED_WRITE",
                    "modes": ["MANAGED_WRITE", "IMPLEMENT"],
                },
                {"action": "read", "mode": "READ_ONLY"},
            ]
        )
        acceptance_catalog = acceptance_catalog_for_specs(assertion_specs, test_runner)
        if acceptance_catalog:
            runtime_capabilities.append(
                {"type": "acceptanceCatalog", "checks": acceptance_catalog}
            )
        runtime_capabilities.append(
            workspace_capability(
                facts=self.workspace_facts,
                node_mode=workspace_mode,
                allowed_modes=self.allowed_workspace_modes,
                project_profile=self.project_profile,
            )
        )
        verifier = (
            DeterministicVerifier(
                self.workspace_manager,
                test_runner=test_runner,
            )
            if test_runner is not None
            else None
        )
        self.runtime = NodeRuntime(
            node_id=node_id,
            capability_ref=capability_ref,
            coordinator=coordinator,
            store=store,
            capabilities=runtime_capabilities,
            workspace_manager=self.workspace_manager,
            workspace_source=workspace_source,
            workspace_provider=self.workspace_provider,
            harness=harness,
            verifier=verifier,
            clock=self.clock,
            project_id=project_id,
            harness_name=harness_name,
            plan_ref=self.plan_ref,
            assertion_specs=list(assertion_specs),
            project_explorer=project_explorer,
            context_policy=context_policy,
            takeover_bundle_max_bytes=takeover_bundle_max_bytes,
            takeover_bundle_max_files=takeover_bundle_max_files,
            takeover_bundle_max_uncompressed_bytes=(
                takeover_bundle_max_uncompressed_bytes
            ),
        )
        self.runtime.output_retry_handler = self._handle_output_retry

    def step(self) -> dict[str, Any]:
        self._mark_pending_steers_stale()
        watcher = self._start_cancel_watcher()
        try:
            tick = self.runtime.tick(wait_seconds=self.poll_seconds)
        finally:
            self._stop_cancel_watcher(watcher)
            self.store.set_meta(NATIVE_CANCEL_REQUESTED_KEY, "")
        actions = self._reconcile()
        if not self.store.get_current_lease():
            actions.extend(code_recheck.resume(self))
        try:
            flush_one(self)
        except Exception as error:
            logger.warning("output receipt queue unavailable (%s)", type(error).__name__)
        try:
            flush_source_apply(self)
        except Exception as error:
            logger.warning("source apply report queue unavailable (%s)", type(error).__name__)
        return {"tick": tick, "actions": actions}

    def run(self, *, once: bool = False) -> None:
        if not once and self.heartbeat_interval is not None:
            self._start_heartbeat()
        while True:
            result = self.step()
            tick = result["tick"]
            if tick.get("claimed") or tick.get("executed") or result["actions"]:
                logger.info(
                    "tick claimed=%s executed=%s actions=%s",
                    tick.get("claimed"),
                    tick.get("executed"),
                    result["actions"],
                )
            if once:
                return
            if self.poll_seconds == 0:
                time.sleep(0.1)

    def close(self) -> None:
        self._heartbeat_stop.set()
        if self._heartbeat_thread is not None:
            self._heartbeat_thread.join(timeout=5)
            self._heartbeat_thread = None
        close = getattr(self.harness, "close", None)
        if callable(close):
            close()

    def _start_heartbeat(self) -> None:
        if self._heartbeat_thread is not None:
            return
        self._heartbeat_stop.clear()

        def loop() -> None:
            assert self.heartbeat_interval is not None
            while not self._heartbeat_stop.wait(self.heartbeat_interval):
                try:
                    self.runtime.heartbeat()
                except Exception:
                    logger.exception("background heartbeat failed")

        self._heartbeat_thread = threading.Thread(
            target=loop,
            name=f"heartbeat-{self.node_id}",
            daemon=True,
        )
        self._heartbeat_thread.start()
