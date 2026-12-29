"""Versioned DeliveryProfile contract, overrides and planner resolution."""

from __future__ import annotations

import copy
import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from node import delivery_profiles
from node.delivery_profiles import (
    DeliveryProfileCatalog,
    DeliveryProfileError,
    apply_delivery_profile_overrides,
    load_delivery_profiles,
    profile_for_delivery_type,
    profile_for_legacy_source_ref,
    profile_for_source_ref,
    resolve_project_delivery_profiles,
)
from node.workspace.planner import (
    DELIVERY_TYPES,
    GitFacts,
    plan_execution,
    task_delivery_type,
)
from node.workspace.project_profile import load_project_profile

ROOT = Path(__file__).resolve().parents[2]
SHARED_PATH = ROOT / "contracts" / "delivery_profiles" / "v1.json"
SHARED_DOC = json.loads(SHARED_PATH.read_text(encoding="utf-8"))

REQUIRED_SECTIONS = [
    "结论|Conclusion",
    "目标|Scope",
    "设计|Design",
    "测试|Test",
    "历史|History",
    "风险|Risk",
    "参考|Reference",
]

LEGACY_ANALYSIS_GOAL = {
    "allow": [
        {
            "objectRef": "path:docs/analysis.md",
            "sourceRef": "requirement#analysis-doc-profile",
        }
    ]
}


def _analysis(doc):
    return next(profile for profile in doc["profiles"] if profile["deliveryType"] == "analysis")


def _code(doc):
    return next(profile for profile in doc["profiles"] if profile["deliveryType"] == "code")


