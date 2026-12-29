"""Unit tests for node protocol token loading and the test OIDC stub crypto.

Covers:
* coordinator entrypoint ``load_node_token`` (Docker secret, env override,
  empty/multi-line rejection);
* the test-only OIDC stub's RS256 signing/JWKS derivation against a generated
  RSA key (verified with openssl when available).
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
ENTRYPOINT = DEPLOY / "coordinator" / "entrypoint.py"
OIDC_STUB = DEPLOY / "tests" / "smoke" / "oidc_stub.py"
OPENSSL = shutil.which("openssl")


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CoordinatorTokenLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.entrypoint = _load_module("deploy_coordinator_entrypoint", ENTRYPOINT)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.token_file = self.root / "node-token"

    def test_missing_secret_and_env_returns_none(self) -> None:
        self.assertIsNone(
            self.entrypoint.load_node_token(
                {}, token_file=self.root / "absent"
            )
        )

    def test_reads_docker_secret_and_strips_newline(self) -> None:
        self.token_file.write_text("a" * 64 + "\n", encoding="utf-8")
        token = self.entrypoint.load_node_token({}, token_file=self.token_file)
        self.assertEqual(token, "a" * 64)

    def test_env_override_wins_and_is_trimmed(self) -> None:
        self.token_file.write_text("b" * 64, encoding="utf-8")
        token = self.entrypoint.load_node_token(
            {"AC_NODE_TOKEN": "  " + "c" * 48 + "  "},
            token_file=self.token_file,
        )
        self.assertEqual(token, "c" * 48)

    def test_whitespace_env_falls_back_to_secret(self) -> None:
        self.token_file.write_text("d" * 64, encoding="utf-8")
        token = self.entrypoint.load_node_token(
            {"AC_NODE_TOKEN": "   \n"}, token_file=self.token_file
        )
        self.assertEqual(token, "d" * 64)

    def test_custom_secret_path_from_env(self) -> None:
        custom = self.root / "custom-token"
        custom.write_text("e" * 64, encoding="utf-8")
        token = self.entrypoint.load_node_token(
            {"AC_NODE_TOKEN_FILE": str(custom)}
        )
        self.assertEqual(token, "e" * 64)

    def test_empty_secret_file_is_rejected(self) -> None:
        self.token_file.write_text("\n  \n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.entrypoint.load_node_token({}, token_file=self.token_file)

    def test_multiline_secret_is_rejected(self) -> None:
        self.token_file.write_text("first\nsecond\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.entrypoint.load_node_token({}, token_file=self.token_file)

    def test_multiline_env_override_is_rejected(self) -> None:
        with self.assertRaises(SystemExit):
            self.entrypoint.load_node_token(
                {"AC_NODE_TOKEN": "first\nsecond"}, token_file=self.token_file
            )

    def test_auth_mode_resolution(self) -> None:
        resolve = self.entrypoint.resolve_node_auth_mode
        self.assertEqual(resolve({"AC_NODE_AUTH_MODE": "per-node"}), "per-node")
        self.assertEqual(resolve({"AC_NODE_AUTH_MODE": "shared"}), "shared")
        with self.assertRaises(SystemExit):
            resolve({"AC_NODE_AUTH_MODE": "bogus"})
        self.assertEqual(
            resolve({"AC_NODE_TOKENS": '{"N3": "x"}'}), "per-node"
        )
        self.assertEqual(
            resolve({"AC_NODE_TOKENS_FILE": "/run/secrets/node_tokens"}), "per-node"
        )
        self.assertEqual(resolve({}, tokens_file=self.root / "absent"), "shared")
        default_map = self.root / "node_tokens"
        default_map.write_text('{"N3": "token"}', encoding="utf-8")
        self.assertEqual(
            resolve({}, tokens_file=default_map), "per-node"
        )

    def test_tokens_config_inline_and_file(self) -> None:
        load = self.entrypoint.load_node_tokens_config
        self.assertEqual(load({"AC_NODE_TOKENS": '{"N3": "x"}'}), "AC_NODE_TOKENS")
        map_file = self.root / "node_tokens"
        map_file.write_text('{"N3": "token"}', encoding="utf-8")
        self.assertEqual(
            load({"AC_NODE_TOKENS_FILE": str(map_file)}), str(map_file)
        )
        self.assertEqual(load({}, tokens_file=map_file), str(map_file))
        with self.assertRaises(SystemExit):
            load({}, tokens_file=self.root / "missing")
        empty = self.root / "empty-map"
        empty.write_text("\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            load({}, tokens_file=empty)

    def test_tokens_config_error_does_not_print_secret_values(self) -> None:
        map_file = self.root / "node_tokens"
        secret_value = "S" * 64
        map_file.write_text(json.dumps({"N3": secret_value}), encoding="utf-8")
        self.assertEqual(
            self.entrypoint.load_node_tokens_config(
                {"AC_NODE_TOKENS_FILE": str(map_file)}
            ),
            str(map_file),
        )
        # Missing-file error mentions only the path, never token values.
        try:
            self.entrypoint.load_node_tokens_config({"AC_NODE_TOKENS_FILE": str(self.root / "missing")})
        except SystemExit as error:
            self.assertNotIn(secret_value, str(error))
        else:
            self.fail("expected SystemExit for missing map file")


class OidcStubCryptoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.key = self.root / "oidc-key.pem"
        self.secret = self.root / "client-secret"
        self.secret.write_text("smoke-client-secret", encoding="utf-8")
        if OPENSSL:
            subprocess.run(
                [
                    OPENSSL,
                    "genrsa",
                    "-traditional",
                    "-out",
                    str(self.key),
                    "2048",
                ],
                capture_output=True,
                check=True,
                timeout=60,
            )

    def _load_stub(self):
        previous = dict(os.environ)
        os.environ.update(
            {
                "OIDC_ISSUER": "http://oidc-idp:8090",
                "OIDC_CLIENT_ID": "sinan-smoke",
                "OIDC_CLIENT_SECRET_FILE": str(self.secret),
                "OIDC_KEY_FILE": str(self.key),
                "OIDC_REDIRECT_URI": "https://sinan.smoke.test/oauth2/callback",
            }
        )
        try:
            return _load_module("deploy_oidc_stub", OIDC_STUB)
        finally:
            os.environ.clear()
            os.environ.update(previous)

    @unittest.skipIf(OPENSSL is None, "openssl not available")
    def test_jwks_matches_key_and_rs256_signature_verifies(self) -> None:
        stub = self._load_stub()
        jwks = stub._jwks()
        key = jwks["keys"][0]
        self.assertEqual(key["kty"], "RSA")
        self.assertEqual(key["alg"], "RS256")
        self.assertEqual(key["e"], "AQAB")
        modulus_out = subprocess.run(
            [OPENSSL, "rsa", "-in", str(self.key), "-noout", "-modulus"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
        modulus_hex = modulus_out.strip().split("=", 1)[1]
        n_bytes = base64.urlsafe_b64decode(key["n"] + "=" * (-len(key["n"]) % 4))
        self.assertEqual(int.from_bytes(n_bytes, "big"), int(modulus_hex, 16))

        token = stub._sign_jwt(
            {
                "iss": "http://oidc-idp:8090",
                "sub": "alice@smoke.test",
                "aud": "sinan-smoke",
                "groups": ["P9"],
            }
        )
        parts = token.split(".")
        self.assertEqual(len(parts), 3)
        header = json.loads(
            base64.urlsafe_b64decode(parts[0] + "=" * (-len(parts[0]) % 4))
        )
        payload = json.loads(
            base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        )
        self.assertEqual(header["alg"], "RS256")
        self.assertEqual(header["kid"], "smoke-key")
        self.assertEqual(payload["sub"], "alice@smoke.test")
        self.assertEqual(payload["groups"], ["P9"])

        signing_input = (parts[0] + "." + parts[1]).encode("ascii")
        signature = base64.urlsafe_b64decode(
            parts[2] + "=" * (-len(parts[2]) % 4)
        )
        public_key = self.root / "public.pem"
        subprocess.run(
            [OPENSSL, "rsa", "-in", str(self.key), "-pubout", "-out", str(public_key)],
            capture_output=True,
            check=True,
            timeout=30,
        )
        input_path = self.root / "signing-input.bin"
        signature_path = self.root / "signature.bin"
        input_path.write_bytes(signing_input)
        signature_path.write_bytes(signature)
        verify = subprocess.run(
            [
                OPENSSL,
                "dgst",
                "-sha256",
                "-verify",
                str(public_key),
                "-signature",
                str(signature_path),
                str(input_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertIn("Verified OK", verify.stdout)

    def test_discovery_and_users_cover_project_claim_scenarios(self) -> None:
        stub = self._load_stub()
        discovery = stub._discovery()
        self.assertEqual(discovery["issuer"], "http://oidc-idp:8090")
        self.assertEqual(discovery["authorization_endpoint"], "http://oidc-idp:8090/authorize")
        self.assertEqual(discovery["token_endpoint"], "http://oidc-idp:8090/token")
        self.assertEqual(discovery["jwks_uri"], "http://oidc-idp:8090/jwks")
        self.assertIn("RS256", discovery["id_token_signing_alg_values_supported"])
        self.assertEqual(stub.USERS["alice@smoke.test"]["groups"], ["P9"])
        self.assertEqual(stub.USERS["dave@smoke.test"]["groups"], ["P10"])
        self.assertEqual(stub.USERS["bob@smoke.test"]["groups"], [])


if __name__ == "__main__":
    unittest.main()
