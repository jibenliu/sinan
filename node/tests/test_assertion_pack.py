"""Stage 20A: strict verifier assertion pack validator CLI tests.

Read-only tests: validate all nine T42 packs and custom all-kind packs, cover
the negative schema/path/JSON matrix, CLI exit/JSON contracts, duplicate IDs,
warnings and no-write behavior. ``load_assertion_pack``/verifier semantics are
not modified; a regression check loads the same packs through the old loader.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from node import assertion_pack
from node.assertion_pack import KINDS, check_paths, validate_pack
from node.core.application.verifier import load_assertion_pack

ROOT = Path(__file__).resolve().parents[2]
T42_DIR = ROOT / "quality/fixtures/t42/acceptance"
T42_PACKS = sorted(T42_DIR.glob("*.json"))
EXPECTED_KINDS = {
    "file_sha256",
    "file_exists",
    "file_absent",
    "file_contains",
    "file_not_contains",
    "file_not_modified",
    "path_scope",
    "no_path_changes",
    "manifest_digest",
    "workspace_rev",
    "json_equals",
    "tests_pass",
    "tests_fixed",
    "tests_preserve",
    "material_citations",
    "markdown_sections",
}
SHA_A = "sha256:" + "a" * 64
SHA_B = "sha256:" + "b" * 64


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_state(root: Path) -> dict[str, tuple[int, str]]:
    return {
        str(path.relative_to(root)): (path.stat().st_mtime_ns, _sha(path))
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            code = assertion_pack.main(argv)
        except SystemExit as error:
            code = int(error.code) if isinstance(error.code, int) else 1
    return code, stdout.getvalue(), stderr.getvalue()


def _run_check(paths: list[Path], *, json_output: bool = True):
    argv = ["--check", *[str(path) for path in paths]]
    if json_output:
        argv.append("--json")
    code, stdout, stderr = _run_cli(argv)
    report = json.loads(stdout) if json_output else None
    return code, report, stdout, stderr


def _all_kind_pack() -> dict:
    return {
        "acceptanceId": "AC-CUSTOM",
        "title": "Custom all-kinds pack",
        "description": "Every supported deterministic assertion kind.",
        "assertions": [
            {
                "assertionId": "AC-CUSTOM",
                "kind": "file_exists",
                "path": "src/app.py",
            },
            {
                "assertionId": "AC-CUSTOM-SHA",
                "kind": "file_sha256",
                "path": "src/app.py",
                "expected": SHA_A,
            },
            {
                "assertionId": "AC-CUSTOM-ABSENT",
                "kind": "file_absent",
                "path": "tmp/out.txt",
            },
            {
                "assertionId": "AC-CUSTOM-CONTAINS",
                "kind": "file_contains",
                "path": "src/app.py",
                "expected": "hello",
            },
            {
                "assertionId": "AC-CUSTOM-NOT-CONTAINS",
                "kind": "file_not_contains",
                "path": "src/app.py",
                "expected": "secret",
            },
            {
                "assertionId": "AC-CUSTOM-NOT-MODIFIED",
                "kind": "file_not_modified",
                "path": "src/legacy.py",
            },
            {
                "assertionId": "AC-CUSTOM-SCOPE",
                "kind": "path_scope",
                "expected": ["src/", "docs/"],
            },
            {
                "assertionId": "AC-CUSTOM-PROTECTED",
                "kind": "no_path_changes",
                "expected": ["src/legacy.py", "src/locked.py"],
            },
            {
                "assertionId": "AC-CUSTOM-DIGEST",
                "kind": "manifest_digest",
                "expected": SHA_B,
            },
            {
                "assertionId": "AC-CUSTOM-REV",
                "kind": "workspace_rev",
                "expected": "W1",
            },
            {
                "assertionId": "AC-CUSTOM-JSON",
                "kind": "json_equals",
                "path": "evidence/observation.json",
                "parameters": {"pointer": "/expected/value"},
                "expected": {"ok": True},
            },
            {
                "assertionId": "AC-CUSTOM-TEST-PASS",
                "kind": "tests_pass",
                "expected": ["tests.test_calc.CalcTests.test_add"],
                "parameters": {"suite": "unit", "scopePaths": ["src/"]},
            },
            {
                "assertionId": "AC-CUSTOM-TEST-FIXED",
                "kind": "tests_fixed",
                "expected": ["tests.test_calc.CalcTests.test_add"],
                "parameters": {"suite": "unit", "scopePaths": ["src/"]},
            },
            {
                "assertionId": "AC-CUSTOM-TEST-PRESERVE",
                "kind": "tests_preserve",
                "expected": [
                    "tests.test_calc.CalcTests.test_identity",
                    "tests.test_calc.CalcTests.test_negative",
                ],
                "parameters": {"suite": "unit", "scopePaths": ["src/"]},
            },
            {
                "assertionId": "AC-CUSTOM-CITATIONS",
                "kind": "material_citations",
                "path": "docs/analysis.md",
            },
            {
                "assertionId": "AC-CUSTOM-SECTIONS",
                "kind": "markdown_sections",
                "path": "docs/analysis.md",
                "expected": ["结论|Conclusion", "风险|Risk"],
            },
        ],
    }


class AssertionPackCLITests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def _write(self, name: str, value) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(value, bytes):
            path.write_bytes(value)
        elif isinstance(value, str):
            path.write_text(value, encoding="utf-8")
        else:
            path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return path

    def test_all_nine_t42_packs_pass_cli_json_and_human(self):
        self.assertEqual(len(T42_PACKS), 9)
        before = _tree_state(T42_DIR)
        code, report, stdout, stderr = _run_check(T42_PACKS)
        self.assertEqual(code, 0, stdout)
        self.assertEqual(stderr, "")
        self.assertTrue(report["ok"])
        self.assertEqual(report["checked"], 9)
        self.assertEqual(len(report["packs"]), 9)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(
            [pack["assertions"] for pack in report["packs"]],
            [4, 2, 3, 3, 6, 4, 3, 4, 4],
        )
        self.assertEqual(sum(pack["assertions"] for pack in report["packs"]), 33)
        self.assertEqual(
            [pack["acceptanceId"] for pack in report["packs"]],
            [f"AC{i:02d}" for i in range(1, 10)],
        )
        self.assertTrue(all(pack["ok"] for pack in report["packs"]))
        self.assertEqual(_tree_state(T42_DIR), before)

        code, human, stderr = _run_cli(
            ["--check", *[str(path) for path in T42_PACKS]]
        )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertIn("9 pack(s) checked: 9 valid, 0 invalid, 0 error(s), 0 warning(s)", human)
        for path in T42_PACKS:
            self.assertIn(f"OK {path}", human)

    def test_list_kinds_human_and_json(self):
        code, report_text, stderr = _run_cli(["--list-kinds", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        rows = json.loads(report_text)
        self.assertTrue(rows["ok"])
        self.assertEqual(len(rows["kinds"]), 16)
        self.assertEqual({row["kind"] for row in rows["kinds"]}, EXPECTED_KINDS)
        self.assertEqual(set(KINDS), EXPECTED_KINDS)
        by_kind = {row["kind"]: row for row in rows["kinds"]}
        self.assertEqual(by_kind["file_exists"]["requiredFields"], ["assertionId", "kind", "path"])
        self.assertEqual(by_kind["file_exists"]["optionalFields"], [])
        self.assertIn("fixed expected", by_kind["file_exists"]["expectedFormat"])
        self.assertEqual(
            by_kind["json_equals"]["requiredFields"],
            ["assertionId", "kind", "path", "expected"],
        )
        self.assertEqual(by_kind["json_equals"]["optionalFields"], ["parameters"])
        self.assertEqual(
            by_kind["tests_pass"]["requiredFields"],
            ["assertionId", "kind", "expected", "parameters"],
        )
        self.assertEqual(by_kind["tests_pass"]["optionalFields"], [])
        self.assertEqual(by_kind["tests_pass"]["expectedFormat"], "test_ids")
        self.assertEqual(
            by_kind["tests_pass"]["parameterFields"], ["suite", "scopePaths"]
        )
        self.assertEqual(by_kind["path_scope"]["requiredFields"], ["assertionId", "kind", "expected"])
        for row in rows["kinds"]:
            self.assertTrue(row["description"])
            self.assertIn("assertionId", row["requiredFields"])
            self.assertIn("kind", row["requiredFields"])

        code, human, _ = _run_cli(["--list-kinds"])
        self.assertEqual(code, 0)
        self.assertIn("Supported deterministic assertion kinds:", human)
        for kind in EXPECTED_KINDS:
            self.assertIn(f"- {kind} ", human)

    def test_custom_pack_with_all_sixteen_kinds_passes_and_loads_unchanged(self):
        path = self._write("all-kinds.json", _all_kind_pack())
        before = _tree_state(self.root)
        code, report, stdout, stderr = _run_check([path])
        self.assertEqual(code, 0, stdout)
        self.assertEqual(stderr, "")
        self.assertTrue(report["ok"])
        self.assertEqual(report["checked"], 1)
        self.assertEqual(report["packs"][0]["assertions"], 16)
        self.assertEqual(report["packs"][0]["acceptanceId"], "AC-CUSTOM")
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(_tree_state(self.root), before)

        # The existing loader/evaluator input is unchanged: same 16 specs/ids.
        specs = load_assertion_pack(path)
        self.assertEqual(len(specs), 16)
        self.assertEqual(
            [spec.assertion_id for spec in specs],
            [item["assertionId"] for item in _all_kind_pack()["assertions"]],
        )
        self.assertEqual({spec.kind for spec in specs}, EXPECTED_KINDS)

    def test_minimal_and_boundary_valid_packs(self):
        cases = {
            "minimal.json": {
                "assertions": [
                    {"assertionId": "AC01", "kind": "file_exists", "path": "README.md"}
                ]
            },
            "json-null-root.json": {
                "assertions": [
                    {
                        "assertionId": "AC02",
                        "kind": "json_equals",
                        "path": "evidence/observation.json",
                        "expected": None,
                    }
                ]
            },
            "json-pointer-root.json": {
                "assertions": [
                    {
                        "assertionId": "AC03",
                        "kind": "json_equals",
                        "path": "evidence/observation.json",
                        "parameters": {"pointer": ""},
                        "expected": [1, 2, {"a": "b"}],
                    }
                ]
            },
            "scope-prefix.json": {
                "assertions": [
                    {
                        "assertionId": "AC04",
                        "kind": "path_scope",
                        "expected": ["web/", "ac/timeline_query.py"],
                    }
                ]
            },
            "acceptance-primary.json": {
                "acceptanceId": "AC09",
                "assertions": [
                    {"assertionId": "AC09", "kind": "workspace_rev", "expected": "W0"},
                    {"assertionId": "AC09-EXTRA", "kind": "file_absent", "path": "tmp/x"},
                ],
            },
        }
        paths = [self._write(name, payload) for name, payload in cases.items()]
        code, report, stdout, stderr = _run_check(paths)
        self.assertEqual(code, 0, stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["checked"], 5)
        self.assertTrue(all(pack["ok"] for pack in report["packs"]))
        self.assertEqual(
            load_assertion_pack(paths[3])[0].kind,
            "path_scope",
        )

    def test_warning_when_acceptance_id_has_no_exact_primary_assertion(self):
        path = self._write(
            "warning.json",
            {
                "acceptanceId": "AC09",
                "assertions": [
                    {"assertionId": "AC09-EXTRA", "kind": "file_exists", "path": "a.txt"}
                ],
            },
        )
        code, report, stdout, _ = _run_check([path])
        self.assertEqual(code, 0, stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["errors"], [])
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("acceptanceId", report["warnings"][0]["field"])
        self.assertIn("exact same assertionId", report["warnings"][0]["message"])
        code, human, _ = _run_cli(["--check", str(path)])
        self.assertEqual(code, 0)
        self.assertIn("WARNING ", human)
        self.assertIn("acceptanceId", human)

    def test_negative_schema_kind_and_field_errors_are_clear(self):
        base = {"assertionId": "AC01", "kind": "file_exists", "path": "a.txt"}
        cases = [
            ("unknown-kind", {"assertionId": "AC01", "kind": "magic", "path": "a.txt"}, "assertions[0].kind", "unsupported kind"),
            ("missing-kind", {"assertionId": "AC01", "path": "a.txt"}, "assertions[0].kind", "missing required field 'kind'"),
            ("missing-id", {"kind": "file_exists", "path": "a.txt"}, "assertions[0].assertionId", "missing required field 'assertionId'"),
            ("bad-id", {"assertionId": "bad id", "kind": "file_exists", "path": "a.txt"}, "assertions[0].assertionId", "assertionId must"),
            ("unknown-field", {**base, "foo": 1}, "assertions[0].foo", "unknown assertion field"),
            ("missing-path", {"assertionId": "AC01", "kind": "file_sha256", "expected": SHA_A}, "assertions[0].path", "missing required field 'path'"),
            ("path-on-scope", {"assertionId": "AC01", "kind": "path_scope", "path": "a.txt", "expected": ["a"]}, "assertions[0].path", "not used by kind 'path_scope'"),
            ("expected-on-exists", {**base, "expected": True}, "assertions[0].expected", "fixed expected result"),
            ("params-on-exists", {**base, "parameters": {}}, "assertions[0].parameters", "does not accept 'parameters'"),
            ("params-on-sha", {"assertionId": "AC01", "kind": "file_sha256", "path": "a.txt", "expected": SHA_A, "parameters": {"pointer": ""}}, "assertions[0].parameters", "does not accept 'parameters'"),
            ("missing-expected", {"assertionId": "AC01", "kind": "file_contains", "path": "a.txt"}, "assertions[0].expected", "missing required field 'expected'"),
            ("missing-expected-json", {"assertionId": "AC01", "kind": "json_equals", "path": "e.json"}, "assertions[0].expected", "missing required field 'expected'"),
            ("missing-expected-scope", {"assertionId": "AC01", "kind": "path_scope"}, "assertions[0].expected", "missing required field 'expected'"),
            ("missing-test-params", {"assertionId": "AC01", "kind": "tests_pass", "expected": ["tests.a"]}, "assertions[0].parameters", "missing required field 'parameters'"),
            ("test-params-unknown", {"assertionId": "AC01", "kind": "tests_pass", "expected": ["tests.a"], "parameters": {"suite": "unit", "scopePaths": ["src/"], "extra": 1}}, "assertions[0].parameters.extra", "unknown parameter"),
            ("test-suite-missing", {"assertionId": "AC01", "kind": "tests_pass", "expected": ["tests.a"], "parameters": {"scopePaths": ["src/"]}}, "assertions[0].parameters.suite", "missing required parameter"),
            ("test-suite-bad", {"assertionId": "AC01", "kind": "tests_pass", "expected": ["tests.a"], "parameters": {"suite": "bad suite", "scopePaths": ["src/"]}}, "assertions[0].parameters.suite", "registered suite name"),
            ("test-scopes-missing", {"assertionId": "AC01", "kind": "tests_pass", "expected": ["tests.a"], "parameters": {"suite": "unit"}}, "assertions[0].parameters.scopePaths", "missing required parameter"),
            ("test-scopes-empty", {"assertionId": "AC01", "kind": "tests_pass", "expected": ["tests.a"], "parameters": {"suite": "unit", "scopePaths": []}}, "assertions[0].parameters.scopePaths", "non-empty unique array"),
            ("test-scopes-escape", {"assertionId": "AC01", "kind": "tests_pass", "expected": ["tests.a"], "parameters": {"suite": "unit", "scopePaths": ["/src/"]}}, "assertions[0].parameters.scopePaths[0]", "repo-relative"),
            ("citations-expected", {"assertionId": "AC01", "kind": "material_citations", "path": "docs/a.md", "expected": True}, "assertions[0].expected", "fixed expected result"),
            ("citations-missing-path", {"assertionId": "AC01", "kind": "material_citations"}, "assertions[0].path", "missing required field 'path'"),
            ("citations-params", {"assertionId": "AC01", "kind": "material_citations", "path": "docs/a.md", "parameters": {}}, "assertions[0].parameters", "does not accept 'parameters'"),
            ("sections-missing-expected", {"assertionId": "AC01", "kind": "markdown_sections", "path": "docs/a.md"}, "assertions[0].expected", "missing required field 'expected'"),
            ("sections-missing-path", {"assertionId": "AC01", "kind": "markdown_sections", "expected": ["结论"]}, "assertions[0].path", "missing required field 'path'"),
            ("sections-params", {"assertionId": "AC01", "kind": "markdown_sections", "path": "docs/a.md", "expected": ["结论"], "parameters": {}}, "assertions[0].parameters", "does not accept 'parameters'"),
            ("top-unknown", {**base, "assertions": [base], "version": "1"}, "version", "unknown top-level field"),
            ("assertions-not-list", {"assertions": {"a": 1}}, "assertions", "non-empty array"),
            ("assertions-empty", {"assertions": []}, "assertions", "non-empty array"),
            ("assertion-not-object", {"assertions": ["x"]}, "assertions[0]", "must be a JSON object"),
            ("title-not-str", {"title": 1, "assertions": [base]}, "title", "must be a string"),
            ("acceptanceid-not-str", {"acceptanceId": 7, "assertions": [base]}, "acceptanceId", "acceptanceId must be a string"),
            ("acceptanceid-bad", {"acceptanceId": "bad id", "assertions": [base]}, "acceptanceId", "acceptanceId must"),
        ]
        for name, payload, field, message in cases:
            with self.subTest(case=name):
                document = payload if "assertions" in payload else {"assertions": [payload]}
                path = self._write(f"{name}.json", document)
                code, report, stdout, _ = _run_check([path])
                self.assertEqual(code, 1, stdout)
                self.assertFalse(report["ok"])
                self.assertFalse(report["packs"][0]["ok"])
                all_errors = report["errors"] + report["warnings"]
                matching = [
                    error for error in all_errors
                    if error.get("field") == field and message in error["message"]
                ]
                self.assertTrue(
                    matching,
                    f"expected field={field!r} message~{message!r}; got {all_errors}",
                )
                human = _run_cli(["--check", str(path)])[1]
                self.assertIn(field, human)
                self.assertIn("ERROR ", human)

    def test_negative_expected_types_and_values(self):
        cases = [
            ("sha-bad", {"kind": "file_sha256", "path": "a.txt", "expected": "abc"}, "expected"),
            ("sha-upper", {"kind": "manifest_digest", "expected": "sha256:" + "A" * 64}, "expected"),
            ("text-empty", {"kind": "file_contains", "path": "a.txt", "expected": ""}, "expected"),
            ("text-int", {"kind": "file_not_contains", "path": "a.txt", "expected": 3}, "expected"),
            ("scope-change", {"kind": "path_scope", "expected": ["web/"], "parameters": {"requireChange": 1}},
             "parameters.requireChange"),
            ("scope-str", {"kind": "path_scope", "expected": "web/"}, "expected"),
            ("scope-empty", {"kind": "path_scope", "expected": []}, "expected"),
            ("scope-badpath", {"kind": "path_scope", "expected": ["web", "../x"]}, "expected[1]"),
            ("scope-abs", {"kind": "path_scope", "expected": ["/web"]}, "expected[0]"),
            ("paths-int", {"kind": "no_path_changes", "expected": [1]}, "expected[0]"),
            ("paths-double-slash", {"kind": "no_path_changes", "expected": ["web//"]}, "expected[0]"),
            ("rev-int", {"kind": "workspace_rev", "expected": 1}, "expected"),
            ("rev-space", {"kind": "workspace_rev", "expected": "W 1"}, "expected"),
            ("pointer-int", {"kind": "json_equals", "path": "e.json", "expected": {}, "parameters": {"pointer": 4}}, "parameters.pointer"),
            ("pointer-no-slash", {"kind": "json_equals", "path": "e.json", "expected": {}, "parameters": {"pointer": "expected/x"}}, "parameters.pointer"),
            ("parameters-list", {"kind": "json_equals", "path": "e.json", "expected": {}, "parameters": ["x"]}, "parameters"),
            ("parameters-unknown", {"kind": "json_equals", "path": "e.json", "expected": {}, "parameters": {"regex": "x"}}, "parameters.regex"),
            ("tests-empty", {"kind": "tests_pass", "expected": [], "parameters": {"suite": "unit", "scopePaths": ["src/"]}}, "expected"),
            ("tests-int", {"kind": "tests_fixed", "expected": [1], "parameters": {"suite": "unit", "scopePaths": ["src/"]}}, "expected[0]"),
            ("tests-duplicate", {"kind": "tests_preserve", "expected": ["tests.a", "tests.a"], "parameters": {"suite": "unit", "scopePaths": ["src/"]}}, "expected[1]"),
            ("tests-space", {"kind": "tests_fixed", "expected": [" tests.a"], "parameters": {"suite": "unit", "scopePaths": ["src/"]}}, "expected[0]"),
            ("sections-empty", {"kind": "markdown_sections", "path": "docs/a.md", "expected": []}, "expected"),
            ("sections-int", {"kind": "markdown_sections", "path": "docs/a.md", "expected": [1]}, "expected[0]"),
            ("sections-duplicate", {"kind": "markdown_sections", "path": "docs/a.md", "expected": ["结论", "结论"]}, "expected[1]"),
            ("sections-empty-alt", {"kind": "markdown_sections", "path": "docs/a.md", "expected": ["结论|"]}, "expected[0]"),
        ]
        for index, (name, assertion, field) in enumerate(cases):
            with self.subTest(case=name):
                path = self._write(
                    f"expected-{index}.json",
                    {"assertions": [{"assertionId": f"AC{index:02d}", **assertion}]},
                )
                code, report, stdout, _ = _run_check([path])
                self.assertEqual(code, 1, stdout)
                self.assertFalse(report["ok"])
                fields = [error.get("field", "") for error in report["errors"]]
                expected_field = f"assertions[0].{field}"
                self.assertTrue(
                    any(item == expected_field for item in fields),
                    f"{name}: expected field {expected_field!r}, got {report['errors']}",
                )

    def test_path_safety_negative_matrix(self):
        bad_paths = [
            "/etc/passwd",
            "../secret.txt",
            "a/../b.txt",
            "a/./b.txt",
            "a//b.txt",
            "./a.txt",
            "a/",
            "a\\b.txt",
            "C:/secret.txt",
            "C:\\secret.txt",
            "has\x00nul.txt",
            "has\x07bell.txt",
            " leading.txt",
            "trailing.txt ",
            "x" * 1025,
        ]
        for index, bad_path in enumerate(bad_paths):
            for kind in ("file_exists", "json_equals"):
                with self.subTest(index=index, kind=kind):
                    assertion = {
                        "assertionId": f"P{index:02d}",
                        "kind": kind,
                        "path": bad_path,
                    }
                    if kind == "json_equals":
                        assertion["expected"] = {}
                    path = self._write(f"path-{index}-{kind}.json", {"assertions": [assertion]})
                    code, report, stdout, _ = _run_check([path])
                    self.assertEqual(code, 1, stdout)
                    self.assertIn("assertions[0].path", [e.get("field") for e in report["errors"]])
        # A path_scope prefix may end in '/', but absolute/traversal prefixes fail.
        for index, bad_prefix in enumerate(["/web/", "../web/", "web//", "web/../x"]):
            path = self._write(
                f"prefix-{index}.json",
                {"assertions": [{"assertionId": f"S{index}", "kind": "path_scope", "expected": [bad_prefix]}]},
            )
            code, report, _, _ = _run_check([path])
            self.assertEqual(code, 1)
            self.assertIn("assertions[0].expected[0]", [e.get("field") for e in report["errors"]])

    def test_duplicate_ids_within_and_across_packs(self):
        first = self._write(
            "dup-a.json",
            {
                "assertions": [
                    {"assertionId": "AC01", "kind": "file_exists", "path": "a.txt"},
                    {"assertionId": "AC01", "kind": "file_absent", "path": "b.txt"},
                ]
            },
        )
        code, report, stdout, _ = _run_check([first])
        self.assertEqual(code, 1, stdout)
        self.assertEqual(len(report["errors"]), 1)
        error = report["errors"][0]
        self.assertEqual(error["field"], "assertions[1].assertionId")
        self.assertIn("duplicate assertionId 'AC01'", error["message"])
        self.assertIn("assertions[0]", error["message"])

        second_a = self._write(
            "cross-a.json",
            {"assertions": [{"assertionId": "AC01", "kind": "file_exists", "path": "a.txt"}]},
        )
        second_b = self._write(
            "cross-b.json",
            {"assertions": [{"assertionId": "AC01", "kind": "file_absent", "path": "b.txt"}]},
        )
        code, report, stdout, _ = _run_check([second_a, second_b])
        self.assertEqual(code, 1, stdout)
        self.assertEqual(report["packs"][0]["ok"], True)
        self.assertEqual(report["packs"][1]["ok"], False)
        self.assertEqual(report["errors"][0]["field"], "assertions[0].assertionId")
        self.assertIn("duplicate assertionId 'AC01'", report["errors"][0]["message"])
        self.assertIn(str(second_a), report["errors"][0]["message"])
        self.assertEqual(len(report["errors"]), 1)
        # The same pack passed twice is also a cross-pack duplicate.
        code, report, _, _ = _run_check([second_a, second_a])
        self.assertEqual(code, 1)
        self.assertIn("duplicate assertionId", report["errors"][0]["message"])

    def test_bad_json_json_values_utf8_and_missing_files(self):
        syntax = self._write("syntax.json", '{"assertions": [}')
        code, report, stdout, _ = _run_check([syntax])
        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        error = report["errors"][0]
        self.assertIn("invalid JSON", error["message"])
        self.assertEqual(error["line"], 1)
        self.assertIn("column", error)
        self.assertIn(str(syntax) + ":1:", _run_cli(["--check", str(syntax)])[1])

        top_array = self._write("array.json", "[]")
        code, report, _, _ = _run_check([top_array])
        self.assertEqual(code, 1)
        self.assertIn("top-level JSON value must be an object", report["errors"][0]["message"])

        invalid_utf8 = self._write("utf8.json", b'{"assertions": [\xff]}')
        code, report, _, _ = _run_check([invalid_utf8])
        self.assertEqual(code, 1)
        self.assertIn("not valid UTF-8", report["errors"][0]["message"])

        nan = self._write("nan.json", '{"assertions": [{"assertionId": "AC01", "kind": "json_equals", "path": "e.json", "expected": NaN}]}')
        code, report, _, _ = _run_check([nan])
        self.assertEqual(code, 1)
        self.assertIn("invalid JSON", report["errors"][0]["message"])
        self.assertIn("non-finite", report["errors"][0]["message"])

        duplicate = self._write(
            "dupkey.json",
            '{"assertions": [{"assertionId": "AC01", "kind": "file_exists", "path": "a.txt", "kind": "file_absent"}]}',
        )
        code, report, _, _ = _run_check([duplicate])
        self.assertEqual(code, 1)
        self.assertIn("duplicate JSON object key", report["errors"][0]["message"])

        missing = self.root / "does-not-exist.json"
        code, report, stdout, _ = _run_check([missing])
        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        self.assertIn("cannot read assertion pack", report["errors"][0]["message"])

    def test_multiple_paths_continue_and_report_every_pack(self):
        good1 = self._write(
            "good1.json",
            {"assertions": [{"assertionId": "G1", "kind": "file_exists", "path": "a.txt"}]},
        )
        bad = self._write(
            "bad.json",
            {"assertions": [{"assertionId": "B1", "kind": "magic"}]},
        )
        good2 = self._write(
            "good2.json",
            {"assertions": [{"assertionId": "G2", "kind": "file_absent", "path": "b.txt"}]},
        )
        code, report, stdout, _ = _run_check([good1, bad, good2])
        self.assertEqual(code, 1, stdout)
        self.assertEqual(report["checked"], 3)
        self.assertEqual([pack["ok"] for pack in report["packs"]], [True, False, True])
        self.assertEqual(len(report["errors"]), 1)
        self.assertEqual(report["errors"][0]["path"], str(bad))
        self.assertEqual(report["errors"][0]["field"], "assertions[0].kind")
        code, human, _ = _run_cli(["--check", str(good1), str(bad), str(good2)])
        self.assertEqual(code, 1)
        self.assertIn("3 pack(s) checked: 2 valid, 1 invalid, 1 error(s), 0 warning(s)", human)
        self.assertIn(f"OK {good1}", human)
        self.assertIn(f"OK {good2}", human)
        self.assertIn("ERROR ", human)

    def test_cli_usage_errors_and_no_writes(self):
        before = _tree_state(self.root)
        for argv in ([], ["--check"], ["--check", "a.json", "--list-kinds"]):
            with self.subTest(argv=argv):
                stdout, stderr = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as raised:
                        assertion_pack.main(argv)
                self.assertEqual(raised.exception.code, 2)
        code, help_text, _ = _run_cli(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("--check", help_text)
        self.assertIn("--list-kinds", help_text)
        self.assertEqual(_tree_state(self.root), before)

    def test_direct_validate_and_check_helpers(self):
        path = self._write("direct.json", _all_kind_pack())
        result = validate_pack(path)
        self.assertTrue(result.ok)
        self.assertEqual(result.assertions, 16)
        self.assertEqual(result.acceptance_id, "AC-CUSTOM")
        self.assertEqual(result.errors, [])
        report = check_paths([path])
        self.assertTrue(report["ok"])
        self.assertEqual(report["checked"], 1)
        self.assertEqual(report["packs"][0]["path"], str(path))


class AssertionPackRegressionTests(unittest.TestCase):
    def test_t42_load_assertion_pack_unchanged(self):
        expected_counts = [4, 2, 3, 3, 6, 4, 3, 4, 4]
        specs = []
        for path, count in zip(T42_PACKS, expected_counts):
            loaded = load_assertion_pack(path)
            self.assertEqual(len(loaded), count, path.name)
            specs.extend(loaded)
        self.assertEqual(len(specs), 33)
        self.assertEqual(len({spec.assertion_id for spec in specs}), 33)
        self.assertEqual(
            {spec.kind for spec in specs},
            {"json_equals", "file_not_modified", "path_scope", "no_path_changes"},
        )

    def test_custom_load_assertion_pack_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "custom.json"
            path.write_text(json.dumps(_all_kind_pack()), encoding="utf-8")
            specs = load_assertion_pack(path)
            self.assertEqual(len(specs), 16)
            self.assertEqual(specs[0].assertion_id, "AC-CUSTOM")
            self.assertEqual(specs[0].kind, "file_exists")
            json_spec = next(spec for spec in specs if spec.kind == "json_equals")
            self.assertEqual(json_spec.parameters, {"pointer": "/expected/value"})


if __name__ == "__main__":
    unittest.main()