class DeliveryProfileCatalogTests(unittest.TestCase):
    def test_shared_contract_matches_embedded_fallback(self):
        self.assertEqual(delivery_profiles._FALLBACK_DOCUMENT, SHARED_DOC)
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            delivery_profiles.clear_delivery_profile_cache()
            self.addCleanup(delivery_profiles.clear_delivery_profile_cache)
            with patch.object(delivery_profiles, "DEFAULT_DATA_PATH", missing):
                fallback = load_delivery_profiles()
            self.assertEqual(fallback.to_dict(), SHARED_DOC)

    def test_builtin_profiles_have_required_fields_and_values(self):
        catalog = load_delivery_profiles(SHARED_PATH)
        self.assertEqual(catalog.schema_version, "1")
        self.assertEqual(
            [profile.ref for profile in catalog.profiles],
            ["code@v1", "analysis-doc@v1"],
        )
        self.assertEqual(catalog.delivery_types(), ("code", "analysis"))
        self.assertEqual(
            {profile.delivery_type for profile in catalog.profiles},
            {"code", "analysis"},
        )
        expected_fields = {
            "id",
            "version",
            "deliveryType",
            "defaultOutputPath",
            "outputPattern",
            "allowedWriteScopes",
            "instructionTemplate",
            "requiredSections",
            "citationPolicy",
            "defaultAcceptanceChecks",
            "materialPolicy",
            "legacySourceRefSuffix",
        }
        for profile in catalog.profiles:
            self.assertEqual(set(profile.to_dict()), expected_fields)
            self.assertEqual(profile.to_dict()["id"], profile.id)
            self.assertEqual(profile.to_dict()["version"], profile.version)
            self.assertEqual(profile.ref, f"{profile.id}@v{profile.version}")

        analysis = catalog.require("analysis-doc")
        self.assertEqual(analysis.id, "analysis-doc")
        self.assertEqual(analysis.version, "1")
        self.assertEqual(analysis.delivery_type, "analysis")
        self.assertEqual(analysis.default_output_path, "docs/analysis.md")
        self.assertEqual(analysis.allowed_write_scopes, ("docs/analysis.md",))
        self.assertEqual(list(analysis.required_sections), REQUIRED_SECTIONS)
        self.assertEqual(analysis.citation_policy.mode, "required")
        self.assertEqual(
            analysis.citation_policy.material_id_pattern, "material:[0-9a-f]{16}"
        )
        self.assertTrue(analysis.citation_policy.instruction["en"])
        self.assertTrue(analysis.citation_policy.instruction["zh"])
        self.assertEqual(list(analysis.default_acceptance_checks), [
            "file_exists",
            "path_scope",
            "material_citations",
            "markdown_sections",
        ])
        self.assertEqual(
            analysis.material_policy.to_dict(),
            {
                "attachResolvedMaterials": True,
                "maxMaterials": 8,
                "promptBudgetChars": 7400,
                "instructionMaxChars": 8000,
                "excerptMaxChars": 500,
                "appendixLimitChars": 7400,
            },
        )
        self.assertEqual(analysis.legacy_source_ref_suffix, "#analysis-doc-profile")
        self.assertEqual(analysis.instruction_template["en"].count("{path}"), 1)
        self.assertEqual(analysis.instruction_template["en"].count("{sections}"), 1)
        self.assertEqual(analysis.instruction_template["zh"].count("{path}"), 1)
        self.assertEqual(analysis.instruction_template["zh"].count("{sections}"), 1)

        code = catalog.require("code")
        self.assertEqual(code.delivery_type, "code")
        self.assertIsNone(code.default_output_path)
        self.assertIsNone(code.output_pattern)
        self.assertEqual(code.allowed_write_scopes, ())
        self.assertEqual(code.required_sections, ())
        self.assertEqual(code.citation_policy.mode, "none")
        self.assertEqual(code.default_acceptance_checks, ())
        self.assertIsNone(code.legacy_source_ref_suffix)
        self.assertEqual(code.instruction("en"), "")

        self.assertIs(catalog.get("analysis-doc"), analysis)
        self.assertIs(catalog.get("analysis-doc@v1"), analysis)
        self.assertIs(catalog.get("analysis-doc@1"), analysis)
        self.assertIsNone(catalog.get("analysis-doc@v2"))
        self.assertIsNone(catalog.get("missing"))
        self.assertIs(catalog.by_delivery_type("analysis"), analysis)
        self.assertIs(catalog.by_delivery_type("code"), code)
        self.assertIsNone(catalog.by_delivery_type("report"))
        with self.assertRaises(DeliveryProfileError):
            catalog.require("missing")

    def test_output_pattern_accepts_only_repo_relative_markdown_paths(self):
        import re

        analysis = load_delivery_profiles(SHARED_PATH).require("analysis-doc")
        pattern = re.compile(analysis.output_pattern)
        valid = ["docs/analysis.md", "reports/design.md", "docs/a.MD", "a/b/c.md"]
        invalid = [
            "",
            "/docs/analysis.md",
            "analysis.md",
            "../analysis.md",
            "docs/../analysis.md",
            "docs//analysis.md",
            "docs/analysis.txt",
            "docs\\analysis.md",
            "C:/docs/analysis.md",
        ]
        for path in valid:
            self.assertIsNotNone(pattern.fullmatch(path), path)
        for path in invalid:
            self.assertIsNone(pattern.fullmatch(path), path)

    def test_instruction_rendering_is_localized_and_cites_materials(self):
        analysis = load_delivery_profiles(SHARED_PATH).require("analysis-doc")
        english = analysis.instruction("en", path="docs/analysis.md")
        chinese = analysis.instruction("zh", path="docs/analysis.md")
        self.assertIn("docs/analysis.md", english)
        self.assertIn("Write the full analysis to Markdown at docs/analysis.md", english)
        self.assertIn("结论/Conclusion, 目标/Scope, 设计/Design, 测试/Test", english)
        self.assertTrue(english.endswith("Cite every provided reference material ID and do not invent IDs."))
        self.assertIn("docs/analysis.md", chinese)
        self.assertIn("请把完整分析写入 docs/analysis.md 这个 Markdown 文件", chinese)
        self.assertIn("结论/Conclusion、目标/Scope、设计/Design、测试/Test", chinese)
        self.assertTrue(chinese.endswith("。请引用本次提供的每个 material id，不要编造未提供的 id。"))
        self.assertNotIn("{path}", english)
        self.assertNotIn("{sections}", english)
        self.assertNotIn("{path}", chinese)
        self.assertNotIn("{sections}", chinese)
        custom = analysis.instruction("en", path="reports/design.md")
        self.assertIn("reports/design.md", custom)
        # zh-CN is normalized to zh; unsupported locales fall back to en.
        self.assertEqual(analysis.instruction("zh-CN"), chinese)
        self.assertTrue(analysis.instruction("fr", path="docs/analysis.md").startswith("This task"))
        # A template that already contains the citation text does not duplicate it.
        template = {
            "en": "Write {path} with {sections}. Cite every provided reference material ID and do not invent IDs.",
            "zh": "写入 {path}，覆盖 {sections}。请引用本次提供的每个 material id，不要编造未提供的 id。",
        }
        catalog = apply_delivery_profile_overrides(
            load_delivery_profiles(SHARED_PATH),
            {"analysis-doc": {"instructionTemplate": template}},
        )
        rendered = catalog.require("analysis-doc").instruction("en", path="docs/analysis.md")
        self.assertEqual(rendered.count("Cite every provided reference material ID"), 1)
        rendered_zh = catalog.require("analysis-doc").instruction("zh", path="docs/analysis.md")
        self.assertEqual(rendered_zh.count("请引用本次提供的每个 material id"), 1)

    def test_invalid_contracts_fail_closed(self):
        cases = {
            "wrong schema": lambda d: d.update(schemaVersion="2"),
            "unknown top field": lambda d: d.update(extra=True),
            "empty profiles": lambda d: d.update(profiles=[]),
            "profiles not list": lambda d: d.update(profiles={}),
            "non-object profile": lambda d: d["profiles"].append("nope"),
            "duplicate profile": lambda d: d["profiles"].append(copy.deepcopy(_analysis(d))),
            "unknown profile field": lambda d: _analysis(d).update(extra=True),
            "bad id": lambda d: _analysis(d).update(id="Analysis_Doc"),
            "bad version type": lambda d: _analysis(d).update(version=1),
            "bad delivery type": lambda d: _analysis(d).update(deliveryType="report"),
            "analysis missing output path": lambda d: _analysis(d).update(defaultOutputPath=None),
            "unsafe output path": lambda d: _analysis(d).update(defaultOutputPath="../x.md"),
            "output path mismatch": lambda d: _analysis(d).update(defaultOutputPath="docs/x.txt"),
            "missing output pattern": lambda d: _analysis(d).update(outputPattern=None),
            "unanchored output pattern": lambda d: _analysis(d).update(outputPattern="docs/.*"),
            "invalid output pattern": lambda d: _analysis(d).update(outputPattern="^([$"),
            "code output path": lambda d: _code(d).update(defaultOutputPath="docs/code.md"),
            "code output pattern": lambda d: _code(d).update(outputPattern="^.*$"),
            "empty allowed scopes": lambda d: _analysis(d).update(allowedWriteScopes=[]),
            "scope does not cover output": lambda d: _analysis(d).update(allowedWriteScopes=["reports/"]),
            "unsafe scope": lambda d: _analysis(d).update(allowedWriteScopes=["../docs/"]),
            "empty instruction template": lambda d: _analysis(d).update(
                instructionTemplate={"en": "", "zh": "写入 {path} {sections}"}
            ),
            "unknown template placeholder": lambda d: _analysis(d).update(
                instructionTemplate={"en": "Write {path} {sections} {other}", "zh": "写入 {path} {sections}"}
            ),
            "template missing sections": lambda d: _analysis(d).update(
                instructionTemplate={"en": "Write {path}.", "zh": "写入 {path}。"}
            ),
            "empty required sections": lambda d: _analysis(d).update(requiredSections=[]),
            "duplicate sections": lambda d: _analysis(d).update(requiredSections=["风险|Risk", "风险|Risk"]),
            "empty section alternative": lambda d: _analysis(d).update(requiredSections=["风险|"]),
            "analysis citation none": lambda d: _analysis(d)["citationPolicy"].update(mode="none"),
            "code citation required": lambda d: _code(d)["citationPolicy"].update(mode="required"),
            "invalid citation regex": lambda d: _analysis(d)["citationPolicy"].update(materialIdPattern="(["),
            "citation regex never matches": lambda d: _analysis(d)["citationPolicy"].update(materialIdPattern="[A-Z]+"),
            "analysis missing citation instruction": lambda d: _analysis(d)["citationPolicy"].update(
                instruction={"en": "", "zh": "请引用"}
            ),
            "unknown acceptance check": lambda d: _analysis(d).update(defaultAcceptanceChecks=["not_a_kind"]),
            "duplicate acceptance check": lambda d: _analysis(d).update(
                defaultAcceptanceChecks=["file_exists", "file_exists"]
            ),
            "material policy missing field": lambda d: _analysis(d)["materialPolicy"].pop("maxMaterials"),
            "material policy bad int": lambda d: _analysis(d)["materialPolicy"].update(maxMaterials="8"),
            "material policy bool int": lambda d: _analysis(d)["materialPolicy"].update(maxMaterials=True),
            "material policy budget order": lambda d: _analysis(d)["materialPolicy"].update(
                promptBudgetChars=1000, instructionMaxChars=500
            ),
            "material policy appendix order": lambda d: _analysis(d)["materialPolicy"].update(
                appendixLimitChars=8000, promptBudgetChars=7400
            ),
            "analysis detach materials": lambda d: _analysis(d)["materialPolicy"].update(
                attachResolvedMaterials=False
            ),
            "legacy suffix without hash": lambda d: _analysis(d).update(legacySourceRefSuffix="analysis-doc-profile"),
            "legacy suffix with space": lambda d: _analysis(d).update(legacySourceRefSuffix="#bad suffix"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for label, mutate in cases.items():
                with self.subTest(label=label):
                    document = copy.deepcopy(SHARED_DOC)
                    mutate(document)
                    path = Path(tmp) / "catalog.json"
                    path.write_text(json.dumps(document), encoding="utf-8")
                    with self.assertRaises(DeliveryProfileError) as caught:
                        load_delivery_profiles(path)
                    self.assertTrue(str(caught.exception), label)
            with self.assertRaises(DeliveryProfileError):
                load_delivery_profiles(Path(tmp) / "missing.json")
            bad_json = Path(tmp) / "bad.json"
            bad_json.write_text("{not json", encoding="utf-8")
            with self.assertRaises(DeliveryProfileError):
                load_delivery_profiles(bad_json)
            with self.assertRaises(DeliveryProfileError):
                load_delivery_profiles(Path(tmp))


class DeliveryProfileProjectOverrideTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def _write_project_profile(self, delivery_profiles):
        path = self.root / "project-profile.json"
        path.write_text(
            json.dumps(
                {
                    "schemaVersion": "1",
                    "projectId": "P7",
                    "deliveryProfiles": delivery_profiles,
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_selection_and_project_profile_overload(self):
        path = self._write_project_profile({"analysis-doc": {"version": "1"}})
        loaded = load_project_profile(path)
        self.assertEqual(loaded.delivery_profiles, ("analysis-doc",))
        selected = resolve_project_delivery_profiles(path)
        self.assertEqual(selected.to_dict(), SHARED_DOC)
        self.assertEqual(
            resolve_project_delivery_profiles(loaded).to_dict(), SHARED_DOC
        )
        self.assertEqual(
            resolve_project_delivery_profiles({"analysis-doc": {"enabled": True}}).to_dict(),
            SHARED_DOC,
        )
        document = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(
            resolve_project_delivery_profiles(document).to_dict(), SHARED_DOC
        )
        self.assertEqual(
            resolve_project_delivery_profiles({"schemaVersion": "1"}).to_dict(),
            SHARED_DOC,
        )

    def test_safe_field_overrides_merge_and_validate(self):
        path = self._write_project_profile(
            {
                "analysis-doc": {
                    "version": "1",
                    "defaultOutputPath": "reports/design.md",
                    "allowedWriteScopes": ["reports/"],
                    "requiredSections": ["风险|Risk"],
                    "instructionTemplate": {
                        "en": "Write {sections} at {path}.",
                        "zh": "写入 {path}：{sections}。",
                    },
                    "citationPolicy": {"instruction": {"en": "Cite sources."}},
                    "materialPolicy": {"maxMaterials": 4},
                    "defaultAcceptanceChecks": ["file_exists", "markdown_sections"],
                }
            }
        )
        catalog = resolve_project_delivery_profiles(path)
        analysis = catalog.require("analysis-doc")
        self.assertEqual(analysis.source, "project")
        self.assertEqual(analysis.ref, "analysis-doc@v1")
        self.assertEqual(analysis.default_output_path, "reports/design.md")
        self.assertEqual(analysis.allowed_write_scopes, ("reports/",))
        self.assertEqual(analysis.required_sections, ("风险|Risk",))
        self.assertEqual(analysis.instruction_template["en"], "Write {sections} at {path}.")
        self.assertEqual(analysis.instruction_template["zh"], "写入 {path}：{sections}。")
        # Partial nested overrides merge with the built-in policy.
        self.assertEqual(analysis.citation_policy.mode, "required")
        self.assertEqual(
            analysis.citation_policy.material_id_pattern, "material:[0-9a-f]{16}"
        )
        self.assertEqual(analysis.citation_policy.instruction["en"], "Cite sources.")
        self.assertEqual(
            analysis.citation_policy.instruction["zh"],
            "请引用本次提供的每个 material id，不要编造未提供的 id。",
        )
        self.assertEqual(analysis.material_policy.max_materials, 4)
        self.assertEqual(analysis.material_policy.prompt_budget_chars, 7400)
        self.assertEqual(analysis.material_policy.instruction_max_chars, 8000)
        self.assertEqual(analysis.material_policy.excerpt_max_chars, 500)
        self.assertEqual(analysis.material_policy.appendix_limit_chars, 7400)
        self.assertEqual(
            analysis.default_acceptance_checks, ("file_exists", "markdown_sections")
        )
        self.assertEqual(analysis.legacy_source_ref_suffix, "#analysis-doc-profile")
        self.assertEqual(
            analysis.instruction("en", path="reports/design.md"),
            "Write 风险/Risk at reports/design.md. Cite sources.",
        )
        self.assertEqual(
            analysis.instruction("zh", path="reports/design.md"),
            "写入 reports/design.md：风险/Risk。请引用本次提供的每个 material id，不要编造未提供的 id。",
        )
        # The code profile is untouched.
        self.assertEqual(catalog.require("code").to_dict(), _code(SHARED_DOC))

    def test_disabled_profile_is_removed_but_code_stays_enabled(self):
        catalog = resolve_project_delivery_profiles(
            self._write_project_profile({"analysis-doc": {"enabled": False}})
        )
        self.assertIsNone(catalog.get("analysis-doc"))
        self.assertIsNone(catalog.by_delivery_type("analysis"))
        self.assertEqual(catalog.delivery_types(), ("code",))
        self.assertIn("analysis-doc", catalog.disabled_ids)
        self.assertIsNotNone(catalog.require("code"))
        reenabled = resolve_project_delivery_profiles(
            {"analysis-doc": {"enabled": True, "version": "1"}}
        )
        self.assertIsNotNone(reenabled.require("analysis-doc"))

    def test_invalid_overrides_fail_closed(self):
        cases = {
            "unknown profile": {"missing": {}},
            "version mismatch": {"analysis-doc": {"version": "2"}},
            "non-string version": {"analysis-doc": {"version": 1}},
            "non-bool enabled": {"analysis-doc": {"enabled": "no"}},
            "disable code": {"code": {"enabled": False}},
            "identity deliveryType": {"analysis-doc": {"deliveryType": "code"}},
            "identity id": {"analysis-doc": {"id": "other"}},
            "identity legacy suffix": {"analysis-doc": {"legacySourceRefSuffix": "#x"}},
            "unknown field": {"analysis-doc": {"something": True}},
            "path without scope": {"analysis-doc": {"defaultOutputPath": "reports/design.md"}},
            "unsafe path": {
                "analysis-doc": {
                    "defaultOutputPath": "../evil.md",
                    "allowedWriteScopes": ["../"],
                }
            },
            "unanchored pattern": {"analysis-doc": {"outputPattern": ".*"}},
            "pattern mismatch": {
                "analysis-doc": {
                    "defaultOutputPath": "reports/design.txt",
                    "allowedWriteScopes": ["reports/"],
                }
            },
            "unknown check kind": {"analysis-doc": {"defaultAcceptanceChecks": ["nope"]}},
            "bad material policy": {"analysis-doc": {"materialPolicy": {"maxMaterials": 0}}},
            "non-object entry": {"analysis-doc": "x"},
        }
        builtin = load_delivery_profiles(SHARED_PATH)
        for label, overrides in cases.items():
            with self.subTest(label=label):
                with self.assertRaises(DeliveryProfileError):
                    apply_delivery_profile_overrides(builtin, overrides)
        with self.assertRaises(DeliveryProfileError):
            apply_delivery_profile_overrides(builtin, ["not-a-mapping"])
        with self.assertRaises(DeliveryProfileError):
            resolve_project_delivery_profiles(["not-a-mapping"])
        with self.assertRaises(ValueError):
            resolve_project_delivery_profiles(
                self._write_project_profile({"analysis-doc": "not-an-object"})
            )

    def test_project_profile_resolution_can_drive_planner_catalog(self):
        catalog = resolve_project_delivery_profiles(
            {"analysis-doc": {"defaultOutputPath": "reports/design.md", "allowedWriteScopes": ["reports/"]}}
        )
        analysis = catalog.require("analysis-doc")
        self.assertEqual(analysis.default_output_path, "reports/design.md")
        self.assertEqual(
            profile_for_delivery_type("analysis", catalog=catalog), analysis
        )


class DeliveryProfilePlannerTests(unittest.TestCase):
    def test_planner_delivery_types_come_from_registry(self):
        self.assertEqual(DELIVERY_TYPES, ("code", "analysis"))
        source = (ROOT / "node" / "workspace" / "planner.py").read_text(encoding="utf-8")
        self.assertNotIn("#analysis-doc-profile", source)
        self.assertNotIn("analysis-doc-profile", source)

    def test_explicit_delivery_type_wins_over_profile_and_legacy(self):
        self.assertEqual(task_delivery_type({"deliveryType": "analysis"}), "analysis")
        self.assertEqual(task_delivery_type({"deliveryType": "code"}), "code")
        self.assertEqual(
            task_delivery_type(
                {
                    "deliveryType": "analysis",
                    "deliveryProfileId": "code",
                    "goal": LEGACY_ANALYSIS_GOAL,
                }
            ),
            "analysis",
        )
        self.assertEqual(
            task_delivery_type(
                {"deliveryType": "code", "deliveryProfileId": "analysis-doc"}
            ),
            "code",
        )
        self.assertEqual(task_delivery_type({"deliveryType": "report"}), "code")

    def test_explicit_profile_id_on_task_or_goal(self):
        for task in (
            {"deliveryProfileId": "analysis-doc"},
            {"deliveryProfileId": "analysis-doc@v1"},
            {"deliveryProfile": "analysis-doc"},
            {"deliveryProfile": "analysis-doc@1"},
            {"deliveryProfileRef": "analysis-doc@v1"},
            {"goal": {"deliveryProfileId": "analysis-doc"}},
            {"goal": {"deliveryProfile": "analysis-doc@v1"}},
            {"goal": {"deliveryProfileRef": "analysis-doc"}},
        ):
            with self.subTest(task=task):
                self.assertEqual(task_delivery_type(task), "analysis")
        self.assertEqual(task_delivery_type({"deliveryProfileId": "code"}), "code")
        self.assertEqual(task_delivery_type({"deliveryProfileId": "missing"}), "code")
        self.assertEqual(
            task_delivery_type(
                {
                    "deliveryProfileId": "missing",
                    "goal": LEGACY_ANALYSIS_GOAL,
                }
            ),
            "analysis",
        )
        self.assertEqual(
            task_delivery_type(
                {"deliveryProfileId": "analysis-doc", "goal": {"allow": [{"sourceRef": "x#other"}]}}
            ),
            "analysis",
        )

    def test_legacy_goal_suffix_comes_from_profile_registry(self):
        self.assertEqual(task_delivery_type({"goal": LEGACY_ANALYSIS_GOAL}), "analysis")
        self.assertEqual(
            task_delivery_type({"goal": LEGACY_ANALYSIS_GOAL, "deliveryType": "code"}),
            "code",
        )
        self.assertEqual(
            task_delivery_type(
                {"goal": {"allow": [{"sourceRef": "requirement#other-profile"}]}}
            ),
            "code",
        )
        self.assertEqual(
            task_delivery_type(
                {"goal": {"allow": [{"sourceRef": "requirement#analysis-doc-profile-extra"}]}}
            ),
            "code",
        )
        self.assertEqual(
            profile_for_legacy_source_ref("requirement#analysis-doc-profile").id,
            "analysis-doc",
        )
        self.assertIsNone(profile_for_legacy_source_ref("requirement#other"))
        self.assertIsNone(profile_for_delivery_type("report"))

    def test_current_delivery_profile_source_ref_convention(self):
        self.assertEqual(
            task_delivery_type(
                {
                    "goal": {
                        "allow": [
                            {"sourceRef": "delivery-profile:analysis-doc@v1"}
                        ]
                    }
                }
            ),
            "analysis",
        )
        self.assertEqual(
            task_delivery_type(
                {
                    "goal": {
                        "sourceRefs": [
                            {
                                "ref": "delivery-profile:analysis-doc@v1",
                                "locator": "analysis",
                            }
                        ]
                    }
                }
            ),
            "analysis",
        )
        self.assertEqual(
            task_delivery_type(
                {
                    "goal": {
                        "allow": [
                            {"sourceRef": "delivery-profile:analysis-doc@v2"}
                        ]
                    }
                }
            ),
            "code",
        )
        self.assertEqual(
            task_delivery_type(
                {"goal": {"allow": [{"sourceRef": "delivery-profile:missing@v1"}]}}
            ),
            "code",
        )
        self.assertEqual(
            profile_for_source_ref("delivery-profile:analysis-doc@v1").id,
            "analysis-doc",
        )
        self.assertIsNone(profile_for_source_ref("requirement#analysis-doc-profile"))
        self.assertIsNone(profile_for_source_ref("delivery-profile:"))

    def test_legacy_suffix_is_read_from_the_supplied_catalog(self):
        builtin = load_delivery_profiles(SHARED_PATH)
        custom = DeliveryProfileCatalog(
            schema_version=builtin.schema_version,
            profiles=tuple(
                dataclasses.replace(profile, legacy_source_ref_suffix="#custom-profile")
                if profile.id == "analysis-doc"
                else profile
                for profile in builtin.profiles
            ),
        )
        self.assertEqual(
            task_delivery_type(
                {"goal": {"allow": [{"sourceRef": "requirement#custom-profile"}]}},
                catalog=custom,
            ),
            "analysis",
        )
        self.assertEqual(
            task_delivery_type({"goal": LEGACY_ANALYSIS_GOAL}, catalog=custom), "code"
        )
        disabled = apply_delivery_profile_overrides(
            builtin, {"analysis-doc": {"enabled": False}}
        )
        self.assertEqual(
            task_delivery_type({"deliveryProfileId": "analysis-doc"}, catalog=disabled),
            "code",
        )
        self.assertEqual(
            task_delivery_type({"goal": LEGACY_ANALYSIS_GOAL}, catalog=disabled), "code"
        )
        self.assertEqual(
            task_delivery_type({"deliveryType": "analysis"}, catalog=disabled),
            "analysis",
        )

    def test_plan_execution_accepts_profile_and_legacy_goals(self):
        facts = GitFacts(True, True, "/tmp/project", False)
        legacy = plan_execution({"goal": LEGACY_ANALYSIS_GOAL}, facts=facts)
        self.assertEqual(legacy.delivery_type, "analysis")
        self.assertEqual(legacy.mode, "isolated_copy")
        self.assertIsNone(legacy.session_id)
        by_profile = plan_execution({"deliveryProfileId": "analysis-doc"}, facts=facts)
        self.assertEqual(by_profile.delivery_type, "analysis")
        self.assertEqual(by_profile.mode, "isolated_copy")


if __name__ == "__main__":
    unittest.main()
