"""Runs the Node DOM behaviour harness against real target HTTP servers."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import platform_app
from tests.support import BAD_PROXY_ENV, ROOT, RunningServer, trusted_fixture
from tools import scenario


class UiBehaviorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        work = Path(cls.temporary.name)
        fixture = trusted_fixture()
        golden_db = work / "golden.sqlite3"
        pagination_db = work / "pagination.sqlite3"
        old_db = work / "old-data.sqlite3"
        scenario.seed_golden_fixture(golden_db, fixture)
        scenario.seed_pagination_fixture(pagination_db, fixture)
        scenario.seed_old_data_fixture(old_db)
        # Match the observation protocol: append F7 n=15 to the pagination DB.
        from ac import engine

        engine.append_event(
            pagination_db,
            "F7",
            15,
            "assistant",
            "后续补充事件",
        )
        cls.servers = []
        cls.urls = {}
        for name, db_path in (
            ("golden", golden_db),
            ("pagination", pagination_db),
            ("old", old_db),
        ):
            server = platform_app.create_server(db_path, port=0)
            running = RunningServer(server).start()
            cls.servers.append(running)
            cls.urls[name] = running.base_url

    @classmethod
    def tearDownClass(cls) -> None:
        for running in cls.servers:
            running.stop()
        cls.temporary.cleanup()

    def _node_command(self, node: str, *, extra_node_args: list[str] | None = None):
        harness = ROOT / "tests" / "ui_behavior.cjs"
        return [
            node,
            *(extra_node_args or []),
            str(harness),
            "--root",
            str(ROOT),
            "--golden",
            self.urls["golden"],
            "--pagination",
            self.urls["pagination"],
            "--old",
            self.urls["old"],
        ]

    def _run_harness(self, command, *, env=None):
        return subprocess.run(
            command,
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )

    def _assert_harness_report(self, completed) -> dict:
        self.assertEqual(
            completed.returncode,
            0,
            f"UI harness failed:\nstdout={completed.stdout[-4000:]}\nstderr={completed.stderr[-4000:]}",
        )
        report = json.loads(completed.stdout)
        self.assertTrue(report["ok"], report.get("errors"))
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["labels"]["unknownTime"], "UNKNOWN")
        self.assertEqual(report["labels"]["unknownTool"], "UNKNOWN")
        self.assertEqual(report["labels"]["emptyTaskState"], "EMPTY")
        self.assertEqual(report["labels"]["relativeTimes"], ["+0ms", "+1500ms"])
        self.assertTrue(report["ui"]["narrowScreenUsable"])
        self.assertTrue(report["ui"]["detailNavigationUsable"])
        self.assertTrue(report["ui"]["filterAndEmptyStateUsable"])
        self.assertTrue(report["checks"])
        self.assertTrue(all(report["checks"].values()), report["checks"])
        self.assertEqual(
            set(report["requests"]["byMethod"].keys()),
            {"GET"},
            "the UI must only issue read requests",
        )
        self.assertGreater(report["requests"]["total"], 10)
        return report

    def test_node_dom_harness_passes_all_ui_checks(self) -> None:
        node = shutil.which("node")
        self.assertIsNotNone(node, "Node.js is required for the T42 UI harness")
        completed = self._run_harness(self._node_command(node))
        self._assert_harness_report(completed)

    def test_node_dom_harness_works_with_bad_proxy_environment(self) -> None:
        node = shutil.which("node")
        self.assertIsNotNone(node, "Node.js is required for the T42 UI harness")
        environment = dict(os.environ)
        environment.update(BAD_PROXY_ENV)
        environment.pop("NODE_OPTIONS", None)
        # Node's global fetch honors env proxies under --use-env-proxy; the
        # harness uses direct node:http/https requests so the local target is
        # still reachable. Skip the flag on older Node builds that lack it.
        help_text = subprocess.run(
            [node, "--help"],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
        extra = ["--use-env-proxy"] if "--use-env-proxy" in help_text else []
        completed = self._run_harness(
            self._node_command(node, extra_node_args=extra),
            env=environment,
        )
        self._assert_harness_report(completed)

    def test_ui_is_self_contained_and_has_no_write_calls(self) -> None:
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('name="viewport"', html)
        self.assertNotIn("<script src=", html)
        self.assertNotIn("<link", html)
        script = re.search(r"<script>([\s\S]*?)</script>", html)
        self.assertIsNotNone(script)
        body = script.group(1)
        self.assertNotIn("method:", body)
        self.assertNotIn("POST", body)
        self.assertIn("fetch(", body)
        self.assertIn("UNKNOWN", body)


if __name__ == "__main__":
    unittest.main()
