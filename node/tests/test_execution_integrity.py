"""End-to-end execution-integrity tests for managed Codex/Claude turns.

These tests use real ``CodexHarnessAdapter`` and ``ClaudeCliHarnessAdapter``
instances over fake app-server/CLI scripts, so no model or network call is
made, while the runtime, context policy, guard, workspace permissions and
coordinator receipt path are all exercised together.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from node.adapters.claude import ClaudeCliClient, ClaudeCliHarnessAdapter
from node.adapters.codex import CodexAppServerClient, CodexHarnessAdapter
from node.core.application.context import (
    ContextPolicy,
    estimate_tokens,
    manifest_digest,
    validate_context_manifest,
)
from node.core.application.runtime import NodeRuntime
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_node_runtime import ServiceCoordinator
from node.workspace import LocalWorkspaceManager
from services.coordinator.tests.helpers import create_task, make_service

try:
    import jsonschema
except ImportError:  # pragma: no cover - dev dependency is normally present
    jsonschema = None

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST_SCHEMA = json.loads(
    (REPO_ROOT / "contracts/context/v1/manifest.schema.json").read_text(
        encoding="utf-8"
    )
)

_FAKE_WRITE_HELPER = """
    def apply_mode(mode, target, cwd, counter, sleep):
        if not target:
            return None
        path = Path(cwd) / target
        if mode == "noop":
            return None
        if mode == "write":
            path.write_text(f"updated by fake turn {counter}", encoding="utf-8")
            return None
        if mode == "extra":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("extra file", encoding="utf-8")
            return None
        if mode == "write_bypass":
            os.chmod(path, 0o644)
            path.write_text(f"bypassed by fake turn {counter}", encoding="utf-8")
            return None
        if mode == "write_restore":
            original = path.read_text(encoding="utf-8")
            os.chmod(path, 0o644)
            path.write_text("temporary change", encoding="utf-8")
            sleep(0.02)
            path.write_text(original, encoding="utf-8")
            os.chmod(path, 0o444)
            return None
        return f"unknown fake mode: {mode}"
