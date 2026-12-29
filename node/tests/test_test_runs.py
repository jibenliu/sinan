"""W0/W1 local test execution for tests_pass / tests_fixed / tests_preserve."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.verifier import AssertionSpec, DeterministicVerifier
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.runner import NodeRunner, build_parser
from node.storage.sqlite.store import LocalNodeStore
from node.test_runs import TestConfigError, TestSuiteRunner, parse_test_runner_config
from node.workspace import LocalWorkspaceManager
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)

CALC_BUGGY = """def add(a, b):
    if a > 0 and b > 0:
        return a - b
    return a + b
"""
CALC_FIXED = """def add(a, b):
    return a + b
"""
CALC_REGRESSION = """def add(a, b):
    if a == 0:
        return 0
    return a + b
"""
CASES = """from src.calc import add

CASES = {
    "tests.test_calc.CalcTests.test_add": lambda: add(2, 3) == 5,
    "tests.test_calc.CalcTests.test_negative": lambda: add(-2, -1) == -3,
    "tests.test_calc.CalcTests.test_identity": lambda: add(0, 5) == 5,
}
"""
RUN_JSON = """import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.cases import CASES

cases = []
for name, check in CASES.items():
    try:
        ok = bool(check())
    except Exception:
        ok = False
    cases.append({"id": name, "status": "PASS" if ok else "FAIL"})
print(json.dumps({"cases": cases}))
sys.exit(0 if all(case["status"] == "PASS" for case in cases) else 1)
"""
RUN_JUNIT = """import sys
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.cases import CASES

rows = []
failed = False
for name, check in CASES.items():
    try:
        ok = bool(check())
    except Exception:
        ok = False
    classname, testname = name.rsplit(".", 1)
    body = "" if ok else "<failure message='expected pass'/>"
    failed = failed or not ok
    rows.append(
        f"<testcase classname='{escape(classname)}' name='{escape(testname)}'>{body}</testcase>"
    )
Path(sys.argv[1]).write_text(
    "<testsuite name='calc'>" + "".join(rows) + "</testsuite>", encoding="utf-8"
)
sys.exit(1 if failed else 0)
"""
RUN_TOUCH = """import json
import sys
from pathlib import Path

