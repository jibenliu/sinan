"""Backlog tests."""

import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer

from clients.web.server import create_web_server


class WebServerBacklogCases:
    """The web proxy must queue parallel connection bursts, not reset them.

    The stdlib ThreadingHTTPServer default listen backlog is 5; a browser
    loading the console module graph alongside API calls can open far more
    simultaneous connections (observed as net::ERR_CONNECTION_RESET on
    /console/core/dom.js during parallel UI capture).  The first test guards
    the configured value; the second exercises the real listen socket with the
    accept loop deliberately not yet draining the queue, which fails with the
    old backlog (resets/timeouts) and succeeds once connections queue.
    """

    def make_server(self):
        server = create_web_server(
            "http://127.0.0.1:9",
            host="127.0.0.1",
            port=0,
            identity_mode="dev",
        )
        self.addCleanup(server.server_close)
        return server

    def test_web_server_configures_large_listen_backlog_and_daemon_threads(self):
        server = self.make_server()
        self.assertIsInstance(server, ThreadingHTTPServer)
        self.assertEqual(server.request_queue_size, 128)
        self.assertGreaterEqual(server.request_queue_size, 128)
        self.assertTrue(server.daemon_threads)
        # Mirrors the coordinator server (which uses the same backlog).
        from clients.web.server import WebClientServer as _WebClientServer

        self.assertEqual(_WebClientServer.request_queue_size, 128)
        self.assertEqual(_WebClientServer.daemon_threads, True)

    def test_pending_parallel_connections_queue_without_connection_reset(self):
        server = self.make_server()
        host, port = server.server_address[:2]
        workers = 24
        barrier = threading.Barrier(workers, timeout=10)
        results = [None] * workers

        def connect(index):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(3.0)
            try:
                barrier.wait()
                sock.connect((host, port))
                results[index] = "ok"
            except OSError as error:
                # ECONNRESET / ECONNREFUSED / ETIMEDOUT when the queue overflows.
                results[index] = f"{type(error).__name__}:{error}"
            finally:
                sock.close()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(connect, index) for index in range(workers)]
            for future in futures:
                future.result(timeout=15)
        failures = [result for result in results if result != "ok"]
        self.assertEqual(
            failures,
            [],
            f"pending connections were reset/timed out: {failures}",
        )
