"""T34–T36. Versioned hints and fixed-label comparison on isolated inputs."""
from __future__ import annotations

import unittest
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import patch

from quality.acceptance.depth.replay import HOLDOUT, MODES, _inputs, _plan, _profile, _score, suspension_reason
from ..acceptance.boundary import freeze, loads, read
from ..acceptance.depth import distill_experience, plan_with_experience
from ..acceptance.evaluation import evaluate
from ..acceptance.planning import compile_method
from ..sops import canonical_json, sha256_digest
from .test_acceptance_evaluation import observation, transcript

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def archive_source(failure=True):
    bad = observation("orders.complete", [["O1"], ["O3", "O3"]], "FAIL", "COUNT_MISMATCH")
    args = transcript("paid-export", overrides={("orders.complete", "W1"): bad} if failure else {})
    frozen = freeze(args["sample"], args["catalog"])
    archives = [
        {"attemptId": key, "verifierId": "independent", "baselineDigest": sha256_digest("W0"),
         "candidateDigest": sha256_digest("W1"), "contractDigest": frozen.contract_digest, "blockers": [],
         "bundle": loads(canonical_json(args["bundle"]).replace("va-7:", key + ":"))}
        for key in ("independent-1", "independent-2")
    ]
    return {"sample": args["sample"], "catalog": args["catalog"], "attempts": archives,
            "environment_ref": "isolated-chromium@1", "expires_at": "2026-02-01T00:00:00+00:00"}


