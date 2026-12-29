"""Stage 25 follow-up: cancel watcher must not spam D2 pull_commands."""

from __future__ import annotations

import inspect
import threading
import time
import unittest

from node.runner import NodeRunner


class _Store:
    def get_current_lease(self):
        return {"runId": "run-1", "taskId": "task-1", "epoch": 1}

    def pending_commands(self):
        return []

    def get_last_cursor(self):
        return "2"

    def set_meta(self, *_args, **_kwargs):
        return None


class _Coordinator:
    def __init__(self):
        self.pull_calls = 0

    def pull_commands(self, node_id, *, after_cursor="0", wait_seconds=0):
        self.pull_calls += 1
        return {"commands": []}


class CancelWatcherPollingTests(unittest.TestCase):
    def _runner(self, *, remote_interval: float) -> NodeRunner:
        runner = NodeRunner.__new__(NodeRunner)
        runner.node_id = "N3"
        runner.store = _Store()
        runner.coordinator = _Coordinator()
        runner.harness = object()
        runner.cancel_poll_seconds = 0.01
        runner.cancel_remote_poll_seconds = remote_interval
        return runner

    def test_watcher_remote_pulls_are_throttled_and_deduped(self):
        runner = self._runner(remote_interval=0.15)
        stop = threading.Event()
        thread = threading.Thread(target=runner._watch_cancellation, args=(stop,), daemon=True)
        thread.start()
        time.sleep(0.45)
        stop.set()
        thread.join(timeout=3.0)
        self.assertFalse(thread.is_alive())
        # Old behaviour: two remote pulls on every 10ms local tick (~90 calls).
        # New behaviour: one combined pull per remote interval (~3 calls).
        self.assertGreaterEqual(runner.coordinator.pull_calls, 1)
        self.assertLessEqual(runner.coordinator.pull_calls, 8)

    def test_remote_interval_default_is_derived(self):
        parameter = inspect.signature(NodeRunner).parameters["cancel_remote_poll_seconds"]
        self.assertIsNone(parameter.default)
        self.assertIn("cancel_remote_poll_seconds", inspect.getsource(NodeRunner.__init__))


if __name__ == "__main__":
    unittest.main()