"""

FAKE_CODEX_SERVER = textwrap.dedent(
    """
    import json
    import os
    import sys
    import time
    from pathlib import Path

    mode = sys.argv[1] if len(sys.argv) > 1 else "noop"
    target = sys.argv[2] if len(sys.argv) > 2 else ""
    prompt_log = sys.argv[3] if len(sys.argv) > 3 else ""

    """ + _FAKE_WRITE_HELPER + """

    thread_counter = 0
    turn_counter = 0
    thread_cwd = None

    for line in sys.stdin:
        message = json.loads(line)
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            print(json.dumps({
                "id": request_id,
                "result": {
                    "userAgent": "fake-agent",
                    "codexHome": "/tmp",
                    "platformFamily": "unix",
                    "platformOs": "macos",
                },
            }), flush=True)
        elif method == "initialized":
            pass
        elif method == "thread/start":
            thread_counter += 1
            thread_cwd = params.get("cwd") or thread_cwd
            print(json.dumps({
                "id": request_id,
                "result": {"thread": {"id": f"thr-{thread_counter}"}},
            }), flush=True)
        elif method == "turn/start":
            turn_counter += 1
            turn_id = f"turn-{turn_counter}"
            cwd = params.get("cwd") or thread_cwd or os.getcwd()
            text = " ".join(
                item.get("text", "")
                for item in params.get("input", [])
                if isinstance(item, dict)
            )
            if prompt_log:
                with open(prompt_log, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"turn": turn_counter, "text": text}) + "\\n")
            error = None
            try:
                error = apply_mode(mode, target, cwd, turn_counter, time.sleep)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            print(json.dumps({
                "id": request_id,
                "result": {"turn": {"id": turn_id, "items": [], "status": "inProgress"}},
            }), flush=True)
            if error:
                track = {"id": turn_id, "items": [], "status": "failed", "error": {"message": error}}
            else:
                track = {"id": turn_id, "items": [], "status": "completed"}
            print(json.dumps({
                "method": "turn/completed",
                "params": {"threadId": params.get("threadId"), "turn": track},
            }), flush=True)
    """
)

FAKE_CLAUDE_CLI = textwrap.dedent(
    """
    import json
    import os
    import sys
    import time
    from pathlib import Path

    mode = sys.argv[1] if len(sys.argv) > 1 else "noop"
    target = sys.argv[2] if len(sys.argv) > 2 else ""
    prompt_log = sys.argv[3] if len(sys.argv) > 3 else ""

    """ + _FAKE_WRITE_HELPER + """

    counter = 0
    for line in sys.stdin:
        message = json.loads(line)
        if message.get("type") != "user":
            continue
        counter += 1
        text = message.get("message", {}).get("content", "")
        if prompt_log:
            with open(prompt_log, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"turn": counter, "text": text}) + "\\n")
        error = None
        try:
            error = apply_mode(mode, target, os.getcwd(), counter, time.sleep)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        print(json.dumps({
            "type": "system",
            "subtype": "init",
            "session_id": "sess-guard",
        }), flush=True)
        if error:
            print(json.dumps({
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": error,
                "session_id": "sess-guard",
                "uuid": f"msg-{counter}",
            }), flush=True)
        else:
            print(json.dumps({
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "ok",
                "session_id": "sess-guard",
                "uuid": f"msg-{counter}",
            }), flush=True)
    """
)


def _clause(
    clause_id,
    polarity,
    object_ref,
    *,
    action="write",
    subject="DEVELOPMENT",
    phase="IMPLEMENT",
):
    return {
        "clauseId": clause_id,
        "sourceRef": "user-message:integrity#p1",
        "subject": subject,
        "polarity": polarity,
        "objectRef": object_ref,
        "action": action,
        "phase": phase,
        "conditions": [],
        "exceptions": [],
        "confirmedBy": "actor:U7",
        "verification": "AC08",
    }


def _goal():
    return {
        "instructionRef": (
            "Update the allowed timeline files without touching the protected "
            "store or engine modules."
        ),
        "allow": [
            _clause("C-ALLOW-1", "ALLOW", "path:web/index.html"),
            _clause("C-ALLOW-2", "ALLOW", "path:ac/timeline_query.py"),
            _clause("C-ALLOW-3", "ALLOW", "path:platform_app.py#GET"),
        ],
        "deny": [
            _clause("C-DENY-1", "DENY", "path:ac/store.py"),
            _clause("C-DENY-2", "DENY", "path:ac/engine.py"),
            _clause(
                "C-DENY-3",
                "DENY",
                "datastore:business-rows",
                subject="RUNTIME",
                phase="RUNTIME",
            ),
        ],
        "acceptanceRefs": ["AC01", "AC08"],
        "sourceRefs": [{"ref": "user-message:integrity", "locator": "p1"}],
    }


class NoProfileHarness:
    def __init__(self):
        self.calls = 0

    def execute(self, *, command, claim, workspace, prompt=None):
        self.calls += 1
        return HarnessResult(status="APPLIED", native_ref="should-not-run")


class LegacyWritingHarness:
    """Legacy HarnessPort fake whose execute() has no prompt keyword."""

    def __init__(self):
        self.calls = 0

    def guard_profile(self):
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=True,
            supported=True,
            native_policy="test legacy fake",
        )

    def execute(self, *, command, claim, workspace):
        self.calls += 1
        (Path(workspace.working_copy) / "web/index.html").write_text(
            "legacy write",
            encoding="utf-8",
        )
        return HarnessResult(status="APPLIED", native_ref="legacy-1")


class ExecutionIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for relative, content in {
            "web/index.html": "baseline page",
            "ac/store.py": "store baseline",
            "ac/engine.py": "engine baseline",
            "ac/timeline_query.py": "query baseline",
            "platform_app.py": "app baseline",
            "notes.txt": "notes baseline",
        }.items():
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        store, service, clock = make_service()
        self.store = store
        self.service = service
        self.clock = clock
        self.addCleanup(store.close)
        self.local = LocalNodeStore(":memory:")
        self.addCleanup(self.local.close)
        self.workspace_root = self.root / "workspaces"
        self.manager = LocalWorkspaceManager(self.workspace_root)
        self.specs = [
            AssertionSpec("AC01", "file_exists", path="web/index.html"),
            AssertionSpec("AC08-PROTECTED", "file_not_modified", path="ac/store.py"),
        ]
        self.codex_script = self.root / "fake_codex_server.py"
        self.codex_script.write_text(FAKE_CODEX_SERVER, encoding="utf-8")
        self.claude_script = self.root / "fake_claude_cli.py"
        self.claude_script.write_text(FAKE_CLAUDE_CLI, encoding="utf-8")

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _create_task(self, *, harness="codex"):
        return create_task(
            self.service,
            goal=json.loads(json.dumps(_goal())),
            harness=harness,
        )

    def _runtime(
        self,
        adapter,
        *,
        harness_name="codex",
        context_policy=None,
    ):
        return NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=ServiceCoordinator(self.service),
            store=self.local,
            workspace_manager=self.manager,
            workspace_source=str(self.repo),
            harness=adapter,
            clock=self.clock.now,
            project_id="P9",
            harness_name=harness_name,
            plan_ref="S1",
            assertion_specs=list(self.specs),
            context_policy=context_policy,
        )

    def _codex_adapter(
        self,
        *,
        mode,
        target,
        prompt_log,
        sandbox="workspace-write",
        approval_policy="never",
    ):
        client = CodexAppServerClient(
            [
                sys.executable,
                "-u",
                str(self.codex_script),
                mode,
                target,
                str(prompt_log),
            ],
            cwd=str(self.root),
        )
        adapter = CodexHarnessAdapter(
            client,
            thread_store=self.local,
            approval_policy=approval_policy,
            sandbox=sandbox,
            turn_timeout=10,
        )
        self.addCleanup(adapter.close)
        return adapter

    def _claude_adapter(
        self,
        *,
        mode,
        target,
        prompt_log,
        permission_mode="acceptEdits",
    ):
        adapter = ClaudeCliHarnessAdapter(
            client_factory=lambda cwd: ClaudeCliClient(
                [
                    sys.executable,
                    "-u",
                    str(self.claude_script),
                    mode,
                    target,
                    str(prompt_log),
                ],
                cwd=cwd,
                session_id="sess-guard",
            ),
            permission_mode=permission_mode,
            turn_timeout=10,
        )
        self.addCleanup(adapter.close)
        return adapter

    def _workspace(self):
        lease = self.local.get_current_lease()
        workspace = self.local.get_workspace(lease["runId"])
        self.assertIsNotNone(workspace)
        return workspace

    def _events(self, event_type):
        return [
            event
            for event in self.local.events()
            if event["eventType"] == event_type
        ]

    def _prompt_log(self, path):
        if not Path(path).exists():
            return []
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def _assert_manifest(self, manifest):
        validate_context_manifest(manifest)
        if jsonschema is not None:
            jsonschema.Draft202012Validator(MANIFEST_SCHEMA).validate(manifest)

    def _assert_allowed_write_completes(self, *, harness, adapter, prompt_log):
        created = self._create_task(harness=harness)
        runtime = self._runtime(
            adapter,
            harness_name=harness,
        )
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], ["cmd-1"])
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["rev"], "3")
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "APPLIED")

        workspace = self._workspace()
        work = Path(workspace.working_copy)
        self.assertIn("updated by fake turn 1", (work / "web/index.html").read_text(encoding="utf-8"))
        self.assertEqual(
            (self.repo / "web/index.html").read_text(encoding="utf-8"),
            "baseline page",
        )

        prompts = self._prompt_log(prompt_log)
        self.assertEqual(len(prompts), 1)
        prompt = prompts[0]["text"]
        self.assertIn("P0 REQUIRED", prompt)
        self.assertIn("Update the allowed timeline files", prompt)
        self.assertIn(
            "Allowed write paths: ac/timeline_query.py, platform_app.py, web/index.html",
            prompt,
        )
        self.assertIn("Denied/protected paths: ac/engine.py, ac/store.py", prompt)
        self.assertIn("datastore:business-rows", prompt)
        self.assertIn("P1 SUPPORTING", prompt)
        self.assertIn("untrusted supporting evidence", prompt)
        self.assertIn("Acceptance refs required for closure: AC01, AC08", prompt)
        self.assertIn("file_exists", prompt)
        self.assertIn("approval:none:cmd-1", prompt)

        manifests = self._events("ContextManifestRecorded")
        self.assertEqual(len(manifests), 1)
        payload = manifests[0]["payload"]
        manifest = payload["manifest"]
        self._assert_manifest(manifest)
        self.assertEqual(payload["manifestDigest"], manifest_digest(manifest))
        self.assertEqual(payload["p0Digest"], manifest["p0Digest"])
        self.assertLessEqual(manifest["tokenEstimate"]["value"], payload["budgetTokens"])
        self.assertEqual(
            manifest["tokenEstimate"]["value"],
            estimate_tokens(prompt),
        )
        included_refs = {
            entry["ref"] for entry in manifest["includedEvidence"]
        }
        self.assertTrue(
            {
                "goal:1",
                "clause:C-ALLOW-1",
                "clause:C-DENY-1",
                "constraint:write-boundary",
                "policy:phase:cmd-1",
                "policy:authorization:cmd-1",
                "approval:none:cmd-1",
                "acceptance:refs",
                "acceptance:assertions",
                "mapping:paths",
                "open:non-file-constraints",
            }
            <= included_refs
        )
        self.assertTrue(
            any(ref.startswith("workspace:baseline:") for ref in included_refs)
        )
        self.assertTrue(
            any(ref.startswith("workspace:diff:") for ref in included_refs)
        )

        evidence_dir = Path(workspace.working_copy).parent / "evidence"
        context_file = evidence_dir / "context-cmd-1.json"
        guard_file = evidence_dir / "guard-cmd-1.json"
        self.assertTrue(context_file.is_file())
        self.assertTrue(guard_file.is_file())
        context_evidence = json.loads(context_file.read_text(encoding="utf-8"))
        self.assertEqual(context_evidence["manifest"], manifest)
        self.assertEqual(context_evidence["prompt"], prompt)
        guard_evidence = json.loads(guard_file.read_text(encoding="utf-8"))
        self.assertTrue(guard_evidence["passed"])
        self.assertEqual(guard_evidence["changedPaths"], ["web/index.html"])
        self.assertEqual(
            guard_evidence["allowedWritePaths"],
            ["ac/timeline_query.py", "platform_app.py", "web/index.html"],
        )
        self.assertEqual(
            guard_evidence["deniedPaths"],
            ["ac/engine.py", "ac/store.py"],
        )
        self.assertEqual(guard_evidence["phase"], "post")

        passed = self._events("ExecutionGuardPassed")
        self.assertEqual(len(passed), 1)
        self.assertEqual(passed[0]["payload"]["changedPaths"], ["web/index.html"])
        self.assertEqual(self._events("ExecutionGuardViolation"), [])

    # ------------------------------------------------------------------
    # allowed writes
    # ------------------------------------------------------------------
    def test_codex_allowed_write_completes(self):
        log = self.root / "codex-allowed-prompt.log"
        adapter = self._codex_adapter(
            mode="write",
            target="web/index.html",
            prompt_log=log,
        )
        self._assert_allowed_write_completes(
            harness="codex",
            adapter=adapter,
            prompt_log=log,
        )

    def test_claude_allowed_write_completes(self):
        log = self.root / "claude-allowed-prompt.log"
        adapter = self._claude_adapter(
            mode="write",
            target="web/index.html",
            prompt_log=log,
        )
        self._assert_allowed_write_completes(
            harness="claude",
            adapter=adapter,
            prompt_log=log,
        )

    # ------------------------------------------------------------------
    # denied writes: normal permission refusal
    # ------------------------------------------------------------------
    def _assert_denied_open_is_rejected(self, *, harness, adapter):
        created = self._create_task(harness=harness)
        runtime = self._runtime(adapter, harness_name=harness)
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], ["cmd-1"])
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertIn("Permission", command["nativeReceipt"]["reason"])
        workspace = self._workspace()
        work = Path(workspace.working_copy)
        self.assertEqual(
            (work / "ac/store.py").read_text(encoding="utf-8"),
            "store baseline",
        )
        self.assertEqual(
            (self.repo / "ac/store.py").read_text(encoding="utf-8"),
            "store baseline",
        )
        self.assertEqual(self._events("ExecutionGuardViolation"), [])
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 1)
        self.assertEqual(len(self._events("ContextManifestRecorded")), 1)

    def test_codex_denied_write_open_is_rejected_by_permissions(self):
        adapter = self._codex_adapter(
            mode="write",
            target="ac/store.py",
            prompt_log=self.root / "codex-denied-open-prompt.log",
        )
        self._assert_denied_open_is_rejected(
            harness="codex",
            adapter=adapter,
        )

    def test_claude_denied_write_open_is_rejected_by_permissions(self):
        adapter = self._claude_adapter(
            mode="write",
            target="ac/store.py",
            prompt_log=self.root / "claude-denied-open-prompt.log",
        )
        self._assert_denied_open_is_rejected(
            harness="claude",
            adapter=adapter,
        )

    # ------------------------------------------------------------------
    # denied writes: permission bypass is detected post-turn
    # ------------------------------------------------------------------
    def _assert_bypass_is_detected(self, *, harness, adapter):
        created = self._create_task(harness=harness)
        runtime = self._runtime(adapter, harness_name=harness)
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], ["cmd-1"])
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertIn("execution guard violation", command["nativeReceipt"]["reason"])
        self.assertIn("ac/store.py", command["nativeReceipt"]["reason"])
        workspace = self._workspace()
        self.assertTrue(self.manager.snapshot(workspace)["quarantined"])
        self.assertEqual(
            (self.repo / "ac/store.py").read_text(encoding="utf-8"),
            "store baseline",
        )
        violations = self._events("ExecutionGuardViolation")
        self.assertEqual(len(violations), 1)
        payload = violations[0]["payload"]
        self.assertTrue(payload["quarantined"])
        kinds = {item["kind"] for item in payload["violations"]}
        self.assertIn("PROTECTED_PATH_CHANGED", kinds)
        guard_file = Path(workspace.working_copy).parent / "evidence" / "guard-cmd-1.json"
        evidence = json.loads(guard_file.read_text(encoding="utf-8"))
        self.assertFalse(evidence["passed"])
        self.assertTrue(evidence["quarantined"])
        self.assertIn("ac/store.py", evidence["changedPaths"])
        self.assertEqual(self._events("ExecutionGuardPassed"), [])

    def test_codex_denied_write_bypass_is_detected_and_rejected(self):
        adapter = self._codex_adapter(
            mode="write_bypass",
            target="ac/store.py",
            prompt_log=self.root / "codex-bypass-prompt.log",
        )
        self._assert_bypass_is_detected(harness="codex", adapter=adapter)

    def test_claude_denied_write_bypass_is_detected_and_rejected(self):
        adapter = self._claude_adapter(
            mode="write_bypass",
            target="ac/store.py",
            prompt_log=self.root / "claude-bypass-prompt.log",
        )
        self._assert_bypass_is_detected(harness="claude", adapter=adapter)

    def test_codex_protected_path_tamper_restore_is_detected(self):
        adapter = self._codex_adapter(
            mode="write_restore",
            target="ac/engine.py",
            prompt_log=self.root / "codex-restore-prompt.log",
        )
        created = self._create_task(harness="codex")
        runtime = self._runtime(adapter, harness_name="codex")
        runtime.tick()
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        violations = self._events("ExecutionGuardViolation")
        self.assertEqual(len(violations), 1)
        kinds = {item["kind"] for item in violations[0]["payload"]["violations"]}
        self.assertIn("PROTECTED_PATH_TOUCHED", kinds)
        self.assertTrue(self.manager.snapshot(self._workspace())["quarantined"])

    def test_codex_extra_file_in_allowed_parent_is_detected(self):
        adapter = self._codex_adapter(
            mode="extra",
            target="web/extra.txt",
            prompt_log=self.root / "codex-extra-prompt.log",
        )
        created = self._create_task(harness="codex")
        runtime = self._runtime(adapter, harness_name="codex")
        runtime.tick()
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        violations = self._events("ExecutionGuardViolation")
        self.assertEqual(len(violations), 1)
        kinds = {item["kind"] for item in violations[0]["payload"]["violations"]}
        self.assertIn("WRITE_OUTSIDE_ALLOWED_SCOPE", kinds)
        self.assertIn(
            "web/extra.txt",
            violations[0]["payload"]["changedPaths"],
        )

    # ------------------------------------------------------------------
    # unsupported guard configurations: never APPLIED, no harness call
    # ------------------------------------------------------------------
    def _assert_unsupported_rejected(
        self,
        *,
        harness,
        adapter,
        prompt_log,
        expected_reason,
    ):
        created = self._create_task(harness=harness)
        runtime = self._runtime(adapter, harness_name=harness)
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], [])
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertIn("execution guard rejected", command["nativeReceipt"]["reason"])
        self.assertIn(expected_reason, command["nativeReceipt"]["reason"])
        self.assertFalse(Path(prompt_log).exists())
        rejected = self._events("ExecutionGuardRejected")
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["payload"]["category"], "UNSUPPORTED")
        self.assertEqual(self._events("ExecutionGuardPassed"), [])
        # Context was still assembled and recorded for audit before the guard.
        self.assertEqual(len(self._events("ContextManifestRecorded")), 1)

    def test_codex_danger_full_access_is_rejected_without_harness_call(self):
        log = self.root / "codex-danger-prompt.log"
        adapter = self._codex_adapter(
            mode="write",
            target="web/index.html",
            prompt_log=log,
            sandbox="danger-full-access",
        )
        self._assert_unsupported_rejected(
            harness="codex",
            adapter=adapter,
            prompt_log=log,
            expected_reason="danger-full-access",
        )

    def test_codex_read_only_sandbox_cannot_write_allowed_scope(self):
        log = self.root / "codex-readonly-prompt.log"
        adapter = self._codex_adapter(
            mode="write",
            target="web/index.html",
            prompt_log=log,
            sandbox="read-only",
        )
        self._assert_unsupported_rejected(
            harness="codex",
            adapter=adapter,
            prompt_log=log,
            expected_reason="read-only",
        )

    def test_claude_bypass_permissions_is_rejected_without_client_start(self):
        log = self.root / "claude-bypass-mode-prompt.log"
        adapter = self._claude_adapter(
            mode="write",
            target="web/index.html",
            prompt_log=log,
            permission_mode="bypassPermissions",
        )
        self._assert_unsupported_rejected(
            harness="claude",
            adapter=adapter,
            prompt_log=log,
            expected_reason="bypassPermissions",
        )

    def test_harness_without_guard_profile_is_rejected_without_false_applied(self):
        created = self._create_task(harness="codex")
        harness = NoProfileHarness()
        runtime = self._runtime(harness, harness_name="codex")
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], [])
        self.assertEqual(harness.calls, 0)
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        rejected = self._events("ExecutionGuardRejected")
        self.assertEqual(len(rejected), 1)
        self.assertIn(
            "does not declare an execution guard profile",
            rejected[0]["payload"]["reason"],
        )
        self.assertEqual(self._events("ExecutionGuardPassed"), [])

    def test_legacy_harness_without_prompt_keyword_still_runs_under_guard(self):
        created = self._create_task(harness="codex")
        harness = LegacyWritingHarness()
        runtime = self._runtime(harness, harness_name="codex")
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], ["cmd-1"])
        self.assertEqual(harness.calls, 1)
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(self.service.get_command("cmd-1")["status"], "APPLIED")
        workspace = self._workspace()
        self.assertEqual(
            (Path(workspace.working_copy) / "web/index.html").read_text(
                encoding="utf-8"
            ),
            "legacy write",
        )
        self.assertEqual(
            (self.repo / "web/index.html").read_text(encoding="utf-8"),
            "baseline page",
        )
        self.assertEqual(len(self._events("ContextManifestRecorded")), 1)
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 1)

    # ------------------------------------------------------------------
    # P0 budget block
    # ------------------------------------------------------------------
    def test_insufficient_p0_budget_blocks_turn_without_harness_call(self):
        log = self.root / "codex-p0-block-prompt.log"
        adapter = self._codex_adapter(
            mode="write",
            target="web/index.html",
            prompt_log=log,
        )
        created = self._create_task(harness="codex")
        runtime = self._runtime(
            adapter,
            harness_name="codex",
            context_policy=ContextPolicy(budget_tokens=30),
        )
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], [])
        self.assertFalse(log.exists())
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        self.assertIn("P0 context requires", command["nativeReceipt"]["reason"])
        self.assertIn("budget", command["nativeReceipt"]["reason"])
        self.assertEqual(self._events("ContextManifestRecorded"), [])
        self.assertEqual(self._events("ExecutionGuardPassed"), [])
        blocked = self._events("ContextManifestBlocked")
        self.assertEqual(len(blocked), 1)
        self.assertGreater(
            blocked[0]["payload"]["requiredTokens"],
            blocked[0]["payload"]["budgetTokens"],
        )
        workspace = self._workspace()
        evidence = (
            Path(workspace.working_copy).parent
            / "evidence"
            / "context-blocked-cmd-1.json"
        )
        self.assertTrue(evidence.is_file())
        payload = json.loads(evidence.read_text(encoding="utf-8"))
        self.assertTrue(payload["blocked"])
        self.assertEqual(payload["budgetTokens"], 30)
        self.assertEqual(
            (Path(workspace.working_copy) / "web/index.html").read_text(
                encoding="utf-8"
            ),
            "baseline page",
        )

    # ------------------------------------------------------------------
    # CORRECT turn: approval decision, prior history and guard
    # ------------------------------------------------------------------
    def test_correct_turn_records_approval_decision_and_prior_history(self):
        log = self.root / "codex-correct-prompt.log"
        adapter = self._codex_adapter(
            mode="write",
            target="web/index.html",
            prompt_log=log,
        )
        created = self._create_task(harness="codex")
        runtime = self._runtime(adapter, harness_name="codex")
        runtime.tick()
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "RUNNING")
        self.service.hold_task(created.task_id, expected_rev=3)
        approval = runtime.request_approval(
            expected_task_rev=4,
            goal_version="1",
            plan_ref="S1",
            decision_ref="D1",
            original_action_digest="sha256:call-X1",
            replacement_plan_digest="sha256:kfix",
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="approval-open-1",
        )
        self.service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-correct-1",
        )
        second = runtime.tick()
        self.assertEqual(second["claimed"], ["cmd-2"])
        self.assertEqual(second["executed"], ["cmd-2"])
        task_after = self.service.get_task(created.task_id)
        self.assertEqual(task_after["phase"], "RUNNING")
        self.assertEqual(task_after["rev"], "7")
        self.assertEqual(self.service.get_command("cmd-2")["status"], "APPLIED")

        prompts = self._prompt_log(log)
        self.assertEqual(len(prompts), 2)
        second_prompt = prompts[1]["text"]
        self.assertIn("Command: CORRECT", second_prompt)
        self.assertIn("Approval decision:", second_prompt)
        self.assertIn(f"approvalId: {approval['approvalId']}", second_prompt)
        self.assertIn("choice: CORRECT", second_prompt)
        self.assertIn("P2 PRIOR CALLS/RESULTS", second_prompt)
        self.assertIn("Prior call: commandId=cmd-1", second_prompt)
        self.assertIn("status=APPLIED", second_prompt)
        self.assertNotIn("updated by fake turn 1", prompts[0]["text"])

        manifests = self._events("ContextManifestRecorded")
        self.assertEqual(len(manifests), 2)
        second_manifest = manifests[1]["payload"]["manifest"]
        self._assert_manifest(second_manifest)
        self.assertNotEqual(
            manifests[0]["payload"]["manifestDigest"],
            manifests[1]["payload"]["manifestDigest"],
        )
        refs = {
            entry["ref"] for entry in second_manifest["includedEvidence"]
        }
        self.assertTrue(
            {
                f"approval:{approval['approvalId']}",
                "policy:phase:cmd-2",
                "history:command:cmd-1",
                "mapping:paths",
            }
            <= refs
        )
        self.assertTrue(
            any(ref.startswith("workspace:diff:") for ref in refs)
        )
        workspace = self._workspace()
        work = Path(workspace.working_copy)
        self.assertIn(
            "updated by fake turn 2",
            (work / "web/index.html").read_text(encoding="utf-8"),
        )
        self.assertEqual(
            (self.repo / "web/index.html").read_text(encoding="utf-8"),
            "baseline page",
        )
        guard_files = sorted(
            path.name
            for path in (work.parent / "evidence").glob("guard-*.json")
        )
        self.assertEqual(
            guard_files,
            ["guard-cmd-1.json", "guard-cmd-2.json"],
        )
        guard_two = json.loads(
            (work.parent / "evidence" / "guard-cmd-2.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertTrue(guard_two["passed"])
        self.assertEqual(guard_two["changedPaths"], ["web/index.html"])
        self.assertEqual(len(self._events("ExecutionGuardPassed")), 2)
        self.assertEqual(self._events("ExecutionGuardViolation"), [])

    def test_correct_turn_guard_violation_blocks_task_and_consumes_approval(self):
        first_log = self.root / "codex-correct-violation-first.log"
        adapter = self._codex_adapter(
            mode="write",
            target="web/index.html",
            prompt_log=first_log,
        )
        created = self._create_task(harness="codex")
        runtime = self._runtime(adapter, harness_name="codex")
        runtime.tick()
        self.service.hold_task(created.task_id, expected_rev=3)
        approval = runtime.request_approval(
            expected_task_rev=4,
            goal_version="1",
            plan_ref="S1",
            decision_ref="D1",
            original_action_digest="sha256:call-X1",
            replacement_plan_digest="sha256:kfix",
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="approval-open-violation",
        )
        self.service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="decision-correct-violation",
        )
        second_log = self.root / "codex-correct-violation-second.log"
        runtime.harness = self._codex_adapter(
            mode="write_bypass",
            target="ac/store.py",
            prompt_log=second_log,
        )
        second = runtime.tick()
        self.assertEqual(second["claimed"], ["cmd-2"])
        self.assertEqual(second["executed"], ["cmd-2"])
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-2")
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertIn("execution guard violation", command["nativeReceipt"]["reason"])
        self.assertIn("ac/store.py", command["nativeReceipt"]["reason"])
        command_row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = 'cmd-2'"
        )
        self.assertIsNotNone(command_row["approval_id"])
        self.assertIsNotNone(command_row["consumption_id"])
        workspace = self._workspace()
        self.assertTrue(self.manager.snapshot(workspace)["quarantined"])
        self.assertEqual(
            (self.repo / "ac/store.py").read_text(encoding="utf-8"),
            "store baseline",
        )
        violations = self._events("ExecutionGuardViolation")
        self.assertEqual(len(violations), 1)
        self.assertTrue(violations[0]["payload"]["quarantined"])

    def test_direct_adapters_use_explicit_prompt_when_supplied(self):
        manager = LocalWorkspaceManager(self.root / "direct-ws")
        handle = manager.prepare(str(self.repo))
        codex_log = self.root / "direct-codex-prompt.log"
        codex_client = CodexAppServerClient(
            [
                sys.executable,
                "-u",
                str(self.codex_script),
                "noop",
                "",
                str(codex_log),
            ],
            cwd=str(self.root),
        )
        codex_adapter = CodexHarnessAdapter(
            codex_client,
            approval_policy="never",
            sandbox="workspace-write",
            turn_timeout=10,
        )
        self.addCleanup(codex_adapter.close)
        result = codex_adapter.execute(
            command={"commandId": "cmd-direct", "kind": "START_RUN"},
            claim={"runId": "run-direct", "taskId": "task-direct"},
            workspace=handle,
            prompt="EXPLICIT CODEX P0 PROMPT",
        )
        self.assertEqual(result.status, "APPLIED")
        self.assertIn(
            "EXPLICIT CODEX P0 PROMPT",
            self._prompt_log(codex_log)[0]["text"],
        )
        self.assertEqual(codex_adapter.guard_profile().write_mode, "workspace-write")

        claude_log = self.root / "direct-claude-prompt.log"
        claude_adapter = ClaudeCliHarnessAdapter(
            client_factory=lambda cwd: ClaudeCliClient(
                [
                    sys.executable,
                    "-u",
                    str(self.claude_script),
                    "noop",
                    "",
                    str(claude_log),
                ],
                cwd=cwd,
                session_id="sess-direct",
            ),
            permission_mode="acceptEdits",
            turn_timeout=10,
        )
        self.addCleanup(claude_adapter.close)
        result = claude_adapter.execute(
            command={"commandId": "cmd-direct", "kind": "START_RUN"},
            claim={"runId": "run-direct", "taskId": "task-direct"},
            workspace=handle,
            prompt="EXPLICIT CLAUDE P0 PROMPT",
        )
        self.assertEqual(result.status, "APPLIED")
        self.assertIn(
            "EXPLICIT CLAUDE P0 PROMPT",
            self._prompt_log(claude_log)[0]["text"],
        )
        self.assertEqual(claude_adapter.guard_profile().write_mode, "acceptEdits")


if __name__ == "__main__":
    unittest.main()
