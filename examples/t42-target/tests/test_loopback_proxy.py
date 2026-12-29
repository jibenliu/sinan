"""Loopback HTTP must bypass ambient proxy settings for the T42 target.

macOS applies the system HTTP proxy to Python urllib requests to 127.0.0.1;
plain urlopen can also be routed through ``HTTP_PROXY``/``HTTPS_PROXY``. The
target's tools/tests must reach their local read-only server directly while
external URLs keep the default proxy-aware opener.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from tests.support import (
    BAD_PROXY_ENV,
    fingerprints,
    http_json,
    start_server,
    timeline_path,
    trusted_fixture,
)
from tools import generate_observation, loopback, scenario


class LoopbackProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.fixture = trusted_fixture()
        self.db_path = self.root / "golden.sqlite3"
        scenario.seed_golden_fixture(self.db_path, self.fixture)
        self.running = start_server(self, self.db_path)
        self.base_url = self.running.base_url

    def test_bad_proxy_environment_is_hostile_to_plain_urllib(self) -> None:
        # A fresh default opener reads proxy settings at construction time, so
        # this proves the environment really would intercept a plain loopback
        # request (rather than silently bypassing it).
        timeout = 4
        request = Request(self.base_url + "/api/health")
        with mock.patch.dict(os.environ, BAD_PROXY_ENV):
            with self.assertRaises((URLError, HTTPError, OSError)):
                build_opener().open(request, timeout=timeout)

    def test_target_tools_and_support_work_with_bad_proxy_environment(self) -> None:
        before = fingerprints(self.db_path)
        path = timeline_path("F7", track="execution", filter_name="all", limit=2)
        with mock.patch.dict(os.environ, BAD_PROXY_ENV):
            # tests/support.py helper (used by all HTTP tests)
            support_response = http_json(
                self.base_url,
                path,
                actor="actor:U7",
            )
            self.assertEqual(support_response.status, 200)
            self.assertEqual(
                [item["ordinal"] for item in support_response.payload["items"]],
                [1, 4],
            )

            # tools/generate_observation.py helper (used by the evidence run)
            generator_response = generate_observation.http_json(
                self.base_url,
                path,
                actor="actor:U7",
            )
            self.assertEqual(generator_response.status, 200)
            self.assertEqual(
                [item["ordinal"] for item in generator_response.payload["items"]],
                [1, 4],
            )
            self.assertEqual(generator_response.code, None)

            # Direct loopback opener works; read-only state is untouched.
            direct_request = Request(self.base_url + "/api/health")
            with loopback.open_url(direct_request, timeout=5) as direct:
                self.assertEqual(direct.status, 200)
                self.assertEqual(direct.read(), b'{"status": "ok"}')

        after = fingerprints(self.db_path)
        self.assertEqual(before["businessDigest"], after["businessDigest"])
        self.assertEqual(before["schemaDigest"], after["schemaDigest"])
        self.assertEqual(before["fileSha256"], after["fileSha256"])

    def test_direct_opener_is_used_only_for_loopback_urls(self) -> None:
        for url in (
            "http://127.0.0.1:8082/x",
            "http://127.0.0.2:9/x",
            "http://localhost:8082/x",
            "http://[::1]:8082/x",
        ):
            with self.subTest(url=url):
                self.assertTrue(loopback.is_loopback_url(url))
        for url in (
            "https://example.com/x",
            "http://127.0.0.1.example.com/x",
            "http://localhost.example.com/x",
            "http://10.0.0.1/x",
        ):
            with self.subTest(url=url):
                self.assertFalse(loopback.is_loopback_url(url))

        sentinel = object()
        external_request = Request("https://example.com/api")
        with mock.patch.object(loopback, "urlopen", return_value=sentinel) as fake:
            result = loopback.open_url(external_request, timeout=3)
        self.assertIs(result, sentinel)
        fake.assert_called_once_with(external_request, timeout=3)


if __name__ == "__main__":
    unittest.main()
