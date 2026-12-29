"""Host CLI configuration commands stay explicit and never hide trust gates."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from node.host import __main__ as host_cli
from node.host.errors import HostError


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.error: HostError | None = None

    def update_project_test_setup(self, project_id: str, payload: dict):
        self.calls.append(("test-setup", project_id, payload))
        if self.error is not None:
            raise self.error
        return {"project": {"projectId": project_id, "testSetup": payload}}

    def reset_project_profile(self, project_id: str, payload: dict):
        self.calls.append(("reset-profile", project_id, payload))
        if self.error is not None:
            raise self.error
        return {"project": {"projectId": project_id, "profileResetKind": None}}


class HostCliTests(unittest.TestCase):
    def run_cli(self, argv: list[str], client: FakeClient):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(host_cli, "_client", return_value=client), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = host_cli.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_test_setup_cli_requires_confirmation_and_sends_explicit_payload(self):
        client = FakeClient()
        with self.assertRaises(SystemExit) as unconfirmed:
            self.run_cli(
                [
                    "project", "test-setup", "P9",
                    "--command", "npm ci --ignore-scripts",
                ],
                client,
            )
        self.assertIn("--confirm", str(unconfirmed.exception))
        self.assertEqual(client.calls, [])
        code, stdout, stderr = self.run_cli(
            [
                "project", "test-setup", "P9",
                "--command", "npm ci --ignore-scripts",
                "--timeout", "240", "--confirm",
            ],
            client,
        )
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(stdout)["project"]["projectId"], "P9")
        self.assertEqual(
            client.calls,
            [
                (
                    "test-setup",
                    "P9",
                    {
                        "enabled": True,
                        "command": "npm ci --ignore-scripts",
                        "timeoutSeconds": 240,
                        "confirmSetup": True,
                    },
                )
            ],
        )
        client.calls.clear()
        code, stdout, stderr = self.run_cli(
            ["project", "test-setup", "P9", "--disable"], client
        )
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(
            client.calls,
            [
                (
                    "test-setup",
                    "P9",
                    {
                        "enabled": False,
                        "command": None,
                        "timeoutSeconds": 300,
                        "confirmSetup": False,
                    },
                )
            ],
        )
        with self.assertRaises(SystemExit):
            self.run_cli(
                [
                    "project", "test-setup", "P9",
                    "--disable", "--command", "true",
                ],
                client,
            )
        with self.assertRaises(SystemExit):
            self.run_cli(
                ["project", "test-setup", "P9", "--confirm"],
                client,
            )

    def test_reset_profile_cli_requires_confirmation_and_reports_host_errors(self):
        client = FakeClient()
        with self.assertRaises(SystemExit) as unconfirmed:
            self.run_cli(
                ["project", "reset-profile", "P9"], client
            )
        self.assertIn("--confirm", str(unconfirmed.exception))
        self.assertEqual(client.calls, [])
        client.error = HostError(
            "PROJECT_HAS_ACTIVE_TASKS", "Wait for the worker to be idle.", status=409
        )
        code, stdout, stderr = self.run_cli(
            ["project", "reset-profile", "P9", "--confirm"], client
        )
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("PROJECT_HAS_ACTIVE_TASKS", stderr)
        self.assertEqual(
            client.calls,
            [("reset-profile", "P9", {"confirmReset": True})],
        )
        client.calls.clear()
        client.error = None
        code, stdout, stderr = self.run_cli(
            ["project", "reset-profile", "P9", "--confirm"], client
        )
        self.assertEqual((code, stderr), (0, ""))
        self.assertIsNone(json.loads(stdout)["project"]["profileResetKind"])

    def test_parser_accepts_configuration_subcommands(self):
        parsed = host_cli.build_parser().parse_args(
            [
                "project", "test-setup", "P9",
                "--command", "python -c pass", "--timeout", "90", "--confirm",
            ]
        )
        self.assertEqual(parsed.project_command, "test-setup")
        self.assertEqual(parsed.timeout, 90)
        self.assertTrue(parsed.confirm)
        reset = host_cli.build_parser().parse_args(
            ["project", "reset-profile", "P9", "--confirm"]
        )
        self.assertEqual(reset.project_command, "reset-profile")


if __name__ == "__main__":
    unittest.main()