class ExperienceTests(unittest.TestCase):
    def setUp(self):
        self.source = archive_source()
        self.entry = distill_experience(**self.source)
        self.digest = sha256_digest(self.entry)
        self.config = {"enabled": True, "entries": [self.entry], "approvedDigests": [self.digest],
                       "revokedDigests": [], "activeSources": self.entry["sourceDigests"],
                       "baselineDigest": self.entry["baselineDigest"], "environmentRef": "isolated-chromium@1"}
        profile = _profile("paid-export")
        self.inputs = _inputs({"id": "new", "requirement": "请下载全部已付款订单。", "project": "paid-export"}, profile)

    def plan(self, config=None, now=NOW):
        return plan_with_experience(project={"experience": self.config if config is None else config},
                                    now=now, **self.inputs)

    def test_only_sanitized_reproduced_successes_or_faults_become_unapproved_hints(self):
        self.assertEqual(self.entry["faults"], ["COUNT_MISMATCH"])
        success = distill_experience(**archive_source(failure=False))
        self.assertEqual(success["faults"], [])
        for entry in (self.entry, success):
            for private in ("O1", "O3", "independent-1", "approved", "allow", "PASS", "FAIL", "effectivePolicy",
                            "candidateDigest", "actionId", "已付款订单", "evidenceId", "bundle", "verifierId"):
                self.assertNotIn(private, canonical_json(entry))

    def test_distillation_rechecks_both_complete_attempts_and_workspace_bindings(self):
        for change in (
            lambda a: a.update(attemptId="independent-1"),
            lambda a: a.update(contractDigest=sha256_digest("other")),
            lambda a: a.update(candidateDigest=sha256_digest("other")),
            lambda a: a.update(blockers=["UNKNOWN_EFFECT"]),
            lambda a: a["bundle"]["checks"].clear(),
            lambda a: a["bundle"]["controlDetails"].clear(),
            lambda a: a.update(bundle=archive_source(failure=False)["attempts"][1]["bundle"]),
        ):
            source = deepcopy(self.source)
            change(source["attempts"][1])
            with self.assertRaises(ValueError):
                distill_experience(**source)

    def test_priority_changes_no_criteria_policy_grants_or_candidate_facts(self):
        before = deepcopy(self.inputs)
        with patch("socket.socket.connect", side_effect=AssertionError("network call")):
            base = plan_with_experience(project={}, **self.inputs)
            preview = self.plan()
        self.assertEqual(self.inputs, before)
        self.assertEqual(preview["experienceAudit"][0]["code"], "ADOPTED")
        self.assertEqual(preview["methodProposal"]["origin"], "EXPERIENCE")
        self.assertEqual(base["methodProposal"]["steps"][0]["actionRef"], "browser.menu@1")
        self.assertEqual(preview["methodProposal"]["steps"][0]["actionRef"], "browser.open@1")
        for key in ("effectivePolicy", "contract", "projectFacts", "previewState", "unresolved"):
            self.assertEqual(base[key], preview[key])
        self.assertEqual(base["methodProposal"]["expectedCost"], preview["methodProposal"]["expectedCost"])
        sample, gaps, _ = _plan("experience", {"project": "paid-export", "id": "new",
                                               "requirement": self.inputs["requirement"]},
                                {**_profile("paid-export"), "experience": self.config})
        self.assertFalse(gaps)
        compile_method(freeze(sample, self.inputs["catalog"]), preview["methodProposal"])
        report = evaluate(sample=sample, catalog=self.inputs["catalog"], attempt_id="new", bundle={}, blockers=[])
        self.assertEqual((report["outcome"], report["eligible"]), ("UNKNOWN", False))

    def test_disabled_expired_withdrawn_missing_sources_and_stale_baselines_fall_back(self):
        for change, code in (
            ({"enabled": False}, "DISABLED"), ({"approvedDigests": []}, "NOT_APPROVED"),
            ({"revokedDigests": [self.digest]}, "REVOKED"), ({"activeSources": []}, "SOURCE_UNAVAILABLE"),
            ({"baselineDigest": sha256_digest("old")}, "BASELINE_MISMATCH"),
            ({"environmentRef": "isolated-chromium@2"}, "ENVIRONMENT_MISMATCH"),
            ({"entries": [{**self.entry, "authorization": "forbidden"}]}, "INVALID_ENTRY"),
            ({"entries": [{**self.entry, "faults": []}]}, "NOT_APPROVED"),
            ({"entries": None}, "INVALID_CONFIGURATION"), ({}, "EXPIRED"),
        ):
            with self.subTest(reason=code):
                now = datetime.fromisoformat(self.entry["expiresAt"]) if code == "EXPIRED" else NOW
                result = self.plan({**self.config, **change}, now=now)
                self.assertEqual(result.pop("experienceAudit")[0]["code"], code)
                self.assertEqual(result, plan_with_experience(project={}, **self.inputs))

    def test_no_cross_project_wrong_version_unavailable_or_client_override(self):
        for alter, code in (
            (lambda kw: kw["context"].update(projectId="P10"), "PROJECT_MISMATCH"),
            (lambda kw: kw["context"]["projectFacts"][0].update(ref="changed@2"), "CONDITIONS_CHANGED"),
            (lambda kw: kw["catalog"].update(version="new@2"), "CONDITIONS_CHANGED"),
            (lambda kw: kw["available_actions"].remove("browser.open@1"), "UNAVAILABLE_ACTION"),
            (lambda kw: kw.update(method_proposal=plan_with_experience(project={}, **kw)["methodProposal"]),
             "EXPLICIT_METHOD"),
        ):
            with self.subTest(reason=code):
                inputs = deepcopy(self.inputs)
                alter(inputs)
                result = plan_with_experience(project={"experience": self.config}, now=NOW, **inputs)
                self.assertEqual(result.pop("experienceAudit")[0]["code"], code)
                self.assertEqual(result, plan_with_experience(project={}, **inputs))


class HoldoutTests(unittest.TestCase):
    def test_independent_input_plan_and_distinct_fixture(self):
        cases = read(HOLDOUT)
        self.assertEqual(len(cases), len({c["id"] for c in cases}))
        original = deepcopy(cases)
        for case in cases:
            self.assertNotEqual(case["requirement"], archive_source()["sample"]["requirement"])
            for mode in MODES:
                profile = _profile(case["project"])
                without_oracle = {k: v for k, v in case.items() if k not in ("oracle", "candidate")}
                sample, gaps, _ = _plan(mode, without_oracle, profile)
                if sample:
                    compile_method(freeze(sample, profile["catalog"]), sample["methodProposal"])
                else:
                    self.assertTrue(gaps)
        self.assertEqual(cases, original)

    def test_false_accept_or_unverified_benefit_never_expands_scope(self):
        oracle = {"parents": 1, "status": "FAIL", "checks": {"required": ["COUNT_MISMATCH", 1]}}
        bad = _score(oracle, {"outcome": "PASS", "eligible": True}, [])
        self.assertTrue(bad["falseAccept"])
        self.assertFalse(bad["correct"])
        for accepted, reason in ((0, "NO_VERIFIED_GAIN"), (1, "FALSE_ACCEPT")):
            self.assertEqual(suspension_reason({"explore": {"correct": 2},
                                                "experience": {"correct": 2, "falseAccept": accepted}}), reason)
