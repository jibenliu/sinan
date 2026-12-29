"""NodeRunner/CoordinatorHttpClient development-session reporting coverage."""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from node.adapters.sync.http import CoordinatorHttpClient, CoordinatorHttpError
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import create_task, make_service


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = "Test"
    env["GIT_AUTHOR_EMAIL"] = "test@example.invalid"
    env["GIT_COMMITTER_NAME"] = "Test"
    env["GIT_COMMITTER_EMAIL"] = "test@example.invalid"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env=_git_env(),
        check=True,
    )
    return result.stdout.strip()


def make_git_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "README.md").write_text("# Project\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


class _NoopHarness:
    def run_turn(self, *args, **kwargs):  # pragma: no cover - never invoked
        raise AssertionError("the runtime is not driven in these tests")


class NodeSessionReportingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = make_git_repo(self.root)
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.local_store = LocalNodeStore(":memory:")
        self.addCleanup(self.local_store.close)
        self.server = create_server(
            CoordinatorApp(self.service),
            host="127.0.0.1",
            port=0,
        )
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.node_http = CoordinatorHttpClient(self.base_url, node_id="N3")
        self.runner = NodeRunner(
            coordinator=self.node_http,
            node_id="N3",
            capability_ref="K1",
            project_id="P9",
            harness=_NoopHarness(),
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            assertion_specs=[],
            workspace_mode="auto",
            clock=self.clock.now,
            poll_seconds=0,
        )
        self.addCleanup(self.runner.close)
        self._counter = 0

    def _create(self, session):
        self._counter += 1
        created = create_task(
            self.service,
            client_task_id=f"node-session-task-{self._counter}",
            idempotency_key=f"node-session-key-{self._counter}",
            delivery_type="code",
            workspace_mode="auto",
            development_session=session,
        )
        run = self.service.claim_command(
            created.command_id,
            node_id="N3",
            capability_ref="K1",
        )
        return created, run

    def _prepare(self, created, run):
        task = self.service.get_task(created.task_id)
        handle = self.runner.workspace_provider.prepare_task(
            task=task,
            task_id=created.task_id,
            run_id=run.run_id,
            now_text=self.clock.now().isoformat().replace("+00:00", "Z"),
        )
        return task, handle

    def _set_phase(self, task_id, phase):
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = ? WHERE task_id = ?",
                (phase, task_id),
            )

    def _finalize(self, task, run, phase="DONE"):
        return self.runner._finalize_workspace(
            task,
            {"taskId": task["taskId"], "runId": run.run_id},
            phase,
        )

    def test_finalize_reports_session_and_is_idempotent(self):
        created, run = self._create("node-iter-1")
        task, handle = self._prepare(created, run)
        Path(handle.working_copy, "feature.txt").write_text(
            "created feature\n", encoding="utf-8"
        )
        self._set_phase(created.task_id, "DONE")

        actions = self._finalize(task, run)
        self.assertEqual(actions, ["session-accepted"])

        local = self.local_store.get_development_session("node-iter-1")
        remote_task = self.node_http.get_task(created.task_id)
        self.assertEqual(remote_task["phase"], "DONE")
        session = self.service.get_development_session(
            "P9", "node-iter-1", actor="actor:U7"
        )
        self.assertEqual(session["state"], "ACTIVE")
        self.assertEqual(session["branch"], "sinan/node-iter-1")
        self.assertEqual(session["baseRef"], "HEAD")
        self.assertEqual(session["baseCommit"], local["base_commit"])
        self.assertEqual(session["headCommit"], local["head_commit"])
        self.assertNotEqual(session["baseCommit"], session["headCommit"])
        self.assertEqual(session["taskCount"], 1)
        self.assertIsNone(session["activeTaskId"])
        self.assertEqual(session["latestTaskId"], created.task_id)
        self.assertEqual(session["latestTaskState"], "ACCEPTED")
        task_link = session["tasks"][0]
        self.assertEqual(task_link["taskId"], created.task_id)
        self.assertEqual(task_link["runId"], run.run_id)
        self.assertEqual(task_link["state"], "ACCEPTED")
        self.assertEqual(task_link["phase"], "DONE")
        self.assertEqual(task_link["baseCommit"], local["base_commit"])
        self.assertEqual(task_link["headCommit"], local["head_commit"])

        # Replaying finalize (e.g. after a crash before lease clear) keeps the
        # same coordinator state instead of duplicating tasks.
        actions = self._finalize(task, run)
        self.assertEqual(actions, ["session-accepted"])
        again = self.service.get_development_session(
            "P9", "node-iter-1", actor="actor:U7"
        )
        self.assertEqual(again["taskCount"], 1)
        self.assertEqual(again["headCommit"], session["headCommit"])
        self.assertEqual(again["state"], "ACTIVE")

    def test_report_failure_does_not_change_task_result(self):
        created, run = self._create("node-fail-1")
        task, handle = self._prepare(created, run)
        Path(handle.working_copy, "feature.txt").write_text(
            "created feature\n", encoding="utf-8"
        )
        self._set_phase(created.task_id, "DONE")
        with mock.patch.object(
            self.node_http,
            "report_development_session",
            side_effect=RuntimeError("coordinator unavailable"),
        ):
            with self.assertLogs(
                "agentconsistency.node", level=logging.ERROR
            ) as captured:
                actions = self._finalize(task, run)
        self.assertEqual(actions, ["session-accepted"])
        self.assertTrue(
            any("development session report failed" in item for item in captured.output),
            captured.output,
        )
        # The node-local result is committed even though reporting failed.
        self.assertEqual(
            self.local_store.get_task_session(run.run_id)["state"], "ACCEPTED"
        )
        session = self.service.get_development_session(
            "P9", "node-fail-1", actor="actor:U7"
        )
        self.assertIsNone(session["headCommit"])
        self.assertIsNone(session["latestTaskState"])

    def test_report_payload_matches_local_session(self):
        created, run = self._create("node-payload-1")
        task, handle = self._prepare(created, run)
        Path(handle.working_copy, "feature.txt").write_text(
            "created feature\n", encoding="utf-8"
        )
        self._set_phase(created.task_id, "DONE")
        calls = []

        def recorder(node_id, **kwargs):
            calls.append((node_id, kwargs))
            return {"ok": True}

        with mock.patch.object(
            self.node_http,
            "report_development_session",
            side_effect=recorder,
        ):
            actions = self._finalize(task, run)
        self.assertEqual(actions, ["session-accepted"])
        self.assertEqual(len(calls), 1)
        node_id, kwargs = calls[0]
        local = self.local_store.get_development_session("node-payload-1")
        task_session = self.local_store.get_task_session(run.run_id)
        self.assertEqual(node_id, "N3")
        self.assertEqual(kwargs["session_id"], "node-payload-1")
        self.assertEqual(kwargs["task_id"], created.task_id)
        self.assertEqual(kwargs["run_id"], run.run_id)
        self.assertEqual(kwargs["branch"], "sinan/node-payload-1")
        self.assertEqual(kwargs["state"], "ACCEPTED")
        self.assertEqual(kwargs["base_ref"], "HEAD")
        self.assertEqual(kwargs["base_commit"], task_session["base_commit"])
        self.assertEqual(kwargs["head_commit"], local["head_commit"])

    def test_report_for_unregistered_session_is_tolerated(self):
        created, run = self._create("node-legacy-1")
        task, handle = self._prepare(created, run)
        Path(handle.working_copy, "feature.txt").write_text(
            "created feature\n", encoding="utf-8"
        )
        self._set_phase(created.task_id, "DONE")
        # Simulate an old coordinator/session that was never registered.
        with self.store.transaction() as conn:
            conn.execute(
                "DELETE FROM development_session_tasks WHERE session_id = ?",
                ("node-legacy-1",),
            )
            conn.execute(
                "DELETE FROM development_sessions WHERE session_id = ?",
                ("node-legacy-1",),
            )
        with self.assertLogs(
            "agentconsistency.node", level=logging.WARNING
        ) as captured:
            actions = self._finalize(task, run)
        self.assertEqual(actions, ["session-accepted"])
        self.assertTrue(
            any("not registered" in item for item in captured.output),
            captured.output,
        )
        self.assertEqual(
            self.local_store.get_task_session(run.run_id)["state"], "ACCEPTED"
        )

    def test_cancelled_task_reports_abandoned(self):
        created, run = self._create("node-cancel-1")
        task, _handle = self._prepare(created, run)
        self._set_phase(created.task_id, "CANCELLED")
        actions = self._finalize(task, run, phase="CANCELLED")
        self.assertEqual(actions, ["session-abandoned"])
        session = self.service.get_development_session(
            "P9", "node-cancel-1", actor="actor:U7"
        )
        self.assertEqual(session["state"], "ACTIVE")
        self.assertEqual(session["latestTaskState"], "ABANDONED")
        self.assertIsNone(session["activeTaskId"])
        self.assertEqual(session["headCommit"], session["baseCommit"])
        self.assertEqual(session["tasks"][0]["state"], "ABANDONED")
        self.assertEqual(session["tasks"][0]["phase"], "CANCELLED")

    def test_dirty_review_reports_needs_sync(self):
        first, first_run = self._create("node-sync-1")
        first_task, first_handle = self._prepare(first, first_run)
        Path(first_handle.working_copy, "one.txt").write_text(
            "one\n", encoding="utf-8"
        )
        self._set_phase(first.task_id, "DONE")
        self.assertEqual(self._finalize(first_task, first_run), ["session-accepted"])
        accepted = self.service.get_development_session(
            "P9", "node-sync-1", actor="actor:U7"
        )

        second, second_run = self._create("node-sync-1")
        second_task, second_handle = self._prepare(second, second_run)
        Path(second_handle.working_copy, "two.txt").write_text(
            "two\n", encoding="utf-8"
        )
        # Dirty the review worktree so accepting task two cannot fast-forward.
        local = self.local_store.get_development_session("node-sync-1")
        (Path(local["review_worktree"]) / "README.md").write_text(
            "dirty\n", encoding="utf-8"
        )
        self._set_phase(second.task_id, "DONE")
        actions = self._finalize(second_task, second_run)
        self.assertEqual(actions, ["session-needs_sync"])
        session = self.service.get_development_session(
            "P9", "node-sync-1", actor="actor:U7"
        )
        self.assertEqual(session["state"], "NEEDS_SYNC")
        self.assertEqual(session["latestTaskId"], second.task_id)
        self.assertEqual(session["latestTaskState"], "NEEDS_SYNC")
        self.assertEqual(session["headCommit"], accepted["headCommit"])
        self.assertEqual(session["baseCommit"], accepted["baseCommit"])
        self.assertEqual(session["taskCount"], 2)
        states = {item["taskId"]: item["state"] for item in session["tasks"]}
        self.assertEqual(
            states,
            {first.task_id: "ACCEPTED", second.task_id: "NEEDS_SYNC"},
        )
        second_link = next(
            item for item in session["tasks"] if item["taskId"] == second.task_id
        )
        self.assertEqual(second_link["baseCommit"], accepted["headCommit"])
        self.assertEqual(second_link["headCommit"], accepted["headCommit"])


class CoordinatorHttpClientSessionReportTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.server = create_server(
            CoordinatorApp(self.service, node_token="session-secret"),
            host="127.0.0.1",
            port=0,
        )
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.created = create_task(
            self.service,
            client_task_id="client-report-task",
            idempotency_key="client-report-key",
            delivery_type="code",
            development_session="client-sess",
        )
        self.run = self.service.claim_command(
            self.created.command_id,
            node_id="N3",
            capability_ref="K1",
        )

    def test_report_method_sends_node_token_and_is_idempotent(self):
        client = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
            node_token="session-secret",
        )
        kwargs = {
            "session_id": "client-sess",
            "task_id": self.created.task_id,
            "run_id": self.run.run_id,
            "branch": "sinan/client-sess",
            "state": "ACCEPTED",
            "base_ref": "HEAD",
            "base_commit": "abc123",
            "head_commit": "def456",
        }
        first = client.report_development_session("N3", **kwargs)
        self.assertEqual(first["sessionId"], "client-sess")
        self.assertEqual(first["state"], "ACTIVE")
        self.assertEqual(first["baseCommit"], "abc123")
        self.assertEqual(first["headCommit"], "def456")
        self.assertEqual(first["tasks"][0]["state"], "ACCEPTED")
        self.assertEqual(first["tasks"][0]["runId"], self.run.run_id)
        replay = client.report_development_session("N3", **kwargs)
        self.assertEqual(replay, first)

        # Missing node token is rejected by the same auth as other node calls.
        anonymous = CoordinatorHttpClient(self.base_url, node_id="N3")
        with self.assertRaises(CoordinatorHttpError) as caught:
            anonymous.report_development_session("N3", **kwargs)
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(caught.exception.code, "NODE_UNAUTHENTICATED")

    def test_report_method_validates_required_arguments(self):
        client = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
            node_token="session-secret",
        )
        with self.assertRaises(ValueError):
            client.report_development_session(
                "N3",
                session_id="",
                task_id=self.created.task_id,
                run_id=self.run.run_id,
                branch="sinan/client-sess",
                state="ACCEPTED",
            )


if __name__ == "__main__":
    unittest.main()
