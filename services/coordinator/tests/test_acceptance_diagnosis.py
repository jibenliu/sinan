"""C1/C3 decisions on real B3 comparisons and a browser-disabled probe run."""

from __future__ import annotations

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from node.verification.probes import run_probes
from quality.acceptance.probes import write_fixture
from ..acceptance.boundary import BoundaryError, check_revision, freeze
from ..acceptance.diagnosis import decide, diagnose
from ..acceptance.evaluation import evaluate
from ..acceptance.planning import compile_method
from ..sops import sha256_digest
from .test_acceptance_evaluation import VECTORS, observation, transcript


def pagination(pages=None):
    fault = observation("page.unique", pages or VECTORS["page.unique"]["negative"], "FAIL", "ORDER_MISMATCH")
    return transcript(overrides={("page.unique", "W1"): fault})


def wheel(rotation):
    # Vary stopping angle within the very same winning sector.
    key = "wheel.pointer.agrees"
    obs = observation(key, {"rotation": rotation, "display": "星星"}, "FAIL", "PRIZE_MISMATCH")
    baseline = observation(key, VECTORS[key]["negative"], "FAIL", "PRIZE_MISMATCH")
    return transcript("wheel", overrides={(key, "W0"): baseline, (key, "W1"): obs})


def settled(args, candidate="a", number=1):
    report = evaluate(**args)
    return {**report, "attemptId": args["attempt_id"], "attemptNo": number,
            "contractDigest": sha256_digest("contract"), "baselineDigest": sha256_digest("baseline"),
            "candidateDigest": sha256_digest(candidate), "artifactRef": "sealed-" + candidate, "goalVersion": "1"}


def inputs(args=None, candidate="a", number=1):
    args = args or pagination()
    sample = args["sample"]
    sample["effectivePolicy"].update(allowAutoRework=True, maxReworks=3, maxReverifies=1)
    report = settled(args, candidate, number)
    failures = diagnose(report)["failures"]
    proposal = {
        "evidenceIds": failures[0]["evidenceIds"], "method": "Use an exclusive cursor",
        "expectedImprovement": "Page two starts at C",
        "expectedCost": {"toolCalls": 2, "durationMs": 1000, "modelCostMicros": 0},
    } if failures else None
    return dict(sample=sample, report=report, policy=deepcopy(sample["effectivePolicy"]),
                authorized=True, metered=True, proposal=proposal,
                spent={"toolCalls": 8, "durationMs": 100, "modelCostMicros": 0})


