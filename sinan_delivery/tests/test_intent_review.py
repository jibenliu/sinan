from __future__ import annotations

import copy
import json
import shlex
import sys
import unittest

from sinan_delivery.errors import DeliveryError
from sinan_delivery.validation import (
    builtin_registry,
    parse_router_output,
    validate_registry,
)

from .support import CliTestCase


def low_risk_payload() -> dict:
    return {
        "formatVersion": 1,
        "decision": "proceed",
        "rationale": "范围与验收标准清楚，未发现影响验收的歧义。",
        "risk": {"level": "low", "reasons": ["仅影响本地文件与人工门禁"]},
        "capabilities": ["intent.assumption-extraction"],
        "hypotheses": [],
        "assumptions": [
            {
                "text": "单用户本地串行使用",
                "basis": "artifact:architecture",
            }
        ],
        "unknowns": [],
        "questions": [],
    }


def clarify_payload() -> dict:
    return {
        "formatVersion": 1,
        "decision": "clarify",
        "rationale": "是否包含导出会影响验收范围，需要先确认。",
        "risk": {"level": "medium", "reasons": ["验收边界可能扩大"]},
        "capabilities": [
            "intent.assumption-extraction",
            "intent.clarification-questions",
        ],
        "hypotheses": [],
        "assumptions": [],
        "unknowns": [
            {"text": "是否包含离线导出", "impact": "若包含则需增加验收项"}
        ],
        "questions": [
            {
                "id": "Q1",
                "question": "本期是否必须支持离线导出？",
                "why": "该答案决定验收范围与测试范围。",
                "affectsAcceptance": True,
                "evidenceRefs": ["artifact:product"],
            }
        ],
    }


def two_question_payload() -> dict:
    payload = clarify_payload()
    payload["questions"].append(
        {
            "id": "Q2",
            "question": "是否需要记录导出日志？",
            "why": "影响运维约束，但不改变本期验收结果。",
            "affectsAcceptance": False,
            "evidenceRefs": ["artifact:architecture"],
        }
    )
    return payload


def high_risk_payload() -> dict:
    return {
        "formatVersion": 1,
        "decision": "proceed",
        "rationale": "需求文本明确，候选解释不影响当前验收。",
        "risk": {"level": "low", "reasons": ["业务文本看起来清楚"]},
        "capabilities": [
            "intent.multi-hypothesis",
            "intent.assumption-extraction",
        ],
        "hypotheses": [
            {
                "id": "H1",
                "summary": "管理员直接修改权限",
                "assumptions": ["管理员已获授权"],
                "unknowns": ["授权范围"],
                "evidenceRefs": ["feedback"],
            },
            {
                "id": "H2",
                "summary": "普通用户申请后由管理员审批",
                "assumptions": ["存在审批角色"],
                "unknowns": ["审批人"],
                "evidenceRefs": ["feedback"],
            },
        ],
        "assumptions": [],
        "unknowns": [],
        "questions": [],
    }


class RegistryValidationTests(unittest.TestCase):
    def test_builtin_registry_is_shadow_only(self) -> None:
        registry = validate_registry(builtin_registry())
        self.assertEqual(registry["mode"], "shadow")
        self.assertIs(registry["policy"]["allowAutoAccept"], False)
        self.assertIs(registry["policy"]["requireHumanApproval"], True)
        self.assertEqual(
            {item["id"] for item in registry["capabilities"]},
            {
                "intent.multi-hypothesis",
                "intent.assumption-extraction",
                "intent.clarification-questions",
            },
        )

    def test_registry_rejects_unsafe_or_unknown_entries(self) -> None:
        base = builtin_registry()
        cases = []
        mode = copy.deepcopy(base)
        mode["mode"] = "auto_accept"
        cases.append((mode, "shadow"))
        auto = copy.deepcopy(base)
        auto["policy"]["allowAutoAccept"] = True
        cases.append((auto, "allowAutoAccept"))
        unknown = copy.deepcopy(base)
        unknown["capabilities"].append(
            {
                **copy.deepcopy(base["capabilities"][0]),
                "id": "intent.unimplemented-plugin",
            }
        )
        cases.append((unknown, "没有内置实现"))
        disabled_required = copy.deepcopy(base)
        for item in disabled_required["capabilities"]:
            if item["id"] == "intent.assumption-extraction":
                item["enabled"] = False
        cases.append((disabled_required, "已停用的能力"))
        missing_policy = copy.deepcopy(base)
        del missing_policy["policy"]["requiredCapabilities"]
        cases.append((missing_policy, "requiredCapabilities"))
        for registry, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaises(DeliveryError) as caught:
                    validate_registry(registry)
                self.assertIn(expected, str(caught.exception))


