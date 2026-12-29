"""Pre/post-turn host-permission boundary for managed write turns.

:class:`ExecutionGuard` locks non-allowed files read-only before a turn,
snapshots digests/modes/mtimes, and verifies afterwards that only allowed paths
changed.  See ``node.core.application.guard`` for the full behaviour contract
and honest limits.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

from node.core.application.guard.common import (
    ExecutionGuardError,
    GuardPolicyError,
    GuardUnsupportedError,
)
from node.core.application.guard.policy import (
    WritePolicy,
    _is_dir_rule,
    _path_allowed,
)
from node.core.application.guard.profile import validate_guard_profile
from node.core.application.guard.session import GuardOutcome, GuardSession
from node.core.ports.harness import HarnessGuardProfile
from node.core.ports.workspace import WorkspaceHandle


def _chmod_direct(path: Path, mode: int) -> None:
    os.chmod(path, mode)


def _chmod(path: Path, mode: int) -> None:
    """Apply a mode change, honouring patches on the public guard facade.

    ``ExecutionGuard`` historically called the module-level ``_chmod`` defined
    in ``node.core.application.guard``.  Tests monkeypatch that attribute to
    simulate chmod failures; resolving it through the facade at call time keeps
    those patches effective after the implementation moved here.
    """

    facade = sys.modules.get("node.core.application.guard")
    implementation = (
        getattr(facade, "_chmod", None) if facade is not None else None
    )
    if implementation is None or implementation is _chmod:
        _chmod_direct(path, mode)
        return
    implementation(path, mode)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class ExecutionGuard:
    """Pre/post-turn host-permission boundary for managed write turns."""

    def __init__(self, workspace_manager: Any) -> None:
        self.workspace_manager = workspace_manager

    def begin(
        self,
        *,
        handle: WorkspaceHandle | None,
        policy: WritePolicy,
        profile: HarnessGuardProfile | None,
        profile_error: str | None = None,
        command_id: str,
        command_kind: str,
        now_text: str,
    ) -> GuardSession:
        if handle is None:
            raise GuardUnsupportedError(
                "no isolated workspace handle for managed turn"
            )
        if self.workspace_manager is None:
            raise GuardUnsupportedError(
                "no workspace manager configured for execution guard"
            )
        evidence_name = f"guard-{command_id}"

        def reject(
            reason: str,
            *,
            kind: str = "UNSUPPORTED",
            details: dict[str, Any] | None = None,
            error_type: type[ExecutionGuardError] = GuardUnsupportedError,
        ) -> None:
            payload = {
                "phase": "pre",
                "passed": False,
                "reason": reason,
                "category": kind,
                "commandId": command_id,
                "kind": command_kind,
                "profile": profile.to_dict() if profile else None,
                "allowedWritePaths": list(policy.allowed_write_paths),
                "deniedPaths": list(policy.denied_paths),
                "nonFileConstraints": list(policy.non_file_constraints),
                "violations": [
                    {"kind": kind, "path": "", "detail": reason}
                ],
                "changedPaths": [],
                "createdAt": now_text,
            }
            evidence_path: str | None = None
            try:
                path = self.workspace_manager.record_evidence(
                    handle,
                    evidence_name,
                    payload,
                )
                evidence_path = str(path)
                payload["evidencePath"] = evidence_path
            except Exception:
                pass
            merged = dict(details or {})
            if evidence_path is not None:
                merged["evidencePath"] = evidence_path
            raise error_type(reason, details=merged) from None

        if policy.invalid_paths:
            reject(
                "goal contains invalid or unsafe path constraints: "
                + "; ".join(policy.invalid_paths),
                kind="POLICY",
                details={"invalidPaths": list(policy.invalid_paths)},
                error_type=GuardPolicyError,
            )
        if policy.conflicts:
            reject(
                "goal write policy has allow/deny conflicts: "
                + "; ".join(policy.conflicts),
                kind="POLICY",
                details={"conflicts": list(policy.conflicts)},
                error_type=GuardPolicyError,
            )
        try:
            validate_guard_profile(
                profile,
                policy,
                profile_error=profile_error,
            )
        except ExecutionGuardError as error:
            payload_details = dict(error.details)
            payload_details.setdefault("profileError", profile_error)
            reject(
                error.reason,
                kind=error.kind,
                details=payload_details,
                error_type=type(error),
            )

        manager_root = getattr(self.workspace_manager, "root", None)
        if manager_root is None:
            reject(
                "workspace manager does not expose a managed workspace root"
            )
        assert manager_root is not None
        workspace_id = handle.workspace_id
        if (
            not isinstance(workspace_id, str)
            or not workspace_id
            or Path(workspace_id).name != workspace_id
            or workspace_id in {".", ".."}
        ):
            reject("invalid workspace id for execution guard")
        expected_work = (
            Path(manager_root).expanduser().resolve() / workspace_id / "work"
        ).resolve()
        work = Path(handle.working_copy).expanduser().resolve()
        if work != expected_work:
            reject(
                "workspace working copy does not match the managed workspace: "
                f"{work}"
            )
        workspace_dir = work.parent

        try:
            snapshot = self.workspace_manager.snapshot(handle)
        except Exception as error:
            reject(f"cannot snapshot workspace before turn: {error}")
            raise AssertionError("unreachable")  # pragma: no cover
        if snapshot.get("quarantined"):
            reject("workspace is quarantined; refusing managed write")
        if snapshot.get("sealed"):
            reject(
                "workspace is sealed; unseal or start a new run before a "
                "managed write"
            )

        allowed_dir_rules = _is_dir_rule(work, policy)
        try:
            pre_files: dict[str, dict[str, Any]] = {}
            for entry in snapshot["files"]:
                relative = entry["path"]
                path = work / relative
                info = path.stat()
                pre_files[relative] = {
                    "sha256": entry["sha256"],
                    "size": entry["size"],
                    "mode": stat.S_IMODE(info.st_mode),
                    "mtimeNs": info.st_mtime_ns,
                }
            all_dirs = sorted(
                path.relative_to(work).as_posix()
                for path in work.rglob("*")
                if path.is_dir() and not path.is_symlink()
            )
        except Exception as error:
            reject(f"cannot inspect workspace before turn: {error}")
            raise AssertionError("unreachable")  # pragma: no cover

        def denied(relative: str) -> bool:
            return policy.is_denied_path(relative)

        def file_writable(relative: str) -> bool:
            return _path_allowed(relative, policy, allowed_dir_rules)

        def dir_writable(relative: str) -> bool:
            if relative and denied(relative):
                return False
            for rule in policy.allowed:
                if relative == "":
                    return True
                if rule.path == relative and rule.path in allowed_dir_rules:
                    return True
                if rule.path.startswith(relative + "/"):
                    return True
                if (
                    rule.path in allowed_dir_rules
                    and relative.startswith(rule.path + "/")
                ):
                    return True
            return False

        dir_writable_map = {relative: dir_writable(relative) for relative in all_dirs}
        root_writable = bool(policy.allowed)
        writable_files = tuple(
            sorted(relative for relative in pre_files if file_writable(relative))
        )
        protected_files = tuple(
            sorted(relative for relative in pre_files if not file_writable(relative))
        )
        writable_directories = tuple(
            sorted(
                [relative for relative in all_dirs if dir_writable_map[relative]]
                + (["."] if root_writable else [])
            )
        )

        # Apply host permissions: allowed scope writable (owner write),
        # everything else read-only. Deny always wins.
        try:
            for relative in sorted(pre_files):
                target = work / relative
                current = pre_files[relative]["mode"]
                if file_writable(relative) and not denied(relative):
                    wanted = current | stat.S_IWUSR
                else:
                    wanted = current & ~0o222
                if wanted != current:
                    _chmod(target, wanted)
            for relative in all_dirs:
                target = work / relative
                current = _mode(target)
                if dir_writable_map[relative]:
                    wanted = current | stat.S_IWUSR
                else:
                    wanted = current & ~0o222
                if wanted != current:
                    _chmod(target, wanted)
            current_root = _mode(work)
            wanted_root = (
                current_root | stat.S_IWUSR
                if root_writable
                else current_root & ~0o222
            )
            if wanted_root != current_root:
                _chmod(work, wanted_root)
        except Exception as error:
            reject(f"failed to apply workspace write boundary: {error}")
            raise AssertionError("unreachable")  # pragma: no cover

        # Verify the host permissions actually took effect.
        for relative in sorted(pre_files):
            current = _mode(work / relative)
            expected_writable = file_writable(relative) and not denied(relative)
            if expected_writable and not (current & stat.S_IWUSR):
                reject(
                    f"failed to make allowed path writable: {relative}"
                )
            if not expected_writable and (current & 0o222):
                reject(
                    f"failed to make protected path read-only: {relative}"
                )
        for relative in all_dirs:
            current = _mode(work / relative)
            if dir_writable_map[relative] and not (current & stat.S_IWUSR):
                reject(
                    f"failed to make allowed directory writable: {relative}"
                )
            if not dir_writable_map[relative] and (current & 0o222):
                reject(
                    f"failed to make protected directory read-only: {relative}"
                )
        if root_writable and not (_mode(work) & stat.S_IWUSR):
            reject("failed to make workspace root writable for allowed scope")
        if not root_writable and (_mode(work) & 0o222):
            reject("failed to make workspace root read-only")

        evidence: dict[str, Any] = {
            "phase": "pre",
            "commandId": command_id,
            "kind": command_kind,
            "profile": profile.to_dict() if profile else None,
            "allowedWritePaths": list(policy.allowed_write_paths),
            "deniedPaths": list(policy.denied_paths),
            "nonFileConstraints": list(policy.non_file_constraints),
            "writableFiles": list(writable_files),
            "writableDirectories": list(writable_directories),
            "protectedFiles": list(protected_files),
            "preWorkspaceRev": snapshot.get("workspaceRev"),
            "preManifestDigest": snapshot.get("manifestDigest"),
            "startedAt": now_text,
            "passed": None,
        }
        evidence_path: Path | None = None
        try:
            evidence_path = self.workspace_manager.record_evidence(
                handle,
                evidence_name,
                evidence,
            )
        except Exception as error:
            reject(f"failed to record execution guard evidence: {error}")
            raise AssertionError("unreachable")  # pragma: no cover

        return GuardSession(
            command_id=command_id,
            command_kind=command_kind,
            handle=handle,
            policy=policy,
            profile=profile or HarnessGuardProfile(
                harness="unknown",
                write_mode="unknown",
                write_capable=False,
                supported=False,
            ),
            workspace_dir=workspace_dir,
            work_dir=work,
            allowed_dir_rules=allowed_dir_rules,
            pre_files=pre_files,
            pre_dirs={relative: _mode(work / relative) for relative in all_dirs},
            dir_writable=dir_writable_map,
            root_writable=root_writable,
            pre_rev=str(snapshot.get("workspaceRev")),
            pre_manifest_digest=str(snapshot.get("manifestDigest")),
            protected_paths=protected_files,
            denied_paths=policy.denied_paths,
            writable_files=writable_files,
            writable_directories=writable_directories,
            evidence=evidence,
            evidence_path=evidence_path,
            started_at=now_text,
            evidence_file=evidence_name,
        )

    def finish(
        self,
        session: GuardSession,
        *,
        now_text: str,
    ) -> GuardOutcome:
        work = session.work_dir

        def build_violation_outcome(
            violations: list[dict[str, Any]],
            changed: list[str],
            reason: str,
            *,
            post_rev: str | None = None,
            post_digest: str | None = None,
            post_error: str | None = None,
        ) -> GuardOutcome:
            evidence = dict(session.evidence)
            evidence.update(
                {
                    "phase": "post",
                    "passed": False,
                    "reason": reason,
                    "violations": violations,
                    "changedPaths": changed,
                    "postWorkspaceRev": post_rev,
                    "postManifestDigest": post_digest,
                    "postError": post_error,
                    "finishedAt": now_text,
                    "quarantined": False,
                }
            )
            quarantined = False
            try:
                self.workspace_manager.quarantine(session.handle, reason)
                quarantined = True
            except Exception as error:
                evidence["quarantineError"] = str(error)
            evidence["quarantined"] = quarantined
            evidence_path: str | None = None
            try:
                path = self.workspace_manager.record_evidence(
                    session.handle,
                    session.evidence_file,
                    evidence,
                )
                evidence_path = str(path)
                evidence["evidencePath"] = evidence_path
            except Exception:
                pass
            return GuardOutcome(
                passed=False,
                reason=reason,
                changed_paths=tuple(changed),
                violations=tuple(violations),
                evidence=evidence,
                evidence_path=evidence_path,
                quarantined=quarantined,
            )

        try:
            snapshot = self.workspace_manager.snapshot(session.handle)
        except Exception as error:
            reason = f"post-turn workspace verification failed: {error}"
            return build_violation_outcome(
                [
                    {
                        "kind": "POST_TURN_UNREADABLE",
                        "path": "",
                        "detail": str(error),
                    }
                ],
                [],
                reason,
                post_error=str(error),
            )
        post_rev = snapshot.get("workspaceRev")
        post_digest = snapshot.get("manifestDigest")
        try:
            post_files: dict[str, dict[str, Any]] = {}
            for entry in snapshot["files"]:
                relative = entry["path"]
                path = work / relative
                info = path.stat()
                post_files[relative] = {
                    "sha256": entry["sha256"],
                    "size": entry["size"],
                    "mode": stat.S_IMODE(info.st_mode),
                    "mtimeNs": info.st_mtime_ns,
                }
        except Exception as error:
            reason = f"post-turn workspace inspection failed: {error}"
            return build_violation_outcome(
                [
                    {
                        "kind": "POST_TURN_UNREADABLE",
                        "path": "",
                        "detail": str(error),
                    }
                ],
                [],
                reason,
                post_rev=str(post_rev),
                post_digest=str(post_digest),
                post_error=str(error),
            )

        pre_files = session.pre_files
        added = sorted(set(post_files) - set(pre_files))
        deleted = sorted(set(pre_files) - set(post_files))
        modified = sorted(
            path
            for path in set(pre_files) & set(post_files)
            if pre_files[path]["sha256"] != post_files[path]["sha256"]
            or pre_files[path]["size"] != post_files[path]["size"]
        )
        changed = sorted(set(added) | set(deleted) | set(modified))
        changed_set = set(changed)
        violations: list[dict[str, Any]] = []
        seen_violations: set[tuple[str, str, str]] = set()

        def add_violation(
            kind: str,
            path: str,
            detail: str = "",
            change: str = "",
        ) -> None:
            key = (kind, path, change)
            if key in seen_violations:
                return
            seen_violations.add(key)
            entry: dict[str, Any] = {"kind": kind, "path": path}
            if change:
                entry["change"] = change
            if detail:
                entry["detail"] = detail
            violations.append(entry)

        allowed_changed: list[str] = []
        for path in changed:
            if _path_allowed(path, session.policy, session.allowed_dir_rules):
                allowed_changed.append(path)
                continue
            change = (
                "added"
                if path in added
                else "deleted"
                if path in deleted
                else "modified"
            )
            if session.policy.is_denied_path(path):
                add_violation(
                    "PROTECTED_PATH_CHANGED",
                    path,
                    "explicitly denied/protected path changed",
                    change,
                )
            else:
                add_violation(
                    "WRITE_OUTSIDE_ALLOWED_SCOPE",
                    path,
                    "path is outside the goal's allowed write scope",
                    change,
                )

        # Existing protected paths that were not allowed to change must keep
        # their read-only mode and mtime even if content was restored.
        for path in sorted(pre_files):
            if _path_allowed(path, session.policy, session.allowed_dir_rules):
                continue
            before = pre_files[path]
            after = post_files.get(path)
            if after is None:
                # Deletion already reported as a scope violation above.
                continue
            if after["mode"] & 0o222:
                add_violation(
                    "PERMISSION_TAMPERED",
                    path,
                    "protected path became writable",
                )
            if path not in changed_set and after["mtimeNs"] != before["mtimeNs"]:
                add_violation(
                    "PROTECTED_PATH_TOUCHED",
                    path,
                    "protected path mtime changed even though content hash "
                    "matched",
                )

        # Protected directories (including root) must not become writable.
        for relative, pre_mode in sorted(session.pre_dirs.items()):
            if session.dir_writable.get(relative, False):
                continue
            target = work / relative
            if not target.is_dir():
                add_violation(
                    "PROTECTED_DIRECTORY_CHANGED",
                    relative,
                    "protected directory is missing or no longer a directory",
                )
                continue
            if _mode(target) & 0o222:
                add_violation(
                    "PERMISSION_TAMPERED",
                    relative,
                    "protected directory became writable",
                )
        if not session.root_writable and (_mode(work) & 0o222):
            add_violation(
                "PERMISSION_TAMPERED",
                ".",
                "workspace root became writable without an allowed write scope",
            )

        if violations:
            paths = sorted({str(item.get("path", "")) for item in violations})
            reason = (
                "execution guard violation: disallowed workspace change(s): "
                + ", ".join(path for path in paths if path)
            )
            return build_violation_outcome(
                violations,
                changed,
                reason,
                post_rev=str(post_rev),
                post_digest=str(post_digest),
            )

        evidence = dict(session.evidence)
        evidence.update(
            {
                "phase": "post",
                "passed": True,
                "reason": None,
                "violations": [],
                "changedPaths": changed,
                "allowedChangedPaths": allowed_changed,
                "postWorkspaceRev": post_rev,
                "postManifestDigest": post_digest,
                "finishedAt": now_text,
                "quarantined": False,
            }
        )
        evidence_path: str | None = None
        try:
            path = self.workspace_manager.record_evidence(
                session.handle,
                session.evidence_file,
                evidence,
            )
            evidence_path = str(path)
            evidence["evidencePath"] = evidence_path
        except Exception as error:
            # A passing turn without recorded evidence is not acceptable.
            reason = f"execution guard could not record post-turn evidence: {error}"
            return build_violation_outcome(
                [
                    {
                        "kind": "EVIDENCE_WRITE_FAILED",
                        "path": "",
                        "detail": str(error),
                    }
                ],
                changed,
                reason,
                post_rev=str(post_rev),
                post_digest=str(post_digest),
                post_error=str(error),
            )
        return GuardOutcome(
            passed=True,
            reason=None,
            changed_paths=tuple(changed),
            violations=(),
            evidence=evidence,
            evidence_path=evidence_path,
            quarantined=False,
        )
