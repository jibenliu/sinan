"""Acceptance catalog metadata for the simple-mode check cards."""

from __future__ import annotations

import unittest

from node.core.application.verifier import AssertionSpec
from node.runner import acceptance_catalog_for_specs


class AcceptanceCatalogTests(unittest.TestCase):
    def test_groups_by_acceptance_prefix_and_summarizes(self):
        catalog = acceptance_catalog_for_specs([
            AssertionSpec(
                "AC01",
                "file_contains",
                path="web/index.html",
                expected="Hello from AgentConsistency",
            ),
            AssertionSpec("AC01-EXTRA", "file_exists", path="web/index.html"),
            AssertionSpec("AC02", "file_exists", path="index.html"),
        ])
        self.assertEqual([item["acceptanceId"] for item in catalog], ["AC01", "AC02"])
        self.assertEqual(catalog[0]["assertionCount"], 2)
        self.assertEqual(catalog[0]["assertionIds"], ["AC01", "AC01-EXTRA"])
        self.assertIn("web/index.html contains", catalog[0]["summary"])
        self.assertIn("Hello from AgentConsistency", catalog[0]["summary"])
        self.assertIn("+1 more check", catalog[0]["summary"])
        self.assertEqual(catalog[1]["summary"], "index.html exists")
        self.assertEqual(catalog[1]["assertionCount"], 1)
        self.assertEqual(catalog[0]["paths"], ["web/index.html"])
        self.assertEqual(catalog[1]["paths"], ["index.html"])

    def test_group_preserves_each_protection_and_document_target(self):
        catalog = acceptance_catalog_for_specs([
            AssertionSpec(assertion_id="AC09-1", kind="file_exists", path="docs/plan.md"),
            AssertionSpec(assertion_id="AC09-2", kind="no_path_changes", expected=["private/"]),
            AssertionSpec(assertion_id="AC09-3", kind="file_not_modified", path="settings.py"),
        ])
        self.assertEqual(catalog[0]["targets"], [
            {"kind": "file_exists", "paths": ["docs/plan.md"]},
            {"kind": "no_path_changes", "paths": ["private/"]},
            {"kind": "file_not_modified", "paths": ["settings.py"]},
        ])

    def test_empty_specs_yield_no_catalog(self):
        self.assertEqual(acceptance_catalog_for_specs([]), [])
        self.assertEqual(acceptance_catalog_for_specs(None), [])  # type: ignore[arg-type]

    def test_path_scope_and_no_path_changes_contribute_paths(self):
        catalog = acceptance_catalog_for_specs([
            AssertionSpec("AC03", "file_exists", path="docs/analysis.md"),
            AssertionSpec("AC04", "path_scope", expected=["docs/"]),
            AssertionSpec("AC05", "no_path_changes", expected=["src/", "tests/"]),
        ])
        by_id = {item["acceptanceId"]: item for item in catalog}
        self.assertEqual(by_id["AC03"]["paths"], ["docs/analysis.md"])
        self.assertEqual(by_id["AC04"]["paths"], ["docs/"])
        self.assertEqual(by_id["AC05"]["paths"], ["src/", "tests/"])

    def test_test_suite_assertions_scope_paths_and_summary(self):
        catalog = acceptance_catalog_for_specs([
            AssertionSpec(
                "AC06",
                "tests_fixed",
                expected=["tests.test_calc.CalcTests.test_add"],
                parameters={"suite": "unit", "scopePaths": ["src/calc.py"]},
            ),
            AssertionSpec(
                "AC07",
                "tests_preserve",
                expected=["tests.test_calc.CalcTests.test_identity"],
                parameters={"suite": "unit", "scopePaths": ["src/"]},
            ),
        ])
        by_id = {item["acceptanceId"]: item for item in catalog}
        self.assertEqual(by_id["AC06"]["paths"], ["src/calc.py"])
        self.assertIn("suite unit", by_id["AC06"]["summary"])
        self.assertIn("fail on W0 and pass on W1", by_id["AC06"]["summary"])
        self.assertIn("pass on W0 and W1", by_id["AC07"]["summary"])


if __name__ == "__main__":
    unittest.main()