class RouterPayloadValidationTests(unittest.TestCase):
    def parse(
        self,
        payload: dict,
        registry: dict | None = None,
        hard_trigger_ids: list[str] | None = None,
    ) -> dict:
        return parse_router_output(
            json.dumps(payload, ensure_ascii=False),
            registry or builtin_registry(),
            hard_trigger_ids or [],
        )

    def test_normalizes_low_risk_payload(self) -> None:
        parsed = self.parse(low_risk_payload())
        self.assertEqual(parsed["ai"]["decision"], "proceed")
        self.assertEqual(parsed["effective"]["decision"], "proceed")
        self.assertEqual(parsed["effective"]["riskLevel"], "low")
        self.assertTrue(parsed["effective"]["readyForHumanApproval"])
        self.assertEqual(
            parsed["ai"]["assumptions"][0]["basis"],
            "artifact:architecture",
        )

    def test_requires_policy_capability_and_registered_capability(self) -> None:
        missing_required = low_risk_payload()
        missing_required["capabilities"] = []
        with self.assertRaises(DeliveryError) as caught:
            self.parse(missing_required)
        self.assertIn("intent.assumption-extraction", str(caught.exception))

        registry = builtin_registry()
        for item in registry["capabilities"]:
            if item["id"] == "intent.multi-hypothesis":
                item["enabled"] = False
        payload = high_risk_payload()
        with self.assertRaises(DeliveryError) as caught:
            self.parse(payload, registry)
        self.assertIn("未启用或未注册", str(caught.exception))

        unknown = low_risk_payload()
        unknown["capabilities"].append("unknown.capability")
        with self.assertRaises(DeliveryError) as caught:
            self.parse(unknown)
        self.assertIn("未启用或未注册", str(caught.exception))

    def test_rejects_data_for_unselected_capability(self) -> None:
        payload = low_risk_payload()
        payload["hypotheses"] = high_risk_payload()["hypotheses"]
        with self.assertRaises(DeliveryError) as caught:
            self.parse(payload)
        self.assertIn("未选择能力", str(caught.exception))

    def test_rejects_incomplete_multi_hypothesis_selection(self) -> None:
        payload = low_risk_payload()
        payload["capabilities"].append("intent.multi-hypothesis")
        payload["hypotheses"] = high_risk_payload()["hypotheses"][:1]
        with self.assertRaises(DeliveryError) as caught:
            self.parse(payload)
        self.assertIn("至少需要 2 项", str(caught.exception))

    def test_rejects_question_budget_overflow(self) -> None:
        registry = builtin_registry()
        registry["policy"]["maxQuestions"] = 1
        payload = clarify_payload()
        payload["questions"].append(
            {
                "id": "Q2",
                "question": "第二个问题？",
                "why": "验证预算上限。",
                "affectsAcceptance": False,
                "evidenceRefs": [],
            }
        )
        with self.assertRaises(DeliveryError) as caught:
            self.parse(payload, registry)
        self.assertIn("最多 1 项", str(caught.exception))

    def test_blocking_question_lifts_proceed_to_clarify(self) -> None:
        payload = clarify_payload()
        payload["decision"] = "proceed"
        parsed = self.parse(payload)
        self.assertEqual(parsed["effective"]["decision"], "clarify")
        self.assertFalse(parsed["effective"]["readyForHumanApproval"])
        self.assertTrue(parsed["effective"]["warnings"])

    def test_hard_trigger_raises_decision_and_risk(self) -> None:
        parsed = self.parse(
            high_risk_payload(),
            hard_trigger_ids=["authority"],
        )
        self.assertEqual(parsed["ai"]["decision"], "proceed")
        self.assertEqual(parsed["effective"]["decision"], "human_review")
        self.assertEqual(parsed["effective"]["riskLevel"], "high")
        self.assertFalse(parsed["effective"]["readyForHumanApproval"])
        self.assertTrue(parsed["effective"]["warnings"])

    def test_hard_trigger_requires_its_mandatory_capability(self) -> None:
        payload = low_risk_payload()
        with self.assertRaises(DeliveryError) as caught:
            self.parse(payload, hard_trigger_ids=["authority"])
        self.assertIn("intent.multi-hypothesis", str(caught.exception))

    def test_format_version_must_be_integer_one(self) -> None:
        payload = low_risk_payload()
        payload["formatVersion"] = True
        with self.assertRaises(DeliveryError) as caught:
            self.parse(payload)
        self.assertIn("formatVersion", str(caught.exception))


