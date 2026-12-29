"""Workspace preview builder and A1/A2/F21 approval integration tests."""

from __future__ import annotations

import json
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.preview import (
    MAX_DIFF_LINES_PER_FILE,
    MAX_FILE_BYTES,
    MAX_PREVIEW_BYTES,
    MAX_PREVIEW_FILES,
    build_workspace_preview,
    compute_preview_digest,
    preview_serialized_size,
)
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.workspace.local import LocalWorkspaceManager
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    goal_with_acceptance_refs,
    make_service,
    p2_request,
)

ALLOWED_PREVIEW_FIELDS = {
    "schemaVersion",
    "workspaceRev",
    "baselineDigest",
    "generatedAt",
    "previewDigest",
    "files",
    "fileCount",
    "truncated",
    "redactions",
}
ALLOWED_FILE_FIELDS = {
    "path",
    "status",
    "additions",
    "deletions",
    "binary",
    "protected",
    "outsideAllow",
    "truncated",
    "diff",
}
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class RecordingPreviewApp:
    """Delegate to a real CoordinatorApp while recording request bodies."""

    def __init__(self, app: CoordinatorApp) -> None:
        self.app = app
        self.requests: list[dict] = []

    def handle(self, method, path, headers, body=b""):
        parsed = None
        if body:
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                parsed = None
        self.requests.append(
            {
                "method": method,
                "path": path.split("?", 1)[0],
                "headers": {
                    str(key).lower(): str(value)
                    for key, value in headers.items()
                },
                "body": parsed,
            }
        )
        return self.app.handle(method, path, headers, body)


class PreviewBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def _prepare(self, name: str, files: dict[str, str | bytes]):
        repo = self.root / f"repo-{name}"
        for relative, content in files.items():
            path = repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
        manager = LocalWorkspaceManager(self.root / f"ws-{name}")
        handle = manager.prepare(str(repo))
        return repo, manager, handle

    def test_preview_shape_flags_redaction_and_determinism(self) -> None:
        repo, manager, handle = self._prepare(
            "shape",
            {
                "web/index.html": "line one\nline two\n",
                "ac/store.py": "protected baseline\n",
                "ac/engine.py": "engine baseline\n",
                "notes.txt": "delete me\n",
                "image.bin": b"\x00baseline-binary",
            },
        )
        work = Path(handle.working_copy)
        (work / "web/index.html").write_text(
            "line one\nline two changed\nline three\n",
            encoding="utf-8",
        )
        (work / "ac/store.py").write_text(
            "protected baseline\ntampered\n",
            encoding="utf-8",
        )
        (work / "ac/engine.py").write_text(
            "engine baseline\ntampered\n",
            encoding="utf-8",
        )
        (work / "notes.txt").unlink()
        (work / "image.bin").write_bytes(b"\x00new-binary")
        (work / "new.txt").write_text(
            "OPENAI_KEY=sk-proj-abcdefghijklmnop123456\n"
            "GITHUB_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz1234567890\n"
            "aws_access_key_id=AKIAABCDEFGHIJKLMNOP\n"
            'password = "hunter2-secret"\n'
            "JWT=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            "signatureabc123\n"
            "Authorization: Bearer bearer-secret-token-123456\n"
            "DATABASE_URL=postgres://admin:db-secret@db.internal/app\n"
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "cGVtLXNlY3JldC1ib2R5\n"
            "-----END RSA PRIVATE KEY-----\n"
            "normal line\n",
            encoding="utf-8",
        )
        (work / ".env").write_text(
            "DB_PASSWORD=supersecret123\n",
            encoding="utf-8",
        )
        outside = self.root / "outside.txt"
        outside.write_text("not in workspace\n", encoding="utf-8")

        goal = p2_request()["goal"]
        result = build_workspace_preview(
            workspace=handle,
            workspace_manager=manager,
            goal=goal,
            generated_at="2026-12-22T09:00:00Z",
        )
        preview = result.preview
        self.assertEqual(set(preview), ALLOWED_PREVIEW_FIELDS)
        self.assertEqual(preview["schemaVersion"], "1")
        self.assertEqual(preview["workspaceRev"], "W1")
        self.assertTrue(preview["baselineDigest"].startswith("sha256:"))
        self.assertEqual(preview["generatedAt"], "2026-12-22T09:00:00Z")
        self.assertRegex(preview["previewDigest"], DIGEST_RE)
        self.assertIsInstance(preview["redactions"], int)
        self.assertGreaterEqual(preview["redactions"], 6)
        self.assertTrue(preview["truncated"])
        self.assertEqual(preview["fileCount"], len(preview["files"]))
        self.assertEqual(
            preview["previewDigest"],
            compute_preview_digest(preview),
        )
        paths = [entry["path"] for entry in preview["files"]]
        self.assertEqual(paths, sorted(paths))
        self.assertNotIn("outside.txt", paths)
        for entry in preview["files"]:
            self.assertLessEqual(set(entry), ALLOWED_FILE_FIELDS)
        by_path = {entry["path"]: entry for entry in preview["files"]}
        self.assertEqual(by_path["web/index.html"]["status"], "MODIFIED")
        self.assertFalse(by_path["web/index.html"]["protected"])
        self.assertFalse(by_path["web/index.html"]["outsideAllow"])
        self.assertEqual(by_path["web/index.html"]["additions"], 2)
        self.assertEqual(by_path["web/index.html"]["deletions"], 1)
        self.assertIn("+line two changed", by_path["web/index.html"]["diff"])
        for protected in ("ac/store.py", "ac/engine.py"):
            self.assertEqual(by_path[protected]["status"], "MODIFIED")
            self.assertTrue(by_path[protected]["protected"])
            self.assertTrue(by_path[protected]["outsideAllow"])
        self.assertEqual(by_path["notes.txt"]["status"], "DELETED")
        self.assertEqual(by_path["notes.txt"]["deletions"], 1)
        self.assertTrue(by_path["notes.txt"]["outsideAllow"])
        self.assertEqual(by_path["new.txt"]["status"], "ADDED")
        self.assertTrue(by_path["new.txt"]["outsideAllow"])
        self.assertEqual(by_path["image.bin"]["status"], "MODIFIED")
        self.assertTrue(by_path["image.bin"]["binary"])
        self.assertEqual(by_path["image.bin"]["additions"], 0)
        self.assertEqual(by_path["image.bin"]["deletions"], 0)
        self.assertNotIn("diff", by_path["image.bin"])
        self.assertTrue(by_path[".env"]["truncated"])
        self.assertNotIn("diff", by_path[".env"])

        serialized = json.dumps(preview, sort_keys=True, ensure_ascii=False)
        for secret in (
            "sk-proj-abcdefghijklmnop123456",
            "ghp_abcdefghijklmnopqrstuvwxyz1234567890",
            "AKIAABCDEFGHIJKLMNOP",
            "hunter2-secret",
            "eyJhbGciOiJIUzI1NiJ9",
            "signatureabc123",
            "bearer-secret-token-123456",
            "db-secret",
            "cGVtLXNlY3JldC1ib2R5",
            "supersecret123",
            "DB_PASSWORD",
        ):
            self.assertNotIn(secret, serialized)
        self.assertIn("[REDACTED]", serialized)

        later = build_workspace_preview(
            workspace=handle,
            workspace_manager=manager,
            goal=goal,
            generated_at="2026-12-22T10:30:00Z",
        ).preview
        self.assertEqual(later["generatedAt"], "2026-12-22T10:30:00Z")
        self.assertEqual(later["previewDigest"], preview["previewDigest"])
        self.assertEqual(later["files"], preview["files"])
        self.assertEqual(later["redactions"], preview["redactions"])

    def test_preview_bounds_truncation_and_oversized_files(self) -> None:
        files: dict[str, str] = {}
        for index in range(30):
            body = "".join(
                f"line {line:03d} of bulk file {index:02d}\n"
                for line in range(100)
            )
            files[f"web/bulk-{index:02d}.txt"] = body
        _, manager, handle = self._prepare("bounds", files)
        work = Path(handle.working_copy)
        for relative in list(files):
            path = work / relative
            path.write_text(
                f"changed {relative}\n" + "extra\n" * 90,
                encoding="utf-8",
            )
        goal = {
            "allow": [
                {
                    "objectRef": "path:web/",
                    "action": "write",
                    "phase": "IMPLEMENT",
                    "subject": "DEVELOPMENT",
                }
            ],
            "deny": [],
        }
        preview = build_workspace_preview(
            workspace=handle,
            workspace_manager=manager,
            goal=goal,
            generated_at="2026-12-22T09:00:00Z",
        ).preview
        self.assertLessEqual(preview_serialized_size(preview), MAX_PREVIEW_BYTES)
        self.assertLessEqual(len(preview["files"]), MAX_PREVIEW_FILES)
        self.assertEqual(preview["fileCount"], len(files))
        self.assertTrue(preview["truncated"])
        for entry in preview["files"]:
            if "diff" in entry:
                lines = entry["diff"].splitlines()
                self.assertLessEqual(len(lines), MAX_DIFF_LINES_PER_FILE)
                self.assertLessEqual(
                    max(len(line) for line in lines),
                    240,
                )
                self.assertTrue(entry.get("truncated"))
        self.assertEqual(preview["previewDigest"], compute_preview_digest(preview))
        # The smallest possible file selection keeps metadata only if needed.
        for entry in preview["files"]:
            self.assertFalse(entry["protected"])
            self.assertFalse(entry["outsideAllow"])

    def test_preview_empty_missing_baseline_and_invalid_paths(self) -> None:
        repo, manager, handle = self._prepare(
            "empty",
            {
                "web/index.html": "same\n",
                "notes.txt": "delete me\n",
                "gone.txt": "gone baseline\n",
            },
        )
        empty = build_workspace_preview(
            workspace=handle,
            workspace_manager=manager,
            goal=p2_request()["goal"],
            generated_at="2026-12-22T09:00:00Z",
        ).preview
        self.assertEqual(empty["files"], [])
        self.assertEqual(empty["fileCount"], 0)
        self.assertFalse(empty["truncated"])
        self.assertEqual(empty["redactions"], 0)
        self.assertEqual(empty["workspaceRev"], "W0")
        self.assertEqual(empty["previewDigest"], compute_preview_digest(empty))

        work = Path(handle.working_copy)
        (work / "web/index.html").write_text("changed\n", encoding="utf-8")
        (work / "notes.txt").write_text("removed in work\n", encoding="utf-8")
        (repo / "notes.txt").unlink()
        (work / "gone.txt").unlink()
        (repo / "gone.txt").unlink()
        (work / "bad\\name.txt").write_text("bad path\n", encoding="utf-8")
        (work / "good.txt").write_text("good\n", encoding="utf-8")
        (repo / "web/index.html").write_text("source changed\n", encoding="utf-8")
        preview = build_workspace_preview(
            workspace=handle,
            workspace_manager=manager,
            goal=p2_request()["goal"],
            generated_at="2026-12-22T09:00:00Z",
        ).preview
        by_path = {entry["path"]: entry for entry in preview["files"]}
        self.assertNotIn("bad\\name.txt", by_path)
        self.assertIn("good.txt", by_path)
        self.assertTrue(preview["truncated"])
        self.assertTrue(by_path["web/index.html"].get("truncated"))
        self.assertNotIn("diff", by_path["web/index.html"])
        self.assertIn("notes.txt", by_path)
        self.assertTrue(by_path["notes.txt"].get("truncated"))
        self.assertEqual(by_path["gone.txt"]["status"], "DELETED")
        self.assertTrue(by_path["gone.txt"].get("truncated"))
        self.assertNotIn("diff", by_path["gone.txt"])
        self.assertEqual(preview["previewDigest"], compute_preview_digest(preview))

    def test_preview_oversized_file_is_truncated_without_content(self) -> None:
        baseline = "huge-baseline-marker\n" * 30000
        _, manager, handle = self._prepare(
            "huge",
            {"web/huge.txt": baseline},
        )
        work = Path(handle.working_copy)
        (work / "web/huge.txt").write_text(
            "changed huge file\n" + "line\n" * 100,
            encoding="utf-8",
        )
        preview = build_workspace_preview(
            workspace=handle,
            workspace_manager=manager,
            goal=p2_request()["goal"],
            generated_at="2026-12-22T09:00:00Z",
        ).preview
        entry = preview["files"][0]
        self.assertEqual(entry["path"], "web/huge.txt")
        self.assertTrue(entry.get("truncated"))
        self.assertNotIn("diff", entry)
        self.assertNotIn("huge-baseline-marker", json.dumps(preview))
        self.assertTrue(preview["truncated"])
        self.assertLessEqual(preview_serialized_size(preview), MAX_PREVIEW_BYTES)

    def test_preview_file_bound_bytes(self) -> None:
        _, manager, handle = self._prepare(
            "large",
            {"web/index.html": "baseline\n"},
        )
        work = Path(handle.working_copy)
        lines = "".join(f"line {index:04d}\n" for index in range(200))
        (work / "web/index.html").write_text(lines, encoding="utf-8")
        preview = build_workspace_preview(
            workspace=handle,
            workspace_manager=manager,
            goal=p2_request()["goal"],
            generated_at="2026-12-22T09:00:00Z",
        ).preview
        entry = preview["files"][0]
        self.assertTrue(entry.get("truncated"))
        self.assertLessEqual(
            len(entry["diff"].splitlines()),
            MAX_DIFF_LINES_PER_FILE,
        )
        self.assertEqual(entry["additions"], 200)
        self.assertTrue(preview["truncated"])
        self.assertLessEqual(len(lines.encode()), MAX_FILE_BYTES)


