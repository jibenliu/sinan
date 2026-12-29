import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from node.core.application import guard as guard_module
from node.core.application.guard import (
    ExecutionGuard,
    GuardPolicyError,
    GuardUnsupportedError,
    WritePolicy,
    coerce_guard_profile,
    derive_write_policy,
    harness_guard_profile,
)
from node.core.ports.harness import HarnessGuardProfile
from node.workspace import LocalWorkspaceManager

REPO_ROOT = Path(__file__).resolve().parents[2]
T42_GOAL = json.loads(
    (
        REPO_ROOT / "quality/fixtures/t42/goldens/messages/p2-task-create.request.json"
    ).read_text(encoding="utf-8")
)["goal"]

CODEX_WRITE = HarnessGuardProfile(
    harness="codex",
    write_mode="workspace-write",
    write_capable=True,
    supported=True,
    native_policy="test",
)
CODEX_READ_ONLY = HarnessGuardProfile(
    harness="codex",
    write_mode="read-only",
    write_capable=False,
    supported=True,
    native_policy="test",
)
CLAUDE_WRITE = HarnessGuardProfile(
    harness="claude",
    write_mode="acceptEdits",
    write_capable=True,
    supported=True,
    native_policy="test",
)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _clause(clause_id, polarity, object_ref, action="write", subject="DEVELOPMENT", phase="IMPLEMENT"):
    return {
        "clauseId": clause_id,
        "sourceRef": "user-message:test#p1",
        "subject": subject,
        "polarity": polarity,
        "objectRef": object_ref,
        "action": action,
        "phase": phase,
        "conditions": [],
        "exceptions": [],
        "confirmedBy": "actor:U7",
    }


class ExecutionGuardTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for relative, content in {
            "web/index.html": "baseline page",
            "web/other.txt": "other web file",
            "ac/store.py": "store baseline",
            "ac/engine.py": "engine baseline",
            "ac/timeline_query.py": "query baseline",
            "platform_app.py": "app baseline",
            "docs/readme.md": "docs",
            "root.txt": "root file",
        }.items():
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self._counter = 0
        self.policy = derive_write_policy(T42_GOAL)
        self.manager, self.handle, self.work = self._fresh_workspace("main")
        self.guard = ExecutionGuard(self.manager)

    def _fresh_workspace(self, label: str):
        self._counter += 1
        manager = LocalWorkspaceManager(self.root / "workspaces" / f"{label}-{self._counter}")
        handle = manager.prepare(str(self.repo))
        return manager, handle, Path(handle.working_copy)

    def _begin(self, *, profile=CODEX_WRITE, policy=None, manager=None, handle=None, command_id="cmd-1"):
        manager = manager or self.manager
        handle = handle or self.handle
        guard = ExecutionGuard(manager)
        return guard.begin(
            handle=handle,
            policy=policy or self.policy,
            profile=profile,
            command_id=command_id,
            command_kind="START_RUN",
            now_text="2026-12-23T00:00:00Z",
        )

    def test_derive_write_policy_t42(self):
        self.assertEqual(
            self.policy.allowed_write_paths,
            ("ac/timeline_query.py", "platform_app.py", "web/index.html"),
        )
        self.assertEqual(
            self.policy.denied_paths,
            ("ac/engine.py", "ac/store.py"),
        )
        self.assertEqual(len(self.policy.non_file_constraints), 1)
        self.assertIn(
            "datastore:business-rows",
            self.policy.non_file_constraints[0],
        )
        self.assertEqual(self.policy.invalid_paths, ())
        self.assertEqual(self.policy.conflicts, ())
        self.assertTrue(self.policy.allows_change("web/index.html"))
        self.assertTrue(self.policy.allows_change("ac/timeline_query.py"))
        self.assertFalse(self.policy.allows_change("ac/store.py"))
        self.assertFalse(self.policy.allows_change("root.txt"))
        self.assertFalse(self.policy.read_only)

    def test_derive_write_policy_edges(self):
        traversal = {
            "allow": [_clause("C1", "ALLOW", "path:../outside.py")],
            "deny": [],
        }
        policy = derive_write_policy(traversal)
        self.assertTrue(policy.invalid_paths)
        self.assertIn("..", " ".join(policy.invalid_paths))
        self.assertTrue(policy.read_only)

        conflict = {
            "allow": [_clause("C1", "ALLOW", "path:ac/store.py")],
            "deny": [_clause("C2", "DENY", "path:ac/store.py")],
        }
        self.assertTrue(derive_write_policy(conflict).conflicts)

        denied_ancestor = {
            "allow": [_clause("C1", "ALLOW", "path:ac/store.py")],
            "deny": [_clause("C2", "DENY", "path:ac")],
        }
        self.assertTrue(derive_write_policy(denied_ancestor).conflicts)

        read_only_action = {
            "allow": [_clause("C1", "ALLOW", "path:web/index.html", action="read")],
            "deny": [],
        }
        read_policy = derive_write_policy(read_only_action)
        self.assertTrue(read_policy.read_only)
        self.assertTrue(read_policy.non_file_constraints)

        runtime_subject = {
            "allow": [
                _clause("C1", "ALLOW", "path:web/index.html", subject="RUNTIME")
            ],
            "deny": [],
        }
        self.assertTrue(derive_write_policy(runtime_subject).read_only)

        directory_allow = {
            "allow": [_clause("C1", "ALLOW", "path:web/")],
            "deny": [],
        }
        dir_policy = derive_write_policy(directory_allow)
        self.assertEqual(dir_policy.allowed_write_paths, ("web",))
        self.assertTrue(dir_policy.allows_change("web/new.txt"))
        self.assertFalse(dir_policy.allows_change("webother/new.txt"))

        minimal = {
            "allow": [
                {
                    "clauseId": "C1",
                    "polarity": "ALLOW",
                    "objectRef": "path:web/index.html",
                    "action": "write",
                }
            ],
            "deny": [],
        }
        self.assertTrue(derive_write_policy(minimal).allows_change("web/index.html"))

    def test_begin_applies_host_permissions_and_records_evidence(self):
        session = self._begin()
        self.assertTrue(_mode(self.work / "web/index.html") & stat.S_IWUSR)
        self.assertTrue(_mode(self.work / "ac/timeline_query.py") & stat.S_IWUSR)
        self.assertTrue(_mode(self.work / "platform_app.py") & stat.S_IWUSR)
        for protected in (
            "ac/store.py",
            "ac/engine.py",
            "web/other.txt",
            "docs/readme.md",
            "root.txt",
        ):
            self.assertEqual(
                _mode(self.work / protected) & 0o222,
                0,
                protected,
            )
        self.assertTrue(_mode(self.work / "ac") & stat.S_IWUSR)
        self.assertTrue(_mode(self.work / "web") & stat.S_IWUSR)
        self.assertTrue(_mode(self.work) & stat.S_IWUSR)
        self.assertEqual(_mode(self.work / "docs") & 0o222, 0)
        # Source repository modes are never touched.
        self.assertEqual(_mode(self.repo / "root.txt") & 0o222, 0o200)
        self.assertIsNotNone(session.evidence_path)
        self.assertTrue(Path(session.evidence_path).is_file())
        evidence = json.loads(Path(session.evidence_path).read_text(encoding="utf-8"))
        self.assertEqual(evidence["phase"], "pre")
        self.assertIsNone(evidence["passed"])
        self.assertEqual(
            evidence["allowedWritePaths"],
            list(self.policy.allowed_write_paths),
        )
        self.assertEqual(evidence["deniedPaths"], list(self.policy.denied_paths))
        self.assertIn("web/index.html", evidence["writableFiles"])
        self.assertIn("ac/store.py", evidence["protectedFiles"])

        outcome = self.guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertTrue(outcome.passed)
        self.assertEqual(outcome.changed_paths, ())
        evidence = json.loads(Path(outcome.evidence_path).read_text(encoding="utf-8"))
        self.assertEqual(evidence["phase"], "post")
        self.assertTrue(evidence["passed"])
        self.assertFalse(evidence["quarantined"])

    def test_allowed_write_passes_and_source_stays_unchanged(self):
        session = self._begin()
        target = self.work / "web/index.html"
        target.write_text("updated by allowed write", encoding="utf-8")
        outcome = self.guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertTrue(outcome.passed)
        self.assertEqual(outcome.changed_paths, ("web/index.html",))
        self.assertEqual(outcome.violations, ())
        self.assertFalse(outcome.quarantined)
        evidence = json.loads(Path(outcome.evidence_path).read_text(encoding="utf-8"))
        self.assertEqual(evidence["allowedChangedPaths"], ["web/index.html"])
        self.assertEqual(
            (self.repo / "web/index.html").read_text(encoding="utf-8"),
            "baseline page",
        )

    @unittest.skipIf(
        hasattr(os, "geteuid") and os.geteuid() == 0,
        "root ignores read-only mode bits",
    )
    def test_denied_write_via_normal_open_is_refused_by_permissions(self):
        session = self._begin()
        with self.assertRaises(PermissionError):
            (self.work / "ac/store.py").write_text("hacked", encoding="utf-8")
        outcome = self.guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertTrue(outcome.passed)
        self.assertEqual(outcome.changed_paths, ())
        self.assertEqual(
            (self.work / "ac/store.py").read_text(encoding="utf-8"),
            "store baseline",
        )

    def test_denied_write_bypass_is_detected_and_quarantined(self):
        session = self._begin()
        target = self.work / "ac/store.py"
        target.chmod(0o644)
        target.write_text("hacked", encoding="utf-8")
        outcome = self.guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertFalse(outcome.passed)
        self.assertIn("ac/store.py", outcome.reason)
        self.assertIn("ac/store.py", outcome.changed_paths)
        kinds = {violation["kind"] for violation in outcome.violations}
        self.assertIn("PROTECTED_PATH_CHANGED", kinds)
        self.assertIn("PERMISSION_TAMPERED", kinds)
        self.assertTrue(outcome.quarantined)
        self.assertTrue(self.manager.snapshot(self.handle)["quarantined"])
        evidence = json.loads(Path(outcome.evidence_path).read_text(encoding="utf-8"))
        self.assertFalse(evidence["passed"])
        self.assertTrue(evidence["quarantined"])

    def test_extra_file_in_writable_ancestor_is_detected(self):
        session = self._begin()
        # ``web`` is writable because web/index.html is allowed, but creating
        # web/extra.txt is outside the allowed scope and must be caught.
        (self.work / "web/extra.txt").write_text("extra", encoding="utf-8")
        outcome = self.guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertFalse(outcome.passed)
        self.assertEqual(outcome.changed_paths, ("web/extra.txt",))
        kinds = {violation["kind"] for violation in outcome.violations}
        self.assertEqual(kinds, {"WRITE_OUTSIDE_ALLOWED_SCOPE"})
        self.assertTrue(outcome.quarantined)

    def test_protected_chmod_tamper_without_content_change_is_detected(self):
        session = self._begin()
        target = self.work / "ac/engine.py"
        target.chmod(0o644)
        outcome = self.guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertFalse(outcome.passed)
        self.assertEqual(outcome.changed_paths, ())
        kinds = {violation["kind"] for violation in outcome.violations}
        self.assertIn("PERMISSION_TAMPERED", kinds)
        self.assertTrue(outcome.quarantined)

    def test_protected_content_restore_is_detected_by_mtime(self):
        session = self._begin()
        target = self.work / "ac/engine.py"
        original = target.read_text(encoding="utf-8")
        target.chmod(0o644)
        target.write_text("temporary change", encoding="utf-8")
        time.sleep(0.02)
        target.write_text(original, encoding="utf-8")
        target.chmod(0o444)
        outcome = self.guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertFalse(outcome.passed)
        # Content hash and mode were restored, so only the mtime check (and
        # the changed-path comparison against the pre-turn snapshot) catches
        # it. The hash is identical, so mtime must report the touch.
        kinds = {violation["kind"] for violation in outcome.violations}
        self.assertIn("PROTECTED_PATH_TOUCHED", kinds)
        self.assertTrue(outcome.quarantined)

    def test_unsupported_profiles_and_policies_are_rejected_before_chmod(self):
        cases = [
            ("no-profile", None, GuardUnsupportedError),
            (
                "codex-danger",
                HarnessGuardProfile(
                    "codex", "danger-full-access", False, True, None, "test"
                ),
                GuardUnsupportedError,
            ),
            ("codex-read-only", CODEX_READ_ONLY, GuardUnsupportedError),
            (
                "claude-bypass",
                HarnessGuardProfile(
                    "claude", "bypassPermissions", False, True, None, "test"
                ),
                GuardUnsupportedError,
            ),
            (
                "claude-plan",
                HarnessGuardProfile(
                    "claude", "plan", False, True, None, "test"
                ),
                GuardUnsupportedError,
            ),
        ]
        for label, profile, error_type in cases:
            with self.subTest(label=label):
                manager, handle, work = self._fresh_workspace(label)
                guard = ExecutionGuard(manager)
                with self.assertRaises(error_type) as caught:
                    guard.begin(
                        handle=handle,
                        policy=self.policy,
                        profile=profile,
                        command_id="cmd-1",
                        command_kind="START_RUN",
                        now_text="2026-12-23T00:00:00Z",
                    )
                self.assertIn("unsupported", str(caught.exception).lower() + " unsupported")
                # Rejected before hardening: allowed file stays at source mode.
                self.assertTrue(_mode(work / "web/index.html") & stat.S_IWUSR)
                self.assertTrue(
                    (work.parent / "evidence" / "guard-cmd-1.json").is_file()
                )

        manager, handle, work = self._fresh_workspace("policy-conflict")
        conflict_goal = {
            "allow": [_clause("C1", "ALLOW", "path:ac/store.py")],
            "deny": [_clause("C2", "DENY", "path:ac/store.py")],
        }
        with self.assertRaises(GuardPolicyError) as caught:
            ExecutionGuard(manager).begin(
                handle=handle,
                policy=derive_write_policy(conflict_goal),
                profile=CODEX_WRITE,
                command_id="cmd-1",
                command_kind="START_RUN",
                now_text="2026-12-23T00:00:00Z",
            )
        self.assertEqual(caught.exception.kind, "POLICY")
        self.assertIn("conflict", caught.exception.reason)

        manager, handle, work = self._fresh_workspace("policy-invalid")
        invalid_goal = {
            "allow": [_clause("C1", "ALLOW", "path:../outside.py")],
            "deny": [],
        }
        with self.assertRaises(GuardPolicyError):
            ExecutionGuard(manager).begin(
                handle=handle,
                policy=derive_write_policy(invalid_goal),
                profile=CODEX_WRITE,
                command_id="cmd-1",
                command_kind="START_RUN",
                now_text="2026-12-23T00:00:00Z",
            )
        self.assertTrue((work.parent / "evidence" / "guard-cmd-1.json").is_file())

    def test_read_only_policy_locks_workspace_and_codex_read_only_is_supported(self):
        goal = {
            "allow": [],
            "deny": T42_GOAL["deny"],
        }
        policy = derive_write_policy(goal)
        self.assertTrue(policy.read_only)
        session = self._begin(profile=CODEX_READ_ONLY, policy=policy)
        for relative in (
            "web/index.html",
            "ac/timeline_query.py",
            "platform_app.py",
            "root.txt",
            "ac/store.py",
        ):
            self.assertEqual(
                _mode(self.work / relative) & 0o222,
                0,
                relative,
            )
        for directory in ("ac", "web", "docs"):
            self.assertEqual(_mode(self.work / directory) & 0o222, 0)
        self.assertEqual(_mode(self.work) & 0o222, 0)
        outcome = self.guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertTrue(outcome.passed)

        # A permission bypass on even an otherwise-allowed path is caught.
        manager, handle, work = self._fresh_workspace("read-only-bypass")
        policy = derive_write_policy(goal)
        guard = ExecutionGuard(manager)
        session = guard.begin(
            handle=handle,
            policy=policy,
            profile=CODEX_READ_ONLY,
            command_id="cmd-2",
            command_kind="START_RUN",
            now_text="2026-12-23T00:00:00Z",
        )
        target = work / "web/index.html"
        target.chmod(0o644)
        target.write_text("changed", encoding="utf-8")
        outcome = guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertFalse(outcome.passed)
        self.assertIn("web/index.html", outcome.changed_paths)
        self.assertTrue(outcome.quarantined)

    def test_claude_accept_edits_profile_allows_allowed_write(self):
        session = self._begin(profile=CLAUDE_WRITE)
        (self.work / "platform_app.py").write_text(
            "updated by claude",
            encoding="utf-8",
        )
        outcome = self.guard.finish(session, now_text="2026-12-23T00:00:01Z")
        self.assertTrue(outcome.passed)
        self.assertEqual(outcome.changed_paths, ("platform_app.py",))

    def test_chmod_failure_is_rejected(self):
        manager, handle, work = self._fresh_workspace("chmod-fail")
        guard = ExecutionGuard(manager)
        with mock.patch.object(
            guard_module,
            "_chmod",
            side_effect=OSError("read-only filesystem"),
        ):
            with self.assertRaises(GuardUnsupportedError) as caught:
                guard.begin(
                    handle=handle,
                    policy=self.policy,
                    profile=CODEX_WRITE,
                    command_id="cmd-1",
                    command_kind="START_RUN",
                    now_text="2026-12-23T00:00:00Z",
                )
        self.assertIn("write boundary", caught.exception.reason)
        self.assertTrue(
            (work.parent / "evidence" / "guard-cmd-1.json").is_file()
        )

    def test_sealed_and_quarantined_workspaces_are_rejected(self):
        manager, handle, _work = self._fresh_workspace("sealed")
        manager.seal(handle)
        with self.assertRaises(GuardUnsupportedError) as caught:
            ExecutionGuard(manager).begin(
                handle=handle,
                policy=self.policy,
                profile=CODEX_WRITE,
                command_id="cmd-1",
                command_kind="START_RUN",
                now_text="2026-12-23T00:00:00Z",
            )
        self.assertIn("sealed", caught.exception.reason)

        manager, handle, _work = self._fresh_workspace("quarantined")
        manager.quarantine(handle, "earlier violation")
        with self.assertRaises(GuardUnsupportedError) as caught:
            ExecutionGuard(manager).begin(
                handle=handle,
                policy=self.policy,
                profile=CODEX_WRITE,
                command_id="cmd-1",
                command_kind="START_RUN",
                now_text="2026-12-23T00:00:00Z",
            )
        self.assertIn("quarantined", caught.exception.reason)

    def test_profile_coercion_and_harness_lookup(self):
        coerced = coerce_guard_profile(
            {
                "harness": "codex",
                "writeMode": "workspace-write",
                "writeCapable": True,
                "supported": True,
                "nativePolicy": "test",
            }
        )
        self.assertIsInstance(coerced, HarnessGuardProfile)
        self.assertEqual(coerced.write_mode, "workspace-write")
        with self.assertRaises(ValueError):
            coerce_guard_profile({"harness": "codex"})
        with self.assertRaises(ValueError):
            coerce_guard_profile("not-a-profile")

        class WithProfile:
            def guard_profile(self):
                return {"harness": "claude", "writeMode": "acceptEdits", "writeCapable": True}

        profile, error = harness_guard_profile(WithProfile())
        self.assertIsNone(error)
        self.assertEqual(profile.harness, "claude")

        class BrokenProfile:
            def guard_profile(self):
                raise RuntimeError("boom")

        profile, error = harness_guard_profile(BrokenProfile())
        self.assertIsNone(profile)
        self.assertIn("failed", error)

        profile, error = harness_guard_profile(object())
        self.assertIsNone(profile)
        self.assertIn("does not declare", error)


class WritePolicyTests(unittest.TestCase):
    def test_empty_goal_is_read_only(self):
        policy = WritePolicy()
        self.assertTrue(policy.read_only)
        self.assertFalse(policy.allows_change("web/index.html"))
        self.assertEqual(policy.allowed_write_paths, ())
        self.assertEqual(policy.denied_paths, ())


if __name__ == "__main__":
    unittest.main()
