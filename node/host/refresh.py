"""Recheck a Host-generated code profile and activate it for future tasks."""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .code_draft import CodeDraft, code_drafts, select_draft
from .code_profile import ActiveCode, active_code, code_digest
from .discovery import inspect_source, validate_profile_for_source
from .errors import HostError
from .profile_draft import Validation, check_copy_source, stale_draft
from .registry import save_state, utc_now
from .supervision import WorkerRuntime, _terminate_process


@contextmanager
def _idle_inbox(path: Path, *, required: bool):
    """Workers persist commands before claiming. Hold the inbox write lock
    across the handoff so neither process can start work mid-switch."""
    if not required and not path.exists():
        yield
        return
    conn = None
    try:
        try:
            conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.25)
            conn.execute("BEGIN EXCLUSIVE")
            lease = conn.execute("SELECT value FROM node_meta WHERE key='current_lease'").fetchone()
            pending = conn.execute("SELECT 1 FROM node_inbox WHERE status IN ('PENDING', 'CLAIMED') LIMIT 1")
            queued = conn.execute("SELECT 1 FROM node_code_rechecks WHERE state='queued' LIMIT 1")
            busy = (lease and json.loads(lease[0]) != {}) or pending.fetchone() or queued.fetchone()
        except (sqlite3.Error, OSError, TypeError, ValueError):
            busy = True
        if busy:
            raise HostError("PROJECT_HAS_ACTIVE_TASKS", "Wait for the worker to be idle.", status=409)
        yield
    finally:
        if conn is not None:
            conn.close()


