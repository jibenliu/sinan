"""Executable design vectors for the A-1 preview and confirmed goal."""

import json
import unittest
from copy import deepcopy

import yaml

from quality.contracts.acceptance.boundary import (
    ROOT, SPEC, BoundaryError, check_revision, freeze, loads, read,
)
from quality.contracts.acceptance.examples import load_example, menu_variant, messages, replay


class AcceptanceBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.sample, self.catalog = load_example("wheel")
        self.frozen = freeze(self.sample, self.catalog)

    def test_all_golden_digests_and_minimum_coverage(self):
        expected = read(SPEC / "digests.json")
        sizes = {"wheel": 6, "pagination": 2, "paid-export": 1}
        self.assertEqual(set(expected), set(sizes))
        for name, count in sizes.items():
            with self.subTest(name=name):
                result = replay(*load_example(name))
                self.assertEqual(result, expected[name])
                self.assertEqual(result["instances"], count)
                self.assertNotEqual(result["verificationPlanDigest"], result["menuPlanDigest"])

    def test_wire_examples_chain_and_do_not_change_legacy_p2(self):
        examples = messages()
        for key, message in examples.items():
            self.assertEqual(message, read(SPEC / "messages" / (key + ".json")))
            self.assertNotIn("canCreate", message["request"])
        preview = examples["preview"]["response"]
        create, attempt = examples["create"], examples["attempt"]
        self.assertTrue(preview["canCreate"])
        self.assertEqual(preview["contract"], create["request"]["contract"])
        self.assertEqual(preview["previewDigest"], create["request"]["previewDigest"])
        self.assertEqual(create["response"]["contractDigest"], attempt["request"]["contractDigest"])
        self.assertEqual(attempt["request"]["candidateDigest"],
                         attempt["response"]["verificationPlan"]["candidateDigest"])
        api = yaml.safe_load((ROOT / "api/v1/openapi.yaml").read_text())
        p2 = api["components"]["schemas"]["TaskCreateRequest"]
        self.assertTrue(set(p2["required"]).issubset(create["request"]))
        self.assertNotIn("contract", p2["properties"])
        matrix = read(SPEC / "compatibility.json")
        self.assertEqual(create["operation"], matrix["creation"]["acceptance"]["request"])
        self.assertNotEqual(create["operation"], matrix["creation"]["P2"]["request"])
        for message in examples.values():
            self.assertLessEqual(len(json.dumps(message["request"]).encode()), 128 * 1024)

    def test_unavailable_parser_keeps_plan_visible_but_blocks_creation(self):
        ready = messages()["preview"]["response"]
        limited = messages()["plan-only"]["response"]
        self.assertFalse(limited["canCreate"])
        self.assertEqual(limited["previewState"], "PLAN_ONLY")
        self.assertEqual(limited["unresolved"], [
            {"code": "CAPABILITY_UNAVAILABLE", "stepId": "parseCsv", "actionRef": "file.parseCsv@1"}
        ])
        self.assertFalse(limited["coverage"])
        self.assertEqual(limited["methodProposal"], ready["methodProposal"])
        self.assertEqual(limited["contract"], ready["contract"])
        self.assertNotEqual(limited["previewDigest"], ready["previewDigest"])

    def test_order_of_object_keys_is_irrelevant(self):
        wire = json.dumps(self.sample, sort_keys=True, ensure_ascii=True)
        self.assertEqual(self.frozen, freeze(loads(wire), self.catalog))

    def test_untrusted_json_and_unexpected_fields(self):
        for raw in ('{"steps": [], "steps": []}', '{"x":{"a":1,"a":2}}',
                    'NaN', '-Infinity', '1e1000'):
            with self.subTest(raw=raw), self.assertRaises(BoundaryError):
                loads(raw)
        for change in ({"canCreate": True}, {"verdict": "PASS"}, {"requirement": ""}):
            with self.subTest(change=change), self.assertRaisesRegex(BoundaryError, "INVALID_FIELD"):
                freeze({**self.sample, **change}, self.catalog)

    def test_exact_parent_ids_and_unique_checks(self):
        sample = self.sample
        first, second = sample["contract"]["criteria"]
        sample["goal"]["acceptanceRefs"] = ["AC", "AC05"]
        with self.assertRaisesRegex(BoundaryError, "PARENT_MISMATCH"):
            freeze(sample, self.catalog)
        second["checks"][0]["id"] = first["checks"][0]["id"]
        with self.assertRaisesRegex(BoundaryError, "DUPLICATE_CHECK"):
            freeze(sample, self.catalog)
        second["id"] = first["id"]
        with self.assertRaisesRegex(BoundaryError, "DUPLICATE_CRITERION"):
            freeze(sample, self.catalog)

    def test_weak_or_incompatible_evidence_is_not_a_valid_goal(self):
        for change, code in (
            ({"requiredEvidence": ["screenshot"]}, "EVIDENCE_WEAKENED"),
            ({"minimumEvidence": "SELF_REPORTED"}, "INVALID_FIELD"),
            ({"selfCheckRef": "other@1"}, "CAPABILITY_MISMATCH"),
            ({"inputs": {"fixture": "orders@1", "trials": 3}}, "FIXTURE_MISMATCH"),
            ({"expected": {"counts": {"O1": 1}}}, "EXPECTED_TYPE"),
        ):
            sample = deepcopy(self.sample)
            sample["contract"]["criteria"][0]["checks"][0].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(BoundaryError, code):
                freeze(sample, self.catalog)

    def test_instance_limit_applies_after_expansion(self):
        first, second = self.sample["contract"]["criteria"]
        first["checks"][0]["inputs"]["trials"] = 125
        freeze(self.sample, self.catalog)
        second["checks"][0]["inputs"]["trials"] = 4
        with self.assertRaisesRegex(BoundaryError, "TOO_MANY_INSTANCES"):
            freeze(self.sample, self.catalog)

    def test_confirmed_scope_and_budget_cannot_be_rewritten(self):
        for key in ("allow", "deny", "budget", "action"):
            changed = deepcopy(self.sample)
            policy = changed["effectivePolicy"]
            if key == "budget":
                policy["budget"]["toolCalls"] += 1
            elif key == "action":
                policy["allowedActions"].append("shell.exec@1")
            elif key == "deny":
                changed["goal"]["deny"].clear()
            else:
                changed["goal"]["allow"][0]["objectRef"] = "path:web/"
            with self.subTest(change=key), self.assertRaisesRegex(BoundaryError, "NEW_AUTHORIZATION"):
                check_revision(self.frozen, changed, self.catalog)

    def test_target_revision_vs_preview_refresh(self):
        for key in ("goalVersion", "nodeId", "harness", "facts", "requirement", "trials"):
            sample = deepcopy(self.sample)
            ctx = sample["context"]
            if key == "facts":
                ctx["projectFacts"][0]["fact"] += " (changed)"
            elif key == "requirement":
                sample["requirement"] += "支持平板。"
            elif key == "trials":
                sample["contract"]["criteria"][0]["checks"][0]["inputs"]["trials"] -= 1
            else:
                ctx[key] = {"nodeId": "N4", "harness": "claude", "goalVersion": "G2"}[key]
            code = "PREVIEW_STALE" if key in ("facts", "nodeId", "harness") else "GOAL_REVISION"
            with self.subTest(key=key), self.assertRaisesRegex(BoundaryError, code):
                check_revision(self.frozen, sample, self.catalog)

    def test_expected_result_and_source_cannot_follow_candidate(self):
        sample, catalog = load_example("paid-export")
        frozen = freeze(sample, catalog)
        check = sample["contract"]["criteria"][0]["checks"][0]
        check["expected"]["counts"]["O1"] = 2
        with self.assertRaisesRegex(BoundaryError, "GOAL_REVISION_REQUIRED"):
            check_revision(frozen, sample, catalog)
        check["expectedSourceRef"] = "candidate@1"
        with self.assertRaisesRegex(BoundaryError, "ORACLE_MISMATCH"):
            freeze(sample, catalog)

    def test_only_referenced_catalog_definitions_enter_goal(self):
        sample, catalog = self.sample, self.catalog
        catalog["actions"]["unused@1"] = {"outputType": "extra"}
        self.assertEqual(freeze(sample, catalog).contract_digest, self.frozen.contract_digest)
        sample["contract"]["catalogVersion"] = catalog["version"] = "demo@2"
        with self.assertRaisesRegex(BoundaryError, "PREVIEW_STALE"):
            check_revision(self.frozen, sample, catalog)
        catalog["actions"]["wheel.spin@1"]["maxCalls"] = 2
        with self.assertRaisesRegex(BoundaryError, "GOAL_REVISION_REQUIRED"):
            check_revision(self.frozen, sample, catalog)

    def test_menu_route_preserves_all_confirmed_fields(self):
        variant = menu_variant(self.sample)
        self.assertEqual(check_revision(self.frozen, variant, self.catalog), self.frozen)
        self.sample["goal"]["allow"].clear()
        self.assertTrue(loads(self.frozen.confirmed)["goal"]["allow"])
