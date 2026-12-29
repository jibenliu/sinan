"""Project onboarding for the generic Host.

Owns the local project-management surface: payload and identifier validation,
profile/path safety checks against the Host data directory and already
registered projects, the read-only preview used by the admin UI, and the
coordinator-coordinated add/remove flows including rollback of partial
registrations.

The helpers are mixed into :class:`node.host.manager.HostManager`, which
supplies Host state, locking, worker supervision and coordinator client
helpers through ``self``; this module does not import the Host facade.
"""

from __future__ import annotations

import json
import logging
import secrets
import shlex
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from node.adapters.sync.http import CoordinatorHttpError
from node.test_runs import TestConfigError, parse_test_runner_config

from .code_draft import CodeDraft, code_drafts, probe_code, select_draft
from .code_profile import ActiveCode, active_code, code_digest
from .discovery import (
    NODE_ID_RE,
    PROJECT_ID_RE,
    discover_profile_candidates,
    inspect_source,
    paths_overlap,
    preview_profile_candidates,
    suggested_checks,
    validate_profile_for_source,
)
from .errors import HostError
from .profile_draft import (
    DRAFT_KINDS,
    ProfileDraft,
    build_draft,
    build_workspace_draft,
    check_copy_source,
    stale_draft,
)
from .registry import save_state, utc_now
from .supervision import WorkerRuntime, _terminate_process

logger = logging.getLogger("agentconsistency.host")


