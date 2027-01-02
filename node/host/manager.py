"""Host facade: identity, lifecycle, startup reconciliation and read APIs.

:class:`HostManager` is the single public entry point for a local Host. It
owns the data-directory lock and persistent Host state, reconciles registered
projects at startup, handles coordinator project registration, and serves the
project read projections (list/get/status/browse).

Project onboarding (payload validation, preview, add/remove) lives in
:mod:`node.host.onboarding`, and worker process supervision lives in
:mod:`node.host.supervision`. Both are mixed into :class:`HostManager`, so
``from node.host.manager import HostManager`` remains the stable import path.
"""

from __future__ import annotations

import logging
import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from node.storage.sqlite.store import LocalNodeStore
from node.adapters.registry import AdapterRegistry, manifest_paths_from_env
from node.adapters.sync.http import CoordinatorHttpClient, CoordinatorHttpError

from .code_adapters import load_code_adapters
from .code_profile import active_code
from .discovery import (
    inspect_source,
    list_directories,
    paths_overlap,
    validate_profile_for_source,
)
from .errors import HostError
from .onboarding import OnboardingMixin
from .profile_draft import DraftValidations
from .refresh import RefreshMixin
from .registry import (
    HostLock,
    ensure_admin_token,
    load_or_create_state,
    save_state,
    utc_now,
)
from .supervision import (
    WORKER_RETRY_SECONDS,
    WORKER_STOP_GRACE_SECONDS,
    SupervisionMixin,
    WorkerRuntime,
    _terminate_process,
)

logger = logging.getLogger("agentconsistency.host")

DEFAULT_COORDINATOR = "http://127.0.0.1:8080"
DEFAULT_HOST_PORT = 8787
DEFAULT_HOST_BIND = "127.0.0.1"
DEFAULT_HOST_ID = ""


def _default_repo_root() -> Path:
    env = os.environ.get("AC_REPO_ROOT")
    if isinstance(env, str) and env.strip():
        return Path(env).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


