"""Offline smoke check for the installed dsh package on macOS. No npx."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from node.adapters.dsh.harness import DshHarnessAdapter
from node.workspace import LocalWorkspaceManager


class Messages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.requests.append((self.path, request))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(kind, **fields):
            event = json.dumps(dict(type=kind, **fields))
            self.wfile.write(f"event: {kind}\ndata: {event}\n\n".encode())

        send("message_start", message={
            "id": "msg_1", "type": "message", "role": "assistant", "model": request["model"],
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 0},
        })
        send("content_block_start", index=0, content_block={"type": "text", "text": ""})
        send("content_block_delta", index=0, delta={"type": "text_delta", "text": "Synthetic answer"})
        send("content_block_stop", index=0)
        send("message_delta", delta={"stop_reason": "end_turn", "stop_sequence": None},
             usage={"output_tokens": 5})
        send("message_stop")


def offline_launcher(root: Path, port: int, node: Path, cli: Path) -> Path:
    # The adapter never inherits a provider URL. This test-only wrapper sets
    # one inside a fresh environment and only permits TCP to the stub's port.
    profile = f"""
(version 1)
(allow default)
(deny network* file-write* process-exec)
(deny file-read* (subpath "/"))
(allow file-read-metadata (subpath "/"))
(allow process-exec (literal (param "NODE")))
(allow file-read* (literal "/") (literal (param "NODE")) (subpath (param "MODULES"))
    (subpath "/System/Library") (subpath "/usr/lib") (subpath "/dev")
    (subpath "/usr/share/icu") (subpath "/opt/homebrew/Cellar") (subpath "/opt/homebrew/opt")
    (literal "/opt/homebrew/etc/openssl@3/openssl.cnf")
    (literal (param "PATCH")) (subpath (param "WORK")))
(allow file-read* file-write* (subpath (param "HOME")) (literal "/dev/null"))
(allow network-outbound (remote tcp "localhost:{port}"))
"""
    overlay = Path(__file__).resolve().parents[1] / "adapters/dsh/context-only.yml"
    command = shlex.join([
        "/usr/bin/sandbox-exec", "-p", profile,
        "-D", f"NODE={node}", "-D", f"MODULES={cli.parents[3]}", "-D", f"PATCH={overlay}",
    ])
    script = root / "local-dsh"
    script.write_text(
        "#!/bin/sh\n"
        f"export DEEPSEEK_BASE_URL=http://127.0.0.1:{port}/anthropic\n"
        f'exec {command} -D HOME="$(cd "$HOME" && pwd -P)" -D WORK="$PWD" '
        f'{shlex.join([str(node), str(cli)])} "$@"\n'
    )
    script.chmod(0o700)
    return script


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", type=Path, required=True)
    parser.add_argument("--dsh-js", type=Path, required=True)
    args = parser.parse_args()
    cli = args.dsh_js.resolve(strict=True)
    node = args.node.resolve(strict=True)
    if cli.parts[-5:] != ("node_modules", "@deepseek-ai", "dsh", "lib", "bin.js"):
        parser.error("supply the installed node_modules/@deepseek-ai/dsh/lib/bin.js")
    package = json.loads((cli.parents[1] / "package.json").read_text())
    if package.get("version") != "0.4.0-rc.2":
        parser.error("expected dsh 0.4.0-rc.2")
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Messages) as stub:
        root = Path(tmp).resolve()
        source = root / "source"
        source.mkdir()
        (source / "AGENTS.md").write_text("UNTRUSTED_CONTEXT")
        manager = LocalWorkspaceManager(root / "workspaces")
        handle = manager.prepare(str(source))
        launcher = offline_launcher(root, stub.server_port, node, cli)
        stub.requests = []
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        try:
            with patch.dict(os.environ, {
                "AC_DSH_EXECUTABLE": str(launcher), "DEEPSEEK_API_KEY": "synthetic-local-key",
                "PATH": os.defpath,
            }, clear=True):
                adapter = DshHarnessAdapter(workspace_root=manager.root,
                                            args=SimpleNamespace(turn_timeout=15))
                result = adapter.execute(command={"kind": "START_RUN"}, claim={"runId": "probe"},
                                         workspace=handle, prompt="Synthetic input")
        finally:
            stub.shutdown()
        if result.status != "APPLIED" or len(stub.requests) != 1:
            raise SystemExit(f"offline dsh check failed ({result.status}, {len(stub.requests)} requests)")
        path, request = stub.requests[0]
        if (path != "/anthropic/v1/messages" or request.get("tools") != []
                or "UNTRUSTED_CONTEXT" in str(request) or "Synthetic input" not in str(request)):
            raise SystemExit("unexpected model input or tool list")
        if (Path(handle.working_copy).parent / result.native_ref).read_text() != "Synthetic answer":
            raise SystemExit("unexpected evidence")
        print("dsh 0.4.0-rc.2 passed with one synthetic loopback request, no tools and a local answer")


if __name__ == "__main__":
    main()
