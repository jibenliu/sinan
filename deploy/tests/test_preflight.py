"""Unit tests for deploy/scripts/preflight.py.

Certificates are generated with the local openssl binary when available; when
it is missing, only the openssl-dependent assertions are skipped. Docker is
stubbed with a tiny script so the tests never touch a Docker daemon.
"""

from __future__ import annotations

import os
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
SCRIPTS = DEPLOY / "scripts"
PYTHON = sys.executable
OPENSSL = shutil.which("openssl")
PROJECT_SETTINGS = (
    "AC_NODE_SOURCE_HOST_PATH",
    "AC_NODE_ASSERTIONS_HOST_PATH",
    "AC_NODE_ASSERTION_PACKS",
)


def _replace_env_value(text: str, key: str, value: str) -> str:
    lines = []
    replaced = False
    for line in text.splitlines():
        if line.startswith(f"{key}="):
            lines.append(f"{key}={value}")
            replaced = True
        else:
            lines.append(line)
    if not replaced:
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


class PreflightTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.tls_dir = self.root / "tls"
        self.secrets_dir = self.root / "secrets"
        self.tls_dir.mkdir()
        self.secrets_dir.mkdir(mode=0o700)
        (self.root / "project").mkdir()
        (self.root / "rules").mkdir()
        check = {"assertionId": "AC01", "kind": "file_exists", "path": "result.txt"}
        (self.root / "rules" / "checks.json").write_text(
            json.dumps({"assertions": [check]}), encoding="utf-8"
        )
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.docker_log = self.root / "docker.log"
        docker = self.bin_dir / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            'printf "%s\\n" "$*" >> "$FAKE_DOCKER_LOG"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        docker.chmod(0o755)
        self._write_cert("sinan.validate.test")
        (self.secrets_dir / "oauth2-client-secret").write_text(
            "SUPER-SECRET-CLIENT-VALUE", encoding="utf-8"
        )
        (self.secrets_dir / "oauth2-cookie-secret").write_bytes(os.urandom(32))
        self.node_token_value = os.urandom(32).hex()
        (self.secrets_dir / "node-token").write_text(
            self.node_token_value, encoding="utf-8"
        )
        (self.secrets_dir / "node-tokens").write_text(
            json.dumps({"N3": self.node_token_value}), encoding="utf-8"
        )
        self.env_path = self.root / "pilot.env"
        self.env_path.write_text(self._env_text(), encoding="utf-8")
        self.env = os.environ.copy()
        for key in (*PROJECT_SETTINGS, "AC_NODE_HARNESS"):
            self.env.pop(key, None)
        self.env["PATH"] = f"{self.bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        self.env["FAKE_DOCKER_LOG"] = str(self.docker_log)

    def _write_node_token_and_map(
        self, token: str, mapping: dict | None = None
    ) -> None:
        (self.secrets_dir / "node-token").write_text(token, encoding="utf-8")
        (self.secrets_dir / "node-tokens").write_text(
            json.dumps(mapping if mapping is not None else {"N3": token}),
            encoding="utf-8",
        )

    def _write_cert(self, host: str) -> None:
        self.cert_host = host
        if OPENSSL is None:
            (self.tls_dir / "fullchain.pem").write_text("dummy-cert", encoding="utf-8")
            (self.tls_dir / "privkey.pem").write_text("dummy-key", encoding="utf-8")
            return
        subprocess.run(
            [
                OPENSSL,
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(self.tls_dir / "privkey.pem"),
                "-out",
                str(self.tls_dir / "fullchain.pem"),
                "-days",
                "2",
                "-subj",
                f"/CN={host}",
                "-addext",
                f"subjectAltName=DNS:{host}",
            ],
            capture_output=True,
            check=True,
            timeout=60,
        )
        (self.tls_dir / "privkey.pem").chmod(0o600)

    def _env_text(self, **overrides: str) -> str:
        template = (DEPLOY / ".env.example").read_text(encoding="utf-8")
        values = {
            "AC_PUBLIC_HOST": "sinan.validate.test",
            "AC_PUBLIC_URL": "https://sinan.validate.test",
            "AC_OIDC_ISSUER_URL": "https://idp.validate.test/realms/pilot",
            "AC_OIDC_CLIENT_ID": "sinan-pilot-validate",
            "AC_OIDC_EMAIL_DOMAINS": "validate.test",
            "AC_TLS_CERT_DIR": str(self.tls_dir),
            "AC_SECRETS_DIR": str(self.secrets_dir),
            "AC_NODE_SOURCE_HOST_PATH": str(self.root / "project"),
            "AC_NODE_ASSERTIONS_HOST_PATH": str(self.root / "rules"),
            "AC_NODE_ASSERTION_PACKS": "/srv/source/assertions/checks.json",
            # Explicit fixture choice: deploy requires AC_NODE_HARNESS and
            # never falls back to codex.
            "AC_NODE_HARNESS": "codex",
            "AC_NODE_ENV_FILE": str(self.root / "missing-node.env"),
            "AC_OAUTH2_PROXY_ENV_FILE": str(self.root / "missing-proxy.env"),
        }
        values.update(overrides)
        for key, value in values.items():
            template = _replace_env_value(template, key, value)
        return template

    def run_preflight(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [PYTHON, str(SCRIPTS / "preflight.py"), *extra],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    def test_valid_configuration_passes_and_renders_compose(self) -> None:
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("preflight passed", result.stdout)
        self.assertNotIn("[FAIL]", result.stdout)
        self.assertIn("compose config", result.stdout)
        log = self.docker_log.read_text(encoding="utf-8")
        self.assertIn("config --quiet", log)
        # Secrets must never be echoed.
        self.assertNotIn("SUPER-SECRET-CLIENT-VALUE", result.stdout + result.stderr)

    def test_placeholders_require_allow_example(self) -> None:
        example_env = self.root / "example.env"
        text = self._env_text(
            AC_PUBLIC_HOST="sinan.example.com",
            AC_PUBLIC_URL="https://sinan.example.com",
            AC_OIDC_ISSUER_URL="https://idp.example.com/realms/sinan-pilot",
            AC_OIDC_EMAIL_DOMAINS="example.com",
        )
        example_env.write_text(text, encoding="utf-8")
        without = self.run_preflight("--env-file", str(example_env))
        self.assertEqual(without.returncode, 1)
        self.assertIn("placeholders", without.stdout)
        with_allow = self.run_preflight(
            "--env-file", str(example_env), "--allow-example"
        )
        self.assertEqual(with_allow.returncode, 0, with_allow.stdout + with_allow.stderr)
        self.assertIn("--allow-example", with_allow.stdout)

    def test_cookie_secret_size_is_enforced(self) -> None:
        (self.secrets_dir / "oauth2-cookie-secret").write_bytes(b"short")
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("cookie secret", result.stdout)
        self.assertIn("16, 24 or 32", result.stdout)

    def test_client_secret_trailing_newline_is_rejected(self) -> None:
        (self.secrets_dir / "oauth2-client-secret").write_bytes(b"secret\n")
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("trailing newline", result.stdout)

    def test_node_protocol_token_is_required_and_validated(self) -> None:
        token_file = self.secrets_dir / "node-token"
        token_file.unlink()
        missing = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(missing.returncode, 1)
        self.assertIn("node protocol token", missing.stdout)
        self.assertIn("missing", missing.stdout)

        token_file.write_text("short", encoding="utf-8")
        short = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(short.returncode, 1)
        self.assertIn("too short", short.stdout)

        token_file.write_text(
            os.urandom(32).hex() + "\n", encoding="utf-8"
        )
        self._write_node_token_and_map(
            token_file.read_text(encoding="utf-8").strip()
        )
        newline = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(newline.returncode, 0, newline.stdout + newline.stderr)
        self.assertIn("[PASS] node protocol token", newline.stdout)

        token_file.write_text(
            os.urandom(16).hex() + "," + os.urandom(16).hex(), encoding="utf-8"
        )
        comma = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(comma.returncode, 1)
        self.assertIn("comma", comma.stdout)

        token_file.write_text(
            os.urandom(16).hex() + " " + os.urandom(16).hex(), encoding="utf-8"
        )
        whitespace = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(whitespace.returncode, 1)
        self.assertIn("whitespace", whitespace.stdout)

        self._write_node_token_and_map(os.urandom(32).hex())

    def test_node_token_map_is_required_and_validated(self) -> None:
        map_file = self.secrets_dir / "node-tokens"
        map_file.unlink()
        missing = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(missing.returncode, 1)
        self.assertIn("node token map", missing.stdout)
        self.assertIn("missing", missing.stdout)

        map_file.write_text("{not-json", encoding="utf-8")
        invalid = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("not valid JSON", invalid.stdout)

        map_file.write_text("{}", encoding="utf-8")
        empty = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(empty.returncode, 1)
        self.assertIn("map is empty", empty.stdout)

        other_token = os.urandom(32).hex()
        map_file.write_text(
            json.dumps({"N3": self.node_token_value, "N10": self.node_token_value}),
            encoding="utf-8",
        )
        shared = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(shared.returncode, 1)
        self.assertIn("share a token", shared.stdout)
        self.assertNotIn(self.node_token_value, shared.stdout + shared.stderr)

        map_file.write_text(
            json.dumps({"N3": self.node_token_value, "N10": other_token}),
            encoding="utf-8",
        )
        valid = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
        self.assertIn("2 node id(s)", valid.stdout)
        self.assertIn("node token consistency", valid.stdout)
        self.assertNotIn(self.node_token_value, valid.stdout + valid.stderr)
        self.assertNotIn(other_token, valid.stdout + valid.stderr)

    def test_node_token_map_rotation_and_consistency(self) -> None:
        old_token = os.urandom(32).hex()
        self._write_node_token_and_map(
            self.node_token_value,
            {"N3": [old_token, self.node_token_value], "N10": os.urandom(32).hex()},
        )
        rotation = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(rotation.returncode, 0, rotation.stdout + rotation.stderr)
        self.assertIn("rotation lists for N3", rotation.stdout)

        map_file = self.secrets_dir / "node-tokens"
        map_file.write_text(
            json.dumps({"N3": old_token, "N10": os.urandom(32).hex()}),
            encoding="utf-8",
        )
        mismatch = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(mismatch.returncode, 1)
        self.assertIn("does not match any token mapped", mismatch.stdout)

        map_file.write_text(
            json.dumps({"N10": os.urandom(32).hex()}), encoding="utf-8"
        )
        missing_id = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(missing_id.returncode, 1)
        self.assertIn("not a key", missing_id.stdout)

    def test_legacy_shared_mode_warns_and_skips_per_node_consistency(self) -> None:
        self.env_path.write_text(
            self._env_text(AC_NODE_AUTH_MODE="shared"), encoding="utf-8"
        )
        (self.secrets_dir / "node-tokens").write_text(
            json.dumps({"N10": os.urandom(32).hex()}), encoding="utf-8"
        )
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("legacy shared-token mode", result.stdout)
        self.assertNotIn("[FAIL]", result.stdout)

        self.env_path.write_text(
            self._env_text(AC_NODE_AUTH_MODE="bogus"), encoding="utf-8"
        )
        invalid = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("unsupported AC_NODE_AUTH_MODE", invalid.stdout)

    def test_host_node_profile_is_validated_and_rendered(self) -> None:
        result = self.run_preflight(
            "--env-file", str(self.env_path), "--host-node"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[PASS] host-node gateway:", result.stdout)
        self.assertIn("loopback port 127.0.0.1:18087", result.stdout)
        self.assertIn("[PASS] host-node gateway override:", result.stdout)
        self.assertIn("[PASS] host-node gateway Caddyfile:", result.stdout)
        self.assertIn("compose.host-node.yaml", self.docker_log.read_text(encoding="utf-8"))

        # Default preflight still renders only the production compose file.
        self.docker_log.write_text("", encoding="utf-8")
        default = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(default.returncode, 0, default.stdout + default.stderr)
        self.assertNotIn("compose.host-node.yaml", self.docker_log.read_text(encoding="utf-8"))

        self.env_path.write_text(
            self._env_text(AC_HOST_NODE_GATEWAY_PORT="443"), encoding="utf-8"
        )
        collision = self.run_preflight(
            "--env-file", str(self.env_path), "--host-node"
        )
        self.assertEqual(collision.returncode, 1)
        self.assertIn("collides with AC_HTTPS_PORT", collision.stdout)

        self.env_path.write_text(
            self._env_text(AC_HOST_NODE_GATEWAY_PORT="not-a-port"), encoding="utf-8"
        )
        invalid = self.run_preflight(
            "--env-file", str(self.env_path), "--host-node"
        )
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("not an integer", invalid.stdout)

    def test_node_token_env_override_warns_but_passes(self) -> None:
        env = dict(self.env)
        env["AC_NODE_TOKEN"] = "x" * 40
        result = subprocess.run(
            [PYTHON, str(SCRIPTS / "preflight.py"), "--env-file", str(self.env_path)],
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("AC_NODE_TOKEN override", result.stdout)
        self.assertNotIn("x" * 40, result.stdout + result.stderr)

    def test_missing_required_setting_fails(self) -> None:
        text = self._env_text()
        text = "\n".join(
            line for line in text.splitlines() if not line.startswith("AC_OIDC_CLIENT_ID=")
        ) + "\n"
        self.env_path.write_text(text, encoding="utf-8")
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("required settings", result.stdout)
        self.assertIn("AC_OIDC_CLIENT_ID", result.stdout)

    def test_public_url_host_must_match(self) -> None:
        self.env_path.write_text(
            self._env_text(AC_PUBLIC_URL="https://other.validate.test"),
            encoding="utf-8",
        )
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match AC_PUBLIC_HOST", result.stdout)

    def test_non_https_issuer_fails(self) -> None:
        self.env_path.write_text(
            self._env_text(AC_OIDC_ISSUER_URL="http://idp.validate.test/realms/pilot"),
            encoding="utf-8",
        )
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("AC_OIDC_ISSUER_URL", result.stdout)

    @unittest.skipIf(OPENSSL is None, "openssl not available")
    def test_certificate_hostname_mismatch_fails(self) -> None:
        self._write_cert("other.validate.test")
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not cover sinan.validate.test", result.stdout)

    @unittest.skipIf(OPENSSL is None, "openssl not available")
    def test_certificate_and_key_mismatch_fails(self) -> None:
        other_dir = self.root / "other-tls"
        other_dir.mkdir()
        subprocess.run(
            [
                OPENSSL,
                "genrsa",
                "-out",
                str(other_dir / "privkey.pem"),
                "2048",
            ],
            capture_output=True,
            check=True,
            timeout=60,
        )
        shutil.copy(other_dir / "privkey.pem", self.tls_dir / "privkey.pem")
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("do not match", result.stdout)

    def test_missing_project_settings_never_pick_up_demo_files(self) -> None:
        for key in PROJECT_SETTINGS:
            with self.subTest(key=key):
                self.env_path.write_text(self._env_text(**{key: ""}), encoding="utf-8")
                result = self.run_preflight("--env-file", str(self.env_path), "--allow-example")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"missing: {key}", result.stdout)
                self.assertNotIn("examples/demo", result.stdout)

    def test_missing_assertion_pack_fails(self) -> None:
        self.env_path.write_text(
            self._env_text(
                AC_NODE_ASSERTION_PACKS="/srv/source/assertions/does-not-exist.json"
            ),
            encoding="utf-8",
        )
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("node assertion pack", result.stdout)

    def test_relaxed_device_scope_warns_but_passes(self) -> None:
        self.env_path.write_text(
            self._env_text(AC_ENFORCE_DEVICE_SCOPE="0"), encoding="utf-8"
        )
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[WARN] AC_ENFORCE_DEVICE_SCOPE", result.stdout)

    def test_missing_docker_fails_compose_check(self) -> None:
        result = self.run_preflight(
            "--env-file", str(self.env_path), "--docker-bin", str(self.root / "nope")
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("compose config", result.stdout)

    def test_missing_node_harness_fails_closed(self) -> None:
        self.env_path.write_text(
            self._env_text(AC_NODE_HARNESS=""), encoding="utf-8"
        )
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("node harness", result.stdout)
        self.assertIn("AC_NODE_HARNESS", result.stdout)

    def test_invalid_node_harness_fails_closed(self) -> None:
        self.env_path.write_text(
            self._env_text(AC_NODE_HARNESS="other"), encoding="utf-8"
        )
        result = self.run_preflight("--env-file", str(self.env_path))
        self.assertEqual(result.returncode, 1)
        self.assertIn("node harness", result.stdout)

    def test_missing_env_file_fails(self) -> None:
        result = self.run_preflight("--env-file", str(self.root / "absent.env"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("environment file not found", result.stderr)


if __name__ == "__main__":
    unittest.main()
