"""Threaded HTTP/SQLite concurrency regressions (task-123)."""

from __future__ import annotations

import copy
import http.client
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.service import TaskService
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import FakeClock, make_service, p2_request
from services.coordinator.tests.test_audit_tooling import (
    _db_snapshot,
    seed_audit_database,
)


def _http(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 15.0,
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        return response.status, data
    finally:
        conn.close()


class ThreadedServerBase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name)
        self.db = self.tmp / "coordinator.sqlite3"
        self.facts = seed_audit_database(self.db)
        self.store = SqliteStore(str(self.db))
        self.addCleanup(self.store.close)
        self.service = TaskService(
            self.store,
            clock=FakeClock(datetime(2026, 12, 1, 0, 30, tzinfo=timezone.utc)),
            enforce_device_scope=False,
        )
        self.app = CoordinatorApp(self.service)
        self.server = create_server(self.app, host="127.0.0.1", port=0)
        self.server.daemon_threads = True
        self.addCleanup(self._stop_server)
        self.port = self.server.server_address[1]
        self.server_thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
        )
        self.server_thread.start()

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=5)

    def get(
        self,
        path: str,
        *,
        actor: str = "actor:U7",
    ) -> tuple[int, bytes]:
        return _http(
            self.port,
            "GET",
            path,
            headers={"X-Actor": actor},
        )


