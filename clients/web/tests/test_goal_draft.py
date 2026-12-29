"""Stage 25: agent-generated goal contract drafts (local web helper)."""

from __future__ import annotations

import http.client
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from clients.web import goal_draft
from clients.web.server import WebClientServer, _api_path_allowed
from clients.web.tests.web_cases.sources import (
    console_source,
    i18n_source,
    web_server_source,
    wizard_source,
)

FAKE_CLI = r'''
import json, sys
raw = sys.stdin.read()
draft = {
    "instruction": "只修改 web/index.html 登录页标题为“欢迎回来”，不修改 ac/store.py，并通过 AC01 验收。",
    "allowPaths": ["web/index.html"],
    "denyPaths": ["ac/store.py"],
    "acceptanceRefs": ["AC01"],
    "assumptions": ["假设登录页标题位于 web/index.html。"],
}
if "CLAUDE_ENVELOPE" in raw:
    print(json.dumps({"type": "result", "subtype": "success", "result": json.dumps(draft, ensure_ascii=False)}))
elif "FENCED" in raw:
    print("```json\n" + json.dumps(draft, ensure_ascii=False) + "\n```")
elif "BAD_JSON" in raw:
    print("not json at all")
else:
    print(json.dumps(draft, ensure_ascii=False))
'''


def _write_fake_cli(directory: Path) -> Path:
    path = directory / "fake_agent_cli.py"
    path.write_text(FAKE_CLI, encoding="utf-8")
    return path


