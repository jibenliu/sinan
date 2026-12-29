"""Positive and negative vectors for proposed methods, independent of HTTP."""

import unittest
from copy import deepcopy

from services.coordinator.sops import sha256_digest

from quality.contracts.acceptance.boundary import BoundaryError, SPEC, freeze, read
from quality.contracts.acceptance.examples import load_example, menu_variant, register_example
from quality.contracts.acceptance.planning import compile_method, verification_plan


class AcceptancePlanningTests(unittest.TestCase):
    def setUp(self):
        self.sample, self.catalog = load_example("paid-export")
        self.goal = freeze(self.sample, self.catalog)
        self.method = self.sample["methodProposal"]
        self.vectors = read(SPEC / "controls.json")

    def test_composition_needs_no_export_template(self):
        plan = compile_method(self.goal, self.method)
        self.assertTrue(all(step["actionRef"].startswith(("browser.", "file.")) for step in plan["steps"]))
        self.assertEqual(plan["worstCase"], {"toolCalls": 14, "durationMs": 70000, "modelCostMicros": 0})
        self.assertEqual(plan["instances"][0]["versions"], ["W0", "W1"])

    def test_changed_candidate_changes_plan_and_old_plan_is_a_snapshot(self):
        first = register_example(self.goal, self.method)
        next_version = register_example(self.goal, self.method, candidate="W2")
        self.assertNotEqual(first["verificationPlanDigest"], next_version["verificationPlanDigest"])
        self.method["steps"].clear()
        self.assertEqual(sha256_digest(first["verificationPlan"]), first["verificationPlanDigest"])

    def test_controls_must_belong_to_new_method(self):
        original = register_example(self.goal, self.method)["verificationPlan"]
        revised = menu_variant(self.sample)["methodProposal"]
        for report in (None, original["selfChecks"], {"controls": []}):
            with self.subTest(report=report), self.assertRaisesRegex(BoundaryError, "SELF_CHECK_REQUIRED"):
                verification_plan(
                    self.goal, revised, candidate_digest=original["candidateDigest"],
                    baseline_digest=original["baselineDigest"], self_checks=report,
                )

    def test_cannot_reuse_unrelated_or_partial_bindings(self):
        sample, catalog = load_example("wheel")
        frozen = freeze(sample, catalog)
        for kind, error in (("missing", "MISSING_INSTANCE"), ("duplicate", "DUPLICATE_INSTANCE"),
                            ("other", "UNEXPECTED_OR_DUPLICATE"), ("unbound", "MISSING_OUTPUT")):
            method = deepcopy(sample["methodProposal"])
            bindings = method["bindings"]
            if kind == "missing":
                bindings.pop()
            elif kind == "duplicate":
                bindings[0] = bindings[-1]
            elif kind == "other":
                bindings[0]["checkId"] = "wheel"
            else:
                bindings[0]["outputRef"] = "unknown"
            with self.subTest(kind=kind), self.assertRaisesRegex(BoundaryError, error):
                compile_method(frozen, method)

    def test_browser_requirement_cannot_be_replaced_with_http_rows(self):
        # Even though the result type matches, this route has no browser
        # interaction, page traversal or download evidence.
        self.method["steps"] = [{
            "id": "parseCsv", "inputRef": "subject", "actionRef": "http.get@1",
            "outputType": "rowSet", "successSignal": "response", "timeoutMs": 5000,
            "maxCalls": 1, "fallbacks": [],
        }]
        with self.assertRaisesRegex(BoundaryError, "MISSING_EVIDENCE"):
            compile_method(self.goal, self.method)

    def test_invalid_action_graphs_are_rejected(self):
        for updates, expected in (
            ({"inputRef": "parseCsv"}, "INVALID_DEPENDENCY"),
            ({"id": "subject"}, "DUPLICATE_STEP"),
            ({"actionRef": "shell.exec@1"}, "ACTION_NOT_ALLOWED"),
            ({"actionRef": "wheel.spin@1"}, "ACTION_NOT_ALLOWED"),
            ({"command": "undeclared"}, "INVALID_FIELD"),
            ({"outputType": "rowSet"}, "SIGNATURE_MISMATCH"),
            ({"successSignal": "any"}, "SIGNATURE_MISMATCH"),
            ({"fallbacks": ["externalWrite"]}, "FALLBACK_NOT_ALLOWED"),
            ({"maxCalls": 0}, "INVALID_FIELD"),
            ({"maxCalls": True}, "INVALID_FIELD"),
            ({"maxCalls": 1.0}, "INVALID_FIELD"),
            ({"timeoutMs": 10001}, "STEP_LIMIT"),
        ):
            method = deepcopy(self.method)
            method["steps"][0].update(updates)
            with self.subTest(updates=updates), self.assertRaisesRegex(BoundaryError, expected):
                compile_method(self.goal, method)

    def test_missing_parser_and_orphan_actions(self):
        parser = self.method["steps"].pop()
        self.method["bindings"][0]["outputRef"] = "download"
        with self.assertRaisesRegex(BoundaryError, "WRONG_OBSERVATION"):
            compile_method(self.goal, self.method)
        self.method["steps"].append({**self.method["steps"][0], "id": "extra"})
        self.method["steps"].append(parser)
        self.method["bindings"][0]["outputRef"] = "parseCsv"
        with self.assertRaisesRegex(BoundaryError, "UNBOUND_STEP"):
            compile_method(self.goal, self.method)

    def test_download_cannot_repeat_on_unknown_response(self):
        self.method["steps"][-2]["maxCalls"] = 2
        with self.assertRaisesRegex(BoundaryError, "STEP_LIMIT"):
            compile_method(self.goal, self.method)

    def test_cost_is_computed_even_if_agent_understates_it(self):
        for field, under in (("toolCalls", 13), ("durationMs", 69999)):
            sample = deepcopy(self.sample)
            sample["methodProposal"]["expectedCost"][field] = under
            with self.subTest(field=field), self.assertRaisesRegex(BoundaryError, "COST_MISMATCH"):
                compile_method(self.goal, sample["methodProposal"])
            sample["effectivePolicy"]["budget"][field] = under
            with self.subTest(field=field), self.assertRaisesRegex(BoundaryError, "BUDGET_EXCEEDED"):
                compile_method(freeze(sample, self.catalog), sample["methodProposal"])

    def test_export_oracle_rejects_partial_unpaid_and_offsetting_duplicates(self):
        for rows in ([["O1"]], [["O1", "O2"], ["O3", "O4"]], [["O1"], ["O3", "O3"]]):
            self.vectors["orders.complete"]["positive"] = rows
            with self.subTest(rows=rows), self.assertRaisesRegex(BoundaryError, "CONTROL_MISMATCH"):
                register_example(self.goal, self.method, vectors=self.vectors)

    def test_unavailable_or_ineffective_negative_control_is_not_a_detection(self):
        vector = self.vectors["orders.complete"]
        del vector["negative"]
        for case in ("missing", "equivalent"):
            if case == "equivalent":
                vector["negative"] = vector["positive"]
            with self.subTest(case=case), self.assertRaisesRegex(BoundaryError, "CONTROL_MISMATCH"):
                register_example(self.goal, self.method, vectors=self.vectors)

    def test_correct_ids_in_a_different_order_are_still_valid(self):
        self.vectors["orders.complete"]["positive"] = [["O1"], ["O4", "O3"]]
        register_example(self.goal, self.method, vectors=self.vectors)

    def test_static_wheel_and_valid_but_wrong_label_both_fail(self):
        sample, catalog = load_example("wheel")
        for key in ("wheel.motion", "wheel.pointer.agrees"):
            vectors = deepcopy(self.vectors)
            vectors[key]["positive"] = vectors[key]["negative"]
            with self.subTest(key=key), self.assertRaisesRegex(BoundaryError, "CONTROL_MISMATCH"):
                register_example(freeze(sample, catalog), sample["methodProposal"], vectors=vectors)

    def test_baseline_must_reproduce_the_specific_bug_and_preserve_existing_behavior(self):
        sample, catalog = load_example("pagination")
        for key, value in (
            ("page.unique", []),
            ("page.unique", [["A", "B"], ["C", "D"]]),
            ("page.unique", [["A", "B"], ["A", "D"]]),
            ("page.filtered", [["A", "C"], ["C"]]),
        ):
            vectors = deepcopy(self.vectors)
            vectors[key]["baseline"] = value
            with self.subTest(key=key, value=value), self.assertRaisesRegex(BoundaryError, "BASELINE_NOT"):
                register_example(freeze(sample, catalog), sample["methodProposal"], vectors=vectors)