class RefreshMixin:
    def refresh_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        check = {"validateCodeDraft", "confirmTestRun"}
        apply = {"codeRevision", "confirmCodeDraft", "validationId"}
        body = self._reject_unknown(payload, allowed=check | apply | {
            "projectId", "relatedRevisions", "confirmOperatorRun",
        })
        project_id = self._validate_project_id(body.get("projectId"))
        scan = set(body) == {"projectId"}
        validate = (set(body) - {"projectId", "relatedRevisions", "confirmOperatorRun"} == check
                    and body.get("confirmTestRun") is True)
        activate = (set(body) - {"projectId", "relatedRevisions"} == apply
                    and body.get("confirmCodeDraft") is True)
        if not (scan or validate or activate):
            raise HostError("INVALID_REQUEST", "Inspect, validate or confirm one project update.")
        with self._lock:
            record = self._record(project_id)
            if not record:
                raise HostError("PROJECT_NOT_FOUND", "project not found", status=404)
            prior = active_code(self.data_dir, record)
            if not self._draft_write_capable or not prior:
                raise HostError("REFRESH_UNAVAILABLE", "Select a Host-managed code starter.", status=409)
            source = inspect_source(record["sourcePath"], requested_kind=record["kind"], home=self._home)
            self._check_code_origin(source, prior)
            plans = code_drafts(source, True, self._code_adapters)
            view = {"projectId": project_id, "codeDrafts": [plan.preview() for plan in plans],
                    "previousCount": sum(len(m.cases) for m in prior.modules),
                    "needsCode": not prior.modules, **prior.view()}
            if scan:
                view["changedSources"] = prior.changed_sources(source["path"], plans)
                return view
            selected = self._select_code(plans, body, validate=validate)
            prior.check_selection(selected)
            if activate:
                if not self._code_probe.acquire(blocking=False):
                    raise HostError("TEST_ALREADY_RUNNING", "A local test check is in progress.", status=409)
                try:
                    entry = self._draft_validations.consume(
                        body["validationId"], selected.validation_revision, binding=prior.binding,
                    )
                    current = self._activate_code(record, source, prior, selected, entry)
                    return {**view, "needsCode": False, **current.view(),
                            "validation": entry.summary, "applied": True}
                finally:
                    self._code_probe.release()
        # The slow probe never holds the project lock. A removal or external
        # profile change during this interval invalidates the review.
        return {
            **view,
            **self._validate_code(
                source, selected, prior,
                test_setup=self._current_test_setup(record),
            ),
        }

    def _activate_code(self, record: dict[str, Any], source: dict[str, Any], prior: ActiveCode,
                       selected: CodeDraft, entry: Validation) -> ActiveCode:
        check_copy_source(
            source["path"],
            exclude=entry.draft.workspace_exclude,
            symlink_policy=entry.draft.workspace_symlink_policy,
        )
        directory = Path(tempfile.mkdtemp(dir=self.data_dir, prefix="profile-"))
        try:
            path = entry.draft.write(directory)
            profile = validate_profile_for_source(path, source=source, explicit=True)
            self._check_profile_against_existing(profile, source_path=source["path"], project_id=record["projectId"])
            update = {**record, "profilePath": str(path), "profileSummary": profile["summary"],
                      "hostCodeDigest": code_digest(entry.draft), "updatedAt": utc_now()}
            candidate = active_code(self.data_dir, update)
            if (not candidate or len(candidate.modules) != len(selected.modules)
                    or (prior.modules and update["profileSummary"] != record["profileSummary"])):
                raise stale_draft()
            candidate.check_selection(selected)
            self._switch_profile(record, update, prior, selected, entry)
            return candidate
        except Exception:
            # The old profile is immutable. Never delete an installed directory.
            if self._record(record["projectId"]) is record:
                shutil.rmtree(directory)
            raise

    def _switch_profile(self, record: dict[str, Any], update: dict[str, Any], prior: ActiveCode,
                        selected: CodeDraft, entry: Validation) -> None:
        def verify() -> None:
            current = inspect_source(
                record["sourcePath"], requested_kind=record["kind"], home=self._home
            )
            self._check_code_origin(current, prior)
            select_draft(
                code_drafts(current, self._draft_write_capable, self._code_adapters),
                selected.revision,
                [peer.revision for peer in selected.related] or None,
            )
            if entry.expires <= time.monotonic() or not active_code(self.data_dir, update):
                raise stale_draft()

        self._install_profile_update(record, update, prior, verify)

    def _install_profile_update(self, record: dict[str, Any], update: dict[str, Any],
                                prior: ActiveCode, verify: Callable[[], None]) -> None:
        """Install one reviewed profile behind the idle guard with rollback."""
        project_id = record["projectId"]
        old = self._workers[project_id]
        running = old.process is not None and old.process.poll() is None
        replacement = WorkerRuntime(project_id, token=old.token)
        store = self._project_data(record) / "node.sqlite3"
        with _idle_inbox(store, required=running and self._argv_builder is None):
            if running:
                _terminate_process(old.process, self._stop_grace_seconds)
                if old.process.poll() is None:
                    raise HostError("WORKER_STOP_FAILED", "Worker is still running.", status=409)
            try:
                # The old worker must not advertise stale capabilities after
                # the coordinator verifies idleness and clears its directory entry.
                self._register_with_coordinator(update, require_idle=True)
                verify()
                if running:
                    self._spawn_worker(update, replacement)
                    try:
                        replacement.process.wait(timeout=0.15)
                    except subprocess.TimeoutExpired:
                        pass
                    else:
                        raise HostError("WORKER_START_FAILED", "Replacement worker exited.", status=500)
                    verify()
                state = {**self._state, "projects": [
                    update if item is record else item for item in self._state["projects"]
                ]}
                try:
                    save_state(self.data_dir, state)
                except OSError as error:
                    raise HostError("HOST_STATE_WRITE_FAILED", "Cannot save the updated profile.", status=500) from error
                self._state = state
                if running:
                    self._workers[project_id] = replacement
            except Exception:
                if running:
                    _terminate_process(replacement.process, self._stop_grace_seconds)
                    if replacement.process and replacement.process.poll() is None:
                        # Keep tracking this process. Never run two workers with
                        # the same node identity, even if the OS cannot stop one.
                        replacement.state = "degraded"
                        replacement.error = "Cannot stop the replacement worker."
                        self._workers[project_id] = replacement
                        raise HostError("WORKER_STOP_FAILED", replacement.error, status=500)
                    old.process = old.pid = None
                    try:
                        self._spawn_worker(record, old)
                    except (OSError, HostError) as error:
                        old.state = "restarting" if self._supervise else "failed"
                        old.error = "Cannot restart the original worker."
                        raise HostError("WORKER_RESTORE_FAILED", old.error, status=500) from error
                raise
