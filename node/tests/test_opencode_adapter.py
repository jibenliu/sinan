"""Hermetic adapter contract and OpenCode 2.7.0 JSONL checks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from node.adapters.opencode import harness
from node.adapters.opencode.sandbox import SANDBOX
from node.adapters.registry import AdapterRegistry, RegistryError
from node.core.application.guard import PathRule, WritePolicy
from node.core.application.managed_turn import invoke_harness
from node.core.ports.harness import harness_supports_native_cancel, harness_supports_native_steer
from node.workspace import LocalWorkspaceManager

MANIFEST = Path(__file__).resolve().parents[1] / "adapters/opencode/capability.json"
VERSION = b"opencode v2.7.0\n"


def event(kind, msg="m1", **fields):
    part = dict(sessionID="s1", messageID=msg,
                type="tool" if kind == "tool_use" else kind.replace("_", "-"), **fields)
    return json.dumps(dict(type=kind, sessionID="s1", part=part)).encode() + b"\n"


def step(msg="m1"):
    return (event("step_start", msg) + event("text", msg, text="local answer")
            + event("step_finish", msg, reason="stop"))


def tool(name, status, path="notes.txt"):
    return (event("step_start") + event("tool_use", tool=name, state={"status": status, "input": {"path": path}})
            + event("step_finish", reason="tool-calls") + step("m2"))


class OpenCodeAdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        source = self.root / "source"
        source.mkdir()
        (source / "notes.txt").write_text("hello")
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.handle = self.manager.prepare(str(source))
        self.work = Path(self.handle.working_copy)
        self.options = dict(command={"kind": "START_RUN", "argv": ["--auto"]},
                            claim={"runId": "run-1"}, workspace=self.handle, prompt="--literal 中文")
        self.policy = WritePolicy(allowed=(PathRule("notes.txt"),), denied=(PathRule("secret"),))
        env = patch.dict(os.environ, {
            "AC_HARNESS_MANIFESTS": "",
            "AC_OPENCODE_EXECUTABLE": sys.executable,
            "AC_OPENCODE_BASE_URL": "http://127.0.0.1:1234/v1",
            "AC_HOST_ADMIN_TOKEN": "fake-admin",
            "AC_NODE_TOKEN": "fake-node",
            "OPENCODE_CONFIG": "untrusted",
            "DEEPSEEK_API_KEY": "synthetic-key",
            "NODE_OPTIONS": "forbidden",
            "HTTP_PROXY": "http://example.invalid",
        })
        env.start()
        self.addCleanup(env.stop)
        self.registry = AdapterRegistry.load([MANIFEST])
        # Only the subprocess boundary is simulated. No CLI runs in this suite.
        run = patch.object(harness, "_run")
        self.run = run.start()
        self.addCleanup(run.stop)

    def adapter(self, *, timeout=7, model="local-test"):
        with patch.object(sys, "platform", "darwin"), patch.object(os, "access", return_value=True):
            return self.registry.create_external("opencode", {
                "workspace_root": self.manager.root,
                "args": SimpleNamespace(turn_timeout=timeout), "model": model,
            })

    def test_explicit_only_and_strict_configuration(self):
        self.assertNotIn("opencode", AdapterRegistry.load().harnesses)
        self.assertTrue(self.registry.check()["ok"])
        with patch.object(sys, "platform", "linux"), self.assertRaisesRegex(RegistryError, "macOS"):
            self.registry.create_external("opencode", {"workspace_root": self.manager.root})
        for url in ("", "http://localhost:1234/v1", "https://example.org", "http://127.0.0.1:0/v1",
                    "http://127.0.0.1:65536/v1", "http://127.0.0.1:8000/v1?secret",
                    "http://127.0.0.1:80@other/v1"):
            with self.subTest(url=url), patch.dict(os.environ, {"AC_OPENCODE_BASE_URL": url}):
                with self.assertRaisesRegex(RegistryError, "AC_OPENCODE_BASE_URL"):
                    self.adapter()
        for cli in ("./opencode", str(self.work / "notes.txt")):
            with patch.dict(os.environ, {"AC_OPENCODE_EXECUTABLE": cli}):
                with self.assertRaisesRegex(RegistryError, "AC_OPENCODE_EXECUTABLE"):
                    self.adapter()
        for changes in (dict(timeout=0), dict(timeout=float("nan")), dict(timeout=float("inf")),
                        dict(model=None), dict(model="provider/remote"), dict(model="--auto")):
            with self.subTest(changes=changes), self.assertRaises(RegistryError):
                self.adapter(**changes)
        self.run.assert_not_called()

    def test_managed_policy_is_passed_only_to_an_explicit_parameter(self):
        adapter = self.adapter()
        self.assertFalse(harness_supports_native_cancel(adapter))
        self.assertFalse(harness_supports_native_steer(adapter))
        self.assertTrue(adapter.guard_profile().write_capable)
        self.run.side_effect = [VERSION, tool("edit", "completed")]
        result = invoke_harness(SimpleNamespace(harness=adapter), **self.options,
                                write_policy=self.policy)
        self.assertEqual(result.status, "APPLIED")
        self.assertNotIn("local answer", repr(result))
        self.assertEqual((self.work.parent / result.native_ref).read_text(), "local answer")
        argv, env, cwd, prompt, timeout = self.run.call_args.args
        self.assertEqual(argv[0], SANDBOX)
        self.assertEqual(argv[-7:], ["--standalone", "--format", "json", "--model",
                                     "sinan/local-test", "--title", "Sinan"])
        self.assertNotIn("--auto", argv)
        self.assertEqual((cwd, prompt, timeout), (self.work, self.options["prompt"], 7))
        self.assertNotIn(prompt, str(argv))
        self.assertIn(f"P3={self.work}/notes.txt", argv)
        self.assertIn(f"P4={self.work}/secret", argv)
        for name in ("AC_HOST_ADMIN_TOKEN", "AC_NODE_TOKEN", "OPENCODE_CONFIG", "DEEPSEEK_API_KEY",
                     "HTTP_PROXY", "NODE_OPTIONS"):
            self.assertNotIn(name, env)
        self.assertFalse(Path(env["HOME"]).exists())
        config = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(config["permission"]["*"], "deny")
        self.assertEqual(config["permission"]["external_directory"], "deny")
        legacy = Mock()
        invoke_harness(SimpleNamespace(harness=legacy), **self.options, write_policy=self.policy)
        legacy.execute.assert_called_once_with(**self.options)

    def test_no_policy_means_read_only_and_profile_does_not_interpolate_paths(self):
        self.run.side_effect = [VERSION, step(), VERSION, step()]
        self.assertEqual(self.adapter().execute(**self.options).status, "APPLIED")
        argv, env, *_ = self.run.call_args.args
        self.assertEqual(json.loads(env["OPENCODE_CONFIG_CONTENT"])["permission"]["edit"], "deny")
        self.assertNotIn("P3=", str(argv))
        name = 'unsafe") (allow default)'
        policy = WritePolicy(allowed=(PathRule(name),))
        self.adapter().execute(**self.options, write_policy=policy)
        argv = self.run.call_args.args[0]
        self.assertNotIn(name, argv[2])
        self.assertIn(f"P3={self.work}/{name}", argv)

    def test_unsafe_workspace_links_and_policy_do_not_launch(self):
        for change in ({"workspace": None}, {"claim": {}}, {"prompt": "   "},
                       {"workspace": replace(self.handle, workspace_id="..")},
                       {"workspace": replace(self.handle, working_copy=str(self.root))},
                       {"command": {"kind": "CANCEL_RUN"}},
                       {"write_policy": WritePolicy(allowed=(PathRule("../bad"),))}):
            with self.subTest(change=change):
                result = self.adapter().execute(**{**self.options, **change})
                self.assertNotEqual(result.status, "APPLIED")
        link = self.work / "alias"
        link.symlink_to(self.root)
        self.assertNotEqual(self.adapter().execute(**self.options).status, "APPLIED")
        link.unlink()
        os.link(self.work / "notes.txt", link)
        self.assertNotEqual(self.adapter().execute(**self.options).status, "APPLIED")
        link.unlink()
        (self.work.parent / "evidence").symlink_to(self.root)
        self.assertEqual(self.adapter().execute(**self.options).status, "REJECTED")
        self.run.assert_not_called()

    def test_no_false_success_or_diagnostic_leaks(self):
        for output, status in (
            (b'{"type":"error","message":"private"}\n', "REJECTED"),
            (tool("write", "error"), "REJECTED"), (tool("bash", "completed"), "REJECTED"),
            (tool("opencode_worktree_remove", "completed"), "REJECTED"),
            (tool("write", "completed"), "REJECTED"),
            (tool("read", "completed", "../private"), "REJECTED"),
            (step() + step(), "UNKNOWN"), (step().replace(b"stop", b"length"), "UNKNOWN"),
            (step().replace(b"local answer", b" "), "UNKNOWN"),
            (event("step_start") + event("text", "other", text="private"), "UNKNOWN"),
            (step().replace(b"s1", b"s2", 1), "UNKNOWN"),
            (step() + b"private", "UNKNOWN"), (event("step_start"), "UNKNOWN"),
            (b"x" * (harness._MAX_OUTPUT + 1), "UNKNOWN"),
            (subprocess.TimeoutExpired("private", 1), "UNKNOWN"),
            (subprocess.CalledProcessError(2, ["private"]), "UNKNOWN"),
        ):
            with self.subTest(status=status, output_type=type(output).__name__):
                self.run.side_effect = [VERSION, output]
                result = self.adapter().execute(**self.options)
                self.assertEqual(result.status, status, result)
                self.assertIsNone(result.native_ref)
                self.assertNotIn("private", repr(result))
        self.run.side_effect = [b"opencode v2.7.1"]
        self.assertEqual(self.adapter().execute(**self.options).status, "REJECTED")
        self.assertFalse((self.work.parent / "evidence").exists())
