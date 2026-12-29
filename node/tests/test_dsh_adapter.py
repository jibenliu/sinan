"""Opt-in dsh and Host/worker registration. Only synthetic CLI programs run."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml

from node.adapters.registry import AdapterRegistry, RegistryError
from node.core.application.guard import (
    GuardUnsupportedError,
    PathRule,
    WritePolicy,
    validate_guard_profile,
)
from node.core.ports.harness import (
    harness_supports_native_cancel,
    harness_supports_native_steer,
)
from node.host import __main__ as host_cli
from node.host.manager import HostManager
from node.tests.test_host import write_sample_project
from node.workspace import LocalWorkspaceManager
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "node/adapters/dsh/capability.json"
REFERENCE = ROOT / "node/adapters/reference/capability.json"
FINAL = """emit('final', sessionId='session-1', reason={'kind':'completed'}, text='Local answer')"""
FAKE = """
import json, os, sys, time
from pathlib import Path

def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)))

Path(__file__).with_name('invocation.json').write_text(json.dumps({
    'cwd': os.getcwd(), 'argv': sys.argv[1:], 'prompt': sys.stdin.read(),
    'names': sorted(os.environ), 'home': os.environ['DSH_HOME'], 'path': os.environ['PATH'],
}))
print('private diagnostic', file=sys.stderr)
emit('session', sessionId='session-1', cwd=os.getcwd())
emit('thinking', text='private event')
"""


@unittest.skipUnless(os.name == "posix", "dsh requires a POSIX worker")
class DshAdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.script = self.root / "fake dsh"
        self.invocation = self.root / "invocation.json"
        self.write_script(FINAL)
        environment = mock.patch.dict(os.environ, {
            "AC_HARNESS_MANIFESTS": "",
            "AC_DSH_EXECUTABLE": str(self.script),
            "DEEPSEEK_API_KEY": "synthetic-key",
            "AC_HOST_ADMIN_TOKEN": "synthetic-admin",
            "AC_NODE_TOKEN": "synthetic-worker",
            "NODE_OPTIONS": "forbidden",
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.source, self.profile = write_sample_project(self.root)
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.workspace = self.manager.prepare(str(self.source))
        self.work = Path(self.workspace.working_copy)
        self.registry = AdapterRegistry.load([MANIFEST])

    def write_script(self, body):
        self.script.write_text(f"#!{Path(sys.executable).resolve()}\n{FAKE}{body}\n")
        self.script.chmod(0o700)

    def adapter(self, timeout=5):
        return self.registry.create_external("dsh", {
            "workspace_root": self.manager.root,
            "args": SimpleNamespace(turn_timeout=timeout),
        })

    def execute(self, *, timeout=5, **changes):
        kwargs = {
            "command": {"kind": "START_RUN", "command": "/untrusted", "args": ["--add-dir", "/"]},
            "claim": {"runId": "run-1"},
            "workspace": self.workspace,
            "prompt": "--session-id other\n中文 $(exit 3)\n",
        }
        return self.adapter(timeout).execute(**{**kwargs, **changes})

    def test_explicit_registry_dry_check_and_guard(self):
        self.assertNotIn("dsh", AdapterRegistry.load().harnesses)
        with mock.patch.dict(os.environ, {"AC_DSH_EXECUTABLE": "./dsh"}):
            self.assertTrue(self.registry.check()["ok"])
            with self.assertRaisesRegex(RegistryError, "AC_DSH_EXECUTABLE"):
                self.adapter()
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=timeout), self.assertRaisesRegex(RegistryError, "timeout"):
                self.adapter(timeout)
        adapter = self.adapter()
        self.assertFalse(harness_supports_native_steer(adapter))
        self.assertFalse(harness_supports_native_cancel(adapter))
        validate_guard_profile(adapter.guard_profile(), WritePolicy())
        with self.assertRaises(GuardUnsupportedError):
            validate_guard_profile(adapter.guard_profile(), WritePolicy(allowed=(PathRule("notes.txt"),)))
        self.assertFalse(self.invocation.exists())

    def test_fixed_invocation_and_private_answer(self):
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([".", str(self.work)])}):
            result = self.execute()
        self.assertEqual(result.status, "APPLIED", result)
        self.assertTrue(result.observed_at)
        invocation = json.loads(self.invocation.read_text())
        self.assertEqual(invocation["cwd"], str(self.work))
        self.assertEqual(invocation["prompt"], "--session-id other\n中文 $(exit 3)\n")
        self.assertEqual(invocation["argv"], [
            "--profile", "headless", "--patch", str(MANIFEST.with_name("context-only.yml")),
            "--permission-mode", "read-only", "--approval-policy", "never", "--json", "-",
        ])
        self.assertIn("DEEPSEEK_API_KEY", invocation["names"])
        self.assertEqual(invocation["path"], os.defpath)
        for name in ("AC_NODE_TOKEN", "AC_HOST_ADMIN_TOKEN", "NODE_OPTIONS"):
            self.assertNotIn(name, invocation["names"])
        self.assertFalse(Path(invocation["home"]).parent.exists())
        self.assertNotIn("private", repr(result))
        self.assertNotIn("Local answer", repr(result))
        self.assertRegex(result.native_ref, r"^evidence/dsh-[\w-]+\.txt$")
        answer = self.work.parent / result.native_ref
        self.assertEqual(answer.read_text(), "Local answer")
        self.assertEqual(answer.stat().st_mode & 0o077, 0)
        self.assertEqual(self.manager.observe_revision(self.workspace), "W0")

    def test_overlay_disables_tools_and_is_required(self):
        rows = yaml.safe_load(MANIFEST.with_name("context-only.yml").read_text())
        disabled = {row["id"] for row in rows if row.get("disabled") is True}
        self.assertTrue({
            "tool-bash", "tool-pwsh", "tool-fs", "tool-fs-search", "tool-web",
            "tool-subagent", "tool-jobs", "tool-plugin-manager", "agent-instructions",
            "working-directory-context", "session-title-llm", "session-telemetry-otel",
        }.issubset(disabled))
        with mock.patch("node.adapters.dsh.harness._PATCH", self.root / "missing.yml"):
            with self.assertRaisesRegex(RegistryError, "overlay"):
                self.adapter()
        self.assertFalse(self.invocation.exists())

    def test_no_spawn_on_unsafe_or_missing_inputs(self):
        for changes in (
            {"workspace": None},
            {"workspace": replace(self.workspace, working_copy=str(self.source))},
            {"workspace": replace(self.workspace, workspace_id="..")},
            {"command": {"kind": "CANCEL_RUN"}},
            {"claim": {}},
            {"prompt": " "},
        ):
            with self.subTest(changes=changes):
                self.assertNotEqual(self.execute(**changes).status, "APPLIED")
        (self.work / ".env").write_text("UNTRUSTED=1")
        self.assertEqual(self.execute().status, "REJECTED")
        self.assertFalse(self.invocation.exists())

    def test_symlink_escapes_are_blocked(self):
        linked = self.manager.root / "linked"
        linked.mkdir()
        (linked / "work").symlink_to(self.source)
        spoofed = replace(self.workspace, working_copy=str(self.source), workspace_id="linked")
        self.assertEqual(self.execute(workspace=spoofed).status, "REJECTED")
        self.assertFalse(self.invocation.exists())
        (self.work.parent / "evidence").symlink_to(self.source)
        self.assertEqual(self.execute().status, "REJECTED")
        self.assertFalse(list(self.source.glob("dsh-*.txt")))

    def test_bad_outcomes_do_not_publish_answers_or_diagnostics(self):
        for body, status in (
            ("emit('error', message='private failure')", "REJECTED"),
            (FINAL + "\nsys.exit(2)", "REJECTED"),
            ("emit('final', sessionId='session-1', reason={'kind':'aborted'})", "REJECTED"),
            ("emit('tool_call', tool='bash')\n" + FINAL, "REJECTED"),
            (FINAL.replace("Local answer", "synthetic-key"), "REJECTED"),
            ("print('private malformed')", "UNKNOWN"),
            ("emit('text', text='no final')", "UNKNOWN"),
            (FINAL.replace("Local answer", " "), "UNKNOWN"),
            (FINAL.replace("session-1", "session-2"), "UNKNOWN"),
            (FINAL + "\n" + FINAL, "UNKNOWN"),
            ("os.kill(os.getpid(), 9)", "UNKNOWN"),
        ):
            with self.subTest(body=body):
                self.write_script(body)
                result = self.execute()
                self.assertEqual(result.status, status, result)
                self.assertIsNone(result.native_ref)
                self.assertNotIn("private", repr(result))
        self.assertFalse((self.work.parent / "evidence").exists())
        self.write_script(FINAL)
        with mock.patch("node.adapters.dsh.harness._MAX_EVENTS_BYTES", 32):
            self.assertEqual(self.execute().status, "UNKNOWN")

    def test_timeout_and_launch_failure(self):
        self.write_script("time.sleep(15)")
        result = self.execute(timeout=0.2)
        self.assertEqual(result.status, "UNKNOWN")
        self.assertIn("timed out", result.reason)
        self.script.write_text("invalid executable")
        self.assertEqual(self.execute().status, "UNKNOWN")

    def test_host_rejects_unregistered_or_invalid_before_creating_state(self):
        data = self.root / "host"
        for extra, code in (
            ([], "UNKNOWN_HARNESS"),
            (["--adapter-manifest", str(self.profile)], "INVALID_ADAPTER_MANIFEST"),
        ):
            with self.subTest(extra=extra), contextlib.redirect_stderr(io.StringIO()) as stderr:
                status = host_cli.main(["run", "--harness", "dsh", "--data-dir", str(data), *extra])
                self.assertEqual(status, 1)
                self.assertIn(code, stderr.getvalue())
                self.assertFalse(data.exists())

    def test_host_freezes_environment_manifest_paths(self):
        os.environ["AC_HARNESS_MANIFESTS"] = os.pathsep.join([str(REFERENCE), str(MANIFEST)])
        manager = HostManager(harness="dsh", data_dir=self.root / "host", supervise=False)
        self.addCleanup(manager.close)
        self.assertEqual(manager.adapter_manifests, (REFERENCE, MANIFEST))
        self.assertNotIn("AC_HARNESS_MANIFESTS", manager._worker_env(None))
        self.assertEqual(manager.status()["harness"], "dsh")

    def run_worker(self, goal):
        store, service, _clock = make_service()
        self.addCleanup(store.close)
        server = create_server(CoordinatorApp(service, node_token=()), host="127.0.0.1", port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, port = server.server_address[:2]
        os.environ["AC_HARNESS_MANIFESTS"] = str(self.root / "missing.json")
        parsed = host_cli.build_parser().parse_args([
            "run", "--harness", "dsh", "--adapter-manifest", os.path.relpath(MANIFEST),
        ])
        manager = HostManager(
            coordinator_url=f"http://{host}:{port}", harness=parsed.harness,
            adapter_manifests=parsed.adapter_manifest, data_dir=self.root / "host",
            supervise=False, poll_seconds=0,
        )
        self.addCleanup(manager.close)
        record = {
            "workerNodeId": "N3", "projectId": "P9", "profilePath": str(self.profile),
            "sourcePath": str(self.source), "harness": "codex", "adapterManifest": "untrusted",
        }
        argv = manager._default_argv(record)
        self.assertEqual(argv[argv.index("--adapter-manifest") + 1], str(MANIFEST))
        self.assertNotIn("untrusted", argv)
        create_task(service, goal=goal, harness="dsh", mode="READ_ONLY")
        worker = subprocess.run(
            [*argv, "--once"], cwd=ROOT, env=manager._worker_env(None),
            timeout=15, capture_output=True, text=True,
        )
        self.assertEqual(worker.returncode, 0, worker.stderr)
        nodes = service.list_nodes("P9", harness="dsh", required_mode="READ_ONLY")
        self.assertEqual([n["availableActions"] for n in nodes], [["read"]])
        self.assertFalse(service.list_nodes("P9", required_mode="MANAGED_WRITE"))
        return service, manager._worker_paths(record)["workspace_root"]

    def test_host_worker_registration_and_read_only_turn(self):
        goal = goal_with_acceptance_refs("AC01")
        goal["allow"] = []
        service, workspace_root = self.run_worker(goal)
        self.assertTrue(self.invocation.exists())
        self.assertEqual(service.get_task("task-1")["phase"], "WAITING_DECISION")
        receipt = service.get_command("cmd-1")["nativeReceipt"]
        self.assertEqual(receipt["status"], "APPLIED")
        self.assertNotIn("Local answer", str(receipt))
        answers = list(workspace_root.glob("*/evidence/dsh-*.txt"))
        self.assertEqual([p.read_text() for p in answers], ["Local answer"])
        self.assertEqual(receipt["nativeRef"], f"evidence/{answers[0].name}")

    def test_worker_guard_rejects_write_goal_before_subprocess(self):
        service, _ = self.run_worker(goal_with_acceptance_refs("AC01"))
        self.assertFalse(self.invocation.exists())
        self.assertEqual(service.get_task("task-1")["phase"], "BLOCKED")
        receipt = service.get_command("cmd-1")["nativeReceipt"]
        self.assertEqual(receipt["status"], "REJECTED")
        self.assertIn("cannot perform managed writes", receipt["reason"])
