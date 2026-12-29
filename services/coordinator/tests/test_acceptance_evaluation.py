"""Deterministic verifier transcripts, independent of the node and any browser."""

from __future__ import annotations

import unittest
from copy import deepcopy

from services.coordinator.acceptance.boundary import SPEC, read
from services.coordinator.acceptance.evaluation import EvaluationError, evaluate
from services.coordinator.sops import canonical_json, sha256_digest

CATALOG = read(SPEC / "catalog.json")
VECTORS = read(SPEC / "controls.json")
FAULTS = {
    "wheel.motion": "NO_MOTION", "wheel.pointer.agrees": "PRIZE_MISMATCH",
    "page.unique": "ORDER_MISMATCH", "page.filtered": "ORDER_MISMATCH",
    "orders.complete": "COUNT_MISMATCH",
}


def observation(key, value, status="PASS", reason="MATCH"):
    obs = {"value": value, "status": status, "reasonCode": reason}
    if key == "wheel.pointer.agrees":
        obs.update(pointerDeg=0, sectors=[[0, 120, "星星"], [120, 240, "月亮"], [240, 360, "太阳"]])
    if key.startswith("page."):
        obs.update(filterState="true" if key == "page.filtered" else "false")
    return obs


def material(obs, page):
    value, status = obs["value"], obs["status"]
    failed = status == "FAIL"
    report = {"cases": [{"id": "test_visible_pages", "status": status}],
              "skipped": [], "failures": ["test_visible_pages"] if failed else [],
              "exitCode": int(failed), "warnings": [], "status": status}
    data = {
        "navigation": {"width": 390, "height": 844, "menu": False}, "screenshot": "PNG",
        "angleSeries": value, "click": {"target": "spin"}, "browserTrace": [1, 2],
        "filterState": obs.get("filterState", "true"), "visibleIds": value, "testReport": report,
        "interaction": {"target": "filter", "before": "false"}, "pageTrail": [1, 2],
        "downloadEvent": {"page": page + 1, "clicks": 1, "bytes": 11},
    }
    if isinstance(value, dict):
        data.update(resultText=value["display"], angleSeries=[0, 90] + [value["rotation"]] * 3, geometry={
            "sectors": obs["sectors"], "pointerDeg": 0, "rotationDeg": value["rotation"],
        })
    else:
        data.update(resultText="月亮", geometry={"pointerDeg": 0, "rotationDeg": 210})
        if isinstance(value[0], list):
            content = "id\r\n" + "".join(row + "\r\n" for row in value[page])
            data["downloadEvent"]["bytes"] = len(content.encode())
            data.update(rows=value[page], artifactDigest=sha256_digest(content),
                        parserReport={"column": "id", "records": len(value[page])})
    return data


def index_entry(entry, data):
    text = canonical_json(data)
    entry.update(digest=sha256_digest(text), byteSize=len(text.encode()), preview=text)