class HostManager(SupervisionMixin, OnboardingMixin, RefreshMixin):
    """Own local project bindings and the workers that serve them.

    One Host process owns one data directory (enforced by an exclusive lock)
    and starts/stops isolated per-project node-runner workers automatically.
    """

    def __init__(
        self,
        *,
        coordinator_url: str = DEFAULT_COORDINATOR,
        data_dir: str | os.PathLike[str],
        harness: str,
        adapter_manifests: Sequence[str | os.PathLike[str]] | None = None,
        code_adapters: str | os.PathLike[str] | None = None,
        host_id: str | None = None,
        host_label: str | None = None,
        capability_ref: str = "K1",
        admin_token: str | None = None,
        shared_node_token: str | None = None,
        node_tokens: Mapping[str, str | Sequence[str]] | None = None,
        repo_root: str | os.PathLike[str] | None = None,
        poll_seconds: int = 2,
        heartbeat_seconds: float = 15.0,
        turn_timeout: float = 300.0,
        codex_approval_policy: str = "never",
        codex_sandbox: str = "workspace-write",
        claude_permission_mode: str = "acceptEdits",
        model: str | None = None,
        argv_builder: Callable[[dict[str, Any]], list[str]] | None = None,
        coordinator_client_factory: Callable[
            [str, str | None], Any
        ]
        | None = None,
        supervise: bool = True,
        retry_seconds: float = WORKER_RETRY_SECONDS,
        max_restarts: int = 5,
        stop_grace_seconds: float = WORKER_STOP_GRACE_SECONDS,
        home: str | os.PathLike[str] | None = None,
    ) -> None:
        if not isinstance(harness, str) or not harness.strip():
            raise HostError("UNKNOWN_HARNESS", "harness is required")
        self.coordinator_url = str(coordinator_url).rstrip("/")
        self.harness = harness.strip()
        # Worker cwd can differ from the Host's. Resolve the operator's paths
        # once, before opening Host state, and leave code loading to the worker.
        try:
            paths = manifest_paths_from_env() if adapter_manifests is None else adapter_manifests
            self.adapter_manifests = tuple(Path(p).expanduser().resolve() for p in paths)
            registry = AdapterRegistry.load(self.adapter_manifests)
        except (OSError, ValueError, RuntimeError) as error:
            raise HostError("INVALID_ADAPTER_MANIFEST", str(error)) from error
        registration = registry.get(self.harness)
        if registration is None:
            raise HostError(
                "UNKNOWN_HARNESS",
                f"Unregistered harness {self.harness!r}. Select codex or claude, "
                "or supply --adapter-manifest PATH or AC_HARNESS_MANIFESTS.",
            )
        self._draft_write_capable = registration.manifest["capabilities"]["writeBoundary"] in {
            "native-sandbox", "guard-only",
        }
        # The Host can restrict either built-in adapter below its declared
        # capabilities. The worker still enforces its own guard on every task.
        if self.harness == "claude":
            self._draft_write_capable &= claude_permission_mode == "acceptEdits"
        elif self.harness == "codex":
            self._draft_write_capable &= (
                codex_sandbox == "workspace-write" and codex_approval_policy in ("never", "on-request")
            )
        self._draft_validations = DraftValidations()
        # A test run can take seconds. Never hold the project lock while it runs.
        self._code_probe = threading.Lock()
        self._code_adapters = load_code_adapters(code_adapters)
        self.capability_ref = capability_ref
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._closed = False
        self._supervise = supervise
        self._argv_builder = argv_builder
        self._client_factory = coordinator_client_factory
        self._home = Path(home).expanduser().resolve() if home is not None else None
        self._repo_root = (
            Path(repo_root).expanduser().resolve()
            if repo_root is not None
            else _default_repo_root()
        )
        self.poll_seconds = int(poll_seconds)
        self.heartbeat_seconds = float(heartbeat_seconds)
        self.turn_timeout = float(turn_timeout)
        self.codex_approval_policy = codex_approval_policy
        self.codex_sandbox = codex_sandbox
        self.claude_permission_mode = claude_permission_mode
        self.model = model
        self._shared_node_token = shared_node_token
        self._node_tokens: dict[str, str] = {}
        for node_id, value in (node_tokens or {}).items():
            if isinstance(value, str):
                token = value.split(",", 1)[0].strip()
            elif isinstance(value, Sequence) and value:
                token = str(value[0]).strip()
            else:
                token = ""
            if token:
                self._node_tokens[node_id] = token
        self._retry_seconds = max(0.05, float(retry_seconds))
        self._max_restarts = max(0, int(max_restarts))
        self._stop_grace_seconds = max(0.1, float(stop_grace_seconds))
        self._supervisor: threading.Thread | None = None
        self._workers: dict[str, WorkerRuntime] = {}
        self._host_token = ""
        self._state: dict[str, Any] = {}
        self._lock_handle: HostLock | None = None
        self._open(
            host_id=host_id,
            host_label=host_label,
            admin_token=admin_token,
        )
        if self._supervise:
            self._supervisor = threading.Thread(
                target=self._supervise_loop,
                name="sinan-host-supervisor",
                daemon=True,
            )
            self._supervisor.start()

    # -- identity / lifecycle -------------------------------------------------

    def _open(
        self,
        *,
        host_id: str | None,
        host_label: str | None,
        admin_token: str | None,
    ) -> None:
        lock = HostLock(self.data_dir)
        lock.acquire()
        self._lock_handle = lock
        try:
            self._state = load_or_create_state(
                self.data_dir,
                host_id=host_id,
                host_label=host_label,
            )
            self._host_token = ensure_admin_token(self.data_dir, admin_token)
            self._reconcile_local_projects()
        except Exception:
            lock.release()
            self._lock_handle = None
            raise

    @property
    def host_id(self) -> str:
        return str(self._state["hostId"])

    @property
    def host_label(self) -> str:
        return str(self._state["hostLabel"])

    @property
    def admin_token(self) -> str:
        return self._host_token

    @property
    def repo_root(self) -> Path:
        return self._repo_root

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._stop.set()
        if self._supervisor is not None and self._supervisor.is_alive():
            self._supervisor.join(timeout=5.0)
        with self._lock:
            for runtime in self._workers.values():
                runtime.stop_requested = True
                _terminate_process(runtime.process, self._stop_grace_seconds)
                runtime.process = None
                runtime.pid = None
                runtime.state = "stopped"
            if self._lock_handle is not None:
                self._lock_handle.release()
                self._lock_handle = None

    def _reconcile_local_projects(self) -> None:
        now = time.monotonic()
        state_changed = False
        project_ids = [
            record["projectId"] for record in self._state.get("projects", [])
        ]
        for record in self._state.get("projects", []):
            runtime = WorkerRuntime(project_id=record["projectId"])
            runtime.next_attempt = now
            self._workers[record["projectId"]] = runtime
            try:
                source = inspect_source(
                    record["sourcePath"],
                    requested_kind=record["kind"],
                    home=self._home,
                )
                if source["fingerprint"] != record["sourceFingerprint"]:
                    raise HostError(
                        "PROJECT_SOURCE_CHANGED",
                        "project directory or Git layout changed since registration",
                        status=409,
                    )
                if paths_overlap(source["path"], self.data_dir):
                    raise HostError(
                        "HOST_DATA_OVERLAP",
                        "project directory overlaps Host data/state directory",
                        status=409,
                    )
                profile = validate_profile_for_source(
                    Path(record["profilePath"]),
                    source=source,
                    explicit=True,
                )
                self._check_profile_output_paths(
                    profile,
                    project_id=record["projectId"],
                )
                summary = profile["summary"]
                if record.get("profileSummary") != summary:
                    record["profileSummary"] = summary
                    record["updatedAt"] = utc_now()
                    state_changed = True
            except HostError as error:
                runtime.state = "degraded"
                runtime.error = f"{error.code}: {error.message}"
                logger.error(
                    "project %s is degraded: %s",
                    record["projectId"],
                    runtime.error,
                )
                continue
            runtime.state = "pending_registration"
        # Overlap between local records is also a degraded condition.
        for project_id in project_ids:
            record = self._record(project_id)
            if record is None:
                continue
            runtime = self._workers[project_id]
            if runtime.state != "pending_registration":
                continue
            for other in self._state.get("projects", []):
                if other["projectId"] == project_id:
                    continue
                if paths_overlap(
                    Path(record["sourcePath"]),
                    Path(other["sourcePath"]),
                ):
                    runtime.state = "degraded"
                    runtime.error = (
                        "PROJECT_PATH_OVERLAP: overlaps registered project "
                        f"{other['projectId']}"
                    )
                    break
        if state_changed:
            try:
                save_state(self.data_dir, self._state)
            except OSError as error:
                raise HostError(
                    "HOST_STATE_WRITE_FAILED",
                    f"cannot persist refreshed profile metadata: {error}",
                    status=500,
                ) from error

    # -- state helpers --------------------------------------------------------

    def recheck_candidate(self, payload: dict[str, Any]) -> dict[str, Any]:
        fields = {"projectId", "taskId", "runId", "bundleId"}
        body = self._reject_unknown(payload, allowed=fields | {"confirmTestRun"})
        if body.get("confirmTestRun") is not True or any(
            not isinstance(body.get(key), str) or not 0 < len(body[key]) <= 128 for key in fields
        ):
            raise HostError("INVALID_REQUEST", "Select and confirm one existing check.")
        with self._lock:
            project_id = body["projectId"]
            record = self._record(project_id)
            worker = self._workers.get(project_id)
            if record and worker and worker.state == "running" and not self._closed:
                try:
                    queued = LocalNodeStore.queue_code_recheck(
                        self._project_data(record) / "node.sqlite3", project_id, record["workerNodeId"],
                        body["taskId"], body["runId"], body["bundleId"],
                    )
                except (sqlite3.Error, OSError, ValueError):
                    queued = False
                if queued:
                    return {"queued": True, "bundleId": body["bundleId"]}
        raise HostError("RECHECK_UNAVAILABLE", "Check the worker or refresh the task.", status=409)

    def _record(self, project_id: str) -> dict[str, Any] | None:
        for record in self._state.get("projects", []):
            if record.get("projectId") == project_id:
                return record
        return None

    def _token_for(self, node_id: str) -> str | None:
        if self._node_tokens:
            return self._node_tokens.get(node_id)
        return self._shared_node_token

    def _require_token_for_add(self, node_id: str) -> str | None:
        token = self._token_for(node_id)
        if self._node_tokens and token is None:
            raise HostError(
                "NODE_TOKEN_NOT_CONFIGURED",
                f"no node token is configured for worker {node_id}; provision it "
                "in the Host node-token map or use a shared node token",
                status=422,
            )
        return token

    def _client(self, node_id: str, token: str | None) -> Any:
        if self._client_factory is not None:
            return self._client_factory(node_id, token)
        return CoordinatorHttpClient(
            self.coordinator_url,
            node_id=node_id,
            node_token=token,
        )

    def _coordinator_error(
        self,
        error: CoordinatorHttpError,
        *,
        action: str,
    ) -> HostError:
        if error.status == 0:
            return HostError(
                "COORDINATOR_UNAVAILABLE",
                f"coordinator is unreachable while {action}",
                status=503,
            )
        if error.status == 409:
            return HostError(
                error.code or "PROJECT_CONFLICT",
                error.message or f"coordinator rejected {action}",
                status=409,
                details=(
                    {"coordinator": error.details}
                    if isinstance(error.details, dict)
                    else {}
                ),
            )
        if error.status in (400, 422):
            return HostError(
                error.code or "INVALID_REQUEST",
                error.message or f"coordinator rejected {action}",
                status=422,
            )
        if error.status in (401, 403):
            return HostError(
                "COORDINATOR_AUTH_FAILED",
                f"coordinator rejected node authentication while {action}",
                status=502,
            )
        return HostError(
            "COORDINATOR_ERROR",
            error.message or f"coordinator failed while {action}",
            status=502,
        )

    def _registration_payload(self, record: dict[str, Any]) -> dict[str, Any]:
        return {
            "projectId": record["projectId"],
            "displayName": record["displayName"],
            "kind": record["kind"],
            "sourceLabel": record["sourceLabel"],
            "sourceFingerprint": record["sourceFingerprint"],
            "hostId": self.host_id,
            "hostLabel": self.host_label,
            "gitRemoteIdentity": record.get("gitRemoteIdentity"),
            "profileSummary": record.get("profileSummary") or {},
        }

    def _registration_key(self, record: dict[str, Any]) -> str:
        return (
            f"project-register:{self.host_id}:{record['workerNodeId']}:"
            f"{record['projectId']}:{record['sourceFingerprint']}"
        )

    def _register_with_coordinator(self, record: dict[str, Any], *, require_idle: bool = False) -> dict[str, Any]:
        node_id = record["workerNodeId"]
        token = self._require_token_for_add(node_id)
        client = self._client(node_id, token)
        payload = self._registration_payload(record)
        key = self._registration_key(record)
        if require_idle:
            payload["requireIdle"] = True
            key = f"project-refresh:{secrets.token_hex(24)}"
        try:
            result = client.register_project(
                node_id,
                payload=payload,
                idempotency_key=key,
            )
        except CoordinatorHttpError as error:
            raise self._coordinator_error(error, action="registering project") from error
        project = result.get("project") if isinstance(result, dict) else None
        if not isinstance(project, dict) or project.get("projectId") != record["projectId"]:
            raise HostError(
                "COORDINATOR_PROTOCOL_ERROR",
                "coordinator returned an unexpected project registration response",
                status=502,
            )
        return result

    # -- read projections -----------------------------------------------------

    def _project_view(self, record: dict[str, Any]) -> dict[str, Any]:
        runtime = self._workers.get(record["projectId"])
        active = active_code(self.data_dir, record)
        reset_kind = self._profile_reset_kind(record, active)
        worker: dict[str, Any] = {
            "nodeId": record["workerNodeId"],
            "state": runtime.state if runtime is not None else "unknown",
            "pid": runtime.pid if runtime is not None else None,
            "restarts": runtime.restarts if runtime is not None else 0,
            "error": runtime.error if runtime is not None else "",
            "logPath": (
                str(runtime.log_path)
                if runtime is not None and runtime.log_path is not None
                else str(self._project_data(record) / "runner.log")
            ),
        }
        return {
            "projectId": record["projectId"],
            "displayName": record["displayName"],
            "kind": record["kind"],
            "sourcePath": record["sourcePath"],
            "profilePath": record["profilePath"],
            "sourceLabel": record["sourceLabel"],
            "sourceFingerprint": record["sourceFingerprint"],
            "gitRemoteIdentity": record.get("gitRemoteIdentity"),
            "profileSummary": record.get("profileSummary") or {},
            "outputSettings": self._output_configuration(record),
            "testSetup": self._current_test_setup(record),
            "canConfigureTestSetup": bool(
                self._draft_write_capable and active is not None and active.modules
            ),
            "profileResetKind": reset_kind,
            "canResetProfile": bool(self._draft_write_capable and reset_kind is not None),
            "canRefreshCode": self._draft_write_capable and active is not None,
            "worker": worker,
            "createdAt": record.get("addedAt"),
            "updatedAt": record.get("updatedAt"),
        }

    def list_projects(self) -> dict[str, Any]:
        with self._lock:
            projects = [
                self._project_view(record)
                for record in sorted(
                    self._state.get("projects", []),
                    key=lambda item: item["projectId"],
                )
            ]
            return {"projects": projects}

    def get_project(self, project_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._record(project_id)
            if record is None:
                raise HostError("PROJECT_NOT_FOUND", "project not found", status=404)
            return {"project": self._project_view(record)}

    def status(self) -> dict[str, Any]:
        with self._lock:
            workers = list(self._workers.values())
            running = sum(1 for item in workers if item.state == "running")
            states: dict[str, int] = {}
            for item in workers:
                states[item.state] = states.get(item.state, 0) + 1
            return {
                "hostId": self.host_id,
                "hostLabel": self.host_label,
                "coordinator": self.coordinator_url,
                "harness": self.harness,
                "dataDir": str(self.data_dir),
                "projectCount": len(self._state.get("projects", [])),
                "runningWorkers": running,
                "workerStates": states,
                "nodeTokenMode": (
                    "per-node"
                    if self._node_tokens
                    else ("shared" if self._shared_node_token else "none")
                ),
            }

    def browse(self, path: str | None) -> dict[str, Any]:
        return list_directories(path, home=self._home)
