"""Tests for delivery documentation in a checkout or a standalone export."""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout

from scripts import check_docs_status as checker


class DocsStatusCheckerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "source"
        self.docs = self.root / "docs"
        self.index = self.docs / "README.md"
        self.page = self.docs / "pilot" / "guide.md"
        self.page.parent.mkdir(parents=True)
        self.index.write_text("[Guide](pilot/guide.md#pilot-guide)\n")
        self.page.write_text("# Pilot guide\n[Home](../README.md)")

    def codes(self):
        return {i["code"] for i in checker.run_checks(self.docs)["issues"]}

    def test_real_repo_passes(self):
        report = checker.run_checks(checker.DEFAULT_DOCS_DIR)
        self.assertTrue(report["ok"], report["issues"])
        self.assertGreater(report["summary"]["linksChecked"], 0)
        self.assertGreater(report["summary"]["readmeIndexed"], 0)

    def test_standalone_copy_passes(self):
        self.assertEqual(self.codes(), set())

    def test_broken_relative_link_detected(self):
        self.page.write_text("# Pilot guide\n[Bad link](bad%20path.md)")
        self.assertEqual(self.codes(), {"missing-link"})

    def test_missing_heading_detected(self):
        self.page.write_text("# Different name")
        self.assertEqual(self.codes(), {"missing-heading"})

    def test_readme_index_gap_detected(self):
        self.index.write_text("No links here")
        self.assertEqual(self.codes(), {"missing-index-entry"})

    def test_links_in_examples_are_not_live(self):
        self.page.write_text("# Pilot guide\n~~~text\n[Example](file.md)\n~~~\n\x60[Example](file.md)\x60")
        self.assertEqual(self.codes(), set())

    def test_checks_component_readmes_in_export(self):
        (self.root / "pyproject.toml").touch()
        (self.root / "README.md").write_text("[Bad](docs/missing.md)")
        self.assertEqual(self.codes(), {"missing-link"})

    def test_symlink_and_encoded_parent_escape(self):
        outside = self.root.parent / "outside.md"
        outside.touch()
        (self.docs / "link.md").symlink_to(outside)
        self.page.write_text("# Pilot guide\n[Bad](../link.md)\n[Also bad](../../%2e%2e/outside.md)")
        self.assertEqual(self.codes(), {"outside-source", "symlink"})

    def test_local_paths_in_code_are_flagged_without_leaking_content(self):
        private = "/".join(("", "Users", "sample-profile", "example"))
        self.page.write_text("# Pilot guide\n~~~\n" + private + "\n~~~\n[Link](file:" + "//" + private + ")")
        self.assertEqual(self.codes(), {"local-path", "nonportable-link"})
        result = json.dumps(checker.run_checks(self.docs))
        self.assertNotIn("sample-profile", result)
        self.assertNotIn(str(self.root), result)

    def test_generated_reports_detected(self):
        generated = self.docs / "evidence"
        generated.mkdir()
        (generated / "report.json").write_text("{}")
        self.assertEqual(self.codes(), {"internal-material"})

    def test_stale_placeholder_detected(self):
        self.page.write_text("# Pilot guide\nTODO finish the guide")
        self.assertEqual(self.codes(), {"placeholder"})

    def test_optional_web_digest(self):
        self.index.write_text(self.index.read_text() + "abcdef123456")
        self.assertTrue(checker.run_checks(self.docs, expected_web_digest="abcdef123456")["ok"])
        self.assertFalse(checker.run_checks(self.docs, expected_web_digest="000000000000")["ok"])

    def test_cli_json_and_exit_codes(self):
        for expected in (0, 1, 2):
            with self.subTest(expected=expected), redirect_stdout(io.StringIO()) as stream:
                actual = checker.main(["--check", "--json", "--docs-dir", str(self.docs)])
                self.assertEqual(actual, expected)
                result = json.loads(stream.getvalue())
                self.assertEqual(result["ok"], expected == 0)
                self.assertEqual(result["schema"], checker.SCHEMA)
                self.assertNotIn(str(self.root), stream.getvalue())
            if expected == 0:
                self.index.write_text("[Bad](gone.md)")
            elif expected == 1:
                self.index.unlink()

    def test_json_report_is_bounded_and_has_summary(self):
        self.page.write_text("# Pilot guide\n" + "[Bad](gone.md)\n" * 100)
        report = checker.run_checks(self.docs)
        self.assertEqual(report["summary"]["issues"], 100)
        self.assertEqual(len(report["issues"]), checker.MAX_ISSUES)


if __name__ == "__main__":
    unittest.main()