class DiagnosisTests(unittest.TestCase):
    def pause(self, args, reason):
        decision = decide(**args)
        self.assertEqual((decision["action"], decision["reasonCode"]), ("PAUSE", reason))
        self.assertIsNone(decision["proposal"])

    def test_confirmed_product_failure_and_frozen_feedback(self):
        args = inputs()
        before = deepcopy(args)
        decision = decide(**args)
        self.assertEqual((decision["category"], decision["action"]), ("PRODUCT", "REWORK"))
        self.assertEqual(decision["expectedCost"], {"toolCalls": 10, "durationMs": 41000, "modelCostMicros": 0})
        self.assertEqual(decision["remainingBudget"],
                         {"toolCalls": 32, "durationMs": 299900, "modelCostMicros": 0,
                          "reworks": 3, "reverifies": 1})
        failure, = decision["failures"]
        self.assertEqual(failure["actual"]["pages"], VECTORS["page.unique"]["negative"])
        self.assertEqual(failure["expected"], {"orderedIds": ["A", "B", "C", "D"]})
        self.assertEqual(failure["steps"], ["browser.open@1", "project.paging@1"])
        self.assertEqual(failure["sourceRef"], "req:pagination:1#p1")
        self.assertEqual(decision, decide(**args))
        decision["scope"]["allow"].clear()
        decision["proposal"]["evidenceIds"].clear()
        failure["expected"].clear()
        failure["actual"]["pages"].clear()
        self.assertEqual(args, before)

    def test_t16_authorization_is_explicit_and_scope_cannot_be_proposed(self):
        args = inputs()
        for changes, reason in (
            ({"authorized": False}, "NOT_AUTHORIZED"),
            ({"authorized": 1}, "NOT_AUTHORIZED"),
            ({"policy": None}, "NOT_AUTHORIZED"),
            ({"policy": {**args["policy"], "allowAutoRework": False}}, "POLICY_CHANGED"),
            ({"policy": {**args["policy"], "policyVersion": "new@2"}}, "POLICY_CHANGED"),
            ({"policy": {**args["policy"], "allowedActions": []}}, "POLICY_CHANGED"),
            ({"proposal": {**args["proposal"], "scope": ["tests/"]}}, "INVALID_PROPOSAL"),
        ):
            with self.subTest(changes=changes):
                self.pause({**args, **changes}, reason)
        args["sample"]["effectivePolicy"]["allowAutoRework"] = False
        self.pause(args, "NOT_AUTHORIZED")
        sample = pagination()["sample"]  # original opt-out, even for an opted-in project
        self.pause({**args, "sample": sample}, "NOT_AUTHORIZED")

    def test_t16_two_corrections_without_progress_even_with_fresh_observations(self):
        first, second, third = [inputs(wheel(angle), candidate, i)
                                for i, (angle, candidate) in enumerate(((210, "a"), (211, "b"), (212, "c")), 1)]
        prior = []
        for i, args in enumerate((first, second, third)):
            args["proposal"].update(method=("Bind label", "Normalize final angle", "Check sector offset")[i],
                                    expectedImprovement="Display 月亮")
            args.update(reworks=i, previous=prior.copy(), history=[a["report"] for a in (first, second)[:i]])
            result = decide(**args)
            self.assertEqual(result["noProgressRounds"], i)
            self.assertEqual(result["action"], "REWORK" if i < 2 else "PAUSE")
            prior.append(args["proposal"])
        self.pause(third, "NO_PROGRESS")
        self.assertEqual(len({f["fingerprint"] for f in diagnose(third["report"])["failures"]}), 1)

    def test_t16_different_failures_do_not_buy_more_attempts(self):
        args = inputs(pagination([["A", "C"], ["D", "B"]]), "d", 4)
        args["history"] = [settled(pagination([["A", "B"], [key, "D"]]), key, i)
                           for i, key in enumerate("BAD", 1)]
        args["reworks"] = 3
        self.pause(args, "REWORK_LIMIT")
        args["reworks"] = 2
        args["report"]["candidateDigest"] = args["history"][0]["candidateDigest"]
        self.pause(args, "REPEATED_CANDIDATE")

    def test_progress_requires_an_improvement_in_the_affected_criterion(self):
        first = settled(wheel(210))
        second = settled(wheel(211), "b", 2)
        trial = wheel(212)
        # One independent trial passes while two still show the same mismatch.
        good = transcript("wheel")["bundle"]
        record = trial["bundle"]["checks"][-1]
        row = good["checks"][-1]
        record.update(status="PASS", reasonCode="MATCH", observation=row["observation"])
        affected = {ref for step in good["methodTrace"]
                    if step["workspaceRev"] == "W1" and step["checkId"] == row["checkId"]
                    and step["instanceId"] == row["instanceId"] for ref in step["evidenceIds"]}
        for i, entry in enumerate(good["evidence"]):
            if entry["evidenceId"] in affected:
                trial["bundle"]["evidence"][i] = entry
        third = inputs(trial, "c", 3)
        decision = decide(**third, history=[first, second], reworks=2)
        self.assertEqual((decision["action"], decision["noProgressRounds"]), ("REWORK", 0))
        # This would not be a W0 regression. It regressed relative to the previous candidate.
        last = inputs(wheel(213), "d", 4)
        self.pause({**last, "history": [third["report"]]}, "NEW_REGRESSION")

    def test_mixed_unknown_regression_conflict_and_unknown_effects_pause(self):
        mixed = pagination()
        mixed["bundle"]["checks"].pop()
        self.pause(inputs(mixed), "MISSING_CHECK")
        fault = observation("page.filtered", [["A", "C"], ["C"]], "FAIL", "ORDER_MISMATCH")
        self.pause(inputs(transcript(overrides={("page.filtered", "W1"): fault})), "NEW_REGRESSION")
        conflict = pagination()
        conflict["bundle"]["checks"][0]["status"] = "PASS"
        self.pause(inputs(conflict), "RESULT_CONFLICT")
        self.pause(inputs({**pagination(), "blockers": ["UNRESOLVED_EFFECT"]}), "UNRESOLVED_EFFECT")
        self.pause(inputs(transcript()), "REVIEW_REQUIRED")

    def test_t17_real_driver_failure_retries_only_after_recovery(self):
        args = transcript()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_fixture(root / "W0", "duplicate")
            write_fixture(root / "W1", "good")
            args["bundle"] = run_probes(args["sample"], args["catalog"], root / "W0", root / "W1",
                                        attempt_id=args["attempt_id"], output_dir=root / "out", browser=False)
        opts = inputs(args)
        opts["sample"]["effectivePolicy"].update(maxReworks=0, allowAutoRework=False)
        self.assertEqual(opts["report"]["outcome"], "UNKNOWN")
        self.pause(opts, "RECOVERY_REQUIRED")
        opts.update(recovered=True)
        result = decide(**opts)
        self.assertEqual((result["category"], result["action"]), ("ENVIRONMENT", "REVERIFY"))
        self.assertEqual(result["expectedCost"], opts["sample"]["methodProposal"]["expectedCost"])
        self.assertEqual(result["remainingBudget"]["reworks"], 0)
        self.pause({**opts, "reverifies": 1}, "REVERIFY_LIMIT")
        # Independent evidence of a product failure on this copy must survive.
        self.pause({**opts, "history": [settled(pagination())]}, "UNRESOLVED_CANDIDATE_FAILURE")
        args["blockers"].append("EVENT_GAP")
        self.pause({**opts, "report": settled(args)}, "EVENT_GAP")

    def test_t32_equal_method_replays_fully_and_does_not_clear_failure(self):
        args = transcript("wheel")
        sample = args["sample"]
        frozen = freeze(sample, args["catalog"])
        method = sample["methodProposal"]
        method["steps"][0]["fallbacks"].reverse()
        check_revision(frozen, sample, args["catalog"])
        self.assertEqual(len(compile_method(frozen, method)["instances"]), 6)
        accepted = inputs(args, number=2)
        self.pause({**accepted, "history": [settled(wheel(210))]}, "UNRESOLVED_CANDIDATE_FAILURE")
        partial = inputs()
        partial["sample"]["methodProposal"]["bindings"].pop()
        self.pause(partial, "INCOMPLETE_COVERAGE")
        with self.assertRaisesRegex(BoundaryError, "MISSING_INSTANCE"):
            compile_method(frozen, {**method, "bindings": method["bindings"][:-1]})
        export = transcript("paid-export")
        original = freeze(export["sample"], export["catalog"])
        check = export["sample"]["contract"]["criteria"][0]["checks"][0]
        check["expected"]["counts"]["O1"] = 2
        with self.assertRaisesRegex(BoundaryError, "GOAL_REVISION_REQUIRED"):
            check_revision(original, export["sample"], export["catalog"])

    def test_t33_only_new_failure_observations_and_different_methods_count(self):
        args = inputs()
        proposal = args["proposal"]
        stale = settled(pagination(), "prior")
        self.pause({**args, "history": [stale]}, "NO_NEW_EVIDENCE")
        self.pause({**args, "proposal": None}, "NO_NEW_EVIDENCE")
        self.pause({**args, "previous": [{**proposal, "method": " use  AN exclusive cursor "}]}, "REPEATED_METHOD")
        old = settled(pagination([["A", "B"], ["D", "C"]]), "prior")
        self.assertEqual(decide(**args, history=[old])["action"], "REWORK")
        trace = args["report"]["methodTrace"]
        for refs in ([], ["old:1"], trace[1]["evidenceIds"], trace[-1]["evidenceIds"], proposal["evidenceIds"] * 2):
            with self.subTest(refs=refs):
                self.pause({**args, "proposal": {**proposal, "evidenceIds": refs}}, "NO_NEW_EVIDENCE")
        self.pause({**args, "proposal": {**proposal, "expectedImprovement": "  "}}, "UNVERIFIABLE_METHOD")

    def test_t33_full_next_attempt_reserved_and_unknown_usage_blocks(self):
        args = inputs()
        for change in ({"spent": None}, {"spent": {}}, {"metered": False},
                       {"spent": {**args["spent"], "toolCalls": -1}}, {"reworks": False}):
            self.pause({**args, **change}, "METERING_UNAVAILABLE")
        for k, limit in (("durationMs", 259001), ("toolCalls", 31), ("modelCostMicros", 1)):
            self.pause({**args, "spent": {**args["spent"], k: limit}}, "BUDGET_EXCEEDED")
        args["spent"]["toolCalls"] = 30
        self.assertEqual(decide(**args)["action"], "REWORK")
        for invalid in (-1, 0, True, 2.0, None):
            args["proposal"]["expectedCost"]["toolCalls"] = invalid
            self.pause(args, "INVALID_ESTIMATE")
