#!/usr/bin/env python3
"""Test-only local webhook receiver for run_notifier_smoke.py.

Never part of the production stack. Stores every POST request (method, path,
headers, raw UTF-8 body) as one JSON line under AC_RECEIVER_OUT so the smoke can
verify notifier payloads, headers and HMAC signatures. No auth, no persistence
beyond the disposable smoke directory.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone
from pathlib import Path

PORT = int(os.environ.get("AC_RECEIVER_PORT", "8099"))
OUT = Path(os.environ.get("AC_RECEIVER_OUT", "/out/received.jsonl"))
MAX_BODY = 256 * 1024
_LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = "SinanNotifyReceiver/1.0"

    def do_GET(self) -> None:  # noqa: N802
        if self.path.split("?", 1)[0] == "/health":
            self._send(200, b'{"status":"ok"}')
        else:
            self._send(404, b'{"error":"not found"}')

    def do_POST(self) -> None:  # noqa: N802
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length < 0 or length > MAX_BODY:
            self._send(413, b'{"error":"body too large"}')
            return
        raw = self.rfile.read(length) if length else b""
        try:
            body_text = raw.decode("utf-8")
        except UnicodeDecodeError:
            self._send(400, b'{"error":"invalid utf-8"}')
            return
        record = {
            "receivedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "method": self.command,
            "path": self.path,
            "headers": {name: value for name, value in self.headers.items()},
            "body": body_text,
        }
        with _LOCK:
            OUT.parent.mkdir(parents=True, exist_ok=True)
            with OUT.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        self._send(200, b'{"ok":true}')

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
