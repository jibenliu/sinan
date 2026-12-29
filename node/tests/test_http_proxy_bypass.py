"""CoordinatorHttpClient must reach the coordinator directly.

A desktop/system HTTP proxy (or a bad HTTP_PROXY in the environment) must not
intercept loopback/internal coordinator transport. These tests run a real
local coordinator HTTP server and a real local bad proxy, then exercise the
node client under proxy environment variables.
"""

from __future__ import annotations

import contextlib
import http.server
import os
import socket
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.request import build_opener

from node.adapters.sync import CoordinatorHttpClient
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import make_service, p2_request


class _TestHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


class _BadProxyHandler(http.server.BaseHTTPRequestHandler):
    """Simulates a desktop proxy that answers every request with 502."""

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        self.server.hits.append(self.path)  # type: ignore[attr-defined]
        self._bad_gateway()

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length:
            self.rfile.read(length)
        self.server.hits.append(self.path)  # type: ignore[attr-defined]
        self._bad_gateway()

    def do_PUT(self) -> None:  # noqa: N802 - stdlib handler API
        self.do_POST()

    def do_CONNECT(self) -> None:  # noqa: N802 - stdlib handler API
        self.server.hits.append("CONNECT " + self.path)  # type: ignore[attr-defined]
        self._bad_gateway()

    def _bad_gateway(self) -> None:
        body = b"Bad Gateway"
        self.send_response(502)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class CoordinatorProxyBypassTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.server = create_server(
            CoordinatorApp(self.service),
            host="127.0.0.1",
            port=0,
        )
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05),
            daemon=True,
        ).start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"

        self.proxy = _TestHTTPServer(("127.0.0.1", 0), _BadProxyHandler)
        self.proxy.hits = []  # type: ignore[attr-defined]
        self.addCleanup(self.proxy.server_close)
        self.addCleanup(self.proxy.shutdown)
        threading.Thread(
            target=lambda: self.proxy.serve_forever(poll_interval=0.05),
            daemon=True,
        ).start()
        self.proxy_url = f"http://127.0.0.1:{self.proxy.server_address[1]}"

    @contextlib.contextmanager
    def bad_proxy_env(self, proxy_url: str | None = None):
        url = proxy_url or self.proxy_url
        updates = {
            key: url
            for key in (
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "http_proxy",
                "https_proxy",
                "all_proxy",
            )
        }
        with mock.patch.dict(os.environ, updates, clear=False):
            for key in ("NO_PROXY", "no_proxy"):
                os.environ.pop(key, None)
            yield

    def test_default_urllib_is_intercepted_by_bad_proxy(self) -> None:
        with self.bad_proxy_env():
            opener = build_opener()
            intercepted = False
            try:
                opener.open(self.base_url + "/v1/health", timeout=2)
            except HTTPError as error:
                error.close()
                intercepted = True
            except URLError:
                intercepted = True
            self.assertTrue(intercepted)
        self.assertGreaterEqual(len(self.proxy.hits), 1)
        self.assertIn("/v1/health", self.proxy.hits[0])

    def test_health_and_reads_bypass_ambient_proxy(self) -> None:
        client = CoordinatorHttpClient(self.base_url, node_id="N3")
        with self.bad_proxy_env():
            health = client.health()
            self.assertEqual(health, {"status": "ok"})
            created = client.create_task(
                p2_request(),
                actor="actor:U7",
                idempotency_key="proxy-task-1",
            )
            self.assertEqual(created["taskId"], "task-1")
            task = client.get_task("task-1")
            self.assertEqual(task["taskId"], "task-1")
            self.assertEqual(task["phase"], "QUEUED")
            page = client.list_tasks(project_id="P9", creator="actor:U7")
            self.assertEqual([item["taskId"] for item in page["items"]], ["task-1"])
            nodes = client.list_nodes("P9", harness="codex")
            self.assertEqual([node["nodeId"] for node in nodes["nodes"]], ["N3"])
            heartbeat = client.heartbeat(
                "N3",
                device_version="proxy-test",
                capabilities=[
                    {"action": "write", "mode": "MANAGED_WRITE"}
                ],
                current_lease={},
                last_cursor="0",
            )
            self.assertIn("serverTime", heartbeat)
            with self.assertRaises(Exception) as caught:
                client.get_task("missing-task")
            error = caught.exception
            self.assertEqual(getattr(error, "status", None), 404)
        self.assertEqual(self.proxy.hits, [])

    def test_client_bypasses_dead_proxy_environment(self) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            dead_port = int(sock.getsockname()[1])
        with self.bad_proxy_env(f"http://127.0.0.1:{dead_port}"):
            client = CoordinatorHttpClient(self.base_url)
            self.assertEqual(client.health(), {"status": "ok"})
        self.assertEqual(self.proxy.hits, [])

    def test_client_still_reports_real_http_errors_directly(self) -> None:
        client = CoordinatorHttpClient(self.base_url)
        with self.bad_proxy_env():
            with self.assertRaises(Exception) as caught:
                client.get_task("does-not-exist")
        self.assertEqual(getattr(caught.exception, "status", None), 404)
        self.assertEqual(self.proxy.hits, [])


if __name__ == "__main__":
    unittest.main()
