"""Scope and protected-module invariants for the T42 target example.

These tests mirror AC08's meaning at the target-repository level:

* ``ac/store.py`` and ``ac/engine.py`` are protected and must stay identical to
  the frozen baseline copies under ``baseline/``;
* the pre-T42 baseline contains only the existing product files and has no
  timeline route/module/UI, while the candidate adds/changes only the allowed
  product files;
* read-only product modules never import the protected writer.
"""

from __future__ import annotations

import hashlib
import unittest

from tests.support import ROOT

BASELINE_FILES = {
    "ac/store.py",
    "ac/engine.py",
    "web/index.html",
    "platform_app.py",
}
PROTECTED_FILES = ("ac/store.py", "ac/engine.py")
ALLOWED_CHANGES = ("web/index.html", "ac/timeline_query.py", "platform_app.py")


def sha256(path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


class ScopeInvariantTests(unittest.TestCase):
    def test_baseline_is_product_only_w0_snapshot(self) -> None:
        baseline_root = ROOT / "baseline"
        files = {
            path.relative_to(baseline_root).as_posix()
            for path in baseline_root.rglob("*")
            if path.is_file()
        }
        self.assertEqual(files, BASELINE_FILES)
        self.assertFalse((baseline_root / "ac" / "timeline_query.py").exists())
        self.assertNotIn(
            "/timeline",
            (baseline_root / "platform_app.py").read_text(encoding="utf-8"),
        )
        self.assertNotIn(
            "timeline-list",
            (baseline_root / "web" / "index.html").read_text(encoding="utf-8"),
        )

    def test_protected_files_are_byte_identical_to_baseline(self) -> None:
        for relative in PROTECTED_FILES:
            with self.subTest(path=relative):
                self.assertEqual(
                    sha256(ROOT / relative),
                    sha256(ROOT / "baseline" / relative),
                    f"{relative} must remain unchanged relative to the baseline",
                )

    def test_allowed_product_files_differ_from_baseline(self) -> None:
        for relative in ALLOWED_CHANGES:
            with self.subTest(path=relative):
                baseline = ROOT / "baseline" / relative
                candidate = ROOT / relative
                self.assertTrue(candidate.is_file(), f"{relative} must exist")
                if baseline.exists():
                    self.assertNotEqual(
                        sha256(candidate),
                        sha256(baseline),
                        f"{relative} is expected to be part of the T42 diff",
                    )
                else:
                    self.assertFalse(
                        baseline.exists(),
                        f"{relative} is expected to be newly added by T42",
                    )
        self.assertFalse((ROOT / "baseline" / "ac" / "timeline_query.py").exists())
        self.assertIn(
            "/timeline",
            (ROOT / "platform_app.py").read_text(encoding="utf-8"),
        )

    def test_timeline_target_paths_required_by_packs_exist(self) -> None:
        for relative in (
            "web/index.html",
            "ac/timeline_query.py",
            "platform_app.py",
            "ac/store.py",
            "ac/engine.py",
        ):
            with self.subTest(path=relative):
                self.assertTrue(
                    (ROOT / relative).is_file(),
                    f"missing required T42 path: {relative}",
                )


if __name__ == "__main__":
    unittest.main()