Path("touched-by-tests.txt").write_text("temporary", encoding="utf-8")
print(json.dumps({"cases": [{"id": "tests.test_calc.CalcTests.test_add", "status": "PASS"}]}))
"""
LOCAL_RUNNER = """import json
print(json.dumps({"cases": [{"id": "local.test.extra", "status": "PASS"}]}))
"""


def _write_project(root: Path, calc: str) -> None:
    (root / "src").mkdir(parents=True)
    (root / "src" / "calc.py").write_text(calc, encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "cases.py").write_text(CASES, encoding="utf-8")
    (root / "tests" / "run_tests.py").write_text(RUN_JSON, encoding="utf-8")
    (root / "tests" / "run_junit.py").write_text(RUN_JUNIT, encoding="utf-8")
    (root / "tests" / "run_touch.py").write_text(RUN_TOUCH, encoding="utf-8")


def _suite(
    *,
    report: str = "json",
    command: list[str] | None = None,
    timeout: int = 30,
    test_paths: list[str] | None = None,
    test_source_dir: str | None = None,
) -> dict:
    if command is None:
        script = "tests/run_junit.py" if report == "junit" else "tests/run_tests.py"
        command = [sys.executable, script]
        if report == "junit":
            command.append("{report}")
    suite = {
        "command": command,
        "cwd": ".",
        "timeoutSeconds": timeout,
        "report": report,
        "testPaths": test_paths or ["tests/"],
    }
    if test_source_dir is not None:
        suite["testSourceDir"] = test_source_dir
    return {"suites": {"unit": suite}}


class TestRunnerConfigTests(unittest.TestCase):
    def test_valid_and_invalid_config(self):
        config = parse_test_runner_config(_suite())
        self.assertEqual(config["unit"].report, "json")
        bad_values = [
            {},
            {"suites": {}},
            {"suites": {"unit": {"command": []}}},
            {"suites": {"unit": {"command": ["python"], "testPaths": []}}},
            {"suites": {"unit": {"command": ["python"], "testPaths": ["../x"]}}},
            {"suites": {"unit": {"command": ["python"], "testPaths": ["tests/"], "report": "xml"}}},
            {"suites": {"unit": {"command": ["python"], "testPaths": ["tests/"], "timeoutSeconds": True}}},
            {"suites": {"unit": {"command": ["python"], "testPaths": ["tests/"], "extra": 1}}},
            {"suites": {"bad name": {"command": ["python"], "testPaths": ["tests/"]}}},
            {"suites": {"unit": {"command": ["python"], "testPaths": ["tests/"], "testSourceDir": "relative"}}},
            {"other": {}},
        ]
        for document in bad_values:
            with self.subTest(document=document):
                with self.assertRaises(TestConfigError):
                    parse_test_runner_config(document)

    def test_from_path_rejects_bad_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "tests.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(TestConfigError):
                TestSuiteRunner.from_path(path)

    def test_cli_accepts_registered_test_runners_path(self):
        args = build_parser().parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--harness",
                "codex",
                "--test-runners",
                "runners.json",
            ]
        )
        self.assertEqual(args.test_runners, "runners.json")


class TestSuiteRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        _write_project(self.repo, CALC_BUGGY)
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.handle = self.manager.prepare(str(self.repo))
        self.work = Path(self.handle.working_copy)

    def _verify(self, specs, *, config=None):
        runner = TestSuiteRunner.from_config(config or _suite())
        verifier = DeterministicVerifier(self.manager, test_runner=runner)
        return verifier.verify(self.handle, specs)

    def _spec(self, assertion_id, kind, expected, suite="unit", scopes=None):
        return AssertionSpec(
            assertion_id,
            kind,
            expected=expected,
            parameters={"suite": suite, "scopePaths": scopes or ["src/"]},
        )

    def _write_candidate(self, calc: str) -> None:
        (self.work / "src" / "calc.py").write_text(calc, encoding="utf-8")

    def test_tests_fixed_and_preserve_after_candidate_fix(self):
        self._write_candidate(CALC_FIXED)
        report = self._verify([
            self._spec("AC01", "tests_fixed", ["tests.test_calc.CalcTests.test_add"]),
            self._spec(
                "AC02",
                "tests_preserve",
                [
                    "tests.test_calc.CalcTests.test_negative",
                    "tests.test_calc.CalcTests.test_identity",
                ],
            ),
            self._spec(
                "AC03",
                "tests_pass",
                ["tests.test_calc.CalcTests.test_add", "tests.test_calc.CalcTests.test_identity"],
            ),
        ])
        self.assertTrue(report.all_pass, report.to_dict())
        self.assertFalse(report.has_unknown)
        results = {row["assertionId"]: row for row in report.assertion_results}
        self.assertEqual(results["AC01"]["status"], "PASS")
        self.assertEqual(results["AC01"]["actual"]["baseline"]["cases"]["tests.test_calc.CalcTests.test_add"], "FAIL")
        self.assertEqual(results["AC01"]["actual"]["candidate"]["cases"]["tests.test_calc.CalcTests.test_add"], "PASS")
        self.assertTrue(results["AC01"]["actual"]["baselineEstablished"])
        self.assertEqual(results["AC02"]["status"], "PASS")
        self.assertEqual(results["AC03"]["status"], "PASS")

    def test_tests_fixed_fails_before_fix(self):
        report = self._verify([
            self._spec("AC01", "tests_fixed", ["tests.test_calc.CalcTests.test_add"]),
        ])
        self.assertEqual(report.assertion_results[0]["status"], "FAIL")
        self.assertEqual(report.assertion_results[0]["actual"]["reasonCode"], "FIX_NOT_VERIFIED")

    def test_tests_preserve_detects_regression(self):
        self._write_candidate(CALC_REGRESSION)
        report = self._verify([
            self._spec(
                "AC01",
                "tests_preserve",
                ["tests.test_calc.CalcTests.test_identity"],
            ),
        ])
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["actual"]["reasonCode"], "REGRESSION")
        self.assertTrue(row["actual"]["baselineEstablished"])

    def test_tests_preserve_can_include_all_baseline_passing_cases(self):
        self._write_candidate(CALC_FIXED)
        report = self._verify(
            [
                AssertionSpec(
                    "AC01",
                    "tests_preserve",
                    expected=[],
                    parameters={
                        "suite": "unit",
                        "scopePaths": ["src/"],
                        "includeAllBaselinePassing": True,
                    },
                )
            ]
        )
        self.assertTrue(report.all_pass, report.to_dict())
        row = report.assertion_results[0]
        self.assertEqual(
            sorted(row["expected"]),
            [
                "tests.test_calc.CalcTests.test_identity",
                "tests.test_calc.CalcTests.test_negative",
            ],
        )
        self.assertEqual(
            row["actual"]["evidence"]["observedCases"]["baseline"][
                "tests.test_calc.CalcTests.test_add"
            ],
            "FAIL",
        )
        self.assertEqual(
            row["actual"]["evidence"]["observedCases"]["candidate"][
                "tests.test_calc.CalcTests.test_add"
            ],
            "PASS",
        )

    def test_tests_preserve_all_baseline_passing_detects_regression(self):
        self._write_candidate(CALC_REGRESSION)
        report = self._verify(
            [
                AssertionSpec(
                    "AC01",
                    "tests_preserve",
                    expected=[],
                    parameters={
                        "suite": "unit",
                        "scopePaths": ["src/"],
                        "includeAllBaselinePassing": True,
                    },
                )
            ]
        )
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["actual"]["reasonCode"], "REGRESSION")

    def test_include_all_baseline_passing_rejects_non_preserve(self):
        self._write_candidate(CALC_FIXED)
        report = self._verify(
            [
                AssertionSpec(
                    "AC01",
                    "tests_fixed",
                    expected=["tests.test_calc.CalcTests.test_add"],
                    parameters={
                        "suite": "unit",
                        "scopePaths": ["src/"],
                        "includeAllBaselinePassing": True,
                    },
                )
            ]
        )
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "UNKNOWN")
        self.assertEqual(row["actual"]["reasonCode"], "INVALID_TEST_PARAMETERS")

    def test_test_evidence_includes_command_and_observed_cases(self):
        self._write_candidate(CALC_FIXED)
        report = self._verify(
            [self._spec("AC01", "tests_pass", ["tests.test_calc.CalcTests.test_add"])]
        )
        actual = report.assertion_results[0]["actual"]
        evidence = actual["evidence"]
        self.assertEqual(evidence["reportFormat"], "json")
        self.assertIn("run_tests.py", " ".join(evidence["command"]))
        self.assertEqual(evidence["cwd"], ".")
        self.assertEqual(evidence["timeoutSeconds"], 30)
        self.assertEqual(evidence["testPaths"], ["tests/"])
        self.assertEqual(
            set(evidence["observedCases"]["candidate"]),
            {
                "tests.test_calc.CalcTests.test_add",
                "tests.test_calc.CalcTests.test_negative",
                "tests.test_calc.CalcTests.test_identity",
            },
        )
        self.assertTrue(
            actual["candidate"]["reportDigest"].startswith("sha256:")
        )

    def test_tests_fixed_is_not_established_when_baseline_passes(self):
        self._write_candidate(CALC_FIXED)
        report = self._verify([
            self._spec(
                "AC01",
                "tests_fixed",
                ["tests.test_calc.CalcTests.test_identity"],
            ),
        ])
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "UNKNOWN")
        self.assertEqual(row["actual"]["reasonCode"], "BASELINE_NOT_ESTABLISHED")
        self.assertFalse(row["actual"]["baselineEstablished"])

    def test_tests_preserve_is_not_established_when_baseline_fails(self):
        self._write_candidate(CALC_FIXED)
        report = self._verify([
            self._spec("AC01", "tests_preserve", ["tests.test_calc.CalcTests.test_add"]),
        ])
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "UNKNOWN")
        self.assertEqual(row["actual"]["reasonCode"], "BASELINE_NOT_ESTABLISHED")

    def test_missing_expected_case_is_a_failure(self):
        self._write_candidate(CALC_FIXED)
        report = self._verify([
            self._spec("AC01", "tests_pass", ["tests.test_calc.CalcTests.does_not_exist"]),
        ])
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["actual"]["missing"]["candidate"], ["tests.test_calc.CalcTests.does_not_exist"])
        self.assertEqual(row["actual"]["candidate"]["cases"]["tests.test_calc.CalcTests.does_not_exist"], "MISSING")

    def test_candidate_test_edits_do_not_change_executed_tests(self):
        # Candidate leaves the bug in place but rewrites its tests to always pass.
        self._write_candidate(CALC_BUGGY)
        (self.work / "tests" / "cases.py").write_text(
            "CASES = {'tests.test_calc.CalcTests.test_add': lambda: True}\n",
            encoding="utf-8",
        )
        report = self._verify([
            self._spec("AC01", "tests_fixed", ["tests.test_calc.CalcTests.test_add"]),
        ])
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["actual"]["candidate"]["cases"]["tests.test_calc.CalcTests.test_add"], "FAIL")

    def test_candidate_test_edits_cannot_hide_a_good_fix(self):
        self._write_candidate(CALC_FIXED)
        (self.work / "tests" / "cases.py").write_text(
            "CASES = {'tests.test_calc.CalcTests.test_add': lambda: False}\n",
            encoding="utf-8",
        )
        report = self._verify([
            self._spec("AC01", "tests_fixed", ["tests.test_calc.CalcTests.test_add"]),
        ])
        self.assertEqual(report.assertion_results[0]["status"], "PASS")

    def test_tests_do_not_modify_the_candidate_workspace(self):
        self._write_candidate(CALC_FIXED)
        before = self.manager.snapshot(self.handle)["files"]
        report = self._verify([
            self._spec("AC01", "tests_pass", ["tests.test_calc.CalcTests.test_add"]),
        ], config=_suite(command=[sys.executable, "tests/run_touch.py"]))
        self.assertEqual(report.assertion_results[0]["status"], "PASS")
        after = self.manager.snapshot(self.handle)["files"]
        self.assertEqual(before, after)
        self.assertFalse((self.work / "touched-by-tests.txt").exists())

    def test_junit_report(self):
        self._write_candidate(CALC_FIXED)
        config = _suite(report="junit")
        report = self._verify([
            self._spec("AC01", "tests_fixed", ["tests.test_calc.CalcTests.test_add"]),
            self._spec("AC02", "tests_preserve", ["tests.test_calc.CalcTests.test_negative"]),
        ], config=config)
        self.assertTrue(report.all_pass, report.to_dict())
        self.assertIn("tests.test_calc.CalcTests.test_add", report.assertion_results[0]["actual"]["candidate"]["cases"])

    def test_local_test_source_directory_is_overlaid_on_both_snapshots(self):
        local = self.root / "local-tests"
        (local / "tests").mkdir(parents=True)
        (local / "tests" / "run_local.py").write_text(LOCAL_RUNNER, encoding="utf-8")
        config = _suite(
            command=[sys.executable, "tests/run_local.py"],
            test_paths=["tests/"],
            test_source_dir=str(local),
        )
        report = self._verify(
            [self._spec("AC01", "tests_pass", ["local.test.extra"])],
            config=config,
        )
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "PASS", row)
        self.assertEqual(row["actual"]["testSource"], "local")

    def test_timeout_is_unknown(self):
        config = _suite(
            command=[sys.executable, "-c", "import time; time.sleep(5)"],
            timeout=1,
        )
        report = self._verify(
            [self._spec("AC01", "tests_pass", ["tests.test_calc.CalcTests.test_add"])],
            config=config,
        )
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "UNKNOWN")
        self.assertEqual(row["actual"]["candidate"]["reasonCode"], "TEST_TIMEOUT")

    def test_runner_not_configured_is_unknown(self):
        self._write_candidate(CALC_FIXED)
        verifier = DeterministicVerifier(self.manager)
        report = verifier.verify(
            self.handle,
            [self._spec("AC01", "tests_pass", ["tests.test_calc.CalcTests.test_add"])],
        )
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "UNKNOWN")
        self.assertEqual(row["actual"]["reasonCode"], "TEST_RUNNER_NOT_CONFIGURED")

    def test_unknown_suite_is_unknown(self):
        self._write_candidate(CALC_FIXED)
        report = self._verify([
            self._spec("AC01", "tests_pass", ["tests.test_calc.CalcTests.test_add"], suite="missing"),
        ])
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "UNKNOWN")
        self.assertEqual(row["actual"]["reasonCode"], "TEST_SUITE_NOT_CONFIGURED")

    def test_baseline_source_change_is_rejected(self):
        self._write_candidate(CALC_FIXED)
        (self.repo / "src" / "calc.py").write_text(CALC_BUGGY + "# drift\n", encoding="utf-8")
        report = self._verify([
            self._spec("AC01", "tests_pass", ["tests.test_calc.CalcTests.test_add"]),
        ])
        row = report.assertion_results[0]
        self.assertEqual(row["status"], "UNKNOWN")
        self.assertEqual(row["actual"]["reasonCode"], "BASELINE_SOURCE_CHANGED")


class FixHarness:
    """Writes the candidate fix on CORRECT, like a minimal managed harness."""

    def __init__(self):
        self.kinds = []

    def guard_profile(self):
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=True,
            supported=True,
            native_policy="test fake",
        )

    def execute(self, *, command, claim, workspace, prompt=None):
        kind = command.get("kind")
        self.kinds.append(kind)
        if kind == "CORRECT":
            (Path(workspace.working_copy) / "src" / "calc.py").write_text(
                CALC_FIXED, encoding="utf-8"
            )
        return HarnessResult(
            status="APPLIED",
            native_ref=f"turn-{len(self.kinds)}",
            observed_at="2026-12-22T09:00:00Z",
        )


class NodeRunnerTestAssertionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        _write_project(self.repo, CALC_BUGGY)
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
        self.harness = FixHarness()
        self.runner = NodeRunner(
            coordinator=CoordinatorHttpClient(f"http://{host}:{port}", node_id="N3"),
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            harness=self.harness,
            assertion_specs=[
                AssertionSpec(
                    "AC01",
                    "tests_fixed",
                    expected=["tests.test_calc.CalcTests.test_add"],
                    parameters={"suite": "unit", "scopePaths": ["src/"]},
                ),
                AssertionSpec(
                    "AC02",
                    "tests_preserve",
                    expected=[
                        "tests.test_calc.CalcTests.test_identity",
                        "tests.test_calc.CalcTests.test_negative",
                    ],
                    parameters={"suite": "unit", "scopePaths": ["src/"]},
                ),
            ],
            test_runner=TestSuiteRunner.from_config(_suite()),
            clock=self.clock.now,
            poll_seconds=0,
        )
        self.addCleanup(self.runner.close)
        goal = goal_with_acceptance_refs("AC01", "AC02")
        goal["allow"] = [
            {
                **goal["allow"][0],
                "clauseId": "C-ALLOW-1",
                "objectRef": "path:src/calc.py",
                "conditions": ["only inside the isolated workspace"],
            }
        ]
        goal["deny"] = []
        self.created = create_task(self.service, goal=goal)

    def test_runner_accepts_when_target_tests_fix_and_history_preserves(self):
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        correction = task["approvals"][0]
        self.service.decide_approval(
            approval_id=correction["approvalId"],
            choice="CORRECT",
            expected_task_rev=int(correction["taskRev"]),
            expected_approval_rev=int(correction["approvalRev"]),
            bound_digest=correction["boundDigest"],
            actor="actor:U7",
            idempotency_key="test-runner-correct-1",
        )
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(self.harness.kinds, ["START_RUN", "CORRECT"])
        bundles = self.service.list_evidence_bundles(
            "task-1", actor="actor:U7"
        )["bundles"]
        self.assertEqual(len(bundles), 1)
        self.assertTrue(bundles[0]["acceptanceEligible"])
        by_id = {row["assertionId"]: row for row in bundles[0]["assertions"]}
        self.assertEqual(by_id["AC01"]["status"], "PASS")
        self.assertEqual(by_id["AC02"]["status"], "PASS")
        self.assertIn("baseline", by_id["AC01"]["actual"])
        self.assertIn("candidate", by_id["AC01"]["actual"])

        final = next(a for a in task["approvals"] if a["kind"] == "FINAL")
        self.service.decide_approval(
            approval_id=final["approvalId"],
            choice="ACCEPT",
            expected_task_rev=int(final["taskRev"]),
            expected_approval_rev=int(final["approvalRev"]),
            bound_digest=final["boundDigest"],
            actor="actor:U7",
            idempotency_key="test-runner-final-1",
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "DONE")


if __name__ == "__main__":
    unittest.main()
