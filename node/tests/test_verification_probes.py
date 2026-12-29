import csv
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from node.core.application.verifier import AssertionSpec
from node.verification.probes import _qualify, run_probes
from node.verification.probes.actions import (
    compare_snapshot, http_get, parse_csv, parse_test_report, run_project_test, run_static,
)
from node.verification.probes.driver import ROOT, config_for
from node.verification.probes.observe import compare_versions, observe
from node.workspace import LocalWorkspaceManager
from services.coordinator.acceptance.boundary import BoundaryError

SPEC = ROOT / "contracts/acceptance/v1"


def read(path):
    return json.loads((SPEC / path).read_text("utf-8"))


class LocalActions(unittest.TestCase):
    def test_static_manifest_protection_and_json(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            repo = path / "repo"
            repo.mkdir()
            (repo / "data.json").write_text('{"n":1}', encoding="utf-8")
            manager = LocalWorkspaceManager(path / "work")
            workspace = manager.prepare(str(repo))
            (Path(workspace.working_copy) / "data.json").write_text('{"n":2}', encoding="utf-8")
            result = run_static(manager, workspace, [
                AssertionSpec("exists", "file_exists", "data.json"),
                AssertionSpec("json", "json_equals", "data.json", 2, {"pointer": "/n"}),
                AssertionSpec("scope", "path_scope", expected=["public/"]),
                AssertionSpec("protected", "no_path_changes", expected=["data.json"]),
            ])
            self.assertEqual(result.failing_assertion_ids, ["scope", "protected"])
            self.assertFalse(result.has_unknown)
            with self.assertRaises(ValueError):
                run_static(manager, workspace, [AssertionSpec("escape", "file_contains", "../x")])

    def test_locked_command_and_incomplete_reports(self):
        rows = [["A", "B"], ["C", "D"]]
        self.assertEqual(run_project_test(rows, rows)["status"], "PASS")
        failure = run_project_test([["A", "B"], ["B", "D"]], rows)
        self.assertEqual((failure["status"], failure["exitCode"]), ("FAIL", 1))
        self.assertEqual(failure["failures"], ["test_visible_pages"])
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("test", 1)):
            self.assertEqual(run_project_test(rows, rows)["status"], "UNKNOWN")
        for body in (b"", b"invalid", b"{}", b'{"cases":[],"warnings":[]}',
                     b'{"cases":[{"id":"other","status":"PASS"}],"warnings":[]}'):
            self.assertEqual(parse_test_report(body, 0)["status"], "UNKNOWN")
        skipped = parse_test_report(
            b'{"cases":[{"id":"test_visible_pages","status":"SKIP"}],"warnings":["ResourceWarning"]}', 0)
        self.assertEqual(skipped["status"], "UNKNOWN")
        self.assertEqual(skipped["skipped"], ["test_visible_pages"])
        self.assertEqual(skipped["warnings"], ["ResourceWarning"])

    def test_zero_and_skipped_case_control_commands(self):
        with tempfile.TemporaryDirectory() as root:
            script = ROOT / "node/verification/probes/project_case.py"
            for arg in ("--zero", "--skip"):
                proc = subprocess.run(
                    [sys.executable, "-I", "-B", str(script), arg], cwd=root,
                    input=b"{}", capture_output=True, timeout=5, env={"HOME": root, "TMPDIR": root},
                )
                self.assertEqual(proc.returncode, 0)
                report = parse_test_report(proc.stdout, proc.returncode)
                self.assertEqual(report["status"], "UNKNOWN")
                self.assertEqual(report["skipped"], ["test_visible_pages"] if arg == "--skip" else [])

    def test_csv_schema_and_multiset(self):
        self.assertEqual(parse_csv(b'id\r\n"X"\r\nX\r\n'), ["X", "X"])
        self.assertEqual(parse_csv(b"id\n"), [])
        for raw in [b"bad\nX", b"id\nA,B", b"id\n=BAD", b'id\n"X', b"z" * 65537]:
            with self.assertRaises((ValueError, csv.Error)):
                parse_csv(raw)

    def test_snapshot_refresh_and_http_boundaries(self):
        class App(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/snapshot":
                    self.server.snapshot = self.server.rows.copy()
                    self.server.rows.append("E")
                    ids = self.server.snapshot[:2]
                elif self.path == "/snapshot/2":
                    ids = (self.server.rows if self.server.drift else self.server.snapshot)[2:]
                else:
                    ids = self.server.rows
                self.send_response(self.server.code)
                self.end_headers()
                self.wfile.write(json.dumps(ids).encode())

        initial = ["A", "B", "C", "D"]
        with HTTPServer(("127.0.0.1", 0), App) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                server.code = 200
                for drift, expected in [(False, "PASS"), (True, "FAIL")]:
                    server.rows, server.drift = initial.copy(), drift
                    result = compare_snapshot(server, initial, "E")
                    self.assertEqual(result["status"], expected)
                    self.assertEqual(result["evidence"][-1]["responseBody"], [*initial, "E"])
                server.code = 503
                self.assertEqual(http_get(server, "/refresh")["status"], "FAIL")
                with self.assertRaises(ValueError):
                    http_get(server, "/not-registered")
            finally:
                server.shutdown()
                thread.join(timeout=2)
        self.assertEqual(http_get(server, "/refresh")["status"], "UNKNOWN")


class ProbeBoundaries(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = read("catalog.json")
        self.sample = read("samples/wheel.json")
        self.pointer = self.sample["contract"]["criteria"][1]["checks"][0]

    def test_missing_driver_stays_unknown_without_http_substitution(self):
        with patch("subprocess.run") as run:
            for name, count in [("wheel", 6), ("pagination", 2), ("paid-export", 1)]:
                result = run_probes(read(f"samples/{name}.json"), self.catalog, None, None,
                                    output_dir=self.root / name, attempt_id="a", browser=False)
                self.assertEqual(len(result["checks"]), count)
                self.assertEqual(result["methodTrace"], [])
                for item in result["checks"]:
                    self.assertEqual((item["status"], item["reasonCode"]), ("UNKNOWN", "BROWSER_UNAVAILABLE"))
            run.assert_not_called()

    def test_unregistered_input_does_not_start_a_process(self):
        self.sample["methodProposal"]["steps"][1]["command"] = "unregistered"
        with patch("subprocess.run") as run, self.assertRaises(BoundaryError):
            run_probes(self.sample, self.catalog, None, None, output_dir=self.root, attempt_id="a")
        run.assert_not_called()
        fixture = self.root / "fixture.json"
        fixture.write_text('{"command":"unregistered"}', encoding="utf-8")
        self.assertIsNone(config_for(self.root))
        other = self.root / "other"
        other.mkdir()
        (other / "fixture.json").symlink_to(fixture)
        self.assertIsNone(config_for(other))
        self.assertIsNone(config_for(None))

    def test_self_check_rejects_wrong_failure_and_timeout(self):
        case = {"check": self.pointer, "fixture": self.catalog["fixtures"]["wheel@1"], "job": {}}
        good = self.pointer_result(210)
        for fault in (good, {"reason": "APP_ERROR"}, {"reason": "DRIVER_TIMEOUT"}):
            with patch("node.verification.probes.execute", return_value=[good, fault]):
                detail = _qualify([case], self.root, True)["wheel.pointer.agrees"]
            self.assertEqual(detail["positive"]["status"], "PASS")
            self.assertFalse(detail["qualified"])

    @staticmethod
    def pointer_result(rotation):
        geometry = {"rotationDeg": rotation, "pointerDeg": 0,
                    "sectors": [[0, 120, "星星"], [120, 240, "月亮"], [240, 360, "太阳"]]}
        return {"trace": [{"evidence": {"geometry": geometry, "resultText": "月亮", "screenshot": "frame"}}]}

    def test_boundaries_wrap_and_missing_geometry(self):
        for angle, status in [(240, "UNKNOWN"), (240.1, "UNKNOWN"), (239.4, "PASS"),
                              (-150, "PASS"), (360.1, "UNKNOWN"), (90, "FAIL")]:
            result = observe(self.pointer, self.catalog["fixtures"]["wheel@1"], self.pointer_result(angle))
            self.assertEqual(result["status"], status)
        trace = self.pointer_result(210)
        trace["trace"][0]["evidence"]["geometry"]["pointerDeg"] = 359.99999
        self.assertEqual(observe(self.pointer, self.catalog["fixtures"]["wheel@1"], trace)["status"], "PASS")
        self.assertEqual(observe(self.pointer, {}, {"trace": []})["reasonCode"], "MISSING_EVIDENCE")

    def test_other_baseline_failure_does_not_establish_fix(self):
        fixture = self.catalog["fixtures"]["list@1"]
        other = {"status": "FAIL", "reasonCode": "ORDER_MISMATCH", "value": [["A", "B"], ["A", "D"]]}
        after = {"status": "PASS", "reasonCode": "MATCH"}
        for objective in ("BUGFIX", "PRESERVE"):
            self.assertEqual(compare_versions(objective, fixture, other, after)["status"], "UNKNOWN")
            self.assertEqual(compare_versions(objective, fixture, other, other)["status"], "FAIL")
        self.assertTrue(compare_versions("FEATURE", fixture, after, after)["alreadyPresent"])
