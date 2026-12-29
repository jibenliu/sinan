"""Deterministic LocalNodeStore concurrency safety tests.

Before read helpers were serialized with the store lock, concurrent heartbeat/
cancel-watcher reads and main-loop writes on the shared check_same_thread=False
sqlite connection produced `sqlite3.InterfaceError: bad parameter or other API
misuse` (and could crash during close-vs-read races).
"""

from __future__ import annotations

import sqlite3
import threading
import time
import unittest

from node.storage.sqlite.store import LocalNodeStore


class LocalNodeStoreConcurrencyTests(unittest.TestCase):
    def test_concurrent_reads_and_writes_are_serialized(self) -> None:
        store = LocalNodeStore(":memory:")
        self.addCleanup(store.close)
        writers = 4
        readers = 4
        writes_per_writer = 150
        reads_per_reader = 400
        errors: list[tuple[str, str]] = []
        barrier = threading.Barrier(writers + readers + 1)

        def writer(index: int) -> None:
            try:
                barrier.wait(timeout=10)
                for iteration in range(writes_per_writer):
                    store.set_current_lease(
                        {
                            "runId": f"r-{index}-{iteration}",
                            "taskId": "task-1",
                            "epoch": "1",
                        }
                    )
                    store.record_event(
                        "StressEvent",
                        {"writer": index, "iteration": iteration},
                        now="2026-12-22T09:00:00Z",
                    )
            except Exception as error:  # pragma: no cover - failure path
                errors.append(("writer", repr(error)))

        def reader(index: int) -> None:
            try:
                barrier.wait(timeout=10)
                for _ in range(reads_per_reader):
                    store.get_current_lease()
                    store.get_last_cursor()
                    store.get_meta("stress-meta")
                    store.pending_commands()
                    store.events()
                    store.get_workspace("run-missing")
                    store.get_approval_binding("run-missing")
                    store.get_thread("run-missing")
            except Exception as error:  # pragma: no cover - failure path
                errors.append(("reader", repr(error)))

        threads = [
            threading.Thread(target=writer, args=(index,))
            for index in range(writers)
        ] + [
            threading.Thread(target=reader, args=(index,))
            for index in range(readers)
        ]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10)
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), "store stress thread did not finish")
        self.assertEqual(errors, [])
        self.assertEqual(len(store.events()), writers * writes_per_writer)
        lease = store.get_current_lease()
        self.assertIn("runId", lease)
        self.assertTrue(str(lease["runId"]).startswith("r-"))

    def test_close_vs_concurrent_reads_never_misuses_connection(self) -> None:
        trials = 5
        readers = 4
        misuse: list[str] = []
        closed_errors = 0
        for trial in range(trials):
            store = LocalNodeStore(":memory:")
            store.set_current_lease(
                {"runId": "run-1", "taskId": "task-1", "epoch": "1"}
            )
            stop = threading.Event()
            read_count = [0]
            trial_misuse: list[str] = []
            trial_closed = [0]

            def reader() -> None:
                try:
                    while not stop.is_set():
                        store.get_current_lease()
                        store.get_last_cursor()
                        store.pending_commands()
                        store.events()
                        read_count[0] += 1
                except sqlite3.ProgrammingError:
                    trial_closed[0] += 1
                except Exception as error:  # pragma: no cover - failure path
                    trial_misuse.append(f"trial={trial} {error!r}")

            threads = [
                threading.Thread(target=reader) for _ in range(readers)
            ]
            for thread in threads:
                thread.start()
            deadline = time.monotonic() + 2
            while read_count[0] < 20 and time.monotonic() < deadline:
                time.sleep(0.001)
            self.assertGreaterEqual(read_count[0], 20)
            store.close()
            for thread in threads:
                thread.join(timeout=5)
                if thread.is_alive():
                    stop.set()
                    thread.join(timeout=2)
            stop.set()
            self.assertFalse(
                any(thread.is_alive() for thread in threads),
                "reader thread did not observe close",
            )
            self.assertGreaterEqual(trial_closed[0], 1)
            closed_errors += trial_closed[0]
            misuse.extend(trial_misuse)

        self.assertEqual(misuse, [])
        self.assertGreaterEqual(closed_errors, trials)
        closed_store = LocalNodeStore(":memory:")
        closed_store.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            closed_store.get_meta("after-close")


if __name__ == "__main__":
    unittest.main()
