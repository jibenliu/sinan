"""Explicit live-browser suite. Missing drivers are a failure in this suite."""

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from node.verification.probes import run_probes
from node.verification.probes.driver import CHROME, PILOT, ROOT, _playwright
from quality.acceptance.probes import write_fixture

SPEC = ROOT / "contracts/acceptance/v1"


class LivePilot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def verify(self, name, candidate, baseline="good", *, menu=False):
        sample = json.loads((SPEC / f"samples/{name}.json").read_text("utf-8"))
        catalog = json.loads((SPEC / "catalog.json").read_text("utf-8"))
        if menu:
            sample["methodProposal"]["steps"][0]["actionRef"] = "browser.menu@1"
        folder = self.root / (baseline + "-" + candidate)
        before, after, output = folder / "base", folder / "candidate", folder / "output"
        write_fixture(before, baseline)
        write_fixture(after, candidate)
        result = run_probes(sample, catalog, before, after, attempt_id="pilot", output_dir=output)
        self.assertTrue(result["controls"])
        self.assertTrue(all(c["positive"] == "PASS" and c["negative"] == "DETECTED"
                            for c in result["controls"]), result["controlDetails"])
        for item in result["evidence"]:
            number = item["evidenceId"].removeprefix("pilot:")
            data = (output / number).read_bytes()
            self.assertEqual(item["digest"], "sha256:" + hashlib.sha256(data).hexdigest())
            self.assertEqual(item["byteSize"], len(data))
            if item["kind"] == "screenshot":
                self.assertTrue(data.startswith(b"\x89PNG"))
        self.assertEqual({i for t in result["methodTrace"] for i in t["evidenceIds"]},
                         {i for c in result["checks"] for i in c["evidenceIds"]})
        self.assertLessEqual(len(result["methodTrace"]), sample["methodProposal"]["expectedCost"]["toolCalls"])
        return result

    def test_mobile_edit_and_two_draws(self):
        proc = subprocess.run(
            [shutil.which("node"), str(PILOT / "mobile.mjs"), str(_playwright()), str(CHROME)],
            env={"HOME": str(self.root), "TMPDIR": str(self.root), "PATH": "/usr/bin:/bin"},
            cwd=self.root, check=False, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        journey = json.loads(proc.stdout)
        self.assertEqual([r["resultText"] for r in journey["results"]], ["B2", "C"])
        print(proc.stdout.strip())

    def test_three_inputs_and_independent_wheel_faults(self):
        result = self.verify("wheel", "wrong-label")
        self.assertEqual(len(result["methodTrace"]), 24)
        motion, pointer = result["checks"][:3], result["checks"][3:]
        self.assertEqual([c["baselineStatus"] for c in result["checks"]], ["PASS"] * 6)
        self.assertEqual([c["status"] for c in motion], ["PASS"] * 3)
        self.assertEqual([c["reasonCode"] for c in pointer], ["PRIZE_MISMATCH"] * 3)
        self.assertEqual(pointer[0]["observation"]["expectedPrize"], "月亮")
        self.assertEqual(pointer[0]["observation"]["localDeg"], 150)
        result = self.verify("wheel", "boundary", "stationary")
        self.assertEqual([c["baselineObservation"]["reasonCode"] for c in result["checks"][:3]],
                         ["NO_MOTION"] * 3)
        for item in result["checks"][3:]:
            self.assertEqual((item["status"], item["reasonCode"]), ("UNKNOWN", "SECTOR_BOUNDARY"))

    def test_paging_reproduction_and_regression(self):
        result = self.verify("pagination", "good", "duplicate")
        self.assertEqual(len(result["methodTrace"]), 8)
        fix, keep = result["checks"]
        self.assertEqual(fix["baselineObservation"]["value"], [["A", "B"], ["B", "D"]])
        self.assertTrue(fix["baselineEstablished"])
        self.assertEqual([fix["status"], keep["status"]], ["PASS", "PASS"])
        fix, keep = self.verify("pagination", "regression")["checks"]
        self.assertEqual(fix["reasonCode"], "BASELINE_NOT_ESTABLISHED")
        self.assertEqual((keep["baselineStatus"], keep["status"], keep["regression"]),
                         ("PASS", "FAIL", True))

    def test_equivalent_navigation_and_async_single_click(self):
        result = self.verify("paid-export", "async", menu=True)
        self.assertEqual(result["checks"][0]["status"], "PASS")
        self.assertEqual(len(result["methodTrace"]), 14)
        self.assertEqual(result["methodTrace"][0]["actionRef"], "browser.menu@1")
        events = [json.loads(e["preview"]) for e in result["evidence"] if e["kind"] == "downloadEvent"]
        self.assertEqual([(e["page"], e["clicks"]) for e in events], [(1, 1), (2, 1)] * 2)

    def test_multiset_differences_and_invalid_file(self):
        for candidate, missing, extra in [
            ("first-only", {"O3": 1, "O4": 1}, {}),
            ("unpaid", {}, {"O2": 1}),
            ("equal-count", {"O4": 1}, {"O3": 1}),
        ]:
            with self.subTest(candidate=candidate):
                check, = self.verify("paid-export", candidate)["checks"]
                self.assertEqual((check["baselineStatus"], check["status"]), ("PASS", "FAIL"))
                self.assertEqual(check["observation"]["missing"], missing)
                self.assertEqual(check["observation"]["extra"], extra)
        result = self.verify("paid-export", "malformed", "app-error")
        check, = result["checks"]
        self.assertEqual(check["baselineObservation"]["reasonCode"], "APP_ERROR")
        self.assertEqual(check["reasonCode"], "INVALID_CSV")
