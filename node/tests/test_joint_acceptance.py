"""A shared change may break a consumer even when all primary tests pass."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from node.core.application.verifier import AssertionSpec, DeterministicVerifier
from node.core.domain.code_starter import code_roots
from node.core.domain.module_impact import impact_reasons, scan_dependencies
from node.core.domain.requirement_plan import build_plan, requirements_met, valid_checks
from node.runner.acceptance import acceptance_catalog_for_specs, bind_requirements
from node.test_runs import TestConfigError, TestSuiteRunner
from node.workspace import LocalWorkspaceManager


SCRIPT = """
import json, os, pathlib
assert "SINAN_EXAMPLE_INPUT" not in os.environ
p = pathlib.Path
if (p("src") / "stop").exists():
    raise SystemExit(2)
bad = p.cwd().name == 'consumer' and p('../base/src/price').read_text() == 'broken'
p(os.environ['SINAN_TEST_REPORT']).write_text(json.dumps(
    {"cases": [{"id":"same", "status":"FAIL" if bad else "PASS"}]}))
raise SystemExit(int(bad))
"""


class JointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        config = {}
        for name in ("base", "consumer"):
            module = self.repo / name
            (module / "src").mkdir(parents=True)
            (module / "src/price").write_text("initial")
            (module / "tests").mkdir()
            (module / "tests/test").write_text(SCRIPT)
            suite = dict(cwd=name, command=[sys.executable, "-I", "-S", "tests/test"],
                         testPaths=[name + "/tests/"])
            config[name] = suite
            runner = TestSuiteRunner.from_config({"suites": config})
            suite["pinnedTestSourceDigest"] = runner.probe(name, self.repo)["testSourceDigest"]
        config["base"].update(jointSuites=[dict(suite="consumer", source="consumer/src/", cases=["same"])],
                              moduleDependencies=[[], [0]])
        self.config = {"suites": config}
        self.runner = TestSuiteRunner.from_config(self.config)
        self.specs = [
            AssertionSpec("CODEUNIT", "path_scope", expected=["base/src/"], parameters={"requireChange": True}),
            AssertionSpec("CODEUNIT-TESTS", "tests_preserve", expected=["same"],
                          parameters={"suite": "base", "scopePaths": ["base/src/"]}),
            AssertionSpec("CODEUNIT-PROTECTED", "no_path_changes", expected=["base/tests/"]),
        ]
        checks = acceptance_catalog_for_specs(self.specs, self.runner)[0]["requirementChecks"]
        self.plan, _ = build_plan("Update the price", checks)
        self.task = {"goal": {"instructionRef": "Update the price"}, "requirementReview": self.plan}
        self.manager = LocalWorkspaceManager(self.root / "work")

    def verify(self, value, extra=None):
        workspace = self.manager.prepare(str(self.repo))
        work = Path(workspace.working_copy)
        (work / "base/src/price").write_text(value)
        if extra:
            (work / extra).write_text("extra")
        bound = bind_requirements(self.task, self.specs, self.runner)
        return DeterministicVerifier(self.manager, test_runner=self.runner).verify(workspace, bound).assertion_results

    def test_extra_general_checks_keep_code_requirement_metadata(self):
        mixed = [
            *self.specs,
            AssertionSpec("AGENTWORK", "workspace_rev", expected="W1"),
            AssertionSpec("ANALYSISDOC", "file_exists", path="docs/analysis.md"),
        ]
        code_only = acceptance_catalog_for_specs(self.specs, self.runner)
        catalog = acceptance_catalog_for_specs(mixed, self.runner)
        code_entry = next(item for item in catalog if item["acceptanceId"] == "CODEUNIT")
        self.assertEqual(code_entry["requirementChecks"], code_only[0]["requirementChecks"])
        self.assertEqual(code_roots(catalog), ("base/src/", "base/tests/"))

    def test_consumer_can_reject_same_case_id_and_is_never_writable(self):
        self.assertEqual(self.plan["impact"], ["primary", "consumer"])
        self.assertNotIn("same", json.dumps(self.plan))
        rows = self.verify("new")
        self.assertTrue(requirements_met(self.plan, rows), rows[1]["actual"])
        rows = self.verify("broken")
        self.assertFalse(requirements_met(self.plan, rows))
        self.assertEqual(rows[1]["status"], "FAIL")
        proof = rows[1]["actual"]["requirementReview"]
        self.assertEqual([r["candidate"] for r in proof["modules"]], ["PASS", "FAIL"])
        self.assertEqual(rows[1]["actual"]["reasonCode"], "REGRESSION")
        rows = self.verify("new", "consumer/src/price")
        self.assertEqual(rows[0]["status"], "FAIL")
        self.assertFalse(requirements_met(self.plan, rows))

    def test_peer_unavailable_does_not_pass_and_failure_beats_unknown(self):
        rows = self.verify("new", "consumer/src/stop")
        self.assertEqual(rows[1]["status"], "UNKNOWN")
        self.assertFalse(requirements_met(self.plan, rows))
        self.assertEqual(self.verify("broken", "base/src/stop")[1]["status"], "FAIL")
        (self.repo / "consumer/tests/test").write_text("changed")
        rows = self.verify("new")
        self.assertEqual(rows[1]["status"], "UNKNOWN")
        self.assertEqual(rows[1]["actual"]["reasonCode"], "TEST_SOURCE_CHANGED")

    def test_peer_command_change_blocks_both_before_execution(self):
        self.config["suites"]["consumer"]["command"].append("changed")
        self.runner = TestSuiteRunner.from_config(self.config)
        with patch.object(self.runner, "_run_snapshot", side_effect=AssertionError("unexpected test run")):
            rows = self.verify("new")
        self.assertEqual(rows[1]["actual"]["reasonCode"], "REQUIREMENT_PLAN_CHANGED")

    def test_fail_closed_on_aliases_recursion_missing_pins_and_invalid_graph(self):
        for change in [dict(jointSuites=[]), dict(moduleDependencies=[[True], []]),
                       dict(moduleDependencies=[[0], []]), dict(readSources=["../outside/"])]:
            config = copy.deepcopy(self.config)
            config["suites"]["base"].update(change)
            with self.assertRaises(TestConfigError):
                TestSuiteRunner.from_config(config)
        for change in [dict(suite="base"), dict(suite="absent"), dict(source="base/src/"),
                       dict(cases=["same", "same"])]:
            config = copy.deepcopy(self.config)
            config["suites"]["base"]["jointSuites"][0].update(change)
            with self.assertRaises(TestConfigError):
                TestSuiteRunner.from_config(config)
        del self.config["suites"]["consumer"]["pinnedTestSourceDigest"]
        with self.assertRaises(TestConfigError):
            TestSuiteRunner.from_config(self.config)
        bad = copy.deepcopy(self.plan["checks"])
        bad["modules"][1].update(source="BASE/src/sub/")
        self.assertFalse(valid_checks(bad))

    def test_transitive_and_cyclic_consumers_and_ambiguous_short_names(self):
        names = ["libs/pricing", "web/cart", "mobile/cart", "web/help"]
        for name in names:
            (self.repo / name / "src").mkdir(parents=True)
        (self.repo / "web/cart/src/a.ts").write_text("import {tax} from '../../libs/pricing/src/price'")
        (self.repo / "mobile/cart/src/b.py").write_text("from web.cart import quote")
        (self.repo / "libs/pricing/package.json").write_text('{"dependencies":{"mobile/cart":"*"}}')
        sources = [n + "/src/" for n in names]
        graph = scan_dependencies(self.repo, sources)
        self.assertEqual(graph, [[2], [0], [1], []])
        rows = [dict(source=s, dependsOn=g) for s, g in zip(sources, graph)]
        self.assertEqual(impact_reasons(rows, "cart"),
                         ["primary", "consumer", "consumer", "precaution"])
        self.assertEqual(impact_reasons(rows, "请检查 mobile/cart")[2], "requested")