class OnboardingMixin:
    """Validate, preview, add and remove projects for a Host.

    Expects the hosting class to provide Host state/lock, worker supervision
    helpers and coordinator client/registration helpers used below.
    """

    # -- local validation -----------------------------------------------------

    def _check_profile_output_paths(
        self,
        profile: dict[str, Any],
        *,
        project_id: str,
    ) -> None:
        for label in ("outputDir", "worktreeRoot"):
            raw = profile.get(label)
            if not raw:
                continue
            path = Path(raw)
            for record in self._state.get("projects", []):
                if record["projectId"] == project_id:
                    continue
                if paths_overlap(path, Path(record["sourcePath"])):
                    raise HostError(
                        "PROFILE_PATH_OVERLAP",
                        f"profile {label} overlaps registered project "
                        f"{record['projectId']}",
                        status=409,
                    )

    def _path_checks(
        self,
        source: dict[str, Any],
        *,
        ignore_project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        errors: list[dict[str, Any]] = []
        if paths_overlap(source["path"], self.data_dir):
            errors.append(
                {
                    "code": "HOST_DATA_OVERLAP",
                    "message": (
                        "project directory overlaps the Host data/state "
                        "directory; choose a project outside Host state"
                    ),
                }
            )
        for record in self._state.get("projects", []):
            if ignore_project_id and record["projectId"] == ignore_project_id:
                continue
            other = Path(record["sourcePath"])
            if source["path"] == other:
                errors.append(
                    {
                        "code": "PROJECT_PATH_ALREADY_REGISTERED",
                        "message": "this directory is already registered",
                        "details": {"projectId": record["projectId"]},
                    }
                )
            elif paths_overlap(source["path"], other):
                errors.append(
                    {
                        "code": "PROJECT_PATH_OVERLAP",
                        "message": (
                            "directory overlaps registered project "
                            f"{record['projectId']}; each file must belong to one project"
                        ),
                        "details": {"projectId": record["projectId"]},
                    }
                )
        return errors

    def _check_profile_against_existing(
        self,
        profile: dict[str, Any],
        *,
        source_path: Path,
        project_id: str | None,
    ) -> None:
        for label in ("outputDir", "worktreeRoot"):
            raw = profile.get(label)
            if not raw:
                continue
            path = Path(raw)
            if paths_overlap(path, source_path):
                raise HostError(
                    "PROFILE_PATH_OVERLAP",
                    f"profile {label} must stay outside the project source",
                    status=422,
                )
            for record in self._state.get("projects", []):
                if project_id and record["projectId"] == project_id:
                    continue
                if paths_overlap(path, Path(record["sourcePath"])):
                    raise HostError(
                        "PROFILE_PATH_OVERLAP",
                        f"profile {label} overlaps registered project "
                        f"{record['projectId']}",
                        status=409,
                    )

    @staticmethod
    def _reject_unknown(payload: Any, *, allowed: set[str]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise HostError("INVALID_REQUEST", "request body must be a JSON object")
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise HostError(
                "INVALID_REQUEST",
                "unknown field(s): " + ", ".join(unknown),
            )
        return payload

    @staticmethod
    def _validate_display_name(value: Any, fallback: str) -> str:
        if value is None:
            return fallback
        if not isinstance(value, str) or not value.strip():
            raise HostError("INVALID_REQUEST", "displayName must be a non-empty string")
        text = value.strip()
        if len(text) > 80:
            raise HostError("INVALID_REQUEST", "displayName must be at most 80 characters")
        if any(ord(char) < 32 or ord(char) == 127 for char in text):
            raise HostError("INVALID_REQUEST", "displayName must not contain control characters")
        return text

    @staticmethod
    def _validate_project_id(value: Any) -> str:
        if not isinstance(value, str) or not PROJECT_ID_RE.fullmatch(value):
            raise HostError(
                "INVALID_PROJECT_ID",
                "projectId must start with a letter and contain only letters, "
                "digits, '.', '_' or '-' (at most 64 characters)",
                status=422,
            )
        return value

    @staticmethod
    def _validate_node_id(value: Any) -> str:
        if not isinstance(value, str) or not NODE_ID_RE.fullmatch(value):
            raise HostError(
                "INVALID_NODE_ID",
                "nodeId is invalid",
                status=422,
            )
        return value

    def _derive_node_id(self, project_id: str | None) -> str:
        if project_id is not None:
            candidate = f"{self.host_id}:{project_id}"
            if len(candidate) <= 128 and NODE_ID_RE.fullmatch(candidate):
                return candidate
        for _ in range(8):
            candidate = f"{self.host_id}:w-{secrets.token_hex(4)}"
            if NODE_ID_RE.fullmatch(candidate) and candidate not in self._workers:
                return candidate
        raise HostError("NODE_ID_EXHAUSTED", "could not allocate a worker node id", status=500)

    # -- preview --------------------------------------------------------------

    @staticmethod
    def _select_code(plans: list[CodeDraft], body: dict[str, Any], *, validate: bool) -> CodeDraft:
        key = "validateCodeDraft" if validate else "codeRevision"
        if "relatedRevisions" in body and body["relatedRevisions"] is None:
            raise HostError("INVALID_REQUEST", "Related modules must be a nonempty list.")
        selected = select_draft(plans, body.get(key), body.get("relatedRevisions"))
        if validate and ((selected.adapter and body.get("confirmOperatorRun") is not True)
                         or (not selected.adapter and "confirmOperatorRun" in body)):
            raise HostError("INVALID_REQUEST", "Explicitly confirm the test execution permissions.")
        return selected

    def _check_code_origin(self, source: dict[str, Any], prior: ActiveCode | None) -> None:
        project_id = prior.project_id if prior else None
        if (self._closed or self._path_checks(source, ignore_project_id=project_id)
                or discover_profile_candidates(source["path"])):
            raise stale_draft()
        if prior:
            record = self._record(project_id)
            if (not record or source["fingerprint"] != record["sourceFingerprint"]
                    or active_code(self.data_dir, record) != prior):
                raise stale_draft()

    def _current_test_setup(self, record: dict[str, Any]) -> dict[str, Any] | None:
        """Uniform optional setup command from a generated code profile."""
        try:
            path = Path(record["profilePath"])
            if path.name != "project.json" or path.parent.parent != self.data_dir:
                return None
            runner = json.loads(
                (path.parent / "runner.json").read_text(encoding="utf-8")
            )
            suites = parse_test_runner_config(runner)
        except (OSError, UnicodeDecodeError, ValueError, TestConfigError):
            return None
        pairs = [
            (suite.setup_command, suite.setup_timeout_seconds)
            for suite in suites.values()
        ]
        if not pairs or any(command is None for command, _timeout in pairs):
            return None
        if len(set(pairs)) != 1:
            return None
        command, timeout = pairs[0]
        return {
            "command": list(command),
            "commandText": shlex.join(command),
            "timeoutSeconds": timeout,
        }

    def _profile_reset_kind(
        self, record: dict[str, Any], active: ActiveCode | None = None,
    ) -> str | None:
        """Which Host-managed profile change is meaningful for this record."""
        active = active if active is not None else active_code(self.data_dir, record)
        if active is None:
            return None
        if active.modules:
            return "remove-tests"
        try:
            path = Path(record["profilePath"])
            pack = json.loads(
                (path.parent / "checks.json").read_text(encoding="utf-8")
            )
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        if not isinstance(pack, dict):
            return None
        assertions = pack.get("assertions")
        ids = (
            [item.get("assertionId") for item in assertions if isinstance(item, dict)]
            if isinstance(assertions, list)
            else []
        )
        if pack.get("acceptanceId") == "AGENTWORK" and any(
            isinstance(item, str) and item.startswith("ANALYSISDOC") for item in ids
        ):
            return None
        return "use-workspace"

    def _validate_code(
        self, source: dict[str, Any], draft: CodeDraft,
        prior: ActiveCode | None = None,
        *,
        test_setup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self._code_probe.acquire(blocking=False):
            raise HostError("TEST_ALREADY_RUNNING", "A local test check is in progress.", status=409)
        try:
            with self._lock:
                self._check_code_origin(source, prior)
                binding = prior.binding if prior else ()
                previous = self._draft_validations.previous_code_check(draft.validation_revision, binding)
                if previous:
                    return previous
            summary, checked = probe_code(
                draft, source, self.data_dir,
                setup_command=(
                    tuple(test_setup["command"]) if test_setup is not None else None
                ),
                setup_timeout_seconds=(
                    int(test_setup["timeoutSeconds"])
                    if test_setup is not None else None
                ),
            )
            with self._lock:
                current = inspect_source(str(source["path"]), requested_kind=source["kind"], home=self._home)
                self._check_code_origin(current, prior)
                select_draft(code_drafts(current, self._draft_write_capable, self._code_adapters),
                             draft.revision, [peer.revision for peer in draft.related] or None)
                if checked:
                    if prior:
                        summary["changes"] = prior.changes(checked)
                        if summary["changes"]["removed"]:
                            summary.update(status="failed", reasonCode="REFRESH_CASES_REMOVED")
                            return {"validation": summary}
                    receipt = self._draft_validations.issue(checked, binding=binding, summary=summary)
                    return {"validation": summary, "validationId": receipt}
                return {"validation": summary}
        finally:
            self._code_probe.release()

    def preview_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        body = self._reject_unknown(
            payload,
            allowed={"path", "kind", "profilePath", "validateDraft", "validateCodeDraft",
                     "confirmTestRun", "confirmOperatorRun", "relatedRevisions"},
        )
        check_code = any(key in body for key in (
            "validateCodeDraft", "confirmTestRun", "confirmOperatorRun", "relatedRevisions",
        ))
        if check_code and (body.get("confirmTestRun") is not True or "validateCodeDraft" not in body
                           or "profilePath" in body or "validateDraft" in body):
            raise HostError("INVALID_REQUEST", "Review and explicitly confirm one code test plan.")
        source = inspect_source(
            body.get("path"),
            requested_kind=body.get("kind"),
            home=self._home,
        )
        blocking = self._path_checks(source)
        candidates = preview_profile_candidates(source)
        explicit_path = body.get("profilePath")
        if explicit_path is not None:
            if not isinstance(explicit_path, str) or not explicit_path.strip():
                raise HostError("INVALID_REQUEST", "profilePath must be a non-empty string")
            profile_path = Path(explicit_path).expanduser()
            if not profile_path.is_absolute():
                raise HostError("PROFILE_PATH_INVALID", "profilePath must be absolute", status=422)
            try:
                info = validate_profile_for_source(profile_path, source=source, explicit=True)
                self._check_profile_against_existing(
                    info,
                    source_path=source["path"],
                    project_id=None,
                )
                explicit = {"valid": True, "error": None, **info}
            except HostError as error:
                explicit = {
                    "valid": False,
                    "error": {"code": error.code, "message": error.message},
                    "path": str(profile_path),
                    "relativePath": None,
                    "explicit": True,
                    "projectId": None,
                    "assertionPackCount": 0,
                    "assertionCount": 0,
                    "acceptanceCatalog": [],
                }
            candidates = [
                item
                for item in candidates
                if item["path"] != explicit["path"]
            ] + [explicit]
        for item in candidates:
            if not item["valid"]:
                continue
            try:
                self._check_profile_against_existing(
                    item,
                    source_path=source["path"],
                    project_id=None,
                )
            except HostError as error:
                item["valid"] = False
                item["error"] = {"code": error.code, "message": error.message}
        valid_candidates = [item for item in candidates if item["valid"]]
        warnings = list(source["warnings"])
        hints = suggested_checks(source["path"]) if not valid_candidates and not blocking else []
        draft = None
        workspace_draft = None
        if hints and not candidates:
            if self._draft_write_capable:
                try:
                    draft = build_draft(source, hints)
                except HostError as error:
                    warnings.append({"code": error.code, "message": error.message})
            else:
                warnings.append({"code": "DRAFT_READ_ONLY", "message": "No supported write mode."})
        if not candidates and not blocking:
            if self._draft_write_capable:
                try:
                    workspace_draft = build_workspace_draft(source)
                except HostError as error:
                    warnings.append({"code": error.code, "message": error.message})
            elif not any(item.get("code") == "DRAFT_READ_ONLY" for item in warnings):
                warnings.append(
                    {"code": "DRAFT_READ_ONLY", "message": "No supported write mode."}
                )
        draft_view = draft.preview() if draft else None
        workspace_draft_view = workspace_draft.preview() if workspace_draft else None
        code = code_drafts(source, self._draft_write_capable, self._code_adapters) if not blocking and not candidates else []
        code_views = [item.preview() for item in code]
        if check_code:
            selected = self._select_code(code, body, validate=True)
            view = next(item for item in code_views if item["revision"] == selected.revision)
            view.update(self._validate_code(source, selected))
        if "validateDraft" in body:
            target = next(
                (
                    item
                    for item in (draft, workspace_draft)
                    if item is not None and body["validateDraft"] == item.revision
                ),
                None,
            )
            if target is None:
                raise stale_draft()
            target.validate(self.data_dir, source)
            with self._lock:
                receipt = self._draft_validations.issue(target)
            if target is draft:
                draft_view["validationId"] = receipt
            else:
                workspace_draft_view["validationId"] = receipt
        return {
            "path": str(source["path"]),
            "displayName": source["source_label"],
            "sourceLabel": source["source_label"],
            "kind": source["kind"],
            "kindExplicit": body.get("kind") is not None,
            "git": {
                "root": str(source["git_root"]) if source["git_root"] else None,
                "remoteIdentity": source["git_remote_identity"],
                "dirty": source["dirty"],
                "atRoot": source["at_git_root"],
                "insideRepository": source["inside_git"],
            },
            "requiresFolderMode": source["requires_folder_mode"],
            "nestedGitRepos": source["nested_git_repos"],
            "blockingErrors": blocking,
            "profileCandidates": candidates,
            "suggestedChecks": hints,
            "profileDraft": draft_view,
            "workspaceDraft": workspace_draft_view,
            "codeDrafts": code_views,
            "canAdd": not blocking and bool(valid_candidates),
            "profileRequired": True,
            "warnings": warnings,
        }

    # -- add / remove ---------------------------------------------------------

    def add_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        body = self._reject_unknown(
            payload,
            allowed={
                "path",
                "profilePath",
                "projectId",
                "displayName",
                "kind",
                "nodeId",
                "confirmDraft",
                "draftKind",
                "confirmCodeDraft",
                "codeRevision",
                "relatedRevisions",
                "validationId",
            },
        )
        source = inspect_source(
            body.get("path"),
            requested_kind=body.get("kind"),
            home=self._home,
        )
        code = any(key in body for key in ("confirmCodeDraft", "codeRevision", "relatedRevisions"))
        draft_kind = body.get("draftKind", "analysis")
        if not isinstance(draft_kind, str) or draft_kind not in DRAFT_KINDS:
            raise HostError("INVALID_REQUEST", "draftKind must be analysis or workspace.")
        if code and "draftKind" in body and draft_kind != "analysis":
            raise HostError("INVALID_REQUEST", "Code drafts do not take a workspace draftKind.")
        if code or "confirmDraft" in body or "validationId" in body or "draftKind" in body:
            confirmed = (body.get("confirmCodeDraft") is True and "confirmDraft" not in body
                         if code else body.get("confirmDraft") is True)
            if not confirmed or "profilePath" in body:
                raise HostError("INVALID_REQUEST", "Confirm only the validated draft.")
            with self._lock:
                if (
                    not self._draft_write_capable or self._path_checks(source)
                    or discover_profile_candidates(source["path"])
                ):
                    raise stale_draft()
                if code:
                    plans = code_drafts(source, True, self._code_adapters)
                    revision = self._select_code(plans, body, validate=False).validation_revision
                elif draft_kind == "workspace":
                    revision = build_workspace_draft(source).revision
                else:
                    revision = build_draft(source, suggested_checks(source["path"])).revision
                draft = self._draft_validations.consume(body.get("validationId"), revision).draft
                if code != (draft.runner is not None):
                    raise stale_draft()
                if not code and draft.kind != draft_kind:
                    raise stale_draft()
                check_copy_source(
                    source["path"],
                    exclude=draft.workspace_exclude,
                    symlink_policy=draft.workspace_symlink_policy,
                )
                # Each registration owns fresh files. Roll back only this directory.
                directory = Path(tempfile.mkdtemp(dir=self.data_dir, prefix="profile-"))
                try:
                    path = draft.write(directory)
                    return self._register_project(source, {**body, "profilePath": str(path)},
                                                  host_code_digest=code_digest(draft) if code else None)
                except Exception:
                    if not any(
                        Path(record["profilePath"]).parent == directory
                        for record in self._state.get("projects", [])
                    ):
                        shutil.rmtree(directory)
                    raise
        return self._register_project(source, body)

    def _register_project(self, source: dict[str, Any], body: dict[str, Any], *,
                          host_code_digest: str | None = None) -> dict[str, Any]:
        profile_raw = body.get("profilePath")
        if not isinstance(profile_raw, str) or not profile_raw.strip():
            raise HostError(
                "PROFILE_REQUIRED",
                "an explicit project profile is required; select one of the "
                "detected profiles or pass --profile",
                status=422,
                details={
                    "candidates": [
                        item["relativePath"] or item["path"]
                        for item in preview_profile_candidates(source)
                        if item["valid"]
                    ]
                },
            )
        profile_path = Path(profile_raw).expanduser()
        if not profile_path.is_absolute():
            raise HostError(
                "PROFILE_PATH_INVALID",
                "profilePath must be absolute",
                status=422,
            )
        profile = validate_profile_for_source(profile_path, source=source, explicit=True)
        requested_id = body.get("projectId")
        if requested_id is not None:
            requested_id = self._validate_project_id(requested_id)
        profile_id = profile.get("projectId")
        if requested_id and profile_id and requested_id != profile_id:
            raise HostError(
                "PROJECT_ID_MISMATCH",
                f"requested projectId {requested_id} does not match profile projectId {profile_id}",
                status=422,
            )
        target_project_id = requested_id or profile_id
        requested_node_id = body.get("nodeId")
        if requested_node_id is not None:
            requested_node_id = self._validate_node_id(requested_node_id)
        display_name = self._validate_display_name(
            body.get("displayName"),
            source["source_label"],
        )
        with self._lock:
            if self._closed:
                raise HostError("HOST_CLOSED", "Host is shutting down", status=503)
            existing_by_path = next(
                (
                    record
                    for record in self._state.get("projects", [])
                    if Path(record["sourcePath"]) == source["path"]
                ),
                None,
            )
            if existing_by_path is not None:
                same_profile = (
                    Path(existing_by_path["profilePath"]).resolve()
                    == profile_path.resolve()
                )
                same_id = (
                    target_project_id in (None, existing_by_path["projectId"])
                )
                same_node = (
                    requested_node_id in (None, existing_by_path["workerNodeId"])
                )
                if same_profile and same_id and same_node:
                    runtime = self._workers.get(existing_by_path["projectId"])
                    if runtime is not None and runtime.state in {"degraded", "failed"}:
                        self._attempt_start(existing_by_path, runtime)
                    return {
                        "created": False,
                        "project": self._project_view(existing_by_path),
                    }
                raise HostError(
                    "PROJECT_PATH_ALREADY_REGISTERED",
                    "this directory is already registered",
                    status=409,
                    details={"projectId": existing_by_path["projectId"]},
                )
            if target_project_id is not None:
                existing_by_id = self._record(target_project_id)
                if existing_by_id is not None:
                    raise HostError(
                        "PROJECT_ID_CONFLICT",
                        f"projectId {target_project_id} is already registered",
                        status=409,
                    )
            blocking = self._path_checks(source)
            if blocking:
                first = blocking[0]
                raise HostError(
                    first["code"],
                    first["message"],
                    status=409,
                    details=first.get("details", {}),
                )
            self._check_profile_against_existing(
                profile,
                source_path=source["path"],
                project_id=None,
            )
            if requested_node_id is not None:
                node_id = requested_node_id
                if any(
                    record["workerNodeId"] == node_id
                    for record in self._state.get("projects", [])
                ):
                    raise HostError(
                        "NODE_ID_CONFLICT",
                        f"nodeId {node_id} is already used by another project",
                        status=409,
                    )
            else:
                node_id = self._derive_node_id(target_project_id)
            token = self._require_token_for_add(node_id)
            client = self._client(node_id, token)
            registration_payload = {
                "displayName": display_name,
                "kind": source["kind"],
                "sourceLabel": source["source_label"],
                "sourceFingerprint": source["fingerprint"],
                "hostId": self.host_id,
                "hostLabel": self.host_label,
                "gitRemoteIdentity": source["git_remote_identity"],
                "profileSummary": profile["summary"],
            }
            if target_project_id:
                registration_payload["projectId"] = target_project_id
            try:
                result = client.register_project(
                    node_id,
                    payload=registration_payload,
                    idempotency_key=(
                        f"project-register:{self.host_id}:{node_id}:"
                        f"{target_project_id or 'auto'}:{source['fingerprint']}"
                    ),
                )
            except CoordinatorHttpError as error:
                raise self._coordinator_error(error, action="registering project") from error
            registered = (result or {}).get("project")
            if not isinstance(registered, dict):
                raise HostError(
                    "COORDINATOR_PROTOCOL_ERROR",
                    "coordinator returned no project registration",
                    status=502,
                )
            final_project_id = registered.get("projectId")
            if not isinstance(final_project_id, str) or not PROJECT_ID_RE.fullmatch(
                final_project_id
            ):
                raise HostError(
                    "COORDINATOR_PROTOCOL_ERROR",
                    "coordinator returned an invalid projectId",
                    status=502,
                )
            now = utc_now()
            record = {
                "projectId": final_project_id,
                "displayName": display_name,
                "kind": source["kind"],
                "sourcePath": str(source["path"]),
                "profilePath": str(profile_path.resolve()),
                "hostCodeDigest": host_code_digest,
                "sourceLabel": source["source_label"],
                "sourceFingerprint": source["fingerprint"],
                "gitRemoteIdentity": source["git_remote_identity"],
                "workerNodeId": node_id,
                "profileSummary": profile["summary"],
                "addedAt": now,
                "updatedAt": now,
            }
            try:
                self._prepare_project_dirs(record)
            except OSError as error:
                self._best_effort_unregister(record, token)
                raise HostError(
                    "PROJECT_DIRS_FAILED",
                    f"cannot prepare project state directories: {error}",
                    status=500,
                ) from error
            self._state.setdefault("projects", []).append(record)
            try:
                save_state(self.data_dir, self._state)
            except OSError as error:
                self._state["projects"].remove(record)
                self._best_effort_unregister(record, token)
                raise HostError(
                    "HOST_STATE_WRITE_FAILED",
                    f"cannot persist Host state: {error}",
                    status=500,
                ) from error
            runtime = WorkerRuntime(
                project_id=final_project_id,
                state="starting",
                token=token,
                next_attempt=time.monotonic(),
            )
            self._workers[final_project_id] = runtime
            try:
                self._spawn_worker(record, runtime)
            except HostError:
                self._state["projects"].remove(record)
                self._workers.pop(final_project_id, None)
                try:
                    save_state(self.data_dir, self._state)
                except OSError:
                    pass
                self._best_effort_unregister(record, token)
                raise
            logger.info(
                "registered project %s (node %s) from %s",
                final_project_id,
                node_id,
                record["sourceLabel"],
            )
            view = self._project_view(record)
            if runtime.state == "running":
                # Give the interpreter a moment to fail fast (bad harness,
                # missing module) so the caller sees an actionable state.
                time.sleep(0.15)
                if runtime.process is not None:
                    code = runtime.process.poll()
                    if code is not None:
                        self._handle_exit(record, runtime, code)
                        view = self._project_view(record)
            return {"created": True, "project": view}

    def _best_effort_unregister(
        self,
        record: dict[str, Any],
        token: str | None,
    ) -> None:
        try:
            client = self._client(record["workerNodeId"], token)
            client.remove_project(
                record["workerNodeId"],
                record["projectId"],
                idempotency_key=(
                    f"project-remove:{self.host_id}:{record['workerNodeId']}:"
                    f"{record['projectId']}"
                ),
            )
        except Exception:
            logger.warning(
                "could not roll back coordinator registration for %s",
                record["projectId"],
            )

    def update_project_output(
        self, project_id: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Change where an accepted result is written and restart its worker.

        These settings are Host-local overrides for the validated profile.
        They never go to the coordinator and never change the source content.
        """
        if not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id):
            raise HostError("INVALID_PROJECT_ID", "projectId is invalid", status=422)
        body = self._reject_unknown(
            payload, allowed={"applyToSource", "directory"}
        )
        if set(body) != {"applyToSource", "directory"}:
            raise HostError(
                "INVALID_REQUEST",
                "applyToSource and directory are required",
            )
        apply_to_source = body["applyToSource"]
        if not isinstance(apply_to_source, bool):
            raise HostError(
                "INVALID_REQUEST", "applyToSource must be a boolean"
            )
        raw_directory = body["directory"]
        directory: Path | None = None
        if raw_directory is not None:
            if (
                not isinstance(raw_directory, str)
                or not raw_directory.strip()
                or len(raw_directory) > 1024
                or "\x00" in raw_directory
            ):
                raise HostError(
                    "INVALID_OUTPUT_DIRECTORY",
                    "directory must be null or an absolute path",
                    status=422,
                )
            candidate = Path(raw_directory).expanduser()
            if not candidate.is_absolute():
                raise HostError(
                    "INVALID_OUTPUT_DIRECTORY",
                    "directory must be an absolute path",
                    status=422,
                )
            directory = candidate.resolve()
        with self._lock:
            record = self._record(project_id)
            if record is None:
                raise HostError("PROJECT_NOT_FOUND", "project not found", status=404)
            if directory is not None:
                if directory == Path(directory.anchor):
                    raise HostError(
                        "INVALID_OUTPUT_DIRECTORY",
                        "the filesystem root is not an output directory",
                        status=422,
                    )
                if paths_overlap(directory, self.data_dir):
                    raise HostError(
                        "OUTPUT_DIRECTORY_HOST_DATA",
                        "a custom output directory must be outside Host state",
                        status=422,
                    )
                if paths_overlap(directory, Path(record["sourcePath"])):
                    raise HostError(
                        "OUTPUT_DIRECTORY_SOURCE_OVERLAP",
                        "the output directory must be outside the project source",
                        status=422,
                    )
                for other in self._state.get("projects", []):
                    if other["projectId"] == project_id:
                        continue
                    if paths_overlap(directory, Path(other["sourcePath"])):
                        raise HostError(
                            "OUTPUT_DIRECTORY_PROJECT_OVERLAP",
                            "the output directory overlaps registered project "
                            f"{other['projectId']}",
                            status=409,
                        )
                    effective = self._output_configuration(other)["effectiveDirectory"]
                    if paths_overlap(directory, Path(effective)):
                        raise HostError(
                            "OUTPUT_DIRECTORY_REGISTERED",
                            "the output directory overlaps the output location of "
                            f"{other['projectId']}",
                            status=409,
                        )
            settings = {
                "directory": str(directory) if directory is not None else None,
                "applyToSource": apply_to_source,
            }
            if record.get("outputSettings") != settings:
                runtime = self._workers.get(project_id)
                running = (
                    runtime is not None
                    and runtime.process is not None
                    and runtime.process.poll() is None
                )
                # Hold the worker inbox while replacing its command line. Never
                # interrupt a running task; the user can retry once it is idle.
                from .refresh import _idle_inbox

                store = self._project_data(record) / "node.sqlite3"
                with _idle_inbox(store, required=running and self._argv_builder is None):
                    previous = record.get("outputSettings")
                    previous_updated = record.get("updatedAt")
                    record["outputSettings"] = settings
                    record["updatedAt"] = utc_now()
                    try:
                        save_state(self.data_dir, self._state)
                    except OSError as error:
                        if previous is None:
                            record.pop("outputSettings", None)
                        else:
                            record["outputSettings"] = previous
                        if previous_updated is not None:
                            record["updatedAt"] = previous_updated
                        raise HostError(
                            "HOST_STATE_WRITE_FAILED",
                            f"cannot persist Host state: {error}",
                            status=500,
                        ) from error
                    self._restart_project_worker(project_id)
            return {"project": self._project_view(record)}

    def update_project_test_setup(
        self, project_id: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Enable or disable one explicitly trusted dependency/build setup.

        Only a Host-generated reviewed code profile can be changed. The
        command is stored in its local runner config and runs before future
        test probes/checks with the node account's permissions. It is never
        taken from the repository, task text, browser task form or model.
        """
        if not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id):
            raise HostError("INVALID_PROJECT_ID", "projectId is invalid", status=422)
        body = self._reject_unknown(
            payload,
            allowed={"enabled", "command", "timeoutSeconds", "confirmSetup"},
        )
        if set(body) != {"enabled", "command", "timeoutSeconds", "confirmSetup"}:
            raise HostError(
                "INVALID_REQUEST",
                "enabled, command, timeoutSeconds and confirmSetup are required",
            )
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            raise HostError("INVALID_REQUEST", "enabled must be a boolean")
        if not isinstance(body.get("confirmSetup"), bool):
            raise HostError("INVALID_REQUEST", "confirmSetup must be a boolean")
        if enabled and body.get("confirmSetup") is not True:
            raise HostError(
                "INVALID_REQUEST",
                "Explicit confirmation is required before enabling a trusted test setup command.",
                status=422,
            )
        target: dict[str, Any] | None = None
        if enabled:
            raw = body.get("command")
            if isinstance(raw, str):
                try:
                    command = shlex.split(raw, posix=True)
                except ValueError as error:
                    raise HostError(
                        "INVALID_REQUEST", "setup command quoting is invalid"
                    ) from error
            elif isinstance(raw, list) and all(isinstance(item, str) for item in raw):
                command = list(raw)
            else:
                raise HostError(
                    "INVALID_REQUEST",
                    "command must be a string or a string array",
                )
            if (
                not command
                or len(command) > 64
                or any(
                    not item or len(item) > 1024 or "\x00" in item
                    for item in command
                )
            ):
                raise HostError(
                    "INVALID_REQUEST",
                    "setup command must contain 1..64 non-empty bounded arguments",
                )
            timeout = body.get("timeoutSeconds")
            if type(timeout) is not int or not 1 <= timeout <= 600:
                raise HostError(
                    "INVALID_REQUEST",
                    "timeoutSeconds must be an integer in 1..600",
                )
            target = {"command": command, "timeoutSeconds": timeout}
        with self._lock:
            record = self._record(project_id)
            if record is None:
                raise HostError("PROJECT_NOT_FOUND", "project not found", status=404)
            prior = active_code(self.data_dir, record)
            if not prior or not prior.modules:
                raise HostError(
                    "TEST_SETUP_UNAVAILABLE",
                    "Add reviewed code tests before configuring a test setup command.",
                    status=409,
                )
            profile_path = Path(record["profilePath"])
            directory = profile_path.parent
            try:
                project_doc = json.loads(
                    (directory / "project.json").read_text(encoding="utf-8")
                )
                checks_doc = json.loads(
                    (directory / "checks.json").read_text(encoding="utf-8")
                )
                runner_doc = json.loads(
                    (directory / "runner.json").read_text(encoding="utf-8")
                )
                suites = runner_doc.get("suites") if isinstance(runner_doc, dict) else None
                if not isinstance(suites, dict) or not suites:
                    raise ValueError("missing suites")
            except (OSError, UnicodeDecodeError, ValueError) as error:
                raise HostError(
                    "TEST_SETUP_UNAVAILABLE",
                    "The reviewed code profile cannot be edited safely.",
                    status=409,
                ) from error
            if target is None:
                if not any("setupCommand" in suite for suite in suites.values()):
                    return {"project": self._project_view(record)}
            elif all(
                suite.get("setupCommand") == target["command"]
                and suite.get("setupTimeoutSeconds") == target["timeoutSeconds"]
                for suite in suites.values()
            ):
                return {"project": self._project_view(record)}
            for suite in suites.values():
                if not isinstance(suite, dict):
                    raise HostError(
                        "TEST_SETUP_UNAVAILABLE",
                        "The reviewed code profile cannot be edited safely.",
                        status=409,
                    )
                if target is None:
                    suite.pop("setupCommand", None)
                    suite.pop("setupTimeoutSeconds", None)
                else:
                    suite["setupCommand"] = list(target["command"])
                    suite["setupTimeoutSeconds"] = target["timeoutSeconds"]
            try:
                parse_test_runner_config(runner_doc)
            except TestConfigError as error:
                raise HostError(
                    "INVALID_REQUEST",
                    "The setup command is not valid for this test runner.",
                ) from error
            draft = ProfileDraft("", project_doc, checks_doc, runner_doc)
            new_directory = Path(
                tempfile.mkdtemp(dir=self.data_dir, prefix="profile-")
            )
            committed = False
            try:
                path = draft.write(new_directory)
                source = inspect_source(
                    record["sourcePath"],
                    requested_kind=record["kind"],
                    home=self._home,
                )
                validate_profile_for_source(path, source=source, explicit=True)
                previous_path = record["profilePath"]
                previous_digest = record.get("hostCodeDigest")
                previous_updated = record.get("updatedAt")
                record["profilePath"] = str(path)
                record["hostCodeDigest"] = code_digest(draft)
                record["updatedAt"] = utc_now()
                candidate = active_code(self.data_dir, record)
                if not candidate or candidate.modules != prior.modules:
                    record["profilePath"] = previous_path
                    if previous_digest is None:
                        record.pop("hostCodeDigest", None)
                    else:
                        record["hostCodeDigest"] = previous_digest
                    if previous_updated is not None:
                        record["updatedAt"] = previous_updated
                    raise stale_draft()
                runtime = self._workers.get(project_id)
                running = (
                    runtime is not None
                    and runtime.process is not None
                    and runtime.process.poll() is None
                )
                from .refresh import _idle_inbox

                store = self._project_data(record) / "node.sqlite3"
                try:
                    with _idle_inbox(
                        store, required=running and self._argv_builder is None
                    ):
                        try:
                            save_state(self.data_dir, self._state)
                            committed = True
                        except OSError as error:
                            record["profilePath"] = previous_path
                            if previous_digest is None:
                                record.pop("hostCodeDigest", None)
                            else:
                                record["hostCodeDigest"] = previous_digest
                            if previous_updated is not None:
                                record["updatedAt"] = previous_updated
                            raise HostError(
                                "HOST_STATE_WRITE_FAILED",
                                f"cannot persist Host state: {error}",
                                status=500,
                            ) from error
                        self._restart_project_worker(project_id)
                except Exception:
                    if not committed:
                        record["profilePath"] = previous_path
                        if previous_digest is None:
                            record.pop("hostCodeDigest", None)
                        else:
                            record["hostCodeDigest"] = previous_digest
                        if previous_updated is not None:
                            record["updatedAt"] = previous_updated
                    raise
                return {"project": self._project_view(record)}
            finally:
                if not committed:
                    shutil.rmtree(new_directory, ignore_errors=True)

    def reset_project_profile(
        self, project_id: str, payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Remove reviewed code tests or switch to the general workspace.

        Only a Host-generated profile can be changed, including an
        analysis-only profile. The new profile is a fresh immutable copy of
        the current general workspace template; the replaced profile directory
        stays on disk. Output overrides stored on the Host record are preserved,
        while runner setup disappears with the runner config. Running or queued
        work must finish first.
        """
        if not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id):
            raise HostError("INVALID_PROJECT_ID", "projectId is invalid", status=422)
        body = self._reject_unknown(payload, allowed={"confirmReset"})
        if set(body) != {"confirmReset"} or body.get("confirmReset") is not True:
            raise HostError(
                "INVALID_REQUEST",
                "confirmReset: true is required to reset the project profile.",
            )
        with self._lock:
            record = self._record(project_id)
            if record is None:
                raise HostError("PROJECT_NOT_FOUND", "project not found", status=404)
            prior = active_code(self.data_dir, record)
            if not self._draft_write_capable or prior is None:
                raise HostError(
                    "PROFILE_NOT_MANAGED",
                    "Only a Host-generated profile can be reset.",
                    status=409,
                )
            if self._profile_reset_kind(record, prior) is None:
                raise HostError(
                    "PROFILE_ALREADY_GENERAL",
                    "The project already uses the general workspace.",
                    status=409,
                )
            source = inspect_source(
                record["sourcePath"], requested_kind=record["kind"], home=self._home
            )
            self._check_code_origin(source, prior)
            draft = build_workspace_draft(source)
            expected_fingerprint = source["fingerprint"]
        draft.validate(self.data_dir, source)
        new_directory = Path(
            tempfile.mkdtemp(dir=self.data_dir, prefix="profile-")
        )
        committed = False
        try:
            path = draft.write(new_directory)
            profile = validate_profile_for_source(path, source=source, explicit=True)
            update = {
                **record,
                "profilePath": str(path),
                "profileSummary": profile["summary"],
                "hostCodeDigest": None,
                "updatedAt": utc_now(),
            }
            with self._lock:
                if (
                    self._record(project_id) is not record
                    or active_code(self.data_dir, record) != prior
                ):
                    raise stale_draft()
                candidate = active_code(self.data_dir, update)
                if candidate is None or candidate.modules:
                    raise stale_draft()

                def verify() -> None:
                    current = inspect_source(
                        record["sourcePath"],
                        requested_kind=record["kind"],
                        home=self._home,
                    )
                    self._check_code_origin(current, prior)
                    if current["fingerprint"] != expected_fingerprint:
                        raise stale_draft()
                    checked = active_code(self.data_dir, update)
                    if checked is None or checked.modules:
                        raise stale_draft()

                self._install_profile_update(record, update, prior, verify)
                committed = True
            return {"project": self._project_view(self._record(project_id))}
        finally:
            if not committed:
                shutil.rmtree(new_directory, ignore_errors=True)

    def _restart_project_worker(self, project_id: str) -> None:
        runtime = self._workers.get(project_id)
        if runtime is None:
            return
        runtime.stop_requested = True
        _terminate_process(runtime.process, self._stop_grace_seconds)
        runtime.process = None
        runtime.pid = None
        runtime.state = "restarting"
        runtime.error = ""
        runtime.restarts = 0
        runtime.next_attempt = 0.0
        runtime.stop_requested = False

    def remove_project(self, project_id: str) -> dict[str, Any]:
        if not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id):
            raise HostError("INVALID_PROJECT_ID", "projectId is invalid", status=422)
        with self._lock:
            record = self._record(project_id)
            if record is None:
                raise HostError("PROJECT_NOT_FOUND", "project not found", status=404)
            token = self._token_for(record["workerNodeId"])
            if self._node_tokens and token is None:
                raise HostError(
                    "NODE_TOKEN_NOT_CONFIGURED",
                    f"no node token is configured for worker {record['workerNodeId']}",
                    status=422,
                )
            client = self._client(record["workerNodeId"], token)
            try:
                client.remove_project(
                    record["workerNodeId"],
                    project_id,
                    idempotency_key=(
                        f"project-remove:{self.host_id}:{record['workerNodeId']}:"
                        f"{project_id}"
                    ),
                )
            except CoordinatorHttpError as error:
                if not (error.status == 404 and error.code == "NOT_FOUND"):
                    raise self._coordinator_error(error, action="removing project") from error
            runtime = self._workers.pop(project_id, None)
            if runtime is not None:
                runtime.stop_requested = True
                _terminate_process(runtime.process, self._stop_grace_seconds)
                runtime.process = None
                runtime.pid = None
                runtime.state = "stopped"
            if record in self._state.get("projects", []):
                self._state["projects"].remove(record)
            save_state(self.data_dir, self._state)
            logger.info("removed project %s", project_id)
            return {"projectId": project_id, "removed": True}
