"""Worker process supervision for the generic Host.

Each registered project is served by an isolated node-runner worker process.
This module owns the per-project :class:`WorkerRuntime` record and the worker
lifecycle: state/output paths, runner command line and environment, spawning,
exit handling with bounded exponential backoff, idempotent start attempts and
the background supervision loop.

The helpers are mixed into :class:`node.host.manager.HostManager`, which
supplies Host state, locking, configuration and coordinator registration via
``self``; this module does not import the Host facade.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import HostError

logger = logging.getLogger("agentconsistency.host")

WORKER_RETRY_SECONDS = 3.0
WORKER_BACKOFF_MAX_SECONDS = 10.0
WORKER_STABLE_SECONDS = 60.0
WORKER_STOP_GRACE_SECONDS = 5.0


@dataclass
class WorkerRuntime:
    project_id: str
    process: subprocess.Popen[Any] | None = None
    state: str = "pending_registration"
    error: str = ""
    restarts: int = 0
    next_attempt: float = 0.0
    started_at: float = 0.0
    stop_requested: bool = False
    token: str | None = None
    log_path: Path | None = None
    pid: int | None = None


def _log_tail(path: Path | None, limit: int = 2000) -> str:
    if path is None:
        return ""
    try:
        data = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return data[-limit:].strip()


def _terminate_process(proc: subprocess.Popen[Any] | None, grace: float) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
    except (ProcessLookupError, OSError):
        pass
    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, OSError):
        pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


class SupervisionMixin:
    """Spawn, restart, stop and observe one worker process per Host project.

    Expects the hosting class to provide the Host state/lock, runner
    configuration and coordinator registration helpers used below.
    """

    # -- worker supervision ---------------------------------------------------

    def _project_data(self, record: dict[str, Any]) -> Path:
        return self.data_dir / "projects" / record["projectId"]

    def _prepare_project_dirs(self, record: dict[str, Any]) -> None:
        data = self._project_data(record)
        for child in (data, data / "workspaces", data / "worktrees", data / "output"):
            child.mkdir(parents=True, exist_ok=True)

    def _output_configuration(self, record: dict[str, Any]) -> dict[str, Any]:
        """Resolve profile defaults plus an optional Host-local output override."""
        data = self._project_data(record)
        default = (data / "output").resolve()
        apply_to_source = bool(
            (record.get("profileSummary") or {}).get("applyToSource") is True
        )
        try:
            from node.workspace.project_profile import load_project_profile

            loaded = load_project_profile(record["profilePath"])
            if loaded.output_dir is not None:
                default = loaded.output_dir.resolve()
            apply_to_source = loaded.apply_to_source
        except Exception:
            pass
        custom: Path | None = None
        settings = record.get("outputSettings")
        if isinstance(settings, dict):
            if isinstance(settings.get("applyToSource"), bool):
                apply_to_source = settings["applyToSource"]
            raw = settings.get("directory")
            if isinstance(raw, str) and raw.strip():
                custom = Path(raw).expanduser().resolve()
        return {
            "applyToSource": apply_to_source,
            "directory": str(custom) if custom is not None else None,
            "effectiveDirectory": str(custom if custom is not None else default),
            "defaultDirectory": str(default),
        }

    def _worker_paths(self, record: dict[str, Any]) -> dict[str, Any]:
        data = self._project_data(record)
        configuration = self._output_configuration(record)
        output = Path(configuration["effectiveDirectory"])
        # profileSummary intentionally does not carry paths; recover the
        # explicit worktree path by reading the validated profile.
        try:
            from node.workspace.project_profile import load_project_profile

            loaded = load_project_profile(record["profilePath"])
            worktree = (
                loaded.worktree_root
                if loaded.worktree_root is not None
                else data / "worktrees"
            )
        except Exception:
            worktree = data / "worktrees"
        return {
            "data": data,
            "store": data / "node.sqlite3",
            "workspace_root": data / "workspaces",
            "worktree_root": worktree,
            "output_dir": output,
            "apply_to_source": configuration["applyToSource"],
            "log": data / "runner.log",
        }

    def _default_argv(self, record: dict[str, Any]) -> list[str]:
        paths = self._worker_paths(record)
        for key in ("data", "workspace_root", "worktree_root", "output_dir"):
            try:
                paths[key].mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise HostError(
                    "WORKER_DIRS_FAILED",
                    f"cannot prepare {key} directory: {error}",
                    status=500,
                ) from error
        argv = [
            sys.executable,
            "-u",
            "-m",
            "node.runner",
            "--coordinator",
            self.coordinator_url,
            "--node-id",
            record["workerNodeId"],
            "--project-id",
            record["projectId"],
            "--project-profile",
            record["profilePath"],
            "--source",
            record["sourcePath"],
            "--store",
            str(paths["store"]),
            "--workspace-root",
            str(paths["workspace_root"]),
            "--worktree-root",
            str(paths["worktree_root"]),
            "--output-dir",
            str(paths["output_dir"]),
            "--apply-to-source" if paths["apply_to_source"] else "--no-apply-to-source",
            "--harness",
            self.harness,
            "--capability-ref",
            self.capability_ref,
            "--poll-seconds",
            str(self.poll_seconds),
            "--heartbeat-seconds",
            str(self.heartbeat_seconds),
            "--turn-timeout",
            str(self.turn_timeout),
        ]
        for path in self.adapter_manifests:
            argv += ["--adapter-manifest", str(path)]
        if self.harness == "codex":
            argv += [
                "--codex-approval-policy",
                self.codex_approval_policy,
                "--codex-sandbox",
                self.codex_sandbox,
            ]
        elif self.harness == "claude":
            argv += ["--claude-permission-mode", self.claude_permission_mode]
        if self.model:
            argv += ["--model", self.model]
        return argv

    def _worker_env(self, token: str | None) -> dict[str, str]:
        env = dict(os.environ)
        for name in (
            "AC_HARNESS_MANIFESTS",
            "AC_HOST_TOKEN",
            "AC_HOST_ADMIN_TOKEN",
            "AC_HOST_TOKEN_FILE",
            "AC_NODE_TOKEN",
            "AC_NODE_TOKEN_FILE",
        ):
            env.pop(name, None)
        if token:
            env["AC_NODE_TOKEN"] = token
        env["PYTHONUNBUFFERED"] = "1"
        return env

    def _spawn_worker(self, record: dict[str, Any], runtime: WorkerRuntime) -> None:
        token = runtime.token if runtime.token is not None else self._token_for(
            record["workerNodeId"]
        )
        runtime.token = token
        paths = self._worker_paths(record)
        paths["data"].mkdir(parents=True, exist_ok=True)
        paths["log"].parent.mkdir(parents=True, exist_ok=True)
        try:
            argv = (
                self._argv_builder(record)
                if self._argv_builder is not None
                else self._default_argv(record)
            )
        except HostError:
            raise
        except Exception as error:
            runtime.state = "failed"
            runtime.error = f"cannot build worker command: {error}"
            raise HostError(
                "WORKER_START_FAILED",
                runtime.error,
                status=500,
            ) from error
        if not argv or not all(isinstance(item, str) and item for item in argv):
            raise HostError(
                "WORKER_START_FAILED",
                "worker command is empty or invalid",
                status=500,
            )
        log_path = paths["log"]
        try:
            log_handle = open(log_path, "a", encoding="utf-8")
        except OSError as error:
            runtime.state = "failed"
            runtime.error = f"cannot open worker log: {error}"
            raise HostError("WORKER_LOG_FAILED", runtime.error, status=500) from error
        try:
            process = subprocess.Popen(
                argv,
                cwd=str(self._repo_root),
                env=self._worker_env(token),
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as error:
            runtime.state = "failed"
            runtime.error = f"cannot start worker: {error}"
            raise HostError("WORKER_START_FAILED", runtime.error, status=500) from error
        finally:
            try:
                log_handle.close()
            except OSError:
                pass
        runtime.process = process
        runtime.pid = process.pid
        runtime.state = "running"
        runtime.error = ""
        runtime.log_path = log_path
        runtime.started_at = time.monotonic()
        runtime.next_attempt = 0.0
        logger.info(
            "started worker for project %s as node %s (pid %s)",
            record["projectId"],
            record["workerNodeId"],
            process.pid,
        )

    def _handle_exit(
        self,
        record: dict[str, Any],
        runtime: WorkerRuntime,
        code: int,
    ) -> None:
        runtime.process = None
        runtime.pid = None
        if runtime.stop_requested:
            runtime.state = "stopped"
            return
        ran_for = (
            time.monotonic() - runtime.started_at if runtime.started_at else 0.0
        )
        if ran_for > WORKER_STABLE_SECONDS:
            runtime.restarts = 0
        runtime.restarts += 1
        tail = _log_tail(runtime.log_path)
        runtime.error = (
            f"worker exited with code {code}"
            + (f": {tail}" if tail else "")
        )
        if runtime.restarts > self._max_restarts:
            runtime.state = "failed"
            logger.error(
                "worker for project %s failed after %s restarts",
                record["projectId"],
                runtime.restarts,
            )
            return
        delay = min(
            WORKER_BACKOFF_MAX_SECONDS,
            0.25 * (2 ** (runtime.restarts - 1)),
        )
        runtime.state = "restarting"
        runtime.next_attempt = time.monotonic() + delay
        logger.warning(
            "worker for project %s exited (%s); restart %s in %.2fs",
            record["projectId"],
            code,
            runtime.restarts,
            delay,
        )

    def _attempt_start(self, record: dict[str, Any], runtime: WorkerRuntime) -> None:
        """Register (idempotent) and start a pending/restarting worker."""

        token = self._token_for(record["workerNodeId"])
        if self._node_tokens and token is None:
            runtime.state = "failed"
            runtime.error = (
                f"NODE_TOKEN_NOT_CONFIGURED: no token for {record['workerNodeId']}"
            )
            return
        runtime.token = token
        try:
            result = self._register_with_coordinator(record)
            project = result.get("project")
            if not isinstance(project, dict):
                raise HostError(
                    "COORDINATOR_PROTOCOL_ERROR",
                    "coordinator returned no project registration",
                    status=502,
                )
        except HostError as error:
            if error.status in (409, 422) or error.code in {
                "COORDINATOR_AUTH_FAILED",
                "NODE_TOKEN_NOT_CONFIGURED",
            }:
                runtime.state = "degraded"
                runtime.error = f"{error.code}: {error.message}"
                logger.error(
                    "project %s cannot be registered: %s",
                    record["projectId"],
                    runtime.error,
                )
                return
            runtime.state = "pending_registration"
            runtime.error = f"{error.code}: {error.message}"
            runtime.next_attempt = time.monotonic() + self._retry_seconds
            logger.warning(
                "project %s registration deferred: %s",
                record["projectId"],
                runtime.error,
            )
            return
        try:
            self._spawn_worker(record, runtime)
        except HostError as error:
            runtime.state = "failed"
            runtime.error = f"{error.code}: {error.message}"

    def _supervise_loop(self) -> None:
        while not self._stop.wait(0.25):
            with self._lock:
                if self._closed:
                    return
                now = time.monotonic()
                for project_id, runtime in list(self._workers.items()):
                    record = self._record(project_id)
                    if record is None or runtime.stop_requested:
                        continue
                    if runtime.process is not None:
                        code = runtime.process.poll()
                        if code is not None:
                            self._handle_exit(record, runtime, code)
                        continue
                    if runtime.state in {"pending_registration", "restarting"}:
                        if now < runtime.next_attempt:
                            continue
                        self._attempt_start(record, runtime)