class RegistryCommandTests(CliTestCase):
    def test_init_seeds_editable_registry_and_capabilities_lists_it(self) -> None:
        registry_file = self.data("validation", "registry.json")
        self.assertTrue(registry_file.is_file())
        data = json.loads(registry_file.read_text(encoding="utf-8"))
        self.assertEqual(data["mode"], "shadow")
        result = self.json_cli("capabilities")
        self.assertEqual(result["path"], "validation/registry.json")
        self.assertEqual(result["registry"]["mode"], "shadow")
        self.assertEqual(result["registry"], data)
        self.assertEqual(len(result["sha256"]), 64)
        self.assertEqual(
            {item["id"] for item in result["registry"]["capabilities"]},
            {
                "intent.multi-hypothesis",
                "intent.assumption-extraction",
                "intent.clarification-questions",
            },
        )

        data["capabilities"][0]["description"] += " HUMAN_EDIT"
        registry_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        code, out, err = self.cli("init")
        self.assertEqual(code, 0, err)
        self.assertIn("HUMAN_EDIT", registry_file.read_text(encoding="utf-8"))
        self.assertIn("validation/registry.json", out)

    def test_capabilities_rejects_unsafe_registry_mode(self) -> None:
        registry_file = self.data("validation", "registry.json")
        data = json.loads(registry_file.read_text(encoding="utf-8"))
        data["mode"] = "advisory"
        registry_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.fail_cli("capabilities", contains="shadow")


