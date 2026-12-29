"""Server cli tests."""

import os
import subprocess
import sys

from .fixtures import ROOT


class ServerCliCases:
    def _run_cli(self, args, env_extra=None):
        env = os.environ.copy()
        for key in (
            "AC_WEB_IDENTITY_MODE",
            "AC_WEB_IDENTITY_HEADER",
            "AC_WEB_PROJECT_CLAIMS_HEADER",
            "AC_WEB_HOST",
            "AC_WEB_PORT",
            "AC_COORDINATOR_URL",
        ):
            env.pop(key, None)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, "-m", "clients.web.server", *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=env,
        )

    def test_cli_rejects_ambiguous_identity_configuration(self):
        cases = [
            (
                ["--identity-mode", "dev", "--identity-header", "X-User"],
                {},
                "identity header configuration requires trusted-header mode",
            ),
            (
                [
                    "--identity-mode",
                    "trusted-header",
                    "--identity-header",
                    "X-Actor",
                ],
                {},
                "reserved",
            ),
            (
                ["--identity-mode", "proxy"],
                {},
                "unsupported identity mode",
            ),
            (
                ["--identity-mode", "dev"],
                {"AC_WEB_IDENTITY_MODE": "trusted"},
                "conflicting identity mode",
            ),
            (
                [
                    "--identity-mode",
                    "trusted-header",
                    "--identity-header",
                    "X-User",
                ],
                {"AC_WEB_IDENTITY_HEADER": "X-Other"},
                "conflicting identity header",
            ),
            (
                [],
                {
                    "AC_WEB_IDENTITY_MODE": "trusted",
                    "AC_WEB_IDENTITY_HEADER": "X-Actor",
                },
                "reserved",
            ),
            (
                [
                    "--identity-mode",
                    "dev",
                    "--project-claims-header",
                    "X-Trusted-Projects",
                ],
                {},
                "project claims header configuration requires trusted-header mode",
            ),
            (
                [
                    "--identity-mode",
                    "trusted-header",
                    "--project-claims-header",
                    "X-Actor",
                ],
                {},
                "reserved",
            ),
            (
                [
                    "--identity-mode",
                    "trusted-header",
                    "--project-claims-header",
                    "X-Authenticated-Subject",
                ],
                {},
                "reserved",
            ),
            (
                [
                    "--identity-mode",
                    "trusted-header",
                    "--identity-header",
                    "X-Custom",
                    "--project-claims-header",
                    "X-Custom",
                ],
                {},
                "must be different headers",
            ),
            (
                [
                    "--identity-mode",
                    "trusted-header",
                    "--project-claims-header",
                    "X-Trusted-Projects",
                ],
                {"AC_WEB_PROJECT_CLAIMS_HEADER": "X-Other-Projects"},
                "conflicting project claims header",
            ),
            (
                [],
                {
                    "AC_WEB_IDENTITY_MODE": "trusted",
                    "AC_WEB_PROJECT_CLAIMS_HEADER": "X-Authenticated-Subject",
                },
                "reserved",
            ),
        ]
        for args, env_extra, expected in cases:
            with self.subTest(args=args, env=env_extra):
                result = self._run_cli(args, env_extra)
                self.assertEqual(
                    result.returncode,
                    2,
                    result.stdout + result.stderr,
                )
                self.assertIn(expected, result.stderr)

    def test_cli_rejects_invalid_bind_configuration(self):
        for args, env_extra, expected in (
            ([], {"AC_WEB_PORT": "not-a-port"}, "invalid web port"),
            (["--port", "0"], {}, "between 1 and 65535"),
        ):
            with self.subTest(args=args, env=env_extra):
                result = self._run_cli(args, env_extra)
                self.assertEqual(
                    result.returncode,
                    2,
                    result.stdout + result.stderr,
                )
                self.assertIn(expected, result.stderr)
