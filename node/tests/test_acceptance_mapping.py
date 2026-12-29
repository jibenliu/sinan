"""T01 legacy pack imports and the ownership/limit cases from T03."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from node.acceptance_mapping import (
    load_mapped_assertions,
    parent_id,
    select_mapped_assertions,
)
from node.core.application.verifier import load_assertion_pack


ROOT = Path(__file__).resolve().parents[2]
T42_PACKS = ROOT / "quality/fixtures/t42/acceptance"
MAPPINGS = ROOT / "contracts/acceptance/mappings"
DEMO = ROOT / "examples/demo/ac01.json"
GUIDE = ROOT / "docs/assertion-packs.md"


def _ids(specs):
    return [spec.assertion_id for spec in specs]


class AcceptanceMappingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pack = Path(tmp.name) / "pack.json"
        self.mapping = Path(tmp.name) / "mapping.json"

    def write_mapping(self, mapping):
        self.mapping.write_text(json.dumps(mapping), encoding="utf-8")
        return self.mapping

    def test_guide_selects_five_and_preserves_legacy_wire_format(self):
        section = GUIDE.read_text(encoding="utf-8").split("A minimal custom pack:", 1)[1]
        self.pack.write_text(section.split("```json", 1)[1].split("```", 1)[0], encoding="utf-8")
        original = load_assertion_pack(self.pack)
        self.assertTrue(all(parent_id(spec) is None for spec in original))
        specs = load_mapped_assertions(
            [self.pack], MAPPINGS / "mychange.json", required_refs=["AC-MYCHANGE"]
        )
        self.assertEqual(len(specs), 5)
        self.assertEqual({parent_id(spec) for spec in specs}, {"AC-MYCHANGE"})
        self.assertEqual([s.to_dict() for s in specs], [s.to_dict() for s in original])
        with self.assertRaisesRegex(ValueError, "missing required parents: AC$"):
            select_mapped_assertions(specs, ["AC"])

    def test_runner_and_context_use_the_same_explicit_owners(self):
        from unittest.mock import Mock
        from node.runner import NodeRunner, _load_assertions, acceptance_catalog_for_specs
        from node.core.application.context_builder import select_assertion_baseline

        section = GUIDE.read_text(encoding="utf-8").split("A minimal custom pack:", 1)[1]
        self.pack.write_text(section.split("```json", 1)[1].split("```", 1)[0], encoding="utf-8")
        specs = _load_assertions([str(self.pack)], str(MAPPINGS / "mychange.json"))
        metadata = acceptance_catalog_for_specs(specs)
        self.assertEqual([(i["acceptanceId"], i["assertionCount"]) for i in metadata], [("AC-MYCHANGE", 5)])
        baseline = select_assertion_baseline(specs, ["AC-MYCHANGE"])
        self.assertEqual([item["assertionId"] for item in baseline], _ids(specs))
        runner = Mock(assertion_specs=specs, node_id="N", plan_ref="S1")
        verify = runner.runtime.verify_and_submit_bundle
        verify.return_value = {"report": {"allPass": False}}
        NodeRunner._verify(runner, {"goal": {"acceptanceRefs": ["AC-MYCHANGE"]}, "taskId": "T", "rev": "2"})
        self.assertEqual(_ids(verify.call_args.kwargs["assertions"]), _ids(specs))

    def test_t42_selects_33_and_exactly_the_checks_in_each_of_nine_packs(self):
        paths = sorted(T42_PACKS.glob("*.json"))
        refs = [f"AC{i:02d}" for i in range(1, 10)]
        specs = load_mapped_assertions(paths, MAPPINGS / "t42.json", required_refs=refs)
        self.assertEqual(len(specs), 33)
        self.assertEqual(len(paths), len(refs))
        for ref, path in zip(refs, paths):
            with self.subTest(ref=ref):
                selected = select_mapped_assertions(specs, {ref})
                self.assertEqual(_ids(selected), _ids(load_assertion_pack(path)))

    def test_demo_mixed_pack_does_not_assign_both_to_top_level_acceptance_id(self):
        specs = load_mapped_assertions([DEMO], MAPPINGS / "demo.json")
        for ref in ("AC01", "AC02"):
            self.assertEqual(_ids(select_mapped_assertions(specs, [ref])), [ref])

    def test_only_explicit_case_sensitive_ids_decide_ownership(self):
        mapping = self.write_mapping({"Feature-a": ["AC02"], "feature-a": ["AC01"]})
        document = json.loads(DEMO.read_text(encoding="utf-8"))
        document["assertions"] = [
            item
            for item in document["assertions"]
            if item["assertionId"] in {"AC01", "AC02"}
        ]
        self.pack.write_text(json.dumps(document), encoding="utf-8")
        specs = load_mapped_assertions([self.pack], mapping)
        self.assertEqual(_ids(select_mapped_assertions(specs, ["feature-a"])), ["AC01"])
        self.assertEqual(_ids(select_mapped_assertions(specs, ["Feature-a"])), ["AC02"])
        self.assertEqual(_ids(specs), ["AC01", "AC02"])

    def test_required_parent_coverage_is_checked_before_verification(self):
        for refs, error in [
            ([], "acceptanceRefs"),
            ("AC01", "acceptanceRefs"),
            ({"AC01": False}, "acceptanceRefs"),
            (1, "acceptanceRefs"),
            (["AC01", "AC01"], "duplicate required parent AC01"),
            (["AC01", "ac02", "AC07"], "missing required parents: AC07, ac02"),
            (["AC01", "AC02 "], r"acceptanceRefs\[1\]"),
        ]:
            with self.subTest(refs=refs), self.assertRaisesRegex(ValueError, error):
                load_mapped_assertions([DEMO], MAPPINGS / "demo.json", required_refs=refs)
        with self.assertRaisesRegex(ValueError, "unassigned check: AC01"):
            select_mapped_assertions(load_assertion_pack(DEMO), ["AC01"])

    def test_invalid_ownership_even_outside_required_subset_rejects_whole_import(self):
        for mapping, error in [
            ({"AC01": ["AC01"]}, "unassigned checks: AC02"),
            ({"AC01": ["AC01"], "Other": ["Typo"]}, "unassigned checks: AC02.*unknown checks: Typo"),
            ({"AC01": ["AC01", "AC02"], "Other": ["AC02"]}, "Other.*AC02 already assigned to AC01"),
            ({"AC01": ["AC01", "AC01"]}, "AC01 already assigned to AC01"),
            ({"AC01": ["AC01"], "AC02": []}, "AC02 requires"),
            ({"AC01": "AC01"}, "AC01 requires"),
            ({"AC01": [None]}, r"AC01\[0\]"),
            ({"1parent": ["AC01", "AC02"]}, "1parent"),
            ({"AC01": ["child:id"]}, "child:id"),
            ({"A" * 65: ["AC01", "AC02"]}, "invalid acceptance/v1 ID"),
            ({}, "parent IDs"),
            ([], "parent IDs"),
        ]:
            with self.subTest(mapping=mapping), self.assertRaisesRegex(ValueError, error):
                load_mapped_assertions([DEMO], self.write_mapping(mapping), required_refs=["AC01"])

    def test_strict_pack_validation_and_cross_pack_ids(self):
        mapping = MAPPINGS / "demo.json"
        with self.assertRaisesRegex(ValueError, "duplicate assertionId AC01"):
            load_mapped_assertions([DEMO, DEMO], mapping)
        self.pack.write_text(DEMO.read_text().replace("web/index.html", "../x"))
        with self.assertRaisesRegex(ValueError, r"assertions\[0\].path"):
            load_mapped_assertions([self.pack], mapping)

    def test_rejects_duplicate_keys_and_non_finite_values(self):
        self.mapping.write_text('{"A": ["AC01"], "A": ["AC02"]}')
        with self.assertRaisesRegex(ValueError, "duplicate JSON object key 'A'"):
            load_mapped_assertions([DEMO], self.mapping)
        for invalid in ("NaN", "1e999"):
            self.pack.write_text(DEMO.read_text().replace('"Hello from AgentConsistency"', invalid))
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "non-finite|range"):
                load_mapped_assertions([self.pack], MAPPINGS / "demo.json")

    def test_maximum_ids_parents_and_checks(self):
        parents = ["A" * 62 + f"{i:02d}" for i in range(32)]
        mapping = {parent: [f"c{i}"] for i, parent in enumerate(parents)}
        for i in range(96):
            mapping[parents[i // 15]].append(f"extra{i}")
        assertions = [
            {"assertionId": check, "kind": "file_exists", "path": "index.html"}
            for checks in mapping.values() for check in checks
        ]
        self.pack.write_text(json.dumps({"assertions": assertions}))
        specs = load_mapped_assertions([self.pack], self.write_mapping(mapping), required_refs=parents)
        self.assertEqual(len(specs), 128)
        for changes, error in [
            ({"extra": ["new"]}, "parent IDs"),
            ({parents[0]: [*mapping[parents[0]], "extra"]}, "check IDs"),
            ({parents[-1]: [*mapping[parents[-1]], "new"]}, "new exceeds the 128"),
        ]:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, error):
                load_mapped_assertions([self.pack], self.write_mapping(mapping | changes))


if __name__ == "__main__":
    unittest.main()
