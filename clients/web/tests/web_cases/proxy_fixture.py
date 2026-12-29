"""Proxy fixture for ProxyIdentityTests."""

import threading
import unittest

from clients.web.server import create_web_server

from .fixtures import RecordingServer


class ProxyFixture(unittest.TestCase):
    def _start_upstream(self, response=(200, {"ok": True})):
        upstream = RecordingServer(("127.0.0.1", 0), response=response)
        self.addCleanup(upstream.server_close)
        self.addCleanup(upstream.shutdown)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        host, port = upstream.server_address[:2]
        return upstream, f"http://{host}:{port}"

    def _start_web(self, coordinator_url, **kwargs):
        web = create_web_server(
            coordinator_url,
            host="127.0.0.1",
            port=0,
            **kwargs,
        )
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        host, port = web.server_address[:2]
        return web, f"http://{host}:{port}"
