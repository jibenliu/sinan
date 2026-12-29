import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from node.adapters.codex import (
    CodexAppServerClient,
    CodexRpcError,
)


FAKE_SERVER = textwrap.dedent(
    """
    import json
    import sys

    for line in sys.stdin:
        message = json.loads(line)
        method = message.get("method")
        request_id = message.get("id")
        if method == "initialize":
            print(json.dumps({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "userAgent": "fake-agent",
                    "codexHome": "/tmp",
                    "platformFamily": "unix",
                    "platformOs": "macos",
                },
            }), flush=True)
        elif method == "initialized":
            pass
        elif method == "thread/start":
            print(json.dumps({
                "id": request_id,
                "result": {"thread": {"id": "thr-1"}},
            }), flush=True)
        elif method == "turn/start":
            print(json.dumps({
                "id": request_id,
                "result": {"turn": {"id": "turn-1"}},
            }), flush=True)
            print(json.dumps({
                "method": "turn/completed",
                "params": {"threadId": "thr-1", "turnId": "turn-1"},
            }), flush=True)
        elif method == "bad":
            print(json.dumps({
                "id": request_id,
                "error": {"code": -32601, "message": "bad method"},
            }), flush=True)
        elif method == "server/ping":
            print(json.dumps({
                "id": 999,
                "method": "server/request",
                "params": {"x": 1},
            }), flush=True)
            response = json.loads(sys.stdin.readline())
            print(json.dumps({
                "id": request_id,
                "result": {"clientResponse": response},
            }), flush=True)
    """
)


class CodexClientTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.server_script = self.root / "fake_codex_server.py"
        self.server_script.write_text(FAKE_SERVER, encoding="utf-8")

    def client(self, **kwargs):
        client = CodexAppServerClient(
            [sys.executable, "-u", str(self.server_script)],
            cwd=self.temporary.name,
            **kwargs,
        )
        self.addCleanup(client.close)
        return client

    def test_initialize_thread_turn_and_notification(self):
        client = self.client()
        info = client.initialize()
        self.assertEqual(info["userAgent"], "fake-agent")
        thread = client.start_thread({"ephemeral": True})
        self.assertEqual(thread["thread"]["id"], "thr-1")
        turn = client.start_turn("thr-1", "hello")
        self.assertEqual(turn["turn"]["id"], "turn-1")
        notification = client.wait_for_notification(
            "turn/completed",
            timeout=2,
        )
        self.assertEqual(notification["params"]["turnId"], "turn-1")

    def test_rpc_error_is_raised(self):
        client = self.client()
        client.initialize()
        with self.assertRaises(CodexRpcError) as context:
            client.request("bad")
        self.assertEqual(context.exception.code, -32601)

    def test_server_request_handler_round_trip(self):
        seen = []

        def handler(method, params):
            seen.append((method, params))
            return {"ok": True}

        client = self.client(server_request_handler=handler)
        client.initialize()
        result = client.request("server/ping")
        self.assertIn("clientResponse", result)
        self.assertEqual(seen[0][0], "server/request")
        self.assertEqual(seen[0][1], {"x": 1})

    @unittest.skipUnless(shutil.which("codex"), "codex not installed")
    def test_real_codex_initialize_and_ephemeral_thread(self):
        with CodexAppServerClient(cwd=self.temporary.name) as client:
            info = client.initialize()
            self.assertIn("userAgent", info)
            thread = client.start_thread(
                {"ephemeral": True, "cwd": self.temporary.name}
            )
            self.assertTrue(thread["thread"]["id"])
            self.assertTrue(thread["thread"].get("ephemeral"))

