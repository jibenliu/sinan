"""Stage 14B/19A Accepted-Result Export v0 tests (node-local, read-only CLI).

Fast boundary tests use a tiny local HTTP task-state GET server plus real
LocalWorkspaceManager/LocalNodeStore fixtures. ``RealCoordinatorExportE2ETests``
adds a real in-process CoordinatorApp/TaskService/file-SQLite stack with
per-node token auth, real HTTP node-runtime commands driving a task to DONE,
then the real export CLI + git apply. No real model or production service is
used.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from node import export_result
from node.adapters.sync import CoordinatorHttpClient
from node.core.application.runtime import NodeRuntime
from node.core.application.verifier import AssertionSpec
from node.export_result import ExportError, _patch_for_file, _safe_relpath
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_node_runtime import FakeHarness
from node.workspace.local import LocalWorkspaceManager
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.service import SequenceIdGenerator, TaskService
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    goal_with_acceptance_refs,
    p2_request,
)

TASK_ID = "task-demo"
RUN_ID = "run-demo"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_state(root: Path) -> dict[str, tuple[int, str]]:
    return {
        str(path.relative_to(root)): (
            path.stat().st_mtime_ns,
            _sha(path),
        )
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class _FakeCoordinator:
    """Minimal read-only coordinator task GET server; records every request."""

    def __init__(self, task: dict) -> None:
        self.task = task
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                owner.requests.append(("GET", self.path, dict(self.headers)))
                expected = f"/v1/tasks/{quote(str(owner.task.get('taskId', '')), safe='')}"
                if self.path == expected:
                    body = json.dumps(owner.task).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    body = json.dumps(
                        {"code": "NOT_FOUND", "message": "task not found"}
                    ).encode("utf-8")
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, *args) -> None:  # noqa: D401
                return

            def do_POST(self) -> None:  # noqa: N802
                owner.requests.append(("POST", self.path, dict(self.headers)))
                self.send_response(405)
                self.end_headers()

            do_PUT = do_POST
            do_DELETE = do_POST

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class ExportResultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        (self.source / "web").mkdir(parents=True)
        (self.source / "docs").mkdir()
        (self.source / "web/index.html").write_text("baseline\n", encoding="utf-8")
        (self.source / "docs/guide.md").write_text(
            "guide line\nsecond\n", encoding="utf-8"
        )
        (self.source / "remove.txt").write_text("bye\n", encoding="utf-8")
        (self.source / "empty-del.txt").write_bytes(b"")
        (self.source / "no-newline.txt").write_bytes(b"no newline")
        (self.source / "mod-nonl.txt").write_bytes(b"x")
        (self.source / "same.txt").write_text("same\n", encoding="utf-8")

        self.workspace_root = self.root / "workspaces"
        self.manager = LocalWorkspaceManager(self.workspace_root)
        self.handle = self.manager.prepare(str(self.source))
        work = Path(self.handle.working_copy)
        (work / "web/index.html").write_text(
            "changed line\nnew line\n", encoding="utf-8"
        )
        (work / "docs/guide.md").write_text(
            "guide line changed\nsecond\n", encoding="utf-8"
        )
        (work / "remove.txt").unlink()
        (work / "empty-del.txt").unlink()
        (work / "no-newline.txt").write_bytes(b"no newline changed")
        (work / "mod-nonl.txt").write_bytes(b"x\ny")
        (work / "added.txt").write_text("new file\nline2\n", encoding="utf-8")
        (work / "new-empty.txt").write_bytes(b"")
        self.work = work
        self.manager.seal(self.handle)

        self.store_path = self.root / "node.sqlite3"
        store = LocalNodeStore(self.store_path)
        store.save_workspace(
            TASK_ID, RUN_ID, self.handle, now="2026-12-25T00:00:00Z"
        )
        store.close()
        self.task = {
            "taskId": TASK_ID,
            "phase": "DONE",
            "rev": 8,
            "goalVersion": "1",
            "projectId": "P9",
            "creator": "actor:U7",
            "currentRunId": RUN_ID,
            "currentRunEpoch": "1",
            "approvals": [
                {
                    "approvalId": "ap-final-1",
                    "kind": "FINAL",
                    "state": "DECIDED",
                    "choice": "ACCEPT",
                    "runId": RUN_ID,
                }
            ],
        }
        self.coordinator = _FakeCoordinator(self.task)
        self.addCleanup(self.coordinator.close)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _argv(
        self,
        out: Path,
        *extra: str,
        task_id: str = TASK_ID,
        source: Path | None = None,
        token_file: Path | None = None,
    ) -> list[str]:
        argv = [
            "--task",
            task_id,
            "--store",
            str(self.store_path),
            "--workspace-root",
            str(self.workspace_root),
            "--out",
            str(out),
            "--source",
            str(self.source if source is None else source),
            "--coordinator",
            self.coordinator.url,
            "--node-id",
            "N3",
            "--json",
        ]
        if token_file is not None:
            argv += ["--node-token-file", str(token_file)]
        argv += list(extra)
        return argv

    def _run(
        self,
        out: Path,
        *extra: str,
        task_id: str = TASK_ID,
        source: Path | None = None,
        token_file: Path | None = None,
    ) -> tuple[int, dict | None, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = export_result.main(
                self._argv(
                    out,
                    *extra,
                    task_id=task_id,
                    source=source,
                    token_file=token_file,
                )
            )
        text = stdout.getvalue()
        parsed = json.loads(text) if text.strip().startswith("{") else None
        return code, parsed, text, stderr.getvalue()

    def _export(self, out: Path, *extra: str, **kwargs):
        code, parsed, text, stderr = self._run(out, *extra, **kwargs)
        return code, parsed, text, stderr

    def _apply_patch(self, out: Path) -> Path:
        copy = self.root / ("copy-" + out.name)
        shutil.copytree(self.source, copy)
        subprocess.run(["git", "init", "-q"], cwd=copy, check=True)
        subprocess.run(
            ["git", "apply", "--check", str(out / "result.patch")],
            cwd=copy,
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "apply", str(out / "result.patch")],
            cwd=copy,
            check=True,
            capture_output=True,
            text=True,
        )
        return copy

    # ------------------------------------------------------------------
    # happy path + deterministic artifacts + git apply
    # ------------------------------------------------------------------
    def test_done_export_patch_applies_and_matches_work_hashes(self):
        out = self.root / "out"
        before_source = _tree_state(self.source)
        before_workspace = _tree_state(self.workspace_root)
        before_store = (self.store_path.stat().st_mtime_ns, _sha(self.store_path))
        code, parsed, text, stderr = self._export(out)
        self.assertEqual(code, 0, text + stderr)
        self.assertEqual(stderr, "")
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["task"]["taskId"], TASK_ID)
        self.assertEqual(parsed["run"]["runId"], RUN_ID)
        self.assertEqual(parsed["workspace"]["workspaceId"], self.handle.workspace_id)
        self.assertEqual(parsed["outDir"], str(out.resolve()))
        self.assertEqual(
            sorted(p.name for p in out.iterdir()),
            sorted(export_result.EXPORT_FILES),
        )
        self.assertEqual(
            parsed["counts"],
            {"added": 2, "modified": 4, "deleted": 2, "total": 8},
        )

        # Patch applies to a clean copy of the baseline --source and matches work.
        copy = self._apply_patch(out)
        changes = json.loads((out / "changes.json").read_text(encoding="utf-8"))
        self.assertEqual(changes["counts"], parsed["counts"])
        self.assertEqual(changes["taskId"], TASK_ID)
        self.assertEqual(changes["runId"], RUN_ID)
        self.assertEqual(changes["workspaceId"], self.handle.workspace_id)
        for rel in sorted(
            str(p.relative_to(self.work)) for p in self.work.rglob("*") if p.is_file()
        ):
            self.assertEqual(
                _sha(copy / rel),
                _sha(self.work / rel),
                f"applied result differs from work for {rel}",
            )
        for entry in changes["files"]:
            path = copy / entry["path"]
            if entry["change"] == "deleted":
                self.assertFalse(path.exists(), entry["path"])
                self.assertIsNone(entry["after"])
                self.assertIsNotNone(entry["before"])
            else:
                self.assertTrue(path.is_file(), entry["path"])
                self.assertEqual(_sha(path), entry["after"]["sha256"])
        # Unchanged file survives; empty additions/deletions and no-newline
        # changes are handled by the emitted unified diff.
        self.assertEqual((copy / "same.txt").read_text(encoding="utf-8"), "same\n")
        self.assertEqual((copy / "new-empty.txt").read_bytes(), b"")
        self.assertFalse((copy / "empty-del.txt").exists())
        self.assertEqual((copy / "no-newline.txt").read_bytes(), b"no newline changed")
        self.assertEqual((copy / "mod-nonl.txt").read_bytes(), b"x\ny")

        # Bundle contains expected safe members and no source path leak.
        with tarfile.open(out / "workspace.tar.gz", "r:gz") as archive:
            names = archive.getnames()
            self.assertIn("bundle.json", names)
            self.assertIn("baseline.json", names)
            self.assertIn("work/web/index.html", names)
            self.assertIn("work/added.txt", names)
            self.assertFalse(any(n.startswith("/") or ".." in n.split("/") for n in names))
            bundle_meta = json.loads(archive.extractfile("bundle.json").read())
            self.assertNotIn("sourcePath", bundle_meta)
            self.assertNotIn("source_path", bundle_meta)
            self.assertEqual(bundle_meta["candidateDigest"], parsed["workspace"]["candidateDigest"])
        for path in out.iterdir():
            data = path.read_bytes()
            self.assertNotIn(str(self.source).encode(), data, path.name)

        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["kind"], "sinan-accepted-result-export")
        for name, info in manifest["files"].items():
            self.assertEqual(_sha(out / name), info["sha256"])
            self.assertEqual((out / name).stat().st_size, info["size"])
        readme = (out / "README.md").read_text(encoding="utf-8")
        self.assertIn("not a merge or release", readme.lower())
        self.assertIn(TASK_ID, readme)
        self.assertIn(RUN_ID, readme)
        self.assertIn("ap-final-1", readme)
        self.assertIn("git apply --check", readme)
        self.assertIn("export v0 is a node-local, read-only cli", readme.lower())
        # The coordinator was read with GET only; no mutation path exists.
        self.assertTrue(self.coordinator.requests)
        self.assertTrue(all(method == "GET" for method, _p, _h in self.coordinator.requests))

        # Read-only: source/workspace/store bytes + mtimes unchanged.
        after_source = _tree_state(self.source)
        after_workspace = _tree_state(self.workspace_root)
        self.assertEqual(
            (self.store_path.stat().st_mtime_ns, _sha(self.store_path)),
            before_store,
        )
        for before, after in (
            (before_source, after_source),
            (before_workspace, after_workspace),
        ):
            for key, value in before.items():
                self.assertEqual(after.get(key), value, key)

        # Output permissions are owner-only (dir 700, files 600).
        self.assertEqual(out.stat().st_mode & 0o777, 0o700)
        for path in out.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_export_is_deterministic_across_output_directories(self):
        first, second = self.root / "first", self.root / "second"
        code1, report1, text1, _ = self._export(first)
        code2, report2, text2, _ = self._export(second)
        self.assertEqual((code1, code2), (0, 0), text1 + text2)
        self.assertEqual(report1["files"], report2["files"])
        self.assertEqual(report1["workspace"], report2["workspace"])
        for name in ("workspace.tar.gz", "changes.json", "result.patch", "README.md", "manifest.json"):
            self.assertEqual(_sha(first / name), _sha(second / name), name)
        self.assertEqual(report1["outDir"], str(first.resolve()))
        self.assertEqual(report2["outDir"], str(second.resolve()))

    def test_node_token_is_sent_but_never_written_to_outputs(self):
        token = "tok-export-sentinel-0123456789abcdef"
        token_file = self.root / "node-token"
        token_file.write_text(token + "\n", encoding="utf-8")
        out = self.root / "out-token"
        code, report, text, stderr = self._export(out, token_file=token_file)
        self.assertEqual(code, 0, text + stderr)
        # Fake coordinator saw it in the header; no output contains it.
        self.assertTrue(
            any(
                any(value == token for value in headers.values())
                for _m, _p, headers in self.coordinator.requests
            )
        )
        blobs = [text.encode(), stderr.encode()]
        blobs += [p.read_bytes() for p in out.iterdir()]
        with tarfile.open(out / "workspace.tar.gz", "r:gz") as archive:
            for member in archive.getmembers():
                if member.isfile():
                    blobs.append(archive.extractfile(member).read())
        for blob in blobs:
            self.assertNotIn(token.encode(), blob)

    # ------------------------------------------------------------------
    # state gates, mapping, quarantine
    # ------------------------------------------------------------------
    def test_non_done_phases_rejected_without_output(self):
        for phase in ("AWAITING_ACCEPTANCE", "STOPPING", "CANCELLED", "FAILED", "HOLDING"):
            with self.subTest(phase=phase):
                self.coordinator.task = {**self.task, "phase": phase}
                out = self.root / f"out-{phase}"
                code, report, text, stderr = self._export(out)
                self.assertEqual(code, 1, text + stderr)
                self.assertFalse(out.exists())
                self.assertFalse(report["ok"])
                self.assertIn("DONE only", report["error"])
                self.assertEqual(stderr, "")  # --json stays pure JSON

    def test_quarantined_workspace_rejected(self):
        # Work on a separate disposable fixture because quarantine mutates meta.
        source = self.root / "q-source"
        source.mkdir()
        (source / "a.txt").write_text("a\n", encoding="utf-8")
        root = self.root / "q-workspaces"
        manager = LocalWorkspaceManager(root)
        handle = manager.prepare(str(source))
        (Path(handle.working_copy) / "a.txt").write_text("b\n", encoding="utf-8")
        manager.quarantine(handle, "test quarantine marker")
        store = LocalNodeStore(self.root / "q-node.sqlite3")
        store.save_workspace(TASK_ID, RUN_ID, handle, now="2026-12-25T00:00:00Z")
        store.close()
        out = self.root / "out-q"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = export_result.main(
                [
                    "--task",
                    TASK_ID,
                    "--store",
                    str(self.root / "q-node.sqlite3"),
                    "--workspace-root",
                    str(root),
                    "--out",
                    str(out),
                    "--source",
                    str(source),
                    "--coordinator",
                    self.coordinator.url,
                    "--json",
                ]
            )
        report = json.loads(stdout.getvalue())
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertIn("quarantined", report["error"])

    def test_unknown_task_or_run_and_ambiguous_mapping(self):
        # Unknown task: coordinator 404.
        out = self.root / "unknown-task"
        code, report, _t, _e = self._export(out, task_id="task-missing")
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertIn("cannot read task state", report["error"])

        # Unknown run mapping.
        code, report, _t, _e = self._export(
            self.root / "unknown-run", "--run", "run-nope"
        )
        self.assertEqual(code, 1)
        self.assertIn("no node workspace mapping", report["error"])

        # Add a second workspace mapping for same task, clear currentRunId:
        # ambiguous without --run, explicit --run works.
        store = LocalNodeStore(self.store_path)
        store.save_workspace(TASK_ID, "run-other", self.handle, now="2026-12-25T00:01:00Z")
        store.close()
        self.coordinator.task = {**self.task, "currentRunId": None}
        code, report, _t, _e = self._export(self.root / "ambiguous")
        self.assertEqual(code, 1)
        self.assertIn("multiple workspace runs", report["error"])
        code, report, _t, _e = self._export(
            self.root / "explicit-other", "--run", "run-other"
        )
        self.assertEqual(code, 0, report)
        # With a current accepted run, a different --run is rejected.
        self.coordinator.task = {**self.task, "currentRunId": RUN_ID}
        code, report, _t, _e = self._export(
            self.root / "wrong-current", "--run", "run-other"
        )
        self.assertEqual(code, 1)
        self.assertIn("current/accepted run", report["error"])
        self.assertFalse((self.root / "wrong-current").exists())

    def test_source_mismatch_missing_and_cli_required_source(self):
        out = self.root / "bad-source"
        wrong = self.root / "wrong-source"
        shutil.copytree(self.source, wrong)
        (wrong / "docs/guide.md").write_text("tampered baseline\n", encoding="utf-8")
        code, report, _t, _e = self._export(out, source=wrong)
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertIn("--source does not match baseline", report["error"])

        code, report, _t, _e = self._export(
            self.root / "missing-source", source=self.root / "no-such-source"
        )
        self.assertEqual(code, 1)
        self.assertIn("--source must be an existing", report["error"])

        parser = export_result.build_parser()
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
            parser.parse_args(
                [
                    "--task", TASK_ID, "--store", str(self.store_path),
                    "--workspace-root", str(self.workspace_root),
                    "--out", str(self.root / "no-source-out"),
                    "--coordinator", self.coordinator.url,
                ]
            )
        self.assertEqual(caught.exception.code, 2)

    # ------------------------------------------------------------------
    # path/symlink/traversal/overwrite safety
    # ------------------------------------------------------------------
    def test_out_inside_source_or_workspace_is_rejected(self):
        for out in (
            self.source / "export-out",
            self.workspace_root / "export-out",
            self.workspace_root / self.handle.workspace_id / "export-out",
        ):
            with self.subTest(out=out):
                code, report, _t, _e = self._export(out)
                self.assertEqual(code, 1)
                self.assertIn("--out must not overlap", report["error"])
                self.assertFalse(out.exists())

    def test_workspace_symlink_and_source_symlink_rejected(self):
        work = self.work
        link = work / "evil-link.txt"
        link.symlink_to(self.source / "same.txt")
        out = self.root / "symlink-out"
        code, report, _t, _e = self._export(out)
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertIn("symlink", report["error"].lower())
        link.unlink()

        target = self.source / "same.txt"
        backup = self.root / "same.backup"
        shutil.copyfile(target, backup)
        target.unlink()
        target.symlink_to(backup)
        code, report, _t, _e = self._export(self.root / "source-symlink-out")
        self.assertEqual(code, 1)
        self.assertIn("symlink", report["error"].lower())
        target.unlink()
        shutil.copyfile(backup, target)

    def test_traversal_baseline_path_rejected(self):
        baseline_path = (
            self.workspace_root / self.handle.workspace_id / "baseline.json"
        )
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        baseline.append({"path": "../escape.txt", "size": 0, "sha256": "00" * 32})
        baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
        out = self.root / "traversal-out"
        code, report, _t, _e = self._export(out)
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertIn("traversal", report["error"].lower())
        with self.assertRaises(ExportError):
            _safe_relpath("../escape.txt")
        with self.assertRaises(ExportError):
            _safe_relpath("/abs/path")

    def test_overwrite_policy_and_cli_json(self):
        out = self.root / "out-overwrite"
        code, _report, _t, _e = self._export(out)
        self.assertEqual(code, 0)
        code, report, _t, _e = self._export(out)
        self.assertEqual(code, 1)
        self.assertIn("--overwrite", report["error"])
        code, report, _t, _e = self._export(out, "--overwrite")
        self.assertEqual(code, 0, report)

        arbitrary = self.root / "arbitrary"
        arbitrary.mkdir()
        (arbitrary / "keep.txt").write_text("keep\n", encoding="utf-8")
        code, report, _t, _e = self._export(arbitrary, "--overwrite")
        self.assertEqual(code, 1)
        self.assertIn("prior accepted-result export", report["error"])
        self.assertTrue((arbitrary / "keep.txt").is_file())
        self.assertFalse((arbitrary / "manifest.json").exists())

        empty = self.root / "empty-out"
        empty.mkdir()
        code, report, _t, _e = self._export(empty)
        self.assertEqual(code, 0, report)

    def test_cli_error_json_and_unknown_exit_is_clean(self):
        self.coordinator.task = {**self.task, "phase": "AWAITING_ACCEPTANCE"}
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = export_result.main(self._argv(self.root / "err-out"))
        self.assertEqual(code, 1)
        parsed = json.loads(stdout.getvalue())
        self.assertFalse(parsed["ok"])
        self.assertEqual(stderr.getvalue(), "")
        # Binary/non-UTF-8 patch changes fail closed in the patch generator.
        with self.assertRaises(ExportError):
            _patch_for_file("bin.dat", "added", b"", b"a\x00b")
        with self.assertRaises(ExportError):
            _patch_for_file("bad.txt", "added", b"", b"\xff\xfe")



class _RealExportHarness(FakeHarness):
    """Real runtime harness for export E2E: writes the allowed AC01 page."""

    def execute(self, *, command, claim, workspace, prompt=None):
        if workspace is not None and command.get("kind") in {"START_RUN", "CORRECT"}:
            page = Path(workspace.working_copy) / "web/index.html"
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text("accepted result page\n", encoding="utf-8")
        return super().execute(
            command=command, claim=claim, workspace=workspace, prompt=prompt
        )


class RealCoordinatorExportE2ETests(unittest.TestCase):
    """DONE-gate E2E against a real CoordinatorApp/TaskService/SQLite stack.

    Unlike the fast unit tests above (which use a tiny task-state GET server),
    this starts the real `CoordinatorApp` over a file-backed `SqliteStore` with
    per-node token auth, claims/executes real node runtime commands over HTTP,
    drives a task through A1 CORRECT -> verification -> FINAL ACCEPT -> DONE,
    then runs the real export CLI against the real coordinator URL with the
    node token. No fake coordinator and no direct task-dict injection.
    """

    TASK = "task-real-export"
    TOKEN = "real-export-node-token-4b5b2b"

    def setUp(self):
        self._saved_env = {
            key: os.environ.pop(key, None)
            for key in ("AC_NODE_TOKEN", "AC_NODE_TOKEN_FILE", "AC_HARNESS_MANIFESTS")
        }
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        (self.source / "web").mkdir(parents=True)
        (self.source / "web/index.html").write_text("baseline page\n", encoding="utf-8")
        self.store_path = self.root / "coordinator.sqlite3"
        self.local_path = self.root / "node.sqlite3"
        self.workspace_root = self.root / "workspaces"
        self.sqlite = SqliteStore(self.store_path)
        self.addCleanup(self.sqlite.close)
        self.clock = FakeClock()
        self.service = TaskService(
            self.sqlite, clock=self.clock, ids=SequenceIdGenerator()
        )
        self.app = CoordinatorApp(self.service, node_tokens={"N3": self.TOKEN})
        self.server = create_server(self.app, host="127.0.0.1", port=0)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.server_thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05),
            daemon=True,
        )
        self.server_thread.start()
        self.addCleanup(self.server_thread.join, 5)
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.user = CoordinatorHttpClient(self.base_url)
        self.node_http = CoordinatorHttpClient(
            self.base_url, node_id="N3", node_token=self.TOKEN
        )
        self.local_store = LocalNodeStore(str(self.local_path))
        self.addCleanup(self.local_store.close)
        self.manager = LocalWorkspaceManager(self.workspace_root)
        self.harness = _RealExportHarness()
        self.runtime = NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=self.node_http,
            store=self.local_store,
            workspace_manager=self.manager,
            workspace_source=str(self.source),
            harness=self.harness,
            clock=self.clock.now,
            project_id="P9",
            harness_name="codex",
            capabilities=[
                {
                    "action": "write",
                    "mode": "MANAGED_WRITE",
                    "modes": ["MANAGED_WRITE", "IMPLEMENT"],
                },
                {"action": "read", "mode": "READ_ONLY"},
            ],
        )
        self.runtime.heartbeat()
        request = p2_request()
        request["goal"] = goal_with_acceptance_refs("AC01")
        request["clientTaskId"] = "real-export-client-task"
        request["nodeId"] = "N3"
        self.created = self.user.create_task(
            request,
            actor="actor:U7",
            idempotency_key="real-export-create",
        )
        self.task_id = self.created["taskId"]
        # --- real node runtime drives the task to AWAITING_ACCEPTANCE ---
        first = self.runtime.tick()
        self.assertEqual(first["executed"], ["cmd-1"])
        self.assertEqual(self.user.get_task(self.task_id)["phase"], "RUNNING")
        self.service.hold_task(self.task_id, expected_rev=3)
        a1 = self.runtime.request_approval(
            expected_task_rev=4,
            goal_version="1",
            plan_ref="S1",
            decision_ref="D1",
            original_action_digest="sha256:call-X1",
            replacement_plan_digest="sha256:kfix",
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="real-export-a1-open",
        )
        self.user.decide_approval(
            a1["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=a1["boundDigest"],
            actor="actor:U7",
            idempotency_key="real-export-a1-correct",
        )
        second = self.runtime.tick()
        self.assertEqual(second["executed"], ["cmd-2"])
        verified = self.runtime.verify_and_submit_bundle(
            assertions=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            plan_ref="S1",
            bundle_ref="B1",
            artifact_ref="artifact:W1",
            idempotency_key="real-export-e2",
        )
        self.assertTrue(verified["report"]["allPass"])
        self.assertTrue(verified["bundle"]["acceptanceEligible"])
        self.bundle = verified["bundle"]
        self.task_before_accept = self.user.get_task(self.task_id)
        self.assertEqual(self.task_before_accept["phase"], "AWAITING_ACCEPTANCE")
        self.final_approval = self.user.get_approval(self.bundle["approvalId"])
        self.assertEqual(self.final_approval["kind"], "FINAL")
        self.work = Path(self.local_store.get_workspace("run-1").working_copy)

    def tearDown(self):
        for key, value in self._saved_env.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value

    # ------------------------------------------------------------------
    def _accept_final(self):
        decision = self.user.decide_approval(
            self.bundle["approvalId"],
            choice="ACCEPT",
            expected_task_rev=int(self.task_before_accept["rev"]),
            expected_approval_rev=int(self.final_approval["approvalRev"]),
            bound_digest=self.final_approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="real-export-final-accept",
        )
        self.assertEqual(decision["taskPhase"], "DONE")
        self.assertEqual(self.user.get_task(self.task_id)["phase"], "DONE")

    def _argv(
        self,
        out: Path,
        *,
        task_id: str | None = None,
        token: str | None = "default",
        coordinator: str | None = None,
    ) -> list[str]:
        actual_token = self.TOKEN if token == "default" else token
        argv = [
            "--task", task_id or self.task_id,
            "--store", str(self.local_path),
            "--workspace-root", str(self.workspace_root),
            "--out", str(out),
            "--source", str(self.source),
            "--coordinator", coordinator or self.base_url,
            "--node-id", "N3",
            "--json",
        ]
        if actual_token is not None:
            argv += ["--node-token", actual_token]
        return argv

    def _run_cli(self, out: Path, **kwargs):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = export_result.main(self._argv(out, **kwargs))
        text = stdout.getvalue()
        report = json.loads(text) if text.strip().startswith("{") else None
        return code, report, text, stderr.getvalue()

    def _apply_to_copy(self, out: Path) -> Path:
        copy = self.root / ("applied-" + out.name)
        shutil.copytree(self.source, copy)
        subprocess.run(["git", "init", "-q"], cwd=copy, check=True)
        subprocess.run(
            ["git", "apply", "--check", str(out / "result.patch")],
            cwd=copy,
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "apply", str(out / "result.patch")],
            cwd=copy,
            check=True,
            capture_output=True,
            text=True,
        )
        return copy

    def test_real_done_export_applies_with_real_coordinator_auth(self):
        self.assertIn("N3", self.app.node_token_map)
        self.assertEqual(self.app.node_tokens, ())  # per-node mode, not shared
        self.assertEqual(self.app.node_token_map["N3"], (self.TOKEN,))

        # Real AWAITING_ACCEPTANCE task (not DONE) is refused through the
        # real coordinator and writes no output.
        pending_out = self.root / "out-pending"
        code, report, _text, stderr = self._run_cli(pending_out)
        self.assertEqual(code, 1)
        self.assertFalse(pending_out.exists())
        self.assertFalse(report["ok"])
        self.assertIn("DONE only", report["error"])
        self.assertIn("AWAITING_ACCEPTANCE", report["error"])
        self.assertEqual(stderr, "")

        # Accepting FINAL through the real user HTTP path makes it DONE.
        self._accept_final()
        before_source = _tree_state(self.source)
        before_workspace = _tree_state(self.workspace_root)
        before_store = (
            self.store_path.stat().st_mtime_ns,
            _sha(self.store_path),
        )
        before_task = self.user.get_task(self.task_id)
        out = self.root / "out-real-done"
        code, report, _text, stderr = self._run_cli(out)
        self.assertEqual(code, 0, report)
        self.assertEqual(stderr, "")
        self.assertTrue(report["ok"])
        self.assertEqual(report["task"]["taskId"], self.task_id)
        self.assertEqual(report["task"]["phase"], "DONE")
        self.assertEqual(report["run"]["runId"], "run-1")
        self.assertEqual(
            report["workspace"]["workspaceId"],
            self.local_store.get_workspace("run-1").workspace_id,
        )
        self.assertEqual(
            sorted(p.name for p in out.iterdir()),
            sorted(export_result.EXPORT_FILES),
        )
        self.assertEqual(
            report["counts"],
            {"added": 0, "modified": 1, "deleted": 0, "total": 1},
        )
        self.assertEqual(report["approvals"][0]["approvalId"], self.bundle["approvalId"])
        self.assertEqual(report["approvals"][0]["choice"], "ACCEPT")
        self.assertTrue(report["readOnly"]["storeOpenedReadOnly"])

        # Patch applies to a clean copy of --source and matches the real work tree.
        copy = self._apply_to_copy(out)
        work_files = sorted(
            str(p.relative_to(self.work)) for p in self.work.rglob("*") if p.is_file()
        )
        self.assertIn("web/index.html", work_files)
        for rel in work_files:
            self.assertEqual(_sha(copy / rel), _sha(self.work / rel), rel)
        changes = json.loads((out / "changes.json").read_text(encoding="utf-8"))
        self.assertEqual(changes["files"][0]["path"], "web/index.html")
        self.assertEqual(
            changes["files"][0]["after"]["sha256"],
            _sha(self.work / "web/index.html"),
        )
        self.assertIn(
            "result.patch", (out / "README.md").read_text(encoding="utf-8")
        )
        # Real coordinator GET only: task and store are unchanged; no writes.
        self.assertEqual(self.user.get_task(self.task_id), before_task)
        self.assertEqual(
            (self.store_path.stat().st_mtime_ns, _sha(self.store_path)),
            before_store,
        )
        self.assertEqual(_tree_state(self.source), before_source)
        self.assertEqual(_tree_state(self.workspace_root), before_workspace)
        # Node token never appears in artifacts or rewritten manifest.
        for path in out.iterdir():
            self.assertNotIn(self.TOKEN.encode(), path.read_bytes(), path.name)

        # An unknown task with a valid node token is a real coordinator 404.
        missing_out = self.root / "out-missing"
        code, report, _text, _e = self._run_cli(
            missing_out, task_id="task-does-not-exist"
        )
        self.assertEqual(code, 1)
        self.assertFalse(missing_out.exists())
        self.assertIn("cannot read task state", report["error"])
        self.assertIn("404", report["error"])

    def test_real_auth_failures_and_unreachable_coordinator_fail_closed(self):
        # Wrong per-node token: real CoordinatorApp responds 403.
        out = self.root / "out-wrong-token"
        code, report, _text, _e = self._run_cli(out, token="wrong-node-token")
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertIn("cannot read task state", report["error"])
        self.assertIn("403", report["error"])
        self.assertIn("X-Node-Token header is invalid", report["error"])

        # Missing node token (env explicitly cleared in setUp): real 401.
        out = self.root / "out-missing-token"
        code, report, _text, _e = self._run_cli(out, token=None)
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertIn("cannot read task state", report["error"])
        self.assertIn("401", report["error"])
        self.assertIn("X-Node-Token header is required", report["error"])

        # Unreachable coordinator URL: fail closed, no output.
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        unused_port = probe.getsockname()[1]
        probe.close()
        out = self.root / "out-unreachable"
        code, report, _text, _e = self._run_cli(
            out, coordinator=f"http://127.0.0.1:{unused_port}"
        )
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())
        self.assertIn("cannot read task state", report["error"])
        # The task remains non-DONE (auth/unreachable checks never mutate state).
        self.assertEqual(
            self.user.get_task(self.task_id)["phase"], "AWAITING_ACCEPTANCE"
        )



if __name__ == "__main__":
    unittest.main()
