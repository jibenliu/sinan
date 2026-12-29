import shutil
import subprocess
import unittest

from node.adapters.probe import probe_claude, probe_codex, probe_harnesses


class FakeRunner:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        response = self.responses.get(command[1], self.responses.get("default"))
        if isinstance(response, Exception):
            raise response
        return response


class HarnessProbeTests(unittest.TestCase):
    def test_codex_probe_parses_version_and_app_server(self):
        executable = "/opt/codex"
        runner = FakeRunner(
            {
                "--version": subprocess.CompletedProcess(
                    [executable, "--version"],
                    0,
                    "codex-cli 0.179.0\n",
                    "",
                ),
                "app-server": subprocess.CompletedProcess(
                    [executable, "app-server", "--help"],
                    0,
                    "[experimental] Run the app server\n",
                    "",
                ),
            }
        )
        capability = probe_codex(
            which=lambda name: executable if name == "codex" else None,
            run=runner,
        )
        self.assertTrue(capability.available)
        self.assertEqual(capability.version, "codex-cli 0.179.0")
        self.assertTrue(capability.app_server)
        self.assertTrue(capability.managed_session)
        self.assertIn("experimental", capability.notes)
        self.assertEqual(
            runner.calls,
            [
                [executable, "--version"],
                [executable, "app-server", "--help"],
            ],
        )

    def test_claude_probe_parses_version(self):
        executable = "/opt/claude"
        runner = FakeRunner(
            {
                "--version": subprocess.CompletedProcess(
                    [executable, "--version"],
                    0,
                    "2.1.355 (Claude Code)\n",
                    "",
                )
            }
        )
        capability = probe_claude(
            which=lambda name: executable if name == "claude" else None,
            run=runner,
        )
        self.assertTrue(capability.available)
        self.assertEqual(capability.version, "2.1.355 (Claude Code)")
        self.assertFalse(capability.managed_session)

    def test_missing_executable_is_reported(self):
        codex = probe_codex(which=lambda _name: None, run=FakeRunner({}))
        claude = probe_claude(which=lambda _name: None, run=FakeRunner({}))
        self.assertFalse(codex.available)
        self.assertFalse(claude.available)
        self.assertIn("not found", codex.notes)
        self.assertIn("not found", claude.notes)

    def test_probe_timeout_is_reported(self):
        capability = probe_codex(
            which=lambda _name: "/opt/codex",
            run=FakeRunner(
                {
                    "--version": subprocess.TimeoutExpired(
                        ["/opt/codex", "--version"],
                        5,
                    )
                }
            ),
        )
        self.assertTrue(capability.available)
        self.assertIsNone(capability.version)
        self.assertIn("probe failed", capability.notes)

    def test_probe_harnesses_returns_both(self):
        capabilities = probe_harnesses(
            which=lambda _name: None,
            run=FakeRunner({}),
        )
        self.assertEqual(
            [capability.harness for capability in capabilities],
            ["codex", "claude"],
        )

    @unittest.skipUnless(shutil.which("codex"), "codex not installed")
    def test_installed_codex_probe(self):
        capability = probe_codex()
        self.assertTrue(capability.available)
        self.assertTrue(capability.version)
        self.assertTrue(capability.app_server)

    @unittest.skipUnless(shutil.which("claude"), "claude not installed")
    def test_installed_claude_probe(self):
        capability = probe_claude()
        self.assertTrue(capability.available)
        self.assertTrue(capability.version)