class GoalDraftUnitTests(unittest.TestCase):
    def _draft(self, **overrides):
        draft = {
            "instruction": "只修改 web/index.html；禁止修改 ac/store.py；通过 AC01 验收。",
            "allowPaths": ["web/index.html"],
            "denyPaths": ["ac/store.py"],
            "acceptanceRefs": ["AC01"],
            "assumptions": ["登录页路径来自需求。"],
        }
        draft.update(overrides)
        return draft

    def test_build_compiler_response_valid(self):
        result = goal_draft.build_compiler_response(
            "只修改 web/index.html；禁止修改 ac/store.py；通过 AC01 验收。",
            "codex",
            self._draft(),
        )
        self.assertEqual(result["schemaVersion"], "1")
        self.assertEqual(result["policy"], "CANDIDATES_ONLY_REQUIRES_CONFIRMATION")
        self.assertTrue(result["requiresConfirmation"])
        goal = result["suggestedGoal"]
        self.assertEqual(goal["instructionRef"], "只修改 web/index.html；禁止修改 ac/store.py；通过 AC01 验收。")
        self.assertEqual(goal["acceptanceRefs"], ["AC01"])
        self.assertEqual(len(goal["allow"]), 1)
        self.assertEqual(goal["allow"][0]["objectRef"], "path:web/index.html")
        self.assertEqual(goal["allow"][0]["polarity"], "ALLOW")
        self.assertEqual(goal["deny"][0]["objectRef"], "path:ac/store.py")
        self.assertEqual(goal["deny"][0]["polarity"], "DENY")
        self.assertEqual(result["unresolvedQuestions"], [])
        self.assertEqual(result["agentDraft"]["harness"], "codex")
        self.assertIn("AGENT_ASSUMPTION", " ".join(result["warnings"]))

    def test_default_acceptance_ref_and_warning(self):
        result = goal_draft.build_compiler_response("请更新页面标题", "claude", {
            "instruction": "更新页面标题",
            "allowPaths": ["web/index.html"],
            "denyPaths": [],
            "acceptanceRefs": [],
            "assumptions": [],
        })
        self.assertEqual(result["suggestedGoal"]["acceptanceRefs"], ["AC01"])
        self.assertTrue(any("AC01" in w for w in result["warnings"]))

    def test_directory_allow_path_trailing_slash_is_preserved(self):
        result = goal_draft.build_compiler_response("新增 SOP Agent 页面", "claude", {
            "instruction": "新增 SOP Agent 页面",
            "allowPaths": ["src/pages/sop-agent/"],
            "denyPaths": ["ac/store.py"],
            "acceptanceRefs": ["AC01"],
            "assumptions": ["paths are illustrative"],
        })
        self.assertEqual(result["suggestedGoal"]["allow"][0]["objectRef"], "path:src/pages/sop-agent/")
        self.assertEqual(result["suggestedGoal"]["deny"][0]["objectRef"], "path:ac/store.py")
        with self.assertRaises(goal_draft.DraftError):
            goal_draft.build_compiler_response("需求", "claude", self._draft(allowPaths=["src/pages//"]))

    def test_acceptance_refs_extracted_from_requirement(self):
        refs = goal_draft.acceptance_refs_for("只读查询；通过 AC02 和 AC03 验证。")
        self.assertEqual(refs, ["AC02", "AC03"])

    def test_rejects_invalid_paths_and_shapes(self):
        cases = [
            {"allowPaths": ["/etc/passwd"]},
            {"allowPaths": ["../secret.txt"]},
            {"allowPaths": ["web//index.html"]},
            {"allowPaths": ["web\\index.html"]},
            {"allowPaths": ["C:/Windows/system.ini"]},
            {"allowPaths": ["web/index.html"], "denyPaths": ["web/index.html"]},
            {"allowPaths": [], "denyPaths": []},
            {"allowPaths": [123]},
            {"allowPaths": "web/index.html"},
            {"extra": "not allowed"},
            {"instruction": 5},
        ]
        for override in cases:
            with self.subTest(override=override):
                with self.assertRaises(goal_draft.DraftError):
                    goal_draft.build_compiler_response(
                        "需求", "codex", self._draft(**override)
                    )

    def test_rejects_non_object_and_empty_requirement(self):
        with self.assertRaises(goal_draft.DraftError):
            goal_draft.build_compiler_response("需求", "codex", [])
        with self.assertRaises(goal_draft.DraftError):
            goal_draft.generate_agent_draft(requirement=" ", harness="codex")
        with self.assertRaises(goal_draft.DraftError):
            goal_draft.generate_agent_draft(requirement="x", harness="other")

    def test_extracts_fenced_and_prefixed_json(self):
        fenced = 'prefix\n```json\n{"instruction":"x","allowPaths":["a"],"denyPaths":[],"acceptanceRefs":["AC01"],"assumptions":[]}\n```\n'
        value = goal_draft._extract_json_object(fenced)
        self.assertEqual(value["allowPaths"], ["a"])
        with self.assertRaises(goal_draft.DraftError):
            goal_draft._extract_json_object("no braces here")

    def test_claude_extract_variants(self):
        value = goal_draft._claude_extract(json.dumps({
            "type": "result",
            "structured_output": {"instruction": "x", "allowPaths": [], "denyPaths": ["a"], "acceptanceRefs": ["AC01"], "assumptions": []},
        }))
        self.assertEqual(value["denyPaths"], ["a"])
        value2 = goal_draft._claude_extract(json.dumps({
            "type": "result", "result": json.dumps({"instruction": "y", "allowPaths": ["b"], "denyPaths": [], "acceptanceRefs": ["AC01"], "assumptions": []})
        }))
        self.assertEqual(value2["allowPaths"], ["b"])

    def test_prompt_includes_bounded_reference_materials(self):
        materials = [
            {
                "id": "material:0123456789abcdef",
                "kind": "repo_path",
                "source": "docs/spec.md",
                "title": "Payment spec",
                "digest": "sha256:" + "a" * 64,
                "chars": 42,
                "excerpt": "Refunds must keep the original order id.",
            },
            {
                "id": "material:fedcba9876543210",
                "kind": "url",
                "source": "https://example.test/guide",
                "title": "Guide",
                "digest": "sha256:" + "b" * 64,
                "chars": 10,
                "excerpt": "x" * 2000,
            },
        ]
        prompt = goal_draft._build_prompt(
            "分析退款流程", ["AC01"], "claude", materials=materials
        )
        self.assertIn("<<<REFERENCE_MATERIALS", prompt)
        self.assertIn("[material:0123456789abcdef] Payment spec (docs/spec.md)", prompt)
        self.assertIn("Refunds must keep the original order id.", prompt)
        self.assertIn("https://example.test/guide", prompt)
        # Per-item excerpt cap is enforced before the total prompt budget.
        self.assertIn("x" * goal_draft.MAX_MATERIAL_EXCERPT_CHARS, prompt)
        self.assertNotIn("x" * (goal_draft.MAX_MATERIAL_EXCERPT_CHARS + 1), prompt)
        with self.assertRaises(goal_draft.DraftError):
            goal_draft._materials_for_prompt(materials * 5)
        with self.assertRaises(goal_draft.DraftError):
            goal_draft._materials_for_prompt([{**materials[0], "unexpected": "x"}])
        with self.assertRaises(goal_draft.DraftError):
            goal_draft._materials_for_prompt([{**materials[0], "id": "not-a-material"}])

    def test_prompt_without_materials_is_unchanged(self):
        prompt = goal_draft._build_prompt("分析退款流程", ["AC01"], "claude")
        self.assertNotIn("<<<REFERENCE_MATERIALS", prompt)

    def test_missing_provider_command_raises_provider_error(self):
        with self.assertRaises(goal_draft.DraftProviderError):
            goal_draft.generate_agent_draft(
                requirement="只修改 web/index.html；通过 AC01 验证。",
                harness="codex",
                harness_commands={"codex": ["/nonexistent/sinan-agent-cli"]},
            )

    def test_codex_fake_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = _write_fake_cli(Path(tmp))
            result = goal_draft.generate_agent_draft(
                requirement="只修改 web/index.html 的登录页文案；禁止修改 ac/store.py；通过 AC01 验证。",
                harness="codex",
                harness_commands={"codex": [sys.executable, str(fake)]},
            )
        goal = result["suggestedGoal"]
        self.assertEqual(goal["allow"][0]["objectRef"], "path:web/index.html")
        self.assertEqual(goal["deny"][0]["objectRef"], "path:ac/store.py")
        self.assertEqual(result["agentDraft"]["harness"], "codex")

    def test_claude_envelope_and_fenced_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = _write_fake_cli(Path(tmp))
            result = goal_draft.generate_agent_draft(
                requirement="只修改 web/index.html；通过 AC01 验证。CLAUDE_ENVELOPE",
                harness="claude",
                harness_commands={"claude": [sys.executable, str(fake)]},
            )
            self.assertEqual(result["agentDraft"]["harness"], "claude")
            self.assertEqual(result["suggestedGoal"]["allow"][0]["objectRef"], "path:web/index.html")
            fenced = goal_draft.generate_agent_draft(
                requirement="只修改 web/index.html；通过 AC01 验证。FENCED",
                harness="codex",
                harness_commands={"codex": [sys.executable, str(fake)]},
            )
            self.assertEqual(fenced["suggestedGoal"]["allow"][0]["objectRef"], "path:web/index.html")
            with self.assertRaises(goal_draft.DraftError):
                goal_draft.generate_agent_draft(
                    requirement="BAD_JSON",
                    harness="codex",
                    harness_commands={"codex": [sys.executable, str(fake)]},
                )


class GoalDraftEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fake = _write_fake_cli(Path(self.tmp.name))
        self.server = WebClientServer(
            ("127.0.0.1", 0),
            "http://127.0.0.1:9",
            goal_draft_enabled=True,
            goal_draft_timeout=30,
            goal_draft_commands={
                "codex": [sys.executable, str(self.fake)],
                "claude": [sys.executable, str(self.fake)],
            },
        )
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)

    def _post(self, payload, *, path="/api/v1/goal-drafts"):
        body = json.dumps(payload).encode("utf-8")
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_address[1], timeout=20
        )
        conn.request(
            "POST",
            path,
            body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
        )
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, json.loads(raw.decode("utf-8"))

    def test_endpoint_returns_compiler_shaped_draft(self):
        status, payload = self._post({
            "requirement": "只修改 web/index.html 的登录页文案；禁止修改 ac/store.py；通过 AC01 验证。",
            "harness": "codex",
            "acceptanceRefs": ["AC01"],
        })
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["suggestedGoal"]["acceptanceRefs"], ["AC01"])
        self.assertEqual(payload["suggestedGoal"]["allow"][0]["objectRef"], "path:web/index.html")
        self.assertEqual(payload["unresolvedQuestions"], [])
        self.assertEqual(payload["agentDraft"]["harness"], "codex")

    def test_endpoint_validation_errors(self):
        status, payload = self._post({"requirement": "", "harness": "codex"})
        self.assertEqual(status, 422)
        self.assertEqual(payload["code"], "GOAL_DRAFT_INVALID")
        status, payload = self._post({"requirement": "x", "harness": "not-a-harness"})
        self.assertEqual(status, 422)
        status, payload = self._post({"requirement": "BAD_JSON", "harness": "codex"})
        self.assertIn(status, (422, 502))

    def test_endpoint_bad_json_and_method(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        conn.request("POST", "/api/v1/goal-drafts", body=b"{not json", headers={"Content-Type": "application/json", "Content-Length": "9"})
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        self.assertEqual(response.status, 400)
        self.assertEqual(json.loads(raw)["code"], "INVALID_JSON")
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        conn.request("GET", "/api/v1/goal-drafts")
        response = conn.getresponse()
        response.read()
        conn.close()
        self.assertEqual(response.status, 405)

    def test_endpoint_disabled(self):
        server = WebClientServer(("127.0.0.1", 0), "http://127.0.0.1:9", goal_draft_enabled=False)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        body = json.dumps({"requirement": "x", "harness": "codex"}).encode()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        conn.request("POST", "/api/v1/goal-drafts", body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        self.assertEqual(response.status, 403)
        self.assertEqual(json.loads(raw)["code"], "GOAL_DRAFT_DISABLED")


class GoalDraftWiringTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(__file__).resolve().parents[3]
        self.web = self.repo / "clients" / "web"

    def test_wizard_ui_and_i18n_are_wired(self):
        wizard = wizard_source()
        i18n = i18n_source()
        for token in (
            "wizardAgentDraftSection",
            "wizardAgentDraftCodex",
            "wizardAgentDraftClaude",
            'data-action": "wizard-agent-draft"',
            "runAgentDraft",
            '"/v1/goal-drafts"',
            "wizardAgentDraftStatus",
            "agentAssumptionsBlock",
            "agentAssumptions(options)",
            "data-agent-assumption",
            "wizardAgentAssumptions",
        ):
            self.assertIn(token, wizard, token)
        for key in (
            "wizardAgentDraftTitle",
            "wizardAgentDraftHint",
            "wizardAgentDraftCodex",
            "wizardAgentDraftClaude",
            "wizardAgentDraftBusy",
            "wizardAgentDraftDone",
            "wizardAgentDraftError",
            "wizardAgentDraftNeedRequirement",
            "wizardAgentAssumptionsTitle",
            "wizardAgentAssumptionsHint",
        ):
            self.assertGreaterEqual(i18n.count(f'"{key}"'), 2, key)

    def test_simple_mode_wizard_and_autorun_are_wired(self):
        wizard = wizard_source()
        main = console_source()
        i18n = i18n_source()
        for token in (
            "let simpleMode = true;",
            "let simpleAuto = false;",
            "let simpleAutoAcceptFinal = false;",
            "function renderSimple()",
            "async function runSimpleCreate()",
            "wizard-simple-run",
            "wizard-simple-edit",
            "wizard-switch-advanced",
            "wizard-switch-simple",
            "wizardSimpleAuto",
            "wizardSimpleAutoAcceptFinal",
            "wizardSimpleNoAllow",
            "simpleReviewReady()",
            "simple.simpleMode && simple.simpleAuto",
            "simpleAcceptanceCatalog()",
            "autoSelectSimpleAcceptance()",
            "useMatchingAcceptance()",
            "wizard-simple-acceptance-use-matching",
            "simpleAcceptanceTouched",
            "simpleAcceptanceFacts()",
            "prepareMaterials()",
            'bridge.api("/v1/materials/resolve"',
            "materialsForPrompt()",
            "simpleMaterialSourceRefs()",
            "mergeMaterialSourceRefs(",
            "mergeMaterialSourceRefs(draft.goal.sourceRefs)",
            "validateDelivery()",
            "previewRequirements(bridge, requirement, checks)",
            "simple.applyDelivery(instruction, fromProfile, plan)",
            "deliveryType: simple.simpleDelivery",
            "get simpleDelivery()",
            "simpleExecutionMeta()",
            "wizardSimpleDevelopmentSession",
            "executionMeta",
            "wizardSimpleDelivery",
            "wizardSimpleMaterials",
            "wizardSimpleAnalysisPath",
            "DELIVERY_PROFILES_ENDPOINT",
            "normalizeDeliveryProfiles(",
            "deliveryProfileFor(",
            "deliveryMaterialPolicy(",
            "isValidDeliveryOutputPath(",
            "renderDeliveryDirective(",
            "deliveryProfileSourceRef(",
            "loadDeliveryProfiles()",
            "loadDevelopmentSessions()",
            "wizardSimpleDevelopmentSessionSelect",
            "development-sessions?limit=20",
            "simpleSessionsState",
            'data-simple-analysis": "true"',
            "data-simple-acceptance-choice",
            "wizardSimpleAcceptanceChoices",
            "acceptanceChecks",
        ):
            self.assertIn(token, wizard, token)
        # The new UI no longer emits the legacy analysis-doc-profile magic
        # sourceRef; planner legacy detection reads the suffix from the profile
        # registry instead.
        self.assertNotIn("#analysis-doc-profile", wizard)
        self.assertNotIn("analysis-doc-profile", wizard)
        for token in (
            "async function autoAdvanceSimpleTask(taskId, { acceptFinal = false } = {})",
            "meta.simpleMode === true && meta.simpleAuto === true",
            "meta.simpleAutoAcceptFinal === true",
            "decisionRequestBody(pending, choice)",
            "decisionIdempotencyKey(pending, choice)",
            "/decisions",
        ):
            self.assertIn(token, main, token)
        for key in (
            "wizardSimpleTitle",
            "wizardSimpleRequirementLabel",
            "wizardSimpleIntro",
            "wizardSimpleSwitchAdvanced",
            "wizardSimpleDraftClaude",
            "wizardSimpleReviewTitle",
            "wizardSimpleWhat",
            "wizardSimpleAllow",
            "wizardSimpleDeny",
            "wizardSimplePolicyTeam",
            "wizardSimplePolicyUnavailable",
            "wizardSimpleAnalysisIncomplete",
            "wizardSimpleDraftChanged",
            "wizardSimpleTargetChanged",
            "wizardSimpleAcceptanceChecks",
            "wizardSimpleAcceptanceChecksHint",
            "wizardSimpleAcceptanceUnknown",
            "wizardSimpleAcceptanceMismatch",
            "wizardSimpleAcceptanceAutoSelected",
            "wizardSimpleDelivery",
            "wizardSimpleDeliveryAnalysis",
            "wizardSimpleAnalysisPath",
            "wizardSimpleAnalysisPathInvalid",
            "wizardSimpleAnalysisDirective",
            "wizardSimpleMaterials",
            "wizardSimpleMaterialsDone",
            "wizardSimpleMaterialsResolvedTitle",
            "wizardSimpleAcceptanceAutoRemoved",
            "wizardSimpleAcceptanceMismatchBlocked",
            "wizardSimpleAcceptanceNoSelection",
            "wizardSimpleAcceptanceUseMatching",
            "wizardSimpleAuto",
            "wizardSimpleAutoAcceptFinal",
            "wizardSimpleAutoAcceptFinalHint",
            "wizardSimpleAutoStarted",
            "wizardSimpleFinalWaiting",
            "wizardSimpleStart",
            "wizardSimpleEdit",
            "wizardSimpleNoAllow",
            "wizardSimpleNoNode",
            "wizardSimplePreflightBlocked",
            "wizardSimpleAutoDone",
            "wizardSimpleAutoStopped",
            "wizardSimpleAutoError",
        ):
            self.assertGreaterEqual(i18n.count(f'"{key}"'), 2, key)

    def test_server_registers_local_goal_draft_route(self):
        server = web_server_source()
        for token in (
            "GOAL_DRAFT_PATH",
            "/api/v1/goal-drafts",
            "_handle_goal_draft",
            "GOAL_DRAFT_DISABLED",
            "AC_WEB_GOAL_DRAFT",
        ):
            self.assertIn(token, server, token)

    def test_server_registers_read_only_delivery_profiles_route(self):
        server = web_server_source()
        for token in (
            "DELIVERY_PROFILES_PATH",
            "/api/v1/delivery-profiles",
            "DELIVERY_PROFILES_RELATIVE_PATH",
            "load_delivery_profiles_document",
            "delivery_profiles_path",
            "delivery_profiles_document",
            "_serve_delivery_profiles",
            "DELIVERY_PROFILES_UNAVAILABLE",
            'if route == ["delivery-profiles"]:',
        ):
            self.assertIn(token, server, token)

    def test_stage25_behavior_script(self):
        proc = subprocess.run(
            ["node", str(self.web / "tests" / "stage25_behavior.mjs")],
            cwd=str(self.repo),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("stage25 behavior", proc.stdout)


class DeliveryProfilesEndpointTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(__file__).resolve().parents[3]

    def _server(self, **kwargs):
        server = WebClientServer(("127.0.0.1", 0), "http://127.0.0.1:9", **kwargs)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def _request(self, server, method, path, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", server.server_address[1], timeout=10
        )
        headers = {}
        if body is not None:
            headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        result = (response.status, raw, dict(response.getheaders()))
        conn.close()
        return result

    def test_requirement_preview_matches_the_portable_plan_without_echoing_inputs(self):
        from node.core.domain.requirement_plan import build_plan

        server = self._server()
        path = "/api/v1/requirement-checks"
        checks = {"version": "1", "caseCount": 4, "topics": {"boundary": 2},
                  "fingerprint": "a" * 64, "exampleFunction": "filter"}
        instruction = 'Check empty and negative values.\nfilter("private input") -> null'
        body = json.dumps(dict(instruction=instruction, checks=checks))
        status, raw, headers = self._request(server, "POST", path, body)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertNotIn(b"private input", raw)
        self.assertEqual(json.loads(raw)["plan"]["exampleCount"], 1)
        self.assertEqual(json.loads(raw)["plan"], build_plan(instruction, checks)[0])
        self.assertEqual(self._request(server, "GET", path)[0], 405)
        self.assertEqual(self._request(server, "POST", path, "x" * 66000)[0], 413)
        self.assertEqual(self._request(server, "POST", path, body.replace("null", "NaN"))[0], 400)
        trusted = self._server(identity_mode="trusted-header")
        self.assertEqual(self._request(trusted, "POST", path, body)[0], 401)

    def test_route_serves_shared_contract_and_is_get_only(self):
        shared = json.loads(
            (self.repo / "contracts" / "delivery_profiles" / "v1.json").read_text(
                encoding="utf-8"
            )
        )
        server = self._server()
        status, raw, headers = self._request(
            server, "GET", "/api/v1/delivery-profiles"
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw.decode("utf-8")), shared)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        status, raw, headers = self._request(
            server, "POST", "/api/v1/delivery-profiles", body=b"{}"
        )
        self.assertEqual(status, 405)
        self.assertEqual(json.loads(raw.decode("utf-8"))["code"], "METHOD_NOT_ALLOWED")
        self.assertEqual(headers.get("Allow"), "GET")

    def test_missing_or_invalid_contract_returns_503_without_local_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = self._server(
                delivery_profiles_path=Path(tmp) / "missing.json"
            )
            status, raw, _ = self._request(
                missing, "GET", "/api/v1/delivery-profiles"
            )
            self.assertEqual(status, 503)
            payload = json.loads(raw.decode("utf-8"))
            self.assertEqual(payload["code"], "DELIVERY_PROFILES_UNAVAILABLE")
            self.assertNotIn(tmp, raw.decode("utf-8"))
            bad_path = Path(tmp) / "bad.json"
            bad_path.write_text("{not json", encoding="utf-8")
            broken = self._server(delivery_profiles_path=bad_path)
            status, raw, _ = self._request(
                broken, "GET", "/api/v1/delivery-profiles"
            )
            self.assertEqual(status, 503)
            self.assertEqual(
                json.loads(raw.decode("utf-8"))["code"],
                "DELIVERY_PROFILES_UNAVAILABLE",
            )

    def test_trusted_mode_allowlist_and_local_route(self):
        self.assertTrue(_api_path_allowed("/api/v1/delivery-profiles", "GET"))
        self.assertFalse(_api_path_allowed("/api/v1/delivery-profiles", "POST"))
        server = self._server(identity_mode="trusted-header")
        status, raw, _ = self._request(
            server, "GET", "/api/v1/delivery-profiles"
        )
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw.decode("utf-8"))["schemaVersion"], "1")

    def test_development_session_read_routes_are_get_only_allowlisted(self):
        for path in (
            "/api/v1/projects/P9/development-sessions",
            "/api/v1/projects/P9/development-sessions/iter-1",
        ):
            self.assertTrue(_api_path_allowed(path, "GET"), path)
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                self.assertFalse(_api_path_allowed(path, method), (method, path))
        for path in (
            "/api/v1/projects/P9/development-sessions/",
            "/api/v1/projects/P9/development-sessions/iter-1/extra",
            "/api/v1/projects/P9/development-sessions/bad id",
            "/api/v1/projects/P9/development-sessions/..%2Fescape",
            "/api/v1/nodes/N3/development-sessions/reports",
        ):
            self.assertFalse(_api_path_allowed(path, "GET"), path)
            self.assertFalse(_api_path_allowed(path, "POST"), path)


if __name__ == "__main__":
    unittest.main()
