"""Markdown heading checks for the ANALYSIS_DOC delivery profile."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from node.core.application.verifier import AssertionSpec, DeterministicVerifier
from node.workspace import LocalWorkspaceManager


class MarkdownSectionTests(unittest.TestCase):
    def _report(self, text: str | None, expected: list[str]):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            repo.mkdir()
            (repo / "README.md").write_text("baseline", encoding="utf-8")
            manager = LocalWorkspaceManager(root / "workspaces")
            handle = manager.prepare(str(repo))
            if text is not None:
                path = Path(handle.working_copy) / "docs" / "analysis.md"
                path.parent.mkdir(parents=True)
                path.write_text(text, encoding="utf-8")
            report = DeterministicVerifier(manager).verify(
                handle,
                [
                    AssertionSpec(
                        "AC06",
                        "markdown_sections",
                        path="docs/analysis.md",
                        expected=expected,
                    )
                ],
            )
            return report.assertion_results[0]

    def test_required_sections_with_language_alternatives(self):
        text = """# Technical analysis

## Conclusion
Use snapshots.

## Scope
Only the create wizard.

## Design
Material references.

## Tests
Add local tests.

## History
Preserve existing checks.

## Risks
Remote content can change.

## References
- material:0123456789abcdef
"""
        expected = [
            "结论|Conclusion",
            "目标|Scope",
            "设计|Design",
            "测试|Test",
            "历史|History",
            "风险|Risk",
            "参考|Reference",
        ]
        row = self._report(text, expected)
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(row["actual"]["missing"], [])
        self.assertIn("Conclusion", row["actual"]["headings"])

    def test_keyword_only_in_body_does_not_satisfy_section(self):
        text = "# Analysis\n\nThis body mentions risks and references only.\n"
        row = self._report(text, ["风险|Risk", "参考|Reference"])
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["actual"]["missing"], ["风险|Risk", "参考|Reference"])
        self.assertEqual(row["actual"]["headings"], ["Analysis"])

    def test_missing_section_and_missing_file_fail(self):
        row = self._report("## 结论\n\nDone.\n", ["结论", "风险|Risk"])
        self.assertEqual(row["status"], "FAIL")
        self.assertEqual(row["actual"]["missing"], ["风险|Risk"])
        missing = self._report(None, ["结论"])
        self.assertEqual(missing["status"], "FAIL")
        self.assertEqual(missing["actual"]["missing"], ["结论"])

    def test_nested_and_trailing_hash_headings(self):
        text = "## 1. 结论 ###\n### 2.1 风险\n"
        row = self._report(text, ["结论", "风险"])
        self.assertEqual(row["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
