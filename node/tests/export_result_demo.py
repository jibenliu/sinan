"""Manual demo for Accepted-Result Export v0 (not discovered by unittest).

Builds a temp DONE workspace + tiny read-only coordinator task-state server,
runs the real CLI (captured JSON), applies result.patch to a copy of --source
with git apply, and verifies the patched tree equals the accepted work tree.
Prints a deterministic-ish JSON report (ids/hashes; temp paths are local only).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from node import export_result
from node.export_result import ExportError
from node.storage.sqlite.store import LocalNodeStore
from node.workspace.local import LocalWorkspaceManager

TASK = "task-export-demo"
RUN = "run-export-demo"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _state(root: Path) -> dict[str, tuple[int, str]]:
    return {
        str(p.relative_to(root)): (p.stat().st_mtime_ns, _sha(p))
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


class _Coordinator:
    def __init__(self, task: dict) -> None:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == f"/v1/tasks/{TASK}":
                    body = json.dumps(owner.task).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args) -> None:
                return

        self.task = task
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="sinan-export-demo-") as td:
        root = Path(td)
        source = root / "source"
        (source / "web").mkdir(parents=True)
        (source / "web/index.html").write_text("baseline page\n", encoding="utf-8")
        (source / "docs").mkdir()
        (source / "docs/guide.md").write_text("old guide\nline 2\n", encoding="utf-8")
        (source / "remove.txt").write_text("remove me\n", encoding="utf-8")
        (source / "same.txt").write_text("unchanged\n", encoding="utf-8")
        ws_root = root / "workspaces"
        manager = LocalWorkspaceManager(ws_root)
        handle = manager.prepare(str(source))
        work = Path(handle.working_copy)
        (work / "web/index.html").write_text(
            "<h1>Hello from AgentConsistency</h1>\n", encoding="utf-8"
        )
        (work / "docs/guide.md").write_text(
            "new guide\nline 2\nline 3\n", encoding="utf-8"
        )
        (work / "remove.txt").unlink()
        (work / "added.txt").write_text("new file\n", encoding="utf-8")
        manager.seal(handle)
        store_path = root / "node.sqlite3"
        store = LocalNodeStore(store_path)
        store.save_workspace(TASK, RUN, handle, now="2026-12-25T00:00:00Z")
        store.close()
        task = {
            "taskId": TASK,
            "phase": "DONE",
            "rev": 9,
            "goalVersion": "1",
            "projectId": "P9",
            "creator": "actor:U7",
            "currentRunId": RUN,
            "currentRunEpoch": "1",
            "approvals": [
                {
                    "approvalId": "ap-final-demo",
                    "kind": "FINAL",
                    "state": "DECIDED",
                    "choice": "ACCEPT",
                    "runId": RUN,
                }
            ],
        }
        coordinator = _Coordinator(task)
        try:
            out = root / "export"
            before_source = _state(source)
            before_workspace = _state(ws_root)
            before_store = (store_path.stat().st_mtime_ns, _sha(store_path))
            stdout = io.StringIO()
            stderr = io.StringIO()
            argv = [
                "--task", TASK,
                "--store", str(store_path),
                "--workspace-root", str(ws_root),
                "--out", str(out),
                "--source", str(source),
                "--coordinator", coordinator.url,
                "--node-id", "N3",
                "--json",
            ]
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = export_result.main(argv)
            summary = json.loads(stdout.getvalue())
            copy = root / "applied"
            shutil.copytree(source, copy)
            subprocess.run(["git", "init", "-q"], cwd=copy, check=True)
            check = subprocess.run(
                ["git", "apply", "--check", str(out / "result.patch")],
                cwd=copy,
                capture_output=True,
                text=True,
            )
            apply = subprocess.run(
                ["git", "apply", str(out / "result.patch")],
                cwd=copy,
                capture_output=True,
                text=True,
            )
            changes = json.loads((out / "changes.json").read_text(encoding="utf-8"))
            work_files = sorted(
                str(p.relative_to(work)) for p in work.rglob("*") if p.is_file()
            )
            applied_matches_work = all(
                (copy / rel).is_file() and _sha(copy / rel) == _sha(work / rel)
                for rel in work_files
            )
            # no stale deleted files
            stale_deleted = [
                item["path"]
                for item in changes["files"]
                if item["change"] == "deleted" and (copy / item["path"]).exists()
            ]
            report = {
                "ok": bool(
                    code == 0
                    and summary.get("ok")
                    and check.returncode == 0
                    and apply.returncode == 0
                    and applied_matches_work
                    and not stale_deleted
                    and stderr.getvalue() == ""
                ),
                "cliExitCode": code,
                "taskId": summary["task"]["taskId"],
                "runId": summary["run"]["runId"],
                "workspaceId": summary["workspace"]["workspaceId"],
                "counts": summary["counts"],
                "confidence": {
                    "gitApplyCheckExit": check.returncode,
                    "gitApplyExit": apply.returncode,
                    "appliedMatchesWork": applied_matches_work,
                    "staleDeleted": stale_deleted,
                },
                "files": summary["files"],
                "appliedVsWorkHashes": {
                    rel: _sha(copy / rel) for rel in work_files
                },
                "readOnly": {
                    "sourceUnchanged": before_source == _state(source),
                    "workspaceUnchanged": before_workspace == _state(ws_root),
                    "storeUnchanged": before_store
                    == (store_path.stat().st_mtime_ns, _sha(store_path)),
                },
                "artifactBytes": {
                    name: (out / name).stat().st_size
                    for name in sorted(export_result.EXPORT_FILES)
                },
                "patchHeader": (out / "result.patch").read_text(encoding="utf-8").splitlines()[:8],
            }
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report["ok"] else 1
        finally:
            coordinator.close()


if __name__ == "__main__":
    sys.exit(main())
