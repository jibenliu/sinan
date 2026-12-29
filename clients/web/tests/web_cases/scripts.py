"""Scripts for WebClientTests."""

import shutil
import subprocess
import unittest

from .sources import TEST_DIR, WEB_DIR, classic_paths


class ScriptCases:
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_javascript_syntax(self):
        web_dir = WEB_DIR
        scripts = [web_dir / path[1:] for path in classic_paths()]
        scripts.append(web_dir / "sw.js")
        scripts.extend(sorted((web_dir / "console").rglob("*.js")))
        self.assertGreater(len(scripts), 2)
        for script in scripts:
            with self.subTest(script=script.relative_to(web_dir)):
                result = subprocess.run(
                    ["node", "--check", str(script)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_console_behavior_script(self):
        script = (
            TEST_DIR / "console_behavior.mjs"
        )
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("console behaviour checks passed", result.stdout)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_wizard_behavior_script(self):
        script = TEST_DIR / "wizard_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("wizard behaviour checks passed", result.stdout)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_projects_behavior_script(self):
        script = TEST_DIR / "projects_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("project behaviour checks passed", result.stdout)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_client_behaviour_script(self):
        script = TEST_DIR / "client_behavior.cjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("client behaviour checks passed", result.stdout)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_service_worker_behaviour_script(self):
        script = TEST_DIR / "sw_behavior.cjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("service worker checks passed", result.stdout)


    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_control_behavior_script(self):
        script = TEST_DIR / "control_behavior.mjs"
        result = subprocess.run(
            ["node", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertIn("Stage 4 control behaviour checks passed", result.stdout)
