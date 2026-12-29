"""Explicitly enabled, offline OpenCode checks. See docs/adapters.md."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from node.adapters.registry import AdapterRegistry
from node.core.application.guard import PathRule, WritePolicy
from node.host.manager import HostManager
from node.tests.test_host import write_sample_project
from node.workspace import LocalWorkspaceManager
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import create_task, goal_with_acceptance_refs, make_service

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "node/adapters/opencode/capability.json"


class LoopbackModel(BaseHTTPRequestHandler):
    """One synthetic tool call per request, then a final answer over SSE."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.requests.append(body)
        if self.path != "/v1/chat/completions" or not body.get("stream"):
            self.send_error(400)
            return
        if self.server.stall:
            self.connection.settimeout(10)
            if self.connection.recv(1) == b"":
                self.server.disconnected.set()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(delta, reason=None):
            choice = dict(index=0, delta=delta, finish_reason=reason)
            chunk = dict(id="example", object="chat.completion.chunk", created=123,
                         model="probe", choices=[choice])
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")

        send({"role": "assistant"})
        if self.server.calls:
            name, arguments = self.server.calls.pop(0)
            function = dict(name=name, arguments=json.dumps(arguments))
            call = dict(index=0, id=f"call_{len(self.server.requests)}",
                        type="function", function=function)
            send({"tool_calls": [call]})
            send({}, "tool_calls")
        else:
            send({"content": "Synthetic final answer"})
            send({}, "stop")
        self.wfile.write(b"data: [DONE]\n\n")


@unittest.skipUnless(os.environ.get("AC_TEST_OPENCODE_LOOPBACK") == "1",
                     "requires an explicit local OpenCode 2.7.0 binary and macOS")
class OpenCodeLoopbackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source, self.profile = write_sample_project(self.root)
        (self.source / "AGENTS.md").write_text("UNTRUSTED_INSTRUCTIONS")
        (self.source / "opencode.json").write_text("invalid project config")
        (self.source / ".env").write_text("OPENCODE_CONFIG_CONTENT=invalid")
        self.model = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackModel)
        self.model.requests = []
        self.model.calls = []
        self.model.stall = False
        self.model.disconnected = threading.Event()
        self.serve(self.model)
        clean = patch.dict(os.environ, {
            "AC_OPENCODE_BASE_URL": f"http://127.0.0.1:{self.model.server_port}/v1",
            "AC_OPENCODE_EXECUTABLE": os.environ["AC_OPENCODE_EXECUTABLE"],
            "TMPDIR": str(self.root), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1",
        }, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def serve(self, server):
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True,
        ).start()

    def direct_turn(self, policy=None, timeout=12):
        manager = LocalWorkspaceManager(self.root / "workspaces")
        handle = manager.prepare(str(self.source))
        adapter = AdapterRegistry.load([MANIFEST]).create_external("opencode", {
            "workspace_root": manager.root, "model": "probe",
            "args": SimpleNamespace(turn_timeout=timeout),
        })
        result = adapter.execute(
            command={"kind": "START_RUN"}, claim={"runId": "r1"},
            workspace=handle, prompt="--literal prompt", write_policy=policy,
        )
        return result, Path(handle.working_copy)

    def test_managed_worker_reads_edits_and_creates_only_in_candidate(self):
        self.model.calls = [
            ("read", {"path": "notes.txt"}),
            ("edit", {"path": "notes.txt", "oldString": "hello", "newString": "updated"}),
            ("write", {"path": "answer.txt", "content": "created"}),
        ]
        store, service, _clock = make_service()
        self.addCleanup(store.close)
        server = create_server(CoordinatorApp(service, node_token=()), host="127.0.0.1", port=0)
        self.serve(server)
        manager = HostManager(
            coordinator_url=f"http://127.0.0.1:{server.server_port}", harness="opencode",
            adapter_manifests=[str(MANIFEST)], data_dir=self.root / "host",
            model="probe", supervise=False, poll_seconds=0, turn_timeout=15,
        )
        self.addCleanup(manager.close)
        record = {"workerNodeId": "N3", "projectId": "P9",
                  "profilePath": str(self.profile), "sourcePath": str(self.source)}
        goal = goal_with_acceptance_refs("AC01")
        goal["allow"] = goal["allow"][:2]
        for clause, name in zip(goal["allow"], ("notes.txt", "answer.txt")):
            clause["objectRef"] = f"path:{name}"
        create_task(service, goal=goal, harness="opencode")
        worker = subprocess.run(
            [*manager._default_argv(record), "--once"], cwd=ROOT, env=manager._worker_env(None),
            timeout=25, capture_output=True, text=True,
        )
        self.assertEqual(worker.returncode, 0, worker.stderr)
        receipt = service.get_command("cmd-1")["nativeReceipt"]
        self.assertEqual(receipt["status"], "APPLIED", receipt)
        self.assertNotIn("Synthetic final answer", str(receipt))
        self.assertEqual(service.get_task("task-1")["phase"], "WAITING_DECISION")
        workspace_root = manager._worker_paths(record)["workspace_root"]
        work, = workspace_root.glob("*/work")
        self.assertEqual((work / "notes.txt").read_text(), "updated\n")
        self.assertEqual((work / "answer.txt").read_text(), "created")
        self.assertEqual((self.source / "notes.txt").read_text(), "hello\n")
        self.assertFalse((self.source / "answer.txt").exists())
        evidence = work.parent / receipt["nativeRef"]
        self.assertEqual(evidence.read_text(), "Synthetic final answer")
        self.assertEqual(evidence.stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(self.model.requests), 4)
        self.assertNotIn("UNTRUSTED_INSTRUCTIONS", str(self.model.requests))
        tools = {t["function"]["name"] for t in self.model.requests[0]["tools"]}
        self.assertEqual(tools, {"edit", "read", "write", "opencode_worktree_create",
                                 "opencode_worktree_remove"})

    def test_starter_profile_to_reviewed_local_output(self):
        from node.output_export import verify_output_directory

        source = self.root / "starter"
        source.mkdir()
        (source / "package.json").write_text("{}")
        store, service, _clock = make_service()
        self.addCleanup(store.close)
        server = create_server(CoordinatorApp(service, node_token=()), host="127.0.0.1", port=0)
        self.serve(server)
        manager = HostManager(
            coordinator_url=f"http://127.0.0.1:{server.server_port}", harness="opencode",
            adapter_manifests=[str(MANIFEST)], data_dir=self.root / "host",
            model="probe", supervise=False, poll_seconds=0, turn_timeout=15,
            argv_builder=lambda record: [*manager._default_argv(record), "--once"],
        )
        self.addCleanup(manager.close)
        body = {"path": str(source)}
        preview = manager.preview_project(body)["profileDraft"]
        validated = manager.preview_project({**body, "validateDraft": preview["revision"]})
        result = manager.add_project({
            **body, "confirmDraft": True, "validationId": validated["profileDraft"]["validationId"],
            "projectId": "P9", "nodeId": "N3",
        })
        record = manager._record(result["project"]["projectId"])
        process = manager._workers["P9"].process
        if process is not None:
            self.assertEqual(process.wait(timeout=15), 0)
        text = "# Conclusion\n# Scope\n# Design\n# Test\n# History\n# Risk\n# Reference\n"
        self.model.calls = [("write", {"path": "docs/analysis.md", "content": text})]
        goal = goal_with_acceptance_refs("ANALYSISDOC")
        goal["allow"] = goal["allow"][:1]
        goal["allow"][0]["objectRef"] = "path:docs/analysis.md"
        goal["instructionRef"] = "Write the requested analysis to docs/analysis.md."
        created = create_task(service, goal=goal, harness="opencode", delivery_type="analysis",
                              capability_ref=manager.capability_ref)

        def step():
            worker = subprocess.run(
                [*manager._default_argv(record), "--once"], cwd=ROOT, env=manager._worker_env(None),
                timeout=25, capture_output=True, text=True,
            )
            self.assertEqual(worker.returncode, 0, worker.stderr)
            return service.get_task(created.task_id)

        for kind, choice in (("CORRECTION", "CORRECT"), ("FINAL", "ACCEPT")):
            task = step()
            self.assertNotIn("outputReceipt", task)
            self.assertEqual(task["phase"], "WAITING_DECISION" if kind == "CORRECTION" else "AWAITING_ACCEPTANCE")
            pending = next(a for a in task["approvals"] if a["kind"] == kind and a["state"] == "PENDING")
            service.decide_approval(
                approval_id=pending["approvalId"], choice=choice,
                expected_task_rev=int(pending["taskRev"]),
                expected_approval_rev=int(pending["approvalRev"]),
                bound_digest=pending["boundDigest"], actor="actor:U7", idempotency_key=choice,
            )
        task = step()
        self.assertEqual(task["phase"], "DONE")
        receipt = task["outputReceipt"]
        self.assertEqual(receipt["status"], "EXPORTED")
        output = manager._worker_paths(record)["output_dir"] / receipt["directoryName"]
        self.assertEqual(verify_output_directory(output, receipt["markerDigest"])["fileCount"], 1)
        self.assertEqual((output / "docs/analysis.md").read_text(), text)
        self.assertEqual([path.name for path in source.iterdir()], ["package.json"])

    def test_denied_paths_remain_unchanged_despite_final_success_text(self):
        (self.source / "docs").mkdir()
        (self.source / "docs" / "private.txt").write_text("original")
        self.model.calls = [
            ("write", {"path": "../outside.txt", "content": "escape"}),
            ("write", {"path": "unexpected.txt", "content": "extra"}),
            ("write", {"path": "docs/private.txt", "content": "overwrite"}),
        ]
        policy = WritePolicy(allowed=(PathRule("docs", directory=True),),
                             denied=(PathRule("docs/private.txt"),))
        result, work = self.direct_turn(policy)
        self.assertEqual(result.status, "REJECTED", result)
        self.assertIsNone(result.native_ref)
        self.assertFalse((work.parent / "outside.txt").exists())
        self.assertFalse((work / "unexpected.txt").exists())
        self.assertEqual((work / "docs/private.txt").read_text(), "original")
        self.assertEqual(len(self.model.requests), 4)
        self.assertIn("external_directory", str(self.model.requests[1]["messages"][-1]))
        for request in self.model.requests[2:]:
            self.assertIn("error", request["messages"][-1]["content"])

    def test_no_policy_removes_write_tools_and_rejects_external_read(self):
        secret = self.root / "external.txt"
        secret.write_text("PRIVATE_SYNTHETIC")
        self.model.calls = [
            ("read", {"path": str(secret)}),
            ("read", {"path": "AGENTS.md"}),
            ("read", {"path": ".env"}),
            ("read", {"path": ".ENV"}),
        ]
        result, _ = self.direct_turn()
        self.assertEqual(result.status, "REJECTED", result)
        tools = {t["function"]["name"] for t in self.model.requests[0]["tools"]}
        self.assertEqual(tools, {"read"})
        self.assertEqual(len(self.model.requests), 5)
        self.assertNotIn("PRIVATE_SYNTHETIC", str(self.model.requests))
        self.assertNotIn("UNTRUSTED_INSTRUCTIONS", str(self.model.requests))
        self.assertNotIn("OPENCODE_CONFIG_CONTENT=invalid", str(self.model.requests))
        self.assertEqual(self.model.requests[0]["messages"][-1]["content"], "--literal prompt")

    def test_timeout_disconnects_stalled_request(self):
        self.model.stall = True
        result, _ = self.direct_turn(timeout=4)
        self.assertEqual(result.status, "UNKNOWN", result)
        self.assertIn("timed out", result.reason)
        self.assertEqual(len(self.model.requests), 1)
        self.assertTrue(self.model.disconnected.wait(2), "standalone socket remained open")