class PreviewWritingHarness:
    """Fake harness that writes the managed allowed path on each turn."""

    def __init__(self, contents: dict[str, str]) -> None:
        self.contents = contents
        self.kinds: list[str] = []

    def guard_profile(self):
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=True,
            supported=True,
            native_policy="preview test fake",
        )

    def execute(self, *, command, claim, workspace, prompt=None):
        kind = str(command.get("kind") or "")
        self.kinds.append(kind)
        content = self.contents.get(kind, "changed by harness\n")
        target = Path(workspace.working_copy) / "web/index.html"
        target.write_text(content, encoding="utf-8")
        return HarnessResult(
            status="APPLIED",
            native_ref=f"preview:{command['commandId']}",
        )


class PreviewApprovalHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "web").mkdir(parents=True)
        (self.repo / "ac").mkdir()
        (self.repo / "web" / "index.html").write_text(
            "baseline page\n",
            encoding="utf-8",
        )
        (self.repo / "ac" / "store.py").write_text(
            "protected baseline\n",
            encoding="utf-8",
        )
        (self.repo / "ac" / "engine.py").write_text(
            "engine baseline\n",
            encoding="utf-8",
        )
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.local_store = LocalNodeStore(":memory:")
        self.addCleanup(self.local_store.close)
        self.recording = RecordingPreviewApp(CoordinatorApp(self.service))
        self.server = create_server(
            self.recording,
            host="127.0.0.1",
            port=0,
        )
        self.server_thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05),
            daemon=True,
        )
        self.server_thread.start()
        self.addCleanup(self.server_thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.user = CoordinatorHttpClient(self.base_url)
        self.node_client = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
        )
        self.harness = PreviewWritingHarness(
            {
                "START_RUN": "line one\nharness start change\n",
                "CORRECT": "line one\ntwo\nharness corrected\n",
            }
        )

    def _start(self, key: str = "preview-task") -> tuple[NodeRunner, dict]:
        payload = p2_request()
        payload["goal"] = goal_with_acceptance_refs("AC01")
        created = self.user.create_task(
            payload,
            actor="actor:U7",
            idempotency_key=key,
        )
        runner = NodeRunner(
            coordinator=self.node_client,
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            harness=self.harness,
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            clock=self.clock.now,
            poll_seconds=0,
            project_id="P9",
            harness_name="codex",
        )
        self.addCleanup(runner.close)
        return runner, created

    def _decide(
        self,
        approval: dict,
        choice: str,
        key: str,
    ) -> dict:
        return self.user.decide_approval(
            approval_id=approval["approvalId"],
            choice=choice,
            expected_task_rev=int(approval["taskRev"]),
            expected_approval_rev=int(approval["approvalRev"]),
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key=key,
        )

    def _requests(self, method: str, path: str) -> list[dict]:
        return [
            request
            for request in self.recording.requests
            if request["method"] == method and request["path"] == path
        ]

    def _events(self, event_type: str) -> list[dict]:
        return [
            event
            for event in self.local_store.events()
            if event["eventType"] == event_type
        ]

    def test_a1_and_a2_workspace_preview_http_binding(self) -> None:
        runner, created = self._start()
        first = runner.step()
        self.assertEqual(first["tick"]["executed"], ["cmd-1"])
        task = self.service.get_task(created["taskId"])
        self.assertEqual(task["phase"], "WAITING_DECISION")
        correction = next(
            approval
            for approval in task["approvals"]
            if approval["kind"] == "CORRECTION"
        )
        self.assertIn("preview", correction["boundFacts"])
        a1_preview = correction["boundFacts"]["preview"]
        self.assertEqual(a1_preview["workspaceRev"], "W1")
        self.assertEqual(
            a1_preview["workspaceRev"],
            correction["boundFacts"]["workspaceRev"],
        )
        self.assertEqual(
            a1_preview["previewDigest"],
            compute_preview_digest(a1_preview),
        )
        files = {entry["path"]: entry for entry in a1_preview["files"]}
        self.assertIn("web/index.html", files)
        self.assertEqual(files["web/index.html"]["status"], "MODIFIED")
        self.assertFalse(files["web/index.html"]["protected"])
        self.assertFalse(files["web/index.html"]["outsideAllow"])
        self.assertIn("harness start change", files["web/index.html"]["diff"])
        open_requests = self._requests("POST", "/v1/runs/run-1/approvals")
        self.assertEqual(len(open_requests), 1)
        self.assertEqual(
            open_requests[0]["body"]["boundFacts"]["preview"],
            a1_preview,
        )
        # Retrying the same A1 idempotency key after the clock advances
        # replays the cached preview verbatim instead of tripping KEY_REUSED.
        self.clock.advance(120)
        replayed = runner.runtime.request_approval(
            expected_task_rev=4,
            goal_version="1",
            plan_ref="S1",
            decision_ref="D1",
            original_action_digest=runner.original_action_digest,
            replacement_plan_digest=runner.replacement_plan_digest,
            expires_at=correction["boundFacts"]["expiresAt"],
            idempotency_key=open_requests[0]["headers"]["idempotency-key"],
        )
        self.assertEqual(replayed["approvalId"], correction["approvalId"])
        self.assertEqual(replayed["boundDigest"], correction["boundDigest"])
        self.assertEqual(replayed["boundFacts"]["preview"], a1_preview)

        self._decide(correction, "CORRECT", "preview-correct")
        second = runner.step()
        self.assertEqual(second["tick"]["executed"], ["cmd-2"])
        task = self.service.get_task(created["taskId"])
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        final = next(
            approval
            for approval in task["approvals"]
            if approval["kind"] == "FINAL"
        )
        self.assertIn("preview", final["boundFacts"])
        final_preview = final["boundFacts"]["preview"]
        self.assertEqual(final_preview["workspaceRev"], "W1")
        self.assertEqual(
            final_preview["workspaceRev"],
            final["boundFacts"]["workspaceRev"],
        )
        self.assertEqual(
            final_preview["previewDigest"],
            compute_preview_digest(final_preview),
        )
        final_files = {entry["path"]: entry for entry in final_preview["files"]}
        self.assertIn("web/index.html", final_files)
        self.assertIn(
            "harness corrected",
            final_files["web/index.html"]["diff"],
        )
        bundle_requests = self._requests("POST", "/v1/runs/run-1/bundles")
        self.assertEqual(len(bundle_requests), 1)
        e2_body = bundle_requests[0]["body"]
        self.assertIn("workspacePreview", e2_body)
        self.assertEqual(
            e2_body["workspaceRev"],
            e2_body["workspacePreview"]["workspaceRev"],
        )
        self.assertEqual(
            e2_body["workspacePreview"],
            final_preview,
        )
        self.assertEqual(
            final["boundFacts"]["workspaceRev"],
            e2_body["workspaceRev"],
        )
        for key in (
            "taskId",
            "runId",
            "artifactRef",
            "bundleId",
            "workspaceRev",
            "goalVersion",
            "verifierVersion",
            "expiresAt",
        ):
            self.assertIn(key, final["boundFacts"])
        # Retrying the same E2 idempotency key after the clock advances
        # replays the cached workspacePreview and the original FINAL approval.
        self.clock.advance(60)
        replay_bundle = runner.runtime.verify_and_submit_bundle(
            assertions=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            plan_ref="S1",
            bundle_ref="B1",
            artifact_ref=f"artifact:{created['taskId']}",
            idempotency_key=bundle_requests[0]["headers"]["idempotency-key"],
        )
        self.assertEqual(
            replay_bundle["bundle"]["bundleId"],
            final["boundFacts"]["bundleId"],
        )
        self.assertEqual(
            replay_bundle["bundle"]["approvalId"],
            final["approvalId"],
        )
        self.assertEqual(
            len(
                [
                    approval
                    for approval in self.service.get_task(
                        created["taskId"]
                    )["approvals"]
                    if approval["kind"] == "FINAL"
                ]
            ),
            1,
        )

        self._decide(final, "ACCEPT", "preview-accept")
        self.assertEqual(self.service.get_task(created["taskId"])["phase"], "DONE")

    def _assert_f21_rejected(
        self,
        *,
        mutation,
        drop_fingerprint: bool = False,
    ) -> dict:
        runner, created = self._start(key=f"f21-{mutation.__name__}")
        runner.step()
        task = self.service.get_task(created["taskId"])
        correction = next(
            approval
            for approval in task["approvals"]
            if approval["kind"] == "CORRECTION"
        )
        preview = correction["boundFacts"]["preview"]
        lease = self.local_store.get_current_lease()
        workspace = self.local_store.get_workspace(lease["runId"])
        if drop_fingerprint:
            self.local_store.set_meta(
                f"approval_snapshot:{correction['approvalId']}",
                "",
            )
        mutation(workspace, preview)
        decision = self._decide(
            correction,
            "CORRECT",
            f"f21-decide-{mutation.__name__}",
        )
        result = runner.step()
        task = self.service.get_task(created["taskId"])
        command_id = decision["commandId"]
        self.assertEqual(result["tick"]["claimed"], [])
        self.assertEqual(result["tick"]["executed"], [])
        self.assertEqual(task["phase"], "CORRECTING")
        command = self.service.get_command(command_id)
        self.assertEqual(command["status"], "PENDING")
        self.assertIsNone(command["nativeReceipt"])
        command_row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = ?",
            (command_id,),
        )
        self.assertIsNone(command_row["consumption_id"])
        self.assertEqual(self.harness.kinds, ["START_RUN"])
        mismatches = self._events("WorkspaceRevisionMismatch")
        self.assertEqual(len(mismatches), 1)
        payload = mismatches[0]["payload"]
        self.assertEqual(
            payload["expectedPreviewDigest"],
            preview["previewDigest"],
        )
        self.assertNotEqual(
            payload["observedPreviewDigest"],
            payload["expectedPreviewDigest"],
        )
        self.assertEqual(
            self._requests("POST", "/v1/runs/run-1/bundles"),
            [],
        )
        self.assertNotIn(
            "CommandConsumed",
            [event["eventType"] for event in self.local_store.events()],
        )
        return payload

    def test_f21_allowed_file_mutation_after_preview_rejects_a4(self) -> None:
        def mutate_allowed(workspace, preview) -> None:
            target = Path(workspace.working_copy) / "web/index.html"
            target.chmod(0o644)
            target.write_text("mutated after preview\n", encoding="utf-8")

        payload = self._assert_f21_rejected(mutation=mutate_allowed)
        self.assertIn("preview", payload.get("reason", ""))

    def test_f21_protected_file_mutation_after_preview_rejects_a4(self) -> None:
        def mutate_protected(workspace, preview) -> None:
            target = Path(workspace.working_copy) / "ac/store.py"
            target.chmod(0o644)
            target.write_text(
                "protected baseline\ntampered after preview\n",
                encoding="utf-8",
            )

        payload = self._assert_f21_rejected(mutation=mutate_protected)
        self.assertNotEqual(
            payload.get("expectedContentDigest"),
            payload.get("observedContentDigest"),
        )

    def test_f21_source_baseline_mutation_after_preview_rejects_a4(self) -> None:
        def mutate_source_baseline(workspace, preview) -> None:
            (self.repo / "web" / "index.html").write_text(
                "source baseline changed after preview\n",
                encoding="utf-8",
            )

        payload = self._assert_f21_rejected(
            mutation=mutate_source_baseline
        )
        self.assertIn("preview", payload.get("reason", ""))

    def test_f21_preview_digest_recheck_without_local_fingerprint(self) -> None:
        def mutate_allowed(workspace, preview) -> None:
            target = Path(workspace.working_copy) / "web/index.html"
            target.chmod(0o644)
            target.write_text("mutated after preview\n", encoding="utf-8")

        # Drop the local A1 snapshot fingerprint so only the bound preview can
        # detect the change.
        payload = self._assert_f21_rejected(
            mutation=mutate_allowed,
            drop_fingerprint=True,
        )
        self.assertNotIn("expectedContentDigest", payload)
        self.assertIn("preview", payload.get("reason", ""))

    def test_preview_build_failure_does_not_block_e2(self) -> None:
        with mock.patch(
            "node.core.application.runtime.build_workspace_preview",
            side_effect=RuntimeError("preview unavailable"),
        ):
            runner, created = self._start(key="preview-failure")
            runner.step()
            task = self.service.get_task(created["taskId"])
            self.assertEqual(task["phase"], "WAITING_DECISION")
            correction = next(
                approval
                for approval in task["approvals"]
                if approval["kind"] == "CORRECTION"
            )
            self.assertNotIn("preview", correction["boundFacts"])
            open_request = self._requests(
                "POST", "/v1/runs/run-1/approvals"
            )[0]
            self.assertNotIn("preview", open_request["body"]["boundFacts"])
            self.assertTrue(self._events("WorkspacePreviewFailed"))

            self._decide(correction, "CORRECT", "preview-failure-correct")
            runner.step()
            task = self.service.get_task(created["taskId"])
            self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
            final = next(
                approval
                for approval in task["approvals"]
                if approval["kind"] == "FINAL"
            )
            self.assertNotIn("preview", final["boundFacts"])
            e2_body = self._requests(
                "POST", "/v1/runs/run-1/bundles"
            )[0]["body"]
            self.assertNotIn("workspacePreview", e2_body)
            self._decide(final, "ACCEPT", "preview-failure-accept")
            self.assertEqual(
                self.service.get_task(created["taskId"])["phase"],
                "DONE",
            )


if __name__ == "__main__":
    unittest.main()