def transcript(name="pagination", *, overrides=None):
    sample = read(SPEC / "samples" / f"{name}.json")
    bundle = {"checks": [], "controls": [], "controlDetails": {}, "evidence": [], "methodTrace": []}
    for criterion in sample["contract"]["criteria"]:
        check = criterion["checks"][0]
        key = check["id"]
        control = {"checkId": key, "positive": "PASS", "negative": "DETECTED", "ref": check["selfCheckRef"]}
        positive = observation(key, VECTORS[key]["positive"])
        negative = observation(key, VECTORS[key]["negative"], "FAIL", FAULTS[key])
        bundle["controls"].append(control)
        bundle["controlDetails"][key] = {
            "control": deepcopy(control), "positive": positive, "negative": negative, "qualified": True,
        }
        for i in range(1, check["inputs"]["trials"] + 1):
            identity = {"checkId": key, "instanceId": f"trial-{i}"}
            before = negative if criterion["objective"] == "BUGFIX" else positive
            before = (overrides or {}).get((key, "W0"), before)
            after = (overrides or {}).get((key, "W1"), positive)
            record = {
                **identity, "criterionId": criterion["id"], "probeRef": check["probeRef"],
                "comparatorRef": check["comparatorRef"], "inputsDigest": sha256_digest(check["inputs"]),
                "observation": deepcopy(after), "baselineObservation": deepcopy(before),
                "evidenceIds": [], "status": after["status"], "reasonCode": after["reasonCode"],
            }
            bundle["checks"].append(record)
            for rev, obs in (("W0", before), ("W1", after)):
                for step in sample["methodProposal"]["steps"]:
                    ref = step["actionRef"]
                    action = CATALOG["actions"][ref]
                    for page in range(2 if action["perPage"] else 1):
                        data = material(obs, page)
                        refs = []
                        for kind in action["evidence"]:
                            entry = {"kind": kind, "availability": "AVAILABLE", "redaction": "NONE",
                                     "evidenceId": f"va-7:{len(bundle['evidence']) + 1}"}
                            index_entry(entry, data[kind])
                            bundle["evidence"].append(entry)
                            refs.append(entry["evidenceId"])
                        record["evidenceIds"].extend(refs)
                        row = {**identity, "actionRef": ref, "stepId": step["id"], "workspaceRev": rev,
                               "cost": {"toolCalls": 1, "durationMs": 10, "modelCostMicros": 0},
                               "browserVersion": "159.0", "evidenceIds": refs}
                        if step["fallbacks"] and ref != "browser.open@1":
                            row["branch"] = step["fallbacks"][0]
                        bundle["methodTrace"].append(row)
    return {"sample": sample, "catalog": CATALOG, "attempt_id": "va-7", "bundle": bundle, "blockers": []}


