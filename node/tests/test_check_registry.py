"""Unified CheckRegistry: kind coverage, metadata, parity and adapter boundary."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from node import assertion_pack
from node.assertion_pack import KINDS
from node.core.application.check_registry import (
    DEFAULT_REGISTRY,
    CheckContext,
    CheckRegistry,
    create_default_registry,
    describe,
    probe_check_to_result,
    supported_kinds,
)
from node.core.application.verifier import AssertionSpec, DeterministicVerifier
from node.workspace import LocalWorkspaceManager

M1 = "material:0123456789abcdef"
M2 = "material:fedcba9876543210"
ANALYSIS_DOC = f"""# Technical analysis

## 结论/Conclusion
Use snapshots.

## 风险/Risk
Remote content can change.

- [{M1}] docs/spec.md
- [{M2}] https://example.test/guide
"""


def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


class _FakeTestRunner:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def evaluate(self, kind, expected, parameters, workspace, baseline_manifest):
        self.calls.append(
            {
                "kind": kind,
                "expected": expected,
                "parameters": parameters,
                "workspace": workspace,
                "baseline_manifest": baseline_manifest,
            }
        )
        return "PASS", expected, {"suite": parameters.get("suite"), "kind": kind}


class CheckRegistryMetadataTests(unittest.TestCase):
    def test_registry_covers_exactly_the_assertion_pack_kinds(self):
        kinds = supported_kinds()
        self.assertEqual(kinds, tuple(sorted(KINDS)))
        self.assertEqual(len(kinds), 16)
        self.assertEqual(set(kinds), set(assertion_pack.KINDS))
        rows = describe()
        self.assertEqual([row["kind"] for row in rows], list(kinds))
        self.assertEqual(rows, DEFAULT_REGISTRY.describe())
        self.assertEqual(describe(create_default_registry()), rows)

        by_kind = {row["kind"]: row for row in rows}
        for kind, spec in KINDS.items():
            row = by_kind[kind]
            self.assertEqual(row["description"], spec["description"], kind)
            self.assertEqual(row["requiresPath"], spec["path"], kind)
            self.assertEqual(row["expectedFormat"], spec["expected"], kind)
            self.assertEqual(row["allowsParameters"], spec["parameters"], kind)
            expected_parameters = (
                tuple(spec.get("parameterFields", ("pointer",)))
                if spec["parameters"]
                else ()
            )
            self.assertEqual(tuple(row["parameterFields"]), expected_parameters, kind)
            self.assertEqual(
                row["requiresParameters"],
                bool(spec.get("requiredParameters", False)),
                kind,
            )
            expected_category = "tests" if kind.startswith("tests_") else "deterministic"
            self.assertEqual(row["category"], expected_category, kind)
            self.assertTrue(
                row["evaluator"].startswith("node.core.application.check_registry."),
                row["evaluator"],
            )

    def test_registry_metadata_for_tests_and_json_parameters(self):
        by_kind = {row["kind"]: row for row in describe()}
        self.assertEqual(by_kind["json_equals"]["parameterFields"], ["pointer"])
        self.assertFalse(by_kind["json_equals"]["requiresParameters"])
        for kind in ("tests_pass", "tests_fixed", "tests_preserve"):
            self.assertEqual(by_kind[kind]["category"], "tests")
            self.assertEqual(by_kind[kind]["parameterFields"], ["suite", "scopePaths"])
            self.assertTrue(by_kind[kind]["requiresParameters"])
        self.assertEqual(
            DEFAULT_REGISTRY.get("tests_pass").evaluator.__name__, "check_tests"
        )
        self.assertIsNone(DEFAULT_REGISTRY.get("not_a_kind"))


class CheckRegistryParityTests(unittest.TestCase):
    """Each registered kind must keep the verifier's status/expected/actual."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "docs").mkdir(parents=True)
        (self.repo / "evidence").mkdir()
        (self.repo / "allowed.txt").write_text("old", encoding="utf-8")
        (self.repo / "protected.txt").write_text("keep", encoding="utf-8")
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.handle = self.manager.prepare(str(self.repo))
        self.work = Path(self.handle.working_copy)
        (self.work / "allowed.txt").write_text("new", encoding="utf-8")
        (self.work / "docs" / "analysis.md").write_text(ANALYSIS_DOC, encoding="utf-8")
        (self.work / "evidence" / "observation.json").write_text(
            json.dumps({"expected": {"value": {"ok": True}}}), encoding="utf-8"
        )
        self.snapshot = self.manager.snapshot(self.handle)
        self.baseline = self.manager.baseline_snapshot(self.handle)
        self.current_map = {entry["path"]: entry for entry in self.snapshot["files"]}
        self.baseline_map = {entry["path"]: entry for entry in self.baseline}
        changed = set(self.current_map) ^ set(self.baseline_map)
        changed |= {
            path
            for path in set(self.current_map) & set(self.baseline_map)
            if self.current_map[path] != self.baseline_map[path]
        }
        self.changed = frozenset(changed)

    def _context(
        self,
        spec: AssertionSpec,
        *,
        goal_materials=(),
        workspace=None,
        test_runner=None,
        use_default_workspace=True,
    ) -> CheckContext:
        return CheckContext(
            kind=spec.kind,
            working_copy=self.work,
            assertion_id=spec.assertion_id,
            path=spec.path,
            expected=spec.expected,
            parameters=spec.parameters,
            current_map=self.current_map,
            baseline_map=self.baseline_map,
            changed=self.changed,
            workspace_rev=(
                "W0"
                if self.snapshot["manifestDigest"] == self.handle.baseline_digest
                else "W1"
            ),
            manifest_digest=self.snapshot["manifestDigest"],
            workspace=(
                self.handle
                if workspace is None and use_default_workspace
                else workspace
            ),
            goal_materials=tuple(goal_materials),
            test_runner=test_runner,
        )

    def _verify(self, verifier, spec, goal_materials=()):
        report = verifier.verify(self.handle, [spec], goal_materials=goal_materials)
        row = report.assertion_results[0]
        return row["status"], row["expected"], row["actual"]

    def test_all_static_checks_match_verifier_and_expected_status(self):
        current_sha = self.current_map["allowed.txt"]["sha256"]
        fake_runner = _FakeTestRunner()
        verifier = DeterministicVerifier(self.manager, test_runner=fake_runner)
        cases = [
            (
                AssertionSpec("AC01", "file_sha256", path="allowed.txt", expected=current_sha),
                "PASS",
                current_sha,
            ),
            (
                AssertionSpec("AC02", "file_sha256", path="allowed.txt", expected="sha256:wrong"),
                "FAIL",
                current_sha,
            ),
            (AssertionSpec("AC03", "file_exists", path="allowed.txt"), "PASS", True),
            (AssertionSpec("AC04", "file_exists", path="missing.txt"), "FAIL", False),
            (AssertionSpec("AC05", "file_absent", path="missing.txt"), "PASS", False),
            (AssertionSpec("AC06", "file_absent", path="allowed.txt"), "FAIL", True),
            (
                AssertionSpec("AC07", "file_contains", path="allowed.txt", expected="new"),
                "PASS",
                True,
            ),
            (
                AssertionSpec("AC08", "file_contains", path="allowed.txt", expected="old"),
                "FAIL",
                False,
            ),
            (
                AssertionSpec("AC09", "file_not_contains", path="allowed.txt", expected="old"),
                "PASS",
                False,
            ),
            (
                AssertionSpec("AC10", "file_not_contains", path="allowed.txt", expected="new"),
                "FAIL",
                True,
            ),
            (
                AssertionSpec("AC11", "file_not_modified", path="protected.txt"),
                "PASS",
                True,
            ),
            (
                AssertionSpec("AC12", "file_not_modified", path="allowed.txt"),
                "FAIL",
                False,
            ),
            (
                AssertionSpec("AC13", "path_scope", expected=["allowed.txt"]),
                "FAIL",
                [
                    "docs/analysis.md",
                    "evidence/observation.json",
                ],
            ),
            (
                AssertionSpec(
                    "AC14", "path_scope", expected=["allowed.txt", "docs/", "evidence/"]
                ),
                "PASS",
                [],
            ),
            (
                AssertionSpec("AC15", "no_path_changes", expected=["protected.txt"]),
                "PASS",
                [],
            ),
            (
                AssertionSpec("AC16", "no_path_changes", expected=["allowed.txt"]),
                "FAIL",
                ["allowed.txt"],
            ),
            (
                AssertionSpec(
                    "AC17", "manifest_digest", expected=self.snapshot["manifestDigest"]
                ),
                "PASS",
                self.snapshot["manifestDigest"],
            ),
            (
                AssertionSpec("AC18", "manifest_digest", expected="sha256:wrong"),
                "FAIL",
                self.snapshot["manifestDigest"],
            ),
            (
                AssertionSpec("AC19", "workspace_rev", expected="W1"),
                "PASS",
                "W1",
            ),
            (
                AssertionSpec("AC20", "workspace_rev", expected="W0"),
                "FAIL",
                "W1",
            ),
            (
                AssertionSpec(
                    "AC21",
                    "json_equals",
                    path="evidence/observation.json",
                    parameters={"pointer": "/expected/value"},
                    expected={"ok": True},
                ),
                "PASS",
                {"ok": True},
            ),
            (
                AssertionSpec(
                    "AC22",
                    "json_equals",
                    path="evidence/observation.json",
                    parameters={"pointer": "/missing"},
                    expected=True,
                ),
                "FAIL",
                None,
            ),
            (
                AssertionSpec(
                    "AC23",
                    "json_equals",
                    path="evidence/observation.json",
                    expected={"expected": {"value": {"ok": True}}},
                ),
                "PASS",
                {"expected": {"value": {"ok": True}}},
            ),
            (
                AssertionSpec(
                    "AC24",
                    "markdown_sections",
                    path="docs/analysis.md",
                    expected=["结论|Conclusion", "风险|Risk"],
                ),
                "PASS",
                {
                    "headings": ["Technical analysis", "结论/Conclusion", "风险/Risk"],
                    "headingsTruncated": False,
                    "missing": [],
                },
            ),
            (
                AssertionSpec(
                    "AC25",
                    "markdown_sections",
                    path="docs/analysis.md",
                    expected=["结论|Conclusion", "历史|History"],
                ),
                "FAIL",
                {
                    "headings": ["Technical analysis", "结论/Conclusion", "风险/Risk"],
                    "headingsTruncated": False,
                    "missing": ["历史|History"],
                },
            ),
            (
                AssertionSpec(
                    "AC26",
                    "markdown_sections",
                    path="missing.md",
                    expected=["结论|Conclusion"],
                ),
                "FAIL",
                {"headings": [], "missing": ["结论|Conclusion"]},
            ),
            (
                AssertionSpec("AC27", "material_citations", path="docs/analysis.md"),
                "PASS",
                {
                    "materialRefs": [M1, M2],
                    "cited": [M1, M2],
                    "missing": [],
                    "unknown": [],
                },
            ),
            (
                AssertionSpec(
                    "AC28", "tests_pass", expected=["test_a"], parameters={"suite": "unit", "scopePaths": ["src/"]}
                ),
                "PASS",
                {"suite": "unit", "kind": "tests_pass"},
            ),
            (
                AssertionSpec(
                    "AC29", "tests_fixed", expected=["test_b"], parameters={"suite": "unit", "scopePaths": ["src/"]}
                ),
                "PASS",
                {"suite": "unit", "kind": "tests_fixed"},
            ),
            (
                AssertionSpec(
                    "AC30", "tests_preserve", expected=["test_c"], parameters={"suite": "unit", "scopePaths": ["src/"]}
                ),
                "PASS",
                {"suite": "unit", "kind": "tests_preserve"},
            ),
        ]
        for spec, expected_status, expected_actual in cases:
            with self.subTest(assertion=spec.assertion_id, kind=spec.kind):
                registry_result = DEFAULT_REGISTRY.evaluate(
                    self._context(
                        spec,
                        goal_materials=[M1, M2],
                        test_runner=fake_runner,
                    )
                )
                verifier_result = self._verify(verifier, spec, goal_materials=[M1, M2])
                self.assertEqual(registry_result, verifier_result)
                self.assertEqual(registry_result[0], expected_status)
                self.assertEqual(registry_result[2], expected_actual)

        # Each test case runs once through the registry and once through the
        # verifier, which dispatches through the same registry.
        self.assertEqual(len(fake_runner.calls), 6)
        self.assertEqual(
            [call["kind"] for call in fake_runner.calls],
            [
                "tests_pass",
                "tests_pass",
                "tests_fixed",
                "tests_fixed",
                "tests_preserve",
                "tests_preserve",
            ],
        )
        baseline_paths = [
            entry["path"] for entry in fake_runner.calls[0]["baseline_manifest"]
        ]
        self.assertEqual(baseline_paths, ["allowed.txt", "protected.txt"])

    def test_markdown_sections_missing_keyword_reports_headings_and_missing(self):
        spec = AssertionSpec(
            "AC-SECTIONS",
            "markdown_sections",
            path="docs/analysis.md",
            expected=["风险|Risk", "参考|Reference"],
        )
        status, expected, actual = DEFAULT_REGISTRY.evaluate(self._context(spec))
        self.assertEqual(status, "FAIL")
        self.assertEqual(expected, spec.expected)
        self.assertEqual(actual["missing"], ["参考|Reference"])
        self.assertEqual(actual["headings"][0], "Technical analysis")
        self.assertFalse(actual["headingsTruncated"])
        body_only = (self.work / "docs" / "analysis.md")
        body_only.write_text("# Analysis\n\nBody mentions risks.\n", encoding="utf-8")
        status, _expected, actual = DEFAULT_REGISTRY.evaluate(self._context(spec))
        self.assertEqual(status, "FAIL")
        self.assertEqual(actual["missing"], ["风险|Risk", "参考|Reference"])
        self.assertEqual(actual["headings"], ["Analysis"])

    def test_material_citations_actual_payloads_and_goal_materials(self):
        spec = AssertionSpec("AC-CIT", "material_citations", path="docs/analysis.md")
        cases = [
            ([M1, M2], "PASS", [], []),
            ([M1], "FAIL", [], [M2]),
            ([M1, M2], "FAIL", [], ["material:ffffffffffffffff"]),
            ([], "PASS", [], []),
        ]
        for index, (materials, expected_status, expected_missing, expected_unknown) in enumerate(cases):
            with self.subTest(index=index):
                if index == 2:
                    (self.work / "docs" / "analysis.md").write_text(
                        ANALYSIS_DOC + "\nmaterial:ffffffffffffffff\n", encoding="utf-8"
                    )
                elif index == 3:
                    (self.work / "docs" / "analysis.md").write_text(
                        "# Analysis\n\nNo attachments.\n", encoding="utf-8"
                    )
                status, expected, actual = DEFAULT_REGISTRY.evaluate(
                    self._context(spec, goal_materials=materials)
                )
                self.assertEqual(status, expected_status)
                self.assertIs(expected, True)
                self.assertEqual(expected_missing, actual["missing"])
                self.assertEqual(expected_unknown, actual["unknown"])
                self.assertEqual(actual["materialRefs"], list(dict.fromkeys(materials)))
        missing_doc = AssertionSpec("AC-CIT-MISSING", "material_citations", path="missing.md")
        status, expected, actual = DEFAULT_REGISTRY.evaluate(
            self._context(missing_doc, goal_materials=[M1])
        )
        self.assertEqual(status, "FAIL")
        self.assertIs(expected, True)
        self.assertEqual(
            actual,
            {"materialRefs": [M1], "cited": [], "missing": [M1], "unknown": []},
        )
        self.assertEqual(
            DEFAULT_REGISTRY.evaluate(self._context(AssertionSpec("AC-K", "material_citations"))),
            ("UNKNOWN", True, "assertion path is missing"),
        )

    def test_missing_or_unreadable_files_preserve_fail_and_unknown_semantics(self):
        for spec, expected in (
            (AssertionSpec("AC1", "file_contains", path="missing.txt", expected="x"), ("FAIL", "x", None)),
            (AssertionSpec("AC2", "json_equals", path="missing.json", expected=1), ("FAIL", 1, None)),
        ):
            self.assertEqual(
                DEFAULT_REGISTRY.evaluate(self._context(spec)), expected, spec.kind
            )
        # A directory path raises IsADirectoryError (an OSError) on read.
        for kind, expected_actual_prefix in (
            ("file_contains", "read error:"),
            ("json_equals", "read error:"),
            ("markdown_sections", "read error:"),
            ("material_citations", "read error:"),
        ):
            spec = AssertionSpec(
                "AC-READ",
                kind,
                path="docs",
                expected="x" if kind == "file_contains" else None,
            )
            status, _expected, actual = DEFAULT_REGISTRY.evaluate(self._context(spec))
            self.assertEqual(status, "UNKNOWN", kind)
            self.assertIsInstance(actual, str, kind)
            self.assertTrue(actual.startswith(expected_actual_prefix), actual)
        # Missing path is UNKNOWN for path-required kinds that report it.
        for kind, expected in (
            ("file_contains", "x"),
            ("json_equals", None),
            ("markdown_sections", ["A"]),
            ("material_citations", True),
        ):
            status, expected_value, actual = DEFAULT_REGISTRY.evaluate(
                self._context(AssertionSpec("AC-NOPATH", kind, expected=expected))
            )
            self.assertEqual(status, "UNKNOWN", kind)
            self.assertEqual(expected_value, expected, kind)
            self.assertEqual(actual, "assertion path is missing", kind)

    def test_test_kinds_delegate_and_unknown_runner_or_baseline(self):
        spec = AssertionSpec(
            "AC-TEST",
            "tests_pass",
            expected=["test_a"],
            parameters={"suite": "unit", "scopePaths": ["src/"]},
        )
        without_runner = DEFAULT_REGISTRY.evaluate(self._context(spec))
        self.assertEqual(
            without_runner,
            ("UNKNOWN", ["test_a"], {"reasonCode": "TEST_RUNNER_NOT_CONFIGURED"}),
        )
        runner = _FakeTestRunner()
        without_workspace = DEFAULT_REGISTRY.evaluate(
            self._context(spec, workspace=None, use_default_workspace=False, test_runner=runner)
        )
        self.assertEqual(
            without_workspace,
            ("UNKNOWN", ["test_a"], {"reasonCode": "BASELINE_UNAVAILABLE"}),
        )
        self.assertEqual(runner.calls, [])
        with_workspace = DEFAULT_REGISTRY.evaluate(
            self._context(spec, test_runner=runner)
        )
        self.assertEqual(with_workspace[0], "PASS")

    def test_unknown_kind_is_unknown_with_legacy_message(self):
        spec = AssertionSpec("AC99", "unsupported_kind", expected="x")
        self.assertEqual(
            DEFAULT_REGISTRY.evaluate(self._context(spec)),
            ("UNKNOWN", "x", "unsupported assertion kind: unsupported_kind"),
        )
        verifier = DeterministicVerifier(self.manager)
        row = verifier.verify(self.handle, [spec]).assertion_results[0]
        self.assertEqual(row["status"], "UNKNOWN")
        self.assertEqual(row["expected"], "x")
        self.assertEqual(row["actual"], "unsupported assertion kind: unsupported_kind")

    def test_custom_registry_registration_and_verifier_injection(self):
        registry = CheckRegistry()
        calls: list[str] = []

        def evaluate_custom(context: CheckContext):
            calls.append(context.kind)
            return "PASS", context.expected, {"seen": context.path}

        with self.assertRaises(ValueError):
            registry.register("custom_kind", "not-callable", description="x")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            registry.register("Bad-Kind", evaluate_custom, description="x")
        with self.assertRaises(ValueError):
            registry.register("custom_kind", evaluate_custom, description="")
        with self.assertRaises(ValueError):
            registry.register(
                "custom_kind",
                evaluate_custom,
                description="x",
                parameter_fields=("ok", 1),  # type: ignore[arg-type]
            )
        registry.register(
            "custom_kind",
            evaluate_custom,
            description="Custom check for tests.",
            requires_path=True,
            expected_format="text",
            category="custom",
        )
        self.assertEqual(registry.supported_kinds(), ("custom_kind",))
        self.assertEqual(
            registry.describe()[0]["evaluator"],
            "node.tests.test_check_registry.evaluate_custom",
        )
        with self.assertRaises(ValueError):
            registry.register("custom_kind", evaluate_custom, description="dup")
        registry.register(
            "custom_kind",
            evaluate_custom,
            description="Replaced.",
            requires_path=True,
            expected_format="text",
            replace=True,
        )
        self.assertEqual(registry.describe()[0]["description"], "Replaced.")

        verifier = DeterministicVerifier(self.manager, check_registry=registry)
        report = verifier.verify(
            self.handle,
            [AssertionSpec("AC-CUSTOM", "custom_kind", path="allowed.txt", expected="x")],
        )
        self.assertTrue(report.all_pass)
        row = report.assertion_results[0]
        self.assertEqual(row["source"], "INDEPENDENT_VERIFIER")
        self.assertEqual(row["actual"], {"seen": "allowed.txt"})
        self.assertEqual(calls, ["custom_kind"])
        # Built-in kinds are not present in an isolated custom registry.
        unknown = verifier.verify(
            self.handle, [AssertionSpec("AC01", "file_exists", path="allowed.txt")]
        )
        self.assertTrue(unknown.has_unknown)
        self.assertEqual(
            unknown.assertion_results[0]["actual"],
            "unsupported assertion kind: file_exists",
        )
        # create_default_registry() returns an independent copy.
        copy = create_default_registry()
        copy.register("extra_kind", evaluate_custom, description="extra")
        self.assertNotIn("extra_kind", supported_kinds())
        self.assertIn("extra_kind", copy.supported_kinds())

    def test_probe_adapter_boundary_projects_acceptance_v1_check_rows(self):
        probe = {
            "checkId": "wheel.pointer@1",
            "instanceId": "trial-1",
            "criterionId": "C1",
            "probeRef": "wheel.pointer.probe@1",
            "comparatorRef": "wheel.sector.equals@1",
            "status": "PASS",
            "reasonCode": "MATCH",
            "baselineStatus": "FAIL",
            "baselineEstablished": True,
            "regression": False,
            "alreadyPresent": False,
            "observation": {"value": {"rotation": 90}, "status": "PASS"},
            "baselineObservation": {"value": None, "status": "FAIL"},
            "evidenceIds": ["attempt:1"],
        }
        status, expected, actual = probe_check_to_result(probe)
        self.assertEqual(status, "PASS")
        self.assertEqual(expected["checkId"], "wheel.pointer@1")
        self.assertEqual(expected["instanceId"], "trial-1")
        self.assertEqual(expected["criterionId"], "C1")
        self.assertEqual(expected["probeRef"], "wheel.pointer.probe@1")
        self.assertEqual(expected["comparatorRef"], "wheel.sector.equals@1")
        self.assertEqual(actual["status"], "PASS")
        self.assertEqual(actual["reasonCode"], "MATCH")
        self.assertEqual(actual["baselineStatus"], "FAIL")
        self.assertIs(actual["baselineEstablished"], True)
        self.assertEqual(actual["evidenceIds"], ["attempt:1"])
        self.assertEqual(actual["observation"], probe["observation"])
        invalid = probe_check_to_result({**probe, "status": "SOMETHING"})
        self.assertEqual(invalid[0], "UNKNOWN")
        self.assertEqual(invalid[2]["status"], "UNKNOWN")
        self.assertEqual(probe_check_to_result(None), ("UNKNOWN", None, "probe result must be an object"))
        self.assertNotIn("acceptance_probe", supported_kinds())


if __name__ == "__main__":
    unittest.main()