class IntentReviewFlowTests(CliTestCase):
    def install_router(
        self,
        name: str,
        payload: dict | None = None,
        *,
        raw: str | None = None,
        exit_code: int = 0,
    ) -> str:
        out_text = raw if raw is not None else json.dumps(payload, ensure_ascii=False)
        out_path = self.write_input(f"routing/{name}.out.json", out_text)
        counter = self.root / f"routing/{name}.calls"
        script = self.write_input(
            f"scripts/router_{name}.py",
            "import sys\n"
            "from pathlib import Path\n"
            "sys.stdin.read()\n"
            f"counter = Path({str(counter)!r})\n"
            "with counter.open('a', encoding='utf-8') as handle:\n"
            "    handle.write('call\\n')\n"
            f"code = {int(exit_code)}\n"
            "if code:\n"
            "    print('router-failure-stderr', file=sys.stderr)\n"
            "    raise SystemExit(code)\n"
            f"print(Path({str(out_path)!r}).read_text(encoding='utf-8'), end='')\n",
        )
        return (
            f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} {{project}}"
        )

    def set_router_output(self, name: str, payload: dict) -> None:
        (self.root / f"routing/{name}.out.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    def calls(self, name: str) -> int:
        path = self.root / f"routing/{name}.calls"
        if not path.exists():
            return 0
        return len(path.read_text(encoding="utf-8").splitlines())

    def review(
        self,
        command: str,
        *,
        label: str = "test-router/1",
        refresh: bool = False,
    ) -> dict:
        args = [
            "intent-review",
            "demo",
            "--router-cmd",
            command,
            "--router-label",
            label,
        ]
        if refresh:
            args.append("--refresh")
        return self.json_cli(*args)

    def approve_with_router(
        self,
        command: str,
        *,
        label: str = "test-router/1",
        by: str = "Alice",
    ) -> dict:
        return self.json_cli(
            "approve-plan",
            "demo",
            "--by",
            by,
            "--router-cmd",
            command,
            "--router-label",
            label,
        )

    def answer(self, question_id: str, kind: str, text: str) -> dict:
        return self.json_cli(
            "feedback",
            "demo",
            "--kind",
            kind,
            "--by",
            "Alice",
            "--answer-question",
            question_id,
            "--text",
            text,
        )

    def test_shadow_review_is_advisory_reused_and_invalidated_by_feedback(self) -> None:
        self.make_plan()
        command = self.install_router("main", low_risk_payload())
        before = self.read_state()
        result = self.review(command)
        self.assertFalse(result["reused"])
        self.assertEqual(result["mode"], "shadow")
        self.assertTrue(result["advisoryOnly"])
        self.assertEqual(result["gateImpact"], "none")
        run = result["run"]
        self.assertEqual(run["router"]["label"], "test-router/1")
        self.assertEqual(run["effective"]["decision"], "proceed")
        self.assertEqual(run["hardTriggers"], [])
        self.assertEqual(
            run["ai"]["capabilities"], ["intent.assumption-extraction"]
        )
        self.assertEqual(self.calls("main"), 1)
        self.assertTrue((self.campaign_dir() / result["runPath"]).is_file())

        after = self.read_state()
        for key in ("gate", "handoff", "link", "artifacts", "feedback", "stages"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(after["validation"]["runId"], run["runId"])

        status = self.json_cli("status", "demo")
        intent = status["intentReview"]
        self.assertTrue(intent["current"])
        self.assertEqual(intent["record"]["runId"], run["runId"])
        self.assertEqual(status["gate"]["status"], "approved")

        again = self.review(command)
        self.assertTrue(again["reused"])
        self.assertEqual(self.calls("main"), 1)

        self.json_cli(
            "feedback",
            "demo",
            "--kind",
            "guidance",
            "--by",
            "Alice",
            "--text",
            "实现时复用现有组件",
        )
        stale = self.json_cli("status", "demo")
        self.assertFalse(stale["intentReview"]["current"])
        self.assertTrue(
            any(
                "feedback 内容变化" in item
                for item in stale["intentReview"]["staleReasons"]
            )
        )
        self.assertEqual(stale["gate"]["status"], "approved")
        self.assertTrue(
            any("AI 需求分诊记录已过期" in item for item in stale["warnings"])
        )

        rerun = self.review(command)
        self.assertFalse(rerun["reused"])
        self.assertEqual(self.calls("main"), 2)
        fresh = self.json_cli("status", "demo")
        self.assertTrue(fresh["intentReview"]["current"])
        self.assertEqual(fresh["gate"]["status"], "approved")

        relabeled = self.review(command, label="test-router/2")
        self.assertFalse(relabeled["reused"])
        self.assertEqual(relabeled["run"]["router"]["label"], "test-router/2")
        self.assertEqual(self.calls("main"), 3)

    def test_refresh_and_registry_change_create_new_versions(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("main", low_risk_payload())
        first = self.review(command)
        first_id = first["run"]["runId"]

        self.set_router_output("main", clarify_payload())
        second = self.review(command, refresh=True)
        self.assertFalse(second["reused"])
        self.assertNotEqual(second["run"]["runId"], first_id)
        self.assertEqual(second["run"]["supersedes"], first_id)
        self.assertEqual(second["run"]["effective"]["decision"], "clarify")
        self.assertTrue((self.campaign_dir() / first["runPath"]).is_file())
        self.assertEqual(self.calls("main"), 2)
        current = self.json_cli("status", "demo")
        self.assertTrue(current["intentReview"]["current"])
        self.assertEqual(
            current["intentReview"]["record"]["effective"]["decision"], "clarify"
        )

        registry_file = self.data("validation", "registry.json")
        registry = json.loads(registry_file.read_text(encoding="utf-8"))
        registry["capabilities"][0]["version"] = "0.2.0"
        registry_file.write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")

        stale = self.json_cli("status", "demo")
        self.assertFalse(stale["intentReview"]["current"])
        self.assertTrue(
            any(
                "验证注册表变化" in item
                for item in stale["intentReview"]["staleReasons"]
            )
        )

        third = self.review(command)
        self.assertFalse(third["reused"])
        self.assertNotEqual(third["run"]["runId"], second["run"]["runId"])
        self.assertEqual(self.calls("main"), 3)
        self.assertTrue(self.json_cli("status", "demo")["intentReview"]["current"])

    def test_hard_trigger_lifts_decision_and_is_snapshotted_at_approval(self) -> None:
        self.make_plan(approve=False, handoff=False)
        self.json_cli(
            "feedback",
            "demo",
            "--kind",
            "authority",
            "--by",
            "Alice",
            "--text",
            "允许管理员修改权限",
        )
        command = self.install_router("main", high_risk_payload())
        result = self.review(command)
        run = result["run"]
        self.assertEqual([item["id"] for item in run["hardTriggers"]], ["authority"])
        self.assertEqual(run["ai"]["decision"], "proceed")
        self.assertEqual(run["effective"]["decision"], "human_review")
        self.assertEqual(run["effective"]["riskLevel"], "high")
        self.assertTrue(result["warnings"])

        approved = self.approve()
        self.assertEqual(approved["gateStatus"], "approved")
        snapshot = approved["gate"]["intentReview"]
        self.assertEqual(snapshot["runId"], run["runId"])
        self.assertEqual(snapshot["aiDecision"], "proceed")
        self.assertEqual(snapshot["effectiveDecision"], "human_review")
        self.assertEqual(snapshot["riskLevel"], "high")
        self.assertTrue(
            any("AI 需求分诊" in item for item in approved.get("warnings", []))
        )
        status = self.json_cli("status", "demo")
        self.assertEqual(status["gate"]["status"], "approved")
        self.assertTrue(status["intentReview"]["current"])
        self.assertEqual(status["gate"]["intentReview"]["runId"], run["runId"])

    def test_stale_review_is_not_snapshotted_and_does_not_block_approval(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("main", low_risk_payload())
        self.review(command)
        product = self.campaign_dir() / "artifacts" / "product.md"
        product.write_text(
            product.read_text(encoding="utf-8") + "\n\n## 补充\n\n- 手工补充。\n",
            encoding="utf-8",
        )
        stale = self.json_cli("status", "demo")
        self.assertFalse(stale["intentReview"]["current"])
        self.assertTrue(
            any("工件变化" in item for item in stale["intentReview"]["staleReasons"])
        )

        approved = self.approve()
        self.assertEqual(approved["gateStatus"], "approved")
        self.assertIsNone(approved["gate"]["intentReview"])
        self.assertTrue(
            any(
                "AI 需求分诊记录与当前计划不一致" in item
                for item in approved.get("warnings", [])
            )
        )

    def test_tampered_run_record_is_detected_and_not_snapshotted(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("main", low_risk_payload())
        result = self.review(command)
        run_file = self.campaign_dir() / result["runPath"]
        run_file.write_text(
            run_file.read_text(encoding="utf-8") + "\n", encoding="utf-8"
        )
        status = self.json_cli("status", "demo")
        self.assertFalse(status["intentReview"]["current"])
        self.assertIsNone(status["intentReview"]["record"])
        self.assertTrue(
            any("完整性校验失败" in item for item in status["warnings"])
        )
        approved = self.approve()
        self.assertEqual(approved["gateStatus"], "approved")
        self.assertIsNone(approved["gate"]["intentReview"])

    def test_unavailable_registry_does_not_block_status_or_approval(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("main", low_risk_payload())
        self.review(command)
        registry_file = self.data("validation", "registry.json")
        data = json.loads(registry_file.read_text(encoding="utf-8"))
        data["mode"] = "advisory"
        registry_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        status = self.json_cli("status", "demo")
        self.assertFalse(status["intentReview"]["current"])
        self.assertTrue(any("注册表" in item for item in status["warnings"]))
        approved = self.approve()
        self.assertEqual(approved["gateStatus"], "approved")
        self.assertIsNone(approved["gate"]["intentReview"])
        self.assertTrue(
            any("AI 需求分诊" in item for item in approved.get("warnings", []))
        )

    def test_router_command_is_not_stored_or_saved_in_logs(self) -> None:
        self.make_plan(approve=False, handoff=False)
        secret = "ROUTER_SECRET_TOKEN_SHOULD_NOT_APPEAR"
        command = (
            self.install_router("secret", low_risk_payload())
            + " "
            + shlex.quote(secret)
        )
        result = self.review(command)
        self.assertTrue(result["run"]["runId"])
        for path in sorted((self.root / ".sinan-delivery").rglob("*")):
            if not path.is_file():
                continue
            self.assertNotIn(
                secret,
                path.read_text(encoding="utf-8", errors="ignore"),
                str(path),
            )

    def test_router_failure_and_invalid_output_preserve_state(self) -> None:
        self.make_plan(approve=False, handoff=False)
        before = (self.campaign_dir() / "campaign.json").read_bytes()

        failing = self.install_router("failing", low_risk_payload(), exit_code=3)
        self.fail_cli(
            "intent-review",
            "demo",
            "--router-cmd",
            failing,
            "--router-label",
            "test-router/1",
            contains="退出码 3",
        )
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before)

        invalid = self.install_router("invalid", raw="{not json")
        self.fail_cli(
            "intent-review",
            "demo",
            "--router-cmd",
            invalid,
            "--router-label",
            "test-router/1",
            contains="不是合法 JSON",
        )
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before)

        good = self.install_router("good", low_risk_payload())
        result = self.review(good)
        self.assertEqual(result["run"]["effective"]["decision"], "proceed")

    def test_review_requires_plan_artifacts_before_calling_router(self) -> None:
        self.new_campaign()
        command = self.install_router("main", low_risk_payload())
        self.fail_cli(
            "intent-review",
            "demo",
            "--router-cmd",
            command,
            "--router-label",
            "test-router/1",
            contains="product",
        )
        self.assertEqual(self.calls("main"), 0)

    def test_approve_plan_auto_runs_router_once_and_reuses_current_review(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("main", low_risk_payload())
        first = self.approve_with_router(command)
        self.assertFalse(first["alreadyApproved"])
        self.assertEqual(first["autoIntentReview"]["status"], "recorded")
        self.assertEqual(
            first["gate"]["intentReview"]["runId"],
            first["autoIntentReview"]["runId"],
        )
        self.assertEqual(first["gate"]["intentReview"]["effectiveDecision"], "proceed")
        self.assertEqual(self.calls("main"), 1)

        second = self.approve_with_router(command)
        self.assertTrue(second["alreadyApproved"])
        self.assertEqual(second["autoIntentReview"]["status"], "reused")
        self.assertEqual(self.calls("main"), 1)
        self.assertEqual(
            second["gate"]["intentReview"]["runId"],
            first["gate"]["intentReview"]["runId"],
        )
        self.assertTrue(self.json_cli("status", "demo")["intentReview"]["current"])

    def test_approve_plan_auto_router_failure_does_not_block_human_gate(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("failing", low_risk_payload(), exit_code=3)
        result = self.approve_with_router(command)
        self.assertEqual(result["gateStatus"], "approved")
        self.assertEqual(result["autoIntentReview"]["status"], "failed")
        self.assertIn("退出码", result["autoIntentReview"]["error"])
        self.assertTrue(
            any(
                "AI 需求分诊自动运行失败" in item
                for item in result.get("warnings", [])
            )
        )
        self.assertIsNone(result["gate"]["intentReview"])
        self.assertEqual(self.json_cli("status", "demo")["gate"]["status"], "approved")

    def test_approve_plan_router_flags_must_be_paired(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("main", low_risk_payload())
        self.fail_cli(
            "approve-plan",
            "demo",
            "--by",
            "Alice",
            "--router-cmd",
            command,
            contains="同时提供",
        )
        self.fail_cli(
            "approve-plan",
            "demo",
            "--by",
            "Alice",
            "--router-label",
            "test-router/1",
            contains="同时提供",
        )
        self.fail_cli(
            "approve-plan",
            "demo",
            "--by",
            "Alice",
            "--timeout",
            "1",
            contains="只能和",
        )
        self.assertEqual(self.calls("main"), 0)
        self.assertEqual(self.json_cli("status", "demo")["gate"]["status"], "not_approved")

    def test_question_answers_bind_to_latest_run_and_recheck(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("main", two_question_payload())
        review = self.review(command)
        run_id = review["run"]["runId"]

        first = self.answer("Q1", "scope", "包含离线导出。")
        self.assertTrue(first["requiresReapproval"])
        entry = first["feedback"]
        self.assertEqual(entry["question"], "本期是否必须支持离线导出？")
        self.assertEqual(entry["answersQuestion"]["runId"], run_id)
        self.assertEqual(entry["answersQuestion"]["questionId"], "Q1")

        second = self.answer("Q2", "clarification", "本期不记录导出日志。")
        self.assertFalse(second["requiresReapproval"])
        status = self.json_cli("status", "demo")
        intent = status["intentReview"]
        self.assertFalse(intent["current"])
        self.assertEqual(intent["staleReasons"], ["feedback 内容变化"])
        self.assertEqual(intent["answeredQuestionIds"], ["Q1", "Q2"])
        self.assertEqual(intent["unansweredQuestionIds"], [])
        self.assertEqual(
            intent["answerLinks"]["Q1"]["feedbackId"], first["feedbackId"]
        )

        self.fail_cli(
            "feedback",
            "demo",
            "--kind",
            "clarification",
            "--by",
            "Alice",
            "--answer-question",
            "Q1",
            "--text",
            "重复回答",
            contains="请勿重复回答",
        )
        self.fail_cli(
            "feedback",
            "demo",
            "--kind",
            "clarification",
            "--by",
            "Alice",
            "--answer-question",
            "Q9",
            "--text",
            "不存在的问题",
            contains="不含问题",
        )
        self.fail_cli(
            "feedback",
            "demo",
            "--kind",
            "clarification",
            "--by",
            "Alice",
            "--answer-question",
            "Q1",
            "--question",
            "手工问题文本",
            "--text",
            "同时提供两个问题字段",
            contains="不能同时使用",
        )

        self.set_router_output("main", low_risk_payload())
        rerun = self.review(command)
        self.assertFalse(rerun["reused"])
        self.assertNotEqual(rerun["run"]["runId"], run_id)
        self.assertEqual(rerun["run"]["effective"]["decision"], "proceed")
        fresh = self.json_cli("status", "demo")
        self.assertTrue(fresh["intentReview"]["current"])
        self.assertEqual(fresh["intentReview"]["answeredQuestionIds"], [])

    def test_answer_requires_current_question_record_and_unchanged_plan(self) -> None:
        self.make_plan(approve=False, handoff=False)
        self.fail_cli(
            "feedback",
            "demo",
            "--kind",
            "clarification",
            "--by",
            "Alice",
            "--answer-question",
            "Q1",
            "--text",
            "还没有分诊记录",
            contains="intent-review",
        )
        command = self.install_router("main", two_question_payload())
        self.review(command)
        product = self.campaign_dir() / "artifacts" / "product.md"
        product.write_text(
            product.read_text(encoding="utf-8") + "\n\n## 补充\n\n- 已修改。\n",
            encoding="utf-8",
        )
        self.fail_cli(
            "feedback",
            "demo",
            "--kind",
            "clarification",
            "--by",
            "Alice",
            "--answer-question",
            "Q1",
            "--text",
            "工件已经变化",
            contains="已过期",
        )

    def test_answer_warning_when_ai_flagged_acceptance_but_human_uses_clarification(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("main", clarify_payload())
        review = self.review(command)
        result = self.answer("Q1", "clarification", "本期不做离线导出。")
        self.assertFalse(result["requiresReapproval"])
        self.assertTrue(result["warnings"])
        self.assertTrue(
            any("影响验收" in item for item in result.get("warnings", []))
        )
        self.assertEqual(
            result["feedback"]["answersQuestion"]["runId"], review["run"]["runId"]
        )

    def test_answered_question_feeds_auto_revalidation_at_approval(self) -> None:
        self.make_plan(approve=False, handoff=False)
        command = self.install_router("main", clarify_payload())
        review = self.review(command)
        old_run_id = review["run"]["runId"]
        answer = self.answer("Q1", "clarification", "本期不做离线导出。")
        self.assertTrue(answer.get("warnings"))
        self.assertFalse(
            self.json_cli("status", "demo")["intentReview"]["current"]
        )

        self.set_router_output("main", low_risk_payload())
        approved = self.approve_with_router(command)
        self.assertEqual(self.calls("main"), 2)
        self.assertEqual(approved["gateStatus"], "approved")
        self.assertEqual(approved["autoIntentReview"]["status"], "recorded")
        self.assertNotEqual(approved["gate"]["intentReview"]["runId"], old_run_id)
        self.assertEqual(
            approved["gate"]["intentReview"]["effectiveDecision"], "proceed"
        )
        status = self.json_cli("status", "demo")
        self.assertTrue(status["intentReview"]["current"])
        record = status["intentReview"]["record"]
        self.assertIn(
            answer["feedbackId"],
            [item["id"] for item in record["inputs"]["feedback"]],
        )
        self.assertEqual(status["intentReview"]["answeredQuestionIds"], [])


if __name__ == "__main__":
    unittest.main()