class EvaluationTests(unittest.TestCase):
    def test_complete_coverage_is_pure_and_existing_capability_is_named(self):
        for name in ("wheel", "pagination", "paid-export"):
            with self.subTest(name=name):
                args = transcript(name)
                original = deepcopy(args)
                result = evaluate(**args)
                self.assertEqual((result["outcome"], result["blockers"]), ("PASS", []))
                self.assertTrue(result["eligible"])
                self.assertTrue(all(c["alreadyPresent"] == (name != "pagination") for c in result["checks"]))
                self.assertEqual(len(result["checks"]), len(args["sample"]["methodProposal"]["bindings"]))
                result["checks"][0]["observation"]["value"].clear()
                self.assertEqual(args, original)

    def test_observed_faults_and_sector_margin(self):
        for key, value, reason, status in (
            ("wheel.pointer.agrees", {"rotation": 210, "display": "星星"}, "PRIZE_MISMATCH", "FAIL"),
            ("wheel.pointer.agrees", {"rotation": 240.2, "display": "星星"}, "SECTOR_BOUNDARY", "UNKNOWN"),
            ("wheel.motion", [0] * 5, "NO_MOTION", "FAIL"),
            ("wheel.motion", [0, 20, 30, 40], "NO_STABLE_STOP", "FAIL"),
        ):
            with self.subTest(reason=reason):
                obs = observation(key, value, status, reason)
                result = evaluate(**transcript("wheel", overrides={(key, "W1"): obs}))
                self.assertEqual((result["outcome"], result["blockers"]), (status, [reason]))
                self.assertFalse(result["eligible"])
                if reason == "PRIZE_MISMATCH":
                    raw = result["checks"][-1]["observation"]
                    self.assertEqual((raw["expectedPrize"], raw["localDeg"]), ("月亮", 150))

    def test_same_total_does_not_hide_missing_or_extra_ids(self):
        for pages, missing, extra in (
            ([["O1"], []], {"O3": 1, "O4": 1}, {}),
            ([["O1", "O2"], ["O3", "O4"]], {}, {"O2": 1}),
            ([["O1"], ["O3", "O3"]], {"O4": 1}, {"O3": 1}),
        ):
            with self.subTest(pages=pages):
                obs = observation("orders.complete", pages, "FAIL", "COUNT_MISMATCH")
                args = transcript("paid-export", overrides={("orders.complete", "W1"): obs})
                result = evaluate(**args)
                self.assertEqual((result["outcome"], result["eligible"]), ("FAIL", False))
                diff = result["checks"][0]["observation"]
                self.assertEqual((diff["missing"], diff["extra"]), (missing, extra))

    def test_baseline_must_reproduce_specific_fault_or_pass_for_preserve(self):
        for key, pages, status, reason in (
            ("page.unique", [["A", "B"], ["C", "D"]], "PASS", "MATCH"),
            ("page.unique", [["A", "B"], ["D", "C"]], "FAIL", "ORDER_MISMATCH"),
            ("page.filtered", [["A", "C"], ["C"]], "FAIL", "ORDER_MISMATCH"),
        ):
            with self.subTest(key=key, pages=pages):
                args = transcript(overrides={(key, "W0"): observation(key, pages, status, reason)})
                row = next(c for c in args["bundle"]["checks"] if c["checkId"] == key)
                row.update(status="UNKNOWN", reasonCode="BASELINE_NOT_ESTABLISHED")
                result = evaluate(**args)
                self.assertEqual(result["outcome"], "UNKNOWN")
                self.assertEqual(result["blockers"], ["BASELINE_NOT_ESTABLISHED"])
                self.assertFalse(result["eligible"])

    def test_baseline_reason_alone_does_not_prove_reproduction(self):
        args = transcript()
        args["bundle"]["checks"][0]["baselineObservation"].update(value=None, status="UNKNOWN")
        result = evaluate(**args)
        self.assertIn("BASELINE_NOT_ESTABLISHED", result["blockers"])
        self.assertFalse(result["eligible"])

    def test_failure_unknown_and_advisory_have_independent_counts(self):
        regression = observation("page.filtered", [["A", "C"], ["C"]], "FAIL", "ORDER_MISMATCH")
        args = transcript(overrides={("page.filtered", "W1"): regression})
        criteria = args["sample"]["contract"]["criteria"]
        criteria[1]["required"] = False
        report = evaluate(**args)
        self.assertEqual(report["summary"]["advisory"]["failed"], 1)
        self.assertTrue(report["eligible"])
        criteria[1]["required"] = True
        args["bundle"]["checks"].pop(0)
        report = evaluate(**args)
        self.assertEqual(report["summary"]["unknown"], ["page.unique/trial-1"])
        self.assertEqual(report["summary"]["regressions"], report["summary"]["failed"])
        self.assertEqual(report["outcome"], "FAIL")
        self.assertIn("MISSING_CHECK", report["blockers"])

    def test_unknown_preserves_partial_evidence_and_missing_instance(self):
        args = transcript("wheel")
        args["bundle"]["checks"].pop()
        report = evaluate(**args)
        self.assertEqual(report["summary"]["unknown"], ["wheel.pointer.agrees/trial-3"])
        self.assertEqual(report["evidence"], args["bundle"]["evidence"])
        args["bundle"] = {}
        report = evaluate(**args)
        self.assertEqual(len(report["summary"]["unknown"]), 6)
        self.assertFalse(report["eligible"])

    def test_missing_cost_trace_material_inputs_and_self_check(self):
        for mutation, reason in (
            (lambda b: b["evidence"].pop(), "MISSING_EVIDENCE"),
            (lambda b: b["evidence"][-1].update(availability="EXPIRED"), "EVIDENCE_UNAVAILABLE"),
            (lambda b: b["methodTrace"].pop(), "MISSING_STEP"),
            (lambda b: b["methodTrace"][-1].pop("cost"), "MISSING_COST"),
            (lambda b: b["methodTrace"][0].update(browserVersion="160"), "ENVIRONMENT_MISMATCH"),
            (lambda b: b["methodTrace"][-1]["cost"].update(durationMs=5001), "STEP_TIMEOUT"),
            (lambda b: b["checks"][0].update(inputsDigest=sha256_digest({})), "INPUT_MISMATCH"),
            (lambda b: b["controlDetails"].clear(), "SELF_CHECK_FAILED"),
            (lambda b: b["controls"].pop(), "SELF_CHECK_FAILED"),
            (lambda b: b["controlDetails"]["page.unique"]["negative"].update(
                value=[["A", "B"], ["D", "C"]]), "SELF_CHECK_FAILED"),
            (lambda b: b["controlDetails"]["page.unique"]["negative"].update(
                status="UNKNOWN", reasonCode="STEP_TIMEOUT", value=None), "SELF_CHECK_FAILED"),
        ):
            with self.subTest(reason=reason):
                args = transcript()
                mutation(args["bundle"])
                report = evaluate(**args)
                self.assertEqual(report["outcome"], "UNKNOWN")
                self.assertIn(reason, report["blockers"])
                self.assertFalse(report["eligible"])

    def test_zero_and_skipped_cases_never_pass(self):
        for cases in ([], [{"id": "test_visible_pages", "status": "SKIP"}]):
            with self.subTest(cases=cases):
                args = transcript()
                entry = args["bundle"]["evidence"][-1]
                index_entry(entry, {"cases": cases, "warnings": [], "skipped": [], "exitCode": 0})
                result = evaluate(**args)
                self.assertEqual(result["outcome"], "UNKNOWN")
                self.assertIn("REQUIRED_TEST_MISSING", result["blockers"])

    def test_browser_unavailable_is_distinct_from_an_application_fault(self):
        args = transcript("wheel")
        bundle = args["bundle"]
        unavailable = {"status": "UNKNOWN", "reasonCode": "BROWSER_UNAVAILABLE", "value": None}
        bundle.update(methodTrace=[], evidence=[])
        for row in bundle["checks"]:
            row.update(status="UNKNOWN", reasonCode="BROWSER_UNAVAILABLE", evidenceIds=[],
                       observation=unavailable, baselineObservation=unavailable)
        report = evaluate(**args)
        self.assertEqual(report["outcome"], "UNKNOWN")
        self.assertIn("BROWSER_UNAVAILABLE", report["blockers"])
        self.assertEqual(report["summary"]["failed"], [])

    def test_missing_mandatory_baseline_does_not_hide_verified_w1_failure(self):
        fault = observation("page.unique", [["A", "B"], ["B", "D"]], "FAIL", "ORDER_MISMATCH")
        args = transcript(overrides={("page.unique", "W1"): fault})
        bundle = args["bundle"]
        bundle["checks"][0]["baselineObservation"] = {
            "status": "UNKNOWN", "reasonCode": "FIXTURE_UNAVAILABLE", "value": None,
        }
        del bundle["methodTrace"][:2]
        result = evaluate(**args)
        self.assertEqual(result["outcome"], "FAIL")
        self.assertIn("ORDER_MISMATCH", result["blockers"])
        self.assertIn("BASELINE_NOT_ESTABLISHED", result["blockers"])
        self.assertNotIn("RESULT_CONFLICT", result["blockers"])

    def test_one_parent_keeps_both_failed_and_missing_instances(self):
        obs = observation("wheel.motion", [0] * 5, "FAIL", "NO_MOTION")
        args = transcript("wheel", overrides={("wheel.motion", "W1"): obs})
        args["bundle"]["checks"].pop(2)
        report = evaluate(**args)
        parent = report["criteria"][0]
        self.assertEqual(parent["failed"], ["wheel.motion/trial-1", "wheel.motion/trial-2"])
        self.assertEqual(parent["unknown"], ["wheel.motion/trial-3"])
        self.assertEqual(parent["status"], "FAIL")
        self.assertFalse(report["eligible"])

    def test_control_summary_and_evidence_binding_are_recomputed(self):
        args = transcript("paid-export")
        args["bundle"]["controlSummary"] = {"DETECTED": 20}
        args["bundle"]["checks"][0]["observation"]["value"][1][1] = "O3"
        result = evaluate(**args)
        self.assertEqual(result["controlSummary"]["DETECTED"], 1)
        self.assertIn("RESULT_CONFLICT", result["blockers"])
        self.assertFalse(result["eligible"])
        args["bundle"]["controlDetails"]["orders.complete"]["negative"]["value"] = [["O1"], []]
        result = evaluate(**args)
        self.assertEqual(result["controlSummary"]["INVALID"], 1)
        self.assertIn("SELF_CHECK_FAILED", result["blockers"])

    def test_per_page_trace_is_counted_and_branch_cannot_be_omitted(self):
        for mutation, code in (
            (lambda b: b["methodTrace"].pop(-3), "MISSING_STEP"),
            (lambda b: b["methodTrace"][-3].pop("branch"), "MISSING_BRANCH"),
            (lambda b: b["checks"][0]["evidenceIds"].pop(), "MISSING_EVIDENCE"),
        ):
            with self.subTest(code=code):
                args = transcript("paid-export")
                mutation(args["bundle"])
                result = evaluate(**args)
                self.assertIn(code, result["blockers"])
                self.assertEqual(result["outcome"], "UNKNOWN")

    def test_external_blockers_leave_functional_results_intact(self):
        args = transcript()
        args["blockers"] = ["EVENT_GAP", "UNRESOLVED_EFFECT"]
        result = evaluate(**args)
        self.assertEqual((result["outcome"], result["eligible"]), ("PASS", False))
        self.assertEqual(result["blockers"], args["blockers"])

    def test_reported_pass_cannot_override_a_recomputed_fault_or_vice_versa(self):
        args = transcript("paid-export", overrides={
            ("orders.complete", "W1"): observation("orders.complete", [["O1"], ["O3", "O3"]],
                                                   "FAIL", "COUNT_MISMATCH")})
        args["bundle"]["checks"][0].update(status="PASS")
        result = evaluate(**args)
        self.assertEqual(result["checks"][0]["reportedStatus"], "PASS")
        self.assertEqual(result["checks"][0]["observation"]["status"], "FAIL")
        self.assertIn("RESULT_CONFLICT", result["blockers"])
        self.assertFalse(result["eligible"])
        args = transcript()
        args["bundle"]["checks"][0]["observation"]["status"] = "FAIL"
        result = evaluate(**args)
        self.assertEqual(result["summary"]["conflicts"], ["page.unique/trial-1"])
        self.assertFalse(result["eligible"])

    def test_reject_unbound_untrusted_duplicate_or_unauthorized_data(self):
        for mutation, reason in (
            (lambda b: b["checks"].append(b["checks"][0]), "DUPLICATE_CHECK"),
            (lambda b: b["checks"][0].update(source="MODEL"), "UNTRUSTED_SOURCE"),
            (lambda b: b["checks"][0].update(instanceId="trial-6"), "UNREGISTERED_INSTANCE"),
            (lambda b: b["checks"][0].update(comparatorRef="other@1"), "CHECK_BINDING_MISMATCH"),
            (lambda b: b["methodTrace"][0].update(actionRef="http.get@1"), "ACTION_NOT_ALLOWED"),
            (lambda b: b["methodTrace"][0].update(branch="unlisted"), "BRANCH_NOT_ALLOWED"),
            (lambda b: b["methodTrace"][0]["cost"].update(toolCalls=3), "BUDGET_EXCEEDED"),
            (lambda b: b["evidence"][0].update(evidenceId="va-6:1"), "INVALID_EVIDENCE_ID"),
            (lambda b: b["checks"][0]["evidenceIds"].append("va-6:3"), "INVALID_EVIDENCE_ID"),
            (lambda b: b["methodTrace"][-1]["evidenceIds"].append("va-7:1"), "EVIDENCE_REUSED"),
            (lambda b: b["evidence"].append(b["evidence"][0]), "DUPLICATE_EVIDENCE"),
            (lambda b: b["controls"].append(b["controls"][0]), "DUPLICATE_CONTROL"),
            (lambda b: b["evidence"][0].update(digest=sha256_digest("other")), "EVIDENCE_DIGEST_MISMATCH"),
        ):
            with self.subTest(reason=reason):
                args = transcript()
                mutation(args["bundle"])
                with self.assertRaises(EvaluationError) as caught:
                    evaluate(**args)
                self.assertEqual(caught.exception.code, reason)
                self.assertTrue(caught.exception.location)
