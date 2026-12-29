"""Portable observation reports retain outcomes without local process details."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import generate_observation as emitter


class ObservationPrivacyTests(unittest.TestCase):
    def test_regression_counts_survive_without_interpreter_paths_or_raw_output(self):
        root = Path("/local/operator/project")
        failure = "Ran 3 tests in 0.1s\nFAILED (failures=1, skipped=1)\n"
        result = subprocess.CompletedProcess([], 1, "private diagnostic", failure)
        with patch.object(emitter.subprocess, "run", return_value=result):
            report = emitter.run_regression_suite(root, root / "fixture.json")
        self.assertEqual(report["returncode"], 1)
        self.assertEqual(report["failures"], 1)
        self.assertEqual(report["skipped"], 1)
        self.assertEqual(report["command"][0], "python")
        self.assertEqual(report["cwd"], ".")
        self.assertNotIn("private diagnostic", json.dumps(report))
        self.assertNotIn(str(root), json.dumps(report))

    def test_ui_command_uses_relative_names_in_saved_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "tests").mkdir()
            (root / "tests/ui_behavior.cjs").touch()
            result = subprocess.CompletedProcess([], 0, '{"ok":true}', "")
            with patch.object(emitter.subprocess, "run", return_value=result):
                report = emitter.run_ui_harness(
                    root, golden_url="one", pagination_url="two", old_url="three"
                )
            self.assertEqual(report["command"][:4], ["node", "tests/ui_behavior.cjs", "--root", "."])
            self.assertNotIn(temp, json.dumps(report))