class ThreadedReadConcurrencyTests(ThreadedServerBase):
    def test_parallel_reads_no_500_and_readonly(self):
        paths = (
            "/v1/tasks/task-1",
            "/v1/tasks/task-2",
            "/v1/tasks",
            "/v1/projects/P9/overview",
            "/v1/approvals/approval-1",
            "/v1/projects/P9/nodes",
        )
        before = _db_snapshot(self.db)
        errors: list[str] = []
        error_lock = threading.Lock()
        threads_count = 8
        rounds = 20
        barrier = threading.Barrier(threads_count)

        def reader(worker: int) -> None:
            barrier.wait(timeout=10)
            for round_index in range(rounds):
                for path in paths:
                    try:
                        status, body = self.get(path)
                        if status != 200:
                            with error_lock:
                                errors.append(
                                    f"worker={worker} round={round_index} "
                                    f"path={path} status={status} "
                                    f"body={body[:200]!r}"
                                )
                    except Exception as error:  # noqa: BLE001
                        with error_lock:
                            errors.append(
                                f"worker={worker} round={round_index} "
                                f"path={path} exception={error!r}"
                            )

        threads = [
            threading.Thread(target=reader, args=(index,))
            for index in range(threads_count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
            self.assertFalse(thread.is_alive(), "reader thread hung")
        self.assertEqual(errors, [])
        # Pure reads must not mutate the DB/WAL snapshot.
        self.assertEqual(_db_snapshot(self.db), before)

    def test_long_poll_does_not_block_other_reads(self):
        long_result: dict[str, Any] = {}

        def long_poll() -> None:
            started = time.monotonic()
            status, body = self.get("/v1/nodes/N3/commands?waitSeconds=1")
            long_result.update(
                status=status,
                body=body,
                elapsed=time.monotonic() - started,
            )

        thread = threading.Thread(target=long_poll)
        thread.start()
        time.sleep(0.15)
        started = time.monotonic()
        status, _ = self.get("/v1/tasks")
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertLess(
            elapsed,
            0.8,
            "normal read was blocked by long-poll wait",
        )
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive(), "long-poll thread hung")
        self.assertEqual(long_result.get("status"), 200)
        self.assertGreaterEqual(long_result["elapsed"], 0.7)
        self.assertLess(long_result["elapsed"], 5.0)


class ThreadedWriteConcurrencyTests(ThreadedServerBase):
    def test_parallel_task_create_reads_and_decision(self):
        errors: list[str] = []
        error_lock = threading.Lock()
        created_ids: list[str] = []
        created_lock = threading.Lock()
        writer_threads = 3
        tasks_per_writer = 8
        reader_threads = 3
        reader_rounds = 25
        write_barrier = threading.Barrier(writer_threads + reader_threads)

        def writer(worker: int) -> None:
            write_barrier.wait(timeout=10)
            for index in range(tasks_per_writer):
                body = copy.deepcopy(p2_request())
                body["clientTaskId"] = f"conc-{worker}-{index}"
                try:
                    status, response = _http(
                        self.port,
                        "POST",
                        "/v1/tasks",
                        headers={
                            "X-Actor": "actor:U7",
                            "Idempotency-Key": f"conc-create-{worker}-{index}",
                            "Content-Type": "application/json",
                        },
                        body=json.dumps(body).encode("utf-8"),
                    )
                    if status != 201:
                        with error_lock:
                            errors.append(
                                f"writer={worker} index={index} "
                                f"status={status} body={response[:200]!r}"
                            )
                        continue
                    payload = json.loads(response)
                    with created_lock:
                        created_ids.append(payload["taskId"])
                except Exception as error:  # noqa: BLE001
                    with error_lock:
                        errors.append(
                            f"writer={worker} index={index} exc={error!r}"
                        )

        def reader(worker: int) -> None:
            write_barrier.wait(timeout=10)
            for round_index in range(reader_rounds):
                for path in (
                    "/v1/tasks",
                    "/v1/projects/P9/overview",
                    "/v1/tasks/task-1",
                    "/v1/projects/P9/nodes",
                ):
                    try:
                        status, response = self.get(path)
                        if status != 200:
                            with error_lock:
                                errors.append(
                                    f"reader={worker} round={round_index} "
                                    f"path={path} status={status} "
                                    f"body={response[:200]!r}"
                                )
                    except Exception as error:  # noqa: BLE001
                        with error_lock:
                            errors.append(
                                f"reader={worker} round={round_index} "
                                f"path={path} exc={error!r}"
                            )

        threads = [
            threading.Thread(target=writer, args=(index,))
            for index in range(writer_threads)
        ] + [
            threading.Thread(target=reader, args=(index,))
            for index in range(reader_threads)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
            self.assertFalse(thread.is_alive(), "writer/reader thread hung")
        self.assertEqual(errors, [])
        self.assertEqual(
            len(created_ids),
            writer_threads * tasks_per_writer,
        )

        # Concurrently decide the same PENDING FINAL approval: exactly one
        # decision wins; all other attempts are clean 409 conflicts (no 500s).
        status, task_body = self.get("/v1/tasks/task-1")
        self.assertEqual(status, 200)
        task = json.loads(task_body)
        status, approval_body = self.get("/v1/approvals/approval-2")
        self.assertEqual(status, 200)
        approval = json.loads(approval_body)
        self.assertEqual(approval["state"], "PENDING")
        decision_statuses: list[int] = []
        decision_lock = threading.Lock()
        decision_barrier = threading.Barrier(4)
        decision_errors: list[str] = []

        def decide(index: int) -> None:
            decision_barrier.wait(timeout=10)
            body = {
                "choice": "ACCEPT",
                "expectedTaskRev": task["rev"],
                "expectedApprovalRev": approval["approvalRev"],
                "boundDigest": approval["boundDigest"],
                "reason": f"concurrent decision {index}",
            }
            try:
                status, response = _http(
                    self.port,
                    "POST",
                    f"/v1/approvals/{approval['approvalId']}/decisions",
                    headers={
                        "X-Actor": "actor:U7",
                        "Idempotency-Key": f"conc-decision-{index}",
                        "Content-Type": "application/json",
                    },
                    body=json.dumps(body).encode("utf-8"),
                )
            except Exception as error:  # noqa: BLE001
                with decision_lock:
                    decision_errors.append(repr(error))
                return
            with decision_lock:
                decision_statuses.append(status)
                if status not in {200, 409}:
                    decision_errors.append(
                        f"status={status} body={response[:200]!r}"
                    )

        decision_threads = [
            threading.Thread(target=decide, args=(index,))
            for index in range(4)
        ]
        for thread in decision_threads:
            thread.start()
        for thread in decision_threads:
            thread.join(timeout=30)
        self.assertEqual(decision_errors, [])
        self.assertEqual(decision_statuses.count(200), 1, decision_statuses)
        self.assertEqual(decision_statuses.count(409), 3, decision_statuses)
        status, task_body = self.get("/v1/tasks/task-1")
        self.assertEqual(status, 200)
        task = json.loads(task_body)
        self.assertEqual(task["phase"], "DONE")
        # All created tasks are visible in the list.
        status, list_body = self.get("/v1/tasks?limit=100")
        self.assertEqual(status, 200)
        listed = {item["taskId"] for item in json.loads(list_body)["items"]}
        self.assertTrue(set(created_ids).issubset(listed))


class MemoryStoreConcurrencyTests(unittest.TestCase):
    def test_memory_store_parallel_reads_safe(self):
        store, service, _ = make_service(enforce_device_scope=False)
        self.addCleanup(store.close)
        app = CoordinatorApp(service)
        body = copy.deepcopy(p2_request())
        body["clientTaskId"] = "memory-conc"
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {
                "X-Actor": "actor:U7",
                "Idempotency-Key": "memory-conc-create",
            },
            json.dumps(body).encode(),
        )
        self.assertEqual(status, 201, created)
        task_id = created["taskId"]
        errors: list[str] = []
        error_lock = threading.Lock()
        barrier = threading.Barrier(8)

        def reader(worker: int) -> None:
            barrier.wait(timeout=10)
            for _ in range(10):
                for path in (
                    f"/v1/tasks/{task_id}",
                    "/v1/tasks",
                    "/v1/projects/P9/overview",
                    "/v1/projects/P9/nodes",
                ):
                    try:
                        status, payload = app.handle(
                            "GET",
                            path,
                            {"X-Actor": "actor:U7"},
                            b"",
                        )
                        if status != 200:
                            with error_lock:
                                errors.append(
                                    f"worker={worker} path={path} "
                                    f"status={status} payload={payload}"
                                )
                    except Exception as error:  # noqa: BLE001
                        with error_lock:
                            errors.append(
                                f"worker={worker} path={path} exc={error!r}"
                            )

        threads = [
            threading.Thread(target=reader, args=(index,))
            for index in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
