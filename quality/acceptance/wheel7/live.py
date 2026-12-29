"""Real Chrome and in-process CoordinatorApp replay of design cases T05 and T06."""

import hashlib
import json
import unittest
from copy import deepcopy

from ..journeys import REVIEWER, Scenario
from . import DESCRIPTIONS, settings


class SevenCriteria(Scenario):
    def settings(self, name):
        self.assertEqual(name, "wheel")
        return settings()

    def _verify_trails(self, report):
        records = {item["evidenceId"]: item for item in report["evidence"]}
        traces = report["methodTrace"]
        self.assertEqual(len(traces), 52)
        fixtures = self.config["catalog"]["fixtures"]
        for check in report["checks"]:
            self.assertEqual(check["comparisonSource"], "COORDINATOR_RECOMPUTED")
            key = check["checkId"]
            fixture = fixtures[key + "@1"]
            for revision, field in (("W0", "baselineObservation"), ("W1", "observation")):
                steps = [t for t in traces if (t["checkId"], t["instanceId"], t["workspaceRev"])
                         == (key, check["instanceId"], revision)]
                self.assertEqual(len(steps), 2)
                observed = {}
                for step in steps:
                    for ref in step["evidenceIds"]:
                        self.assertIn(ref, check["evidenceIds"])
                        record = records[ref]
                        preview = self.call(self.report + "/evidence/" + ref, actor=REVIEWER)
                        path = self.root / report["attemptId"] / ref.split(":")[-1]
                        raw = path.read_bytes()
                        self.assertEqual(preview["digest"], "sha256:" + hashlib.sha256(raw).hexdigest())
                        if record["kind"] == "screenshot":
                            self.assertTrue(raw.startswith(b"\x89PNG"))
                        else:
                            observed[record["kind"]] = json.loads(raw)
                nav = observed["navigation"]
                self.assertEqual([nav["width"], nav["height"]], fixture["viewport"])
                if "session" in fixture:
                    self.assertEqual(observed["interactionTrail"], check[field]["value"])

    def test_t05_seven_criteria(self):
        data = self.start("wheel")
        with self.branch():
            # A forged success cannot override the actual second mobile result.
            bad = deepcopy(data)
            phone = next(c for c in bad["checks"] if c["checkId"] == "wheel.phone320")
            phone["observation"]["value"][-2]["visible"] = False
            self.settle(bad, "UNKNOWN", "RESULT_CONFLICT")
        with self.branch():
            bad = deepcopy(data)
            # A failing negative is ineligible if it failed on an unrelated step.
            control = bad["controlDetails"]["wheel.phone390"]
            events = deepcopy(control["positive"]["value"])
            events[1]["enabled"] = False
            control["negative"]["value"] = events
            self.settle(bad, "UNKNOWN", "SELF_CHECK_FAILED")
        report = self.settle(data)
        self.assertEqual(report["summary"]["required"], {"total": 7, "passed": 7, "failed": 0, "unknown": 0})
        self.assertEqual([p["criterionId"] for p in report["criteria"]],
                         [f"AC{i:02d}" for i in range(1, len(DESCRIPTIONS) + 1)])
        self.assertEqual(len(report["checks"]), 13)
        self.assertEqual(report["controlSummary"]["DETECTED"], 9)
        self.assertEqual(report["depthReview"]["counterexamples"]["counts"]["DETECTED"], 9)
        self._verify_trails(report)
        sessions = {c["checkId"]: c["observation"]["value"] for c in report["checks"]}
        for key, width in (("wheel.phone320", 320), ("wheel.phone390", 390)):
            trail = sessions[key]
            self.assertEqual(trail[-1]["width"], width)
            self.assertEqual([e["event"] for e in trail], [
                "initial", "tapAdd", "add", "tapEdit", "rename", "tapRemove", "remove",
                "tapSpin", "draw", "read", "tapSpin", "draw", "read", "layout",
            ])
            self.assertEqual(trail[6]["inputs"], ["B2", "C"])
            self.assertEqual(trail[6]["sectors"], ["B2", "C"])
            draws = [item for item in trail if item["event"] == "draw"]
            self.assertEqual([d["completions"] for d in draws],
                             [[{"round": "1", "text": "B2"}], [{"round": "2", "text": "C"}]])
            self.assertEqual([d["text"] for d in draws], ["B2", "C"])

    def test_t06_wrong_boundary_and_stationary(self):
        for candidate, outcome, reason, criterion in (
            ("previous-prize", "FAIL", "PRIZE_MISMATCH", "AC05"),
            ("boundary", "UNKNOWN", "SECTOR_BOUNDARY", "AC05"),
            ("stationary", "FAIL", "NO_MOTION", "AC03"),
        ):
            with self.subTest(candidate=candidate):
                report = self.settle(self.start("wheel", candidate), outcome, reason)
                affected = [c for c in report["checks"] if reason in c["reasonCodes"]]
                self.assertEqual([c["criterionId"] for c in affected], [criterion] * 3)
                if candidate == "previous-prize":
                    first = affected[0]["observation"]
                    self.assertEqual([first[k] for k in ("pointerDeg", "rotationDeg", "localDeg")], [0, 210, 150])
                    self.assertEqual((first["expectedPrize"], first["displayed"]), ("B", "A"))
                    self.assertEqual([p["criterionId"] for p in report["criteria"] if p["status"] != "PASS"],
                                     ["AC05"])

    def test_hidden_second_mobile_result(self):
        report = self.settle(self.start("wheel", "hidden-result"), "FAIL", "INTERACTION_MISMATCH")
        failed = [c for c in report["checks"] if c["status"] == "FAIL"]
        self.assertEqual([c["checkId"] for c in failed], ["wheel.phone320", "wheel.phone390"])
        for check in failed:
            events = [e for e in check["observation"]["value"] if e["event"] == "read"]
            self.assertEqual([e["visible"] for e in events], [True, False])

    def test_no_browser(self):
        report = self.settle(self.start("wheel", browser=False), "UNKNOWN", "BROWSER_UNAVAILABLE")
        self.assertEqual(report["summary"]["required"]["unknown"], 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
