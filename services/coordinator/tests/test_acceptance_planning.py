"""Local, deterministic acceptance previews from trusted project catalogs."""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from pathlib import Path

from services.coordinator.acceptance_planning import (
    PlanningError, control_examples, plan_acceptance, validate_controls,
)

_SPEC = Path(__file__).resolve().parents[3] / "contracts/acceptance/v1"


def read_json(path):
    return json.loads((_SPEC / path).read_text(encoding="utf-8"))


def inputs(name="paid-export"):
    sample = read_json(f"samples/{name}.json")
    return {
        "requirement": sample["requirement"],
        "requirement_ref": sample["contract"]["requirementRef"],
        "context": sample["context"],
        "catalog": read_json("catalog.json"),
        "effective_policy": sample["effectivePolicy"],
        "available_actions": set(sample["effectivePolicy"]["allowedActions"]),
        "controls": read_json("controls.json"),
    }


def codes(result):
    return {gap["code"] for gap in result["unresolved"]}


class PlanningTests(unittest.TestCase):
    def test_original_requirements_alone_reproduce_the_expected_checks_and_cost(self):
        for name in ("pagination", "paid-export", "wheel"):
            with self.subTest(name=name):
                original = read_json(f"samples/{name}.json")
                response = plan_acceptance(**inputs(name))
                self.assertEqual(response["previewState"], "READY", response["unresolved"])
                self.assertTrue(response["canCreate"])
                self.assertEqual(response["coverage"], response["methodProposal"]["bindings"])
                for key in ("origin", "expectedCost"):
                    self.assertEqual(response["methodProposal"][key], original["methodProposal"][key])
                reference = original["contract"]["criteria"]
                for key in ("objective", "checks"):
                    self.assertEqual([item[key] for item in response["contract"]["criteria"]],
                                     [item[key] for item in reference])

    def test_new_fixture_names_and_actions_do_not_need_a_business_template(self):
        data = inputs()
        data["requirement"] = "为所有借出书目生成清单"
        data["context"]["projectFacts"] = [{"fact": "支持将图书清单分三页保存。", "ref": "books@4"}]
        catalog = data["catalog"]
        fixture = {
            "triggerTerms": ["借出书目"], "pages": [["B2", "A1"], ["C3"], ["D4"]],
            "filter": "onLoan", "onLoan": ["B2", "C3", "D4"], "oracle": "loans@1",
            "comparators": ["ids.multiset@1"], "checkIds": {"ids.multiset@1": "loans.list"},
        }
        catalog["fixtures"] = {"library@2": fixture}
        data["controls"] = {"loans.list": control_examples("ids.multiset@1", fixture)}
        catalog["actions"] = {f"app.a{i}@3": spec for i, spec in enumerate(catalog["actions"].values())
                              if "testReport" not in spec["evidence"]}
        data["effective_policy"]["allowedActions"] = list(catalog["actions"])
        data["available_actions"] = set(catalog["actions"])
        copy = deepcopy(data)
        result = plan_acceptance(**data)
        self.assertEqual(result["previewState"], "READY", result["unresolved"])
        self.assertEqual(result["methodProposal"]["origin"], "COMPOSED")
        self.assertEqual(result["methodProposal"]["expectedCost"]["toolCalls"], 18)
        check = result["contract"]["criteria"][0]["checks"][0]
        self.assertEqual(check["expected"]["counts"], {"B2": 1, "C3": 1, "D4": 1})
        self.assertEqual(check["expectedSourceRef"], "loans@1")
        self.assertEqual(data, copy)
        result["methodProposal"]["steps"][0]["fallbacks"].clear()
        self.assertEqual(data, copy)
        data["requirement"] = "导出发票"
        self.assertIn("NO_MATCHING_FIXTURE", codes(plan_acceptance(**data)))

    def test_prefer_authorized_existing_test_if_its_evidence_and_cost_are_sufficient(self):
        data = inputs()
        catalog = data["catalog"]
        test = deepcopy(catalog["actions"]["http.get@1"])
        test.update({"maxCalls": 8, "origin": "PROJECT_TEST",
                     "evidence": catalog["comparators"]["ids.multiset@1"]["evidence"].copy()})
        catalog["actions"]["project.records@2"] = test
        data["effective_policy"]["allowedActions"].append("project.records@2")
        result = plan_acceptance(**data)
        self.assertEqual(result["methodProposal"]["origin"], "COMPOSED")
        data["available_actions"].add("project.records@2")
        result = plan_acceptance(**data)
        self.assertEqual(result["methodProposal"]["origin"], "PROJECT_TEST")
        self.assertEqual(result["methodProposal"]["expectedCost"]["toolCalls"], 16)
        data["effective_policy"]["budget"]["toolCalls"] = 14
        self.assertEqual(plan_acceptance(**data)["methodProposal"]["origin"], "COMPOSED")
        data["effective_policy"]["budget"]["toolCalls"] = 40
        test["evidence"].remove("rows")
        self.assertEqual(plan_acceptance(**data)["methodProposal"]["origin"], "COMPOSED")

    def test_missing_parser_keeps_method_but_not_http_substitution(self):
        data = inputs()
        data["available_actions"].remove("file.parseCsv@1")
        result = plan_acceptance(**data)
        self.assertEqual(result["previewState"], "PLAN_ONLY")
        self.assertFalse(result["canCreate"])
        self.assertEqual(result["coverage"], [])
        self.assertEqual(codes(result), {"CAPABILITY_UNAVAILABLE"})
        self.assertEqual(result["unresolved"][0]["actionRef"], "file.parseCsv@1")
        actions = [step["actionRef"] for step in result["methodProposal"]["steps"]]
        self.assertNotIn("http.get@1", actions)
        self.assertIn("browser.pages@1", actions)
        self.assertIn("file.parseCsv@1", actions)
        data["effective_policy"]["allowedActions"] = ["http.get@1"]
        self.assertIn("NO_EVIDENCE_PATH", codes(plan_acceptance(**data)))

    def test_unavailable_motion_with_static_checks_only(self):
        data = inputs("wheel")
        data["available_actions"] = {"static.exists@1"}
        result = plan_acceptance(**data)
        self.assertFalse(result["canCreate"])
        self.assertEqual(result["coverage"], [])
        self.assertIn("wheel.spin@1", {gap["actionRef"] for gap in result["unresolved"]})

    def test_explicit_scope_overrides_conflicting_facts_and_defaults_resolve_ties(self):
        data = inputs()
        facts = data["context"]["projectFacts"]
        facts[0]["fact"] = "允许导出当前页或全部筛选结果。"
        data["requirement"] = "导出订单"
        result = plan_acceptance(**data)
        self.assertEqual(result["previewState"], "NEEDS_INPUT")
        self.assertEqual(result["unresolved"][0]["factRefs"], [facts[0]["ref"]])
        self.assertIn("question", result["unresolved"][0])
        data["requirement"] = "导出当前筛选下的所有订单，翻到第二页再导出也一样"
        self.assertTrue(plan_acceptance(**data)["canCreate"])
        data["requirement"] = "只导出当前页订单"
        self.assertEqual(plan_acceptance(**data)["previewState"], "PLAN_ONLY")
        data["requirement"] = "导出订单"
        facts.append({"fact": "约定默认导出全部筛选结果。", "ref": "defaults@1"})
        self.assertTrue(plan_acceptance(**data)["canCreate"])

    def test_evidence_gaps_are_not_user_questions_or_partial_success(self):
        data = inputs()
        data["requirement"] = "导出订单。同时提供文本翻译。"
        result = plan_acceptance(**data)
        self.assertEqual(result["previewState"], "PLAN_ONLY")
        self.assertIn("NO_MATCHING_FIXTURE", codes(result))
        self.assertTrue(result["coverage"])
        data["context"]["projectFacts"] = []
        self.assertIn("PROJECT_FACTS_UNAVAILABLE", codes(plan_acceptance(**data)))

    def test_untrusted_method_cannot_add_an_action_or_drop_an_instance(self):
        data = inputs("wheel")
        method = read_json("samples/wheel.json")["methodProposal"]
        data["method_proposal"] = method
        method["bindings"].pop()
        method["steps"][0]["actionRef"] = "run.shell@1"
        result = plan_acceptance(**data)
        self.assertFalse(result["canCreate"])
        self.assertEqual(codes(result), {"ACTION_NOT_ALLOWED", "MISSING_INSTANCE"})
        self.assertEqual(result["coverage"], [])

    def test_free_command_is_not_echoed_as_a_plan(self):
        data = inputs()
        method = read_json("samples/paid-export.json")["methodProposal"]
        method["steps"][0]["command"] = "unregistered"
        result = plan_acceptance(**data, method_proposal=method)
        self.assertEqual(result["previewState"], "PLAN_ONLY")
        self.assertIn("ACTION_NOT_ALLOWED", codes(result))
        self.assertIsNone(result["methodProposal"])
        self.assertFalse(result["coverage"])

    def test_negative_and_unsupported_requests_do_not_become_positive_checks(self):
        data = inputs()
        for text in ("禁止导出订单", "Do not export records", "导出订单，同时支持标签打印"):
            with self.subTest(requirement=text):
                data["requirement"] = text
                self.assertEqual(plan_acceptance(**data)["previewState"], "PLAN_ONLY")
        data["requirement"] = "导出订单，指针与结果一致"
        del data["catalog"]["fixtures"]["wheel@1"]
        self.assertIn("NO_MATCHING_FIXTURE", codes(plan_acceptance(**data)))

    def test_positive_export_needs_the_requested_population_and_scope(self):
        data = inputs()
        for text in (
            "导出全部未付款订单", "导出所有已支付和待支付订单", "下载订单，不含已付款订单",
            "导出不限制付款状态的所有订单", "只下载第二页的已付款订单", "导出全部三页的已付款订单",
            "Export unpaid orders", "Download all orders except paid orders",
            "Export all paid orders from the first page only", "Export paid orders from all 3 pages",
            "导出全部已付款发票", "Export all invoices", "导出全部订单，翻到第五页再导出也一样",
            "导出全部已付款订单，每笔重复两次", "Export each paid order 2 times",
        ):
            with self.subTest(text=text):
                result = plan_acceptance(**{**data, "requirement": text})
                self.assertEqual(result["previewState"], "PLAN_ONLY")
                self.assertIsNone(result["contract"])
                self.assertEqual(result["unresolved"][0]["sourceRef"], data["requirement_ref"] + "#p1")
                self.assertEqual(result["unresolved"][0]["requirement"], text)

    def test_filter_is_matched_against_the_fixture_not_its_name_or_catalog_order(self):
        data = inputs()
        fixtures = data["catalog"]["fixtures"]
        unpaid = fixtures["other@1"] = {
            **fixtures["orders@1"], "filter": "unpaid", "unpaid": ["O2"], "oracle": "pending@1",
            "checkIds": {"ids.multiset@1": "other.check"},
        }
        data["controls"]["other.check"] = control_examples("ids.multiset@1", unpaid)
        for text, target in (("导出未支付订单", "other@1"), ("Export all paid orders", "orders@1")):
            with self.subTest(text=text):
                result = plan_acceptance(**{**data, "requirement": text})
                self.assertTrue(result["canCreate"], result["unresolved"])
                check = result["contract"]["criteria"][0]["checks"][0]
                self.assertEqual(check["inputs"]["fixture"], target)
        self.assertIn("AMBIGUOUS_FIXTURE", codes(plan_acceptance(**{**data, "requirement": "导出订单"})))

    def test_export_exclusions_multiplicity_and_page_descriptions_keep_their_meaning(self):
        data = inputs()
        data["context"]["projectFacts"][0]["fact"] = "默认只导出当前页。"
        for text in (
            "导出所有页面的已付款订单，每笔恰好一次。", "下载全部两页的已支付订单，排除未支付订单。",
            "在当前页面筛选已付款订单并导出全部结果，每个订单只出现一次，不能包含未付款订单。",
            "Export all paid orders across every page. Include each order once.",
            "Download all paid orders as CSV, excluding unpaid orders.",
            "Export paid orders from both pages exactly once, with no duplicates or omissions.",
        ):
            with self.subTest(text=text):
                result = plan_acceptance(**{**data, "requirement": text})
                self.assertTrue(result["canCreate"], result["unresolved"])
                check = result["contract"]["criteria"][0]["checks"][0]
                self.assertEqual(check["expected"]["counts"], {"O1": 1, "O3": 1, "O4": 1})

    def test_forbidden_action_and_unproven_conditions_are_never_dropped(self):
        data = inputs()
        for text in (
            "禁止批量导出所有订单", "不允许用户通过按钮下载已付款订单", "Do not bulk export paid orders",
            "Users must never be able to download paid orders", "导出全部已付款订单并支持标签打印",
            "导出已付款订单，文件名包含日期", "文件名含日期的已付款订单导出", "导出已付款订单并自动发邮件",
            "Export all paid orders and print labels", "Export all paid orders with a timestamp in the filename",
            "导出今日已付款订单", "导出已付款订单为 Excel", "Export all paid orders encrypted",
        ):
            with self.subTest(text=text):
                result = plan_acceptance(**{**data, "requirement": text})
                self.assertFalse(result["canCreate"])
                self.assertEqual(result["previewState"], "PLAN_ONLY")
                self.assertTrue(result["unresolved"][0]["description"])
                self.assertFalse(result["coverage"])

    def test_implicit_filter_is_disclosed_and_explicit_criteria_are_unchanged(self):
        data = inputs()
        data["requirement"] = "导出订单"
        inferred = plan_acceptance(**data)
        self.assertTrue(inferred["canCreate"])
        description = inferred["contract"]["criteria"][0]["description"]
        self.assertIn("已付款", description)
        self.assertIn("全部页面", description)
        explicit = read_json("samples/paid-export.json")["contract"]["criteria"]
        data["requirement"] = "核验对账附件中的记录。"
        result = plan_acceptance(**data, criteria=explicit)
        self.assertTrue(result["canCreate"])
        self.assertEqual(result["contract"]["criteria"], explicit)

    def test_repeated_outcome_keeps_stronger_trial_count_and_one_owner(self):
        data = inputs()
        data["requirement"] = "导出全部订单。重复十二次导出订单。"
        result = plan_acceptance(**data)
        self.assertEqual(len(result["contract"]["criteria"]), 1)
        self.assertEqual(len(result["methodProposal"]["bindings"]), 12)
        self.assertIn("BUDGET_EXCEEDED", codes(result))

    def test_budget_counts_both_versions_each_trial_and_every_page(self):
        data = inputs()
        data["effective_policy"]["budget"].update(toolCalls=13, durationMs=69999)
        result = plan_acceptance(**data)
        self.assertFalse(result["canCreate"])
        self.assertEqual(codes(result), {"BUDGET_EXCEEDED"})
        self.assertEqual({gap["field"] for gap in result["unresolved"]}, {"toolCalls", "durationMs"})
        self.assertEqual(result["methodProposal"]["expectedCost"]["toolCalls"], 14)

    def test_controls_reject_missing_invalid_or_undetected_negative(self):
        data = inputs()
        pair = data["controls"]["orders.complete"]
        for negative in (None, [], pair["positive"]):
            with self.subTest(negative=negative):
                pair["negative"] = negative
                result = plan_acceptance(**data)
                self.assertIn("CONTROL_MISMATCH", codes(result))
                self.assertEqual(result["coverage"], [])
                self.assertFalse(result["canCreate"])
        wheel = inputs("wheel")
        wheel["controls"]["wheel.pointer.agrees"]["negative"]["rotation"] = 240
        result = plan_acceptance(**wheel)
        self.assertEqual(codes(result), {"CONTROL_MISMATCH"})
        self.assertEqual({row["checkId"] for row in result["coverage"]}, {"wheel.motion"})

    def test_generated_counterexample_has_equal_size_and_different_multiplicity(self):
        data = inputs()
        fixture = data["catalog"]["fixtures"]["orders@1"]
        pair = control_examples("ids.multiset@1", fixture)
        self.assertEqual(len(sum(pair["positive"], [])), len(sum(pair["negative"], [])))
        self.assertNotEqual(sorted(sum(pair["positive"], [])), sorted(sum(pair["negative"], [])))
        data["controls"] = {}
        self.assertFalse(plan_acceptance(**data)["canCreate"])

    def test_exact_baseline_and_independent_oracle_are_required(self):
        data = inputs("pagination")
        data["controls"]["page.unique"]["baseline"] = [["A", "B"], ["A", "D"]]
        result = plan_acceptance(**data)
        self.assertIn("BASELINE_NOT_ESTABLISHED", codes(result))
        self.assertEqual({row["checkId"] for row in result["coverage"]}, {"page.filtered"})
        data = inputs()
        contract = read_json("samples/paid-export.json")["contract"]
        contract["criteria"][0]["checks"][0]["expected"]["counts"]["O2"] = 1
        issues = validate_controls(contract, data["catalog"], data["controls"])
        self.assertEqual(issues, [{"code": "ORACLE_MISMATCH", "checkId": "orders.complete"}])

    def test_mandatory_criteria_cannot_be_replaced_or_impersonated(self):
        data = inputs("pagination")
        both = read_json("samples/pagination.json")["contract"]["criteria"]
        both[1].update(source="PROJECT_POLICY", sourceRef="local@1")
        data["criteria"] = both[:1]
        data["mandatory_criteria"] = deepcopy(both[1:])
        self.assertEqual(plan_acceptance(**data)["contract"]["criteria"], both)
        data["criteria"] = both
        self.assertEqual(plan_acceptance(**data)["contract"]["criteria"], both)
        both[1]["description"] = "改过的约束"
        with self.assertRaisesRegex(PlanningError, "MANDATORY_CRITERION_CHANGED"):
            plan_acceptance(**data)
        with self.assertRaisesRegex(PlanningError, "INVALID_CRITERION_SOURCE"):
            plan_acceptance(**{**data, "mandatory_criteria": ()})

    def test_equivalent_inferred_check_does_not_duplicate_a_mandatory_owner(self):
        data = inputs()
        required = read_json("samples/paid-export.json")["contract"]["criteria"]
        required[0].update(source="PROJECT_POLICY", sourceRef="local@1")
        result = plan_acceptance(**data, mandatory_criteria=required)
        self.assertTrue(result["canCreate"])
        self.assertEqual(result["contract"]["criteria"], required)
        data["requirement"] = "？"
        self.assertFalse(plan_acceptance(**data, mandatory_criteria=required)["canCreate"])

    def test_id_counts_are_not_order_evidence(self):
        data = inputs()
        data["requirement"] = "按时间顺序导出所有筛选结果"
        result = plan_acceptance(**data)
        self.assertEqual(result["previewState"], "PLAN_ONLY")
        self.assertIn("ORDER_UNCOVERED", codes(result))

    def test_trial_cap_is_checked_before_search_or_expansion(self):
        data = inputs("wheel")
        data["requirement"] = "转动并停止，连续 65 次指针与结果一致"
        with self.assertRaisesRegex(PlanningError, "TOO_MANY_INSTANCES"):
            plan_acceptance(**data)


if __name__ == "__main__":
    unittest.main()
