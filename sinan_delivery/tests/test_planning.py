from __future__ import annotations

import hashlib
import json

from .support import ARCH_MD, PRODUCT_MD, RESEARCH_MD, CliTestCase


def sha256_file(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class NewCampaignTests(CliTestCase):
    def test_new_creates_brief_dirs_and_stage_records(self) -> None:
        result = self.new_campaign(description="自定义描述")
        self.assertEqual(result["campaignId"], "demo")
        brief = self.campaign_dir() / "brief.md"
        self.assertIn("自定义描述", brief.read_text(encoding="utf-8"))
        self.assertIn("Demo Campaign", brief.read_text(encoding="utf-8"))
        for directory in ("artifacts", "prompts", "evidence"):
            self.assertTrue((self.campaign_dir() / directory).is_dir(), directory)
        state = self.read_state()
        self.assertEqual(
            list(state["stages"].keys()),
            ["research", "product", "architecture", "build", "acceptance", "learn"],
        )
        self.assertTrue(state["stages"]["research"]["optional"])
        self.assertEqual(state["stages"]["product"]["status"], "pending")
        self.assertEqual(state["artifacts"], {})
        # Listing status without a campaign shows the campaign.
        listing = self.json_cli("status")
        self.assertEqual(listing["campaigns"][0]["id"], "demo")
        self.assertEqual(listing["campaigns"][0]["gateStatus"], "not_approved")
        detail = self.json_cli("status", "demo")
        self.assertEqual(detail["campaign"]["path"], ".sinan-delivery/campaigns/demo")
        self.assertIn("stages", detail)
        self.assertEqual(detail["stages"]["research"]["status"], "pending")
        self.assertTrue(detail["stages"]["research"]["optional"])
        # Duplicate id is rejected; no overwrite.
        before = brief.read_bytes()
        self.fail_cli(
            "new", "Another", "--id", "demo", contains="已存在"
        )
        self.assertEqual(brief.read_bytes(), before)

    def test_generated_id_and_timestamps_are_deterministic(self) -> None:
        code, out, err = self.cli(
            "new", "Release Notes", "--description", "x", "--json",
            time="2026-03-04T05:06:07Z",
        )
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["campaignId"], "release-notes-20260304-050607")
        self.assertEqual(result["createdAt"], "2026-03-04T05:06:07Z")


class DraftTests(CliTestCase):
    def test_architecture_requires_product_and_prompt_only_makes_no_artifact(self) -> None:
        self.new_campaign()
        architecture_input = self.write_input("inputs/arch.md", ARCH_MD)
        self.fail_cli(
            "draft",
            "demo",
            "architecture",
            "--input",
            str(architecture_input),
            contains="product",
        )
        self.assertFalse((self.campaign_dir() / "artifacts" / "architecture.md").exists())
        self.assertFalse((self.campaign_dir() / "prompts" / "architecture.md").exists())

        result = self.json_cli("draft", "demo", "product")
        self.assertFalse(result["artifactWritten"])
        self.assertEqual(result["source"], "prompt-only")
        prompt_file = self.campaign_dir() / "prompts" / "product.md"
        self.assertTrue(prompt_file.is_file())
        prompt = prompt_file.read_text(encoding="utf-8")
        self.assertIn("角色技能：产品（product）", prompt)
        self.assertIn("活动简报 brief.md", prompt)
        self.assertIn("A small offline demo.", prompt)
        self.assertIn("输出要求", prompt)
        self.assertFalse((self.campaign_dir() / "artifacts" / "product.md").exists())
        self.assertEqual(self.read_state()["stages"]["product"]["status"], "prompted")
        self.assertFalse(self.read_state()["stages"]["product"].get("optional", False))

        self.draft_input("demo", "product", PRODUCT_MD)
        self.assertTrue((self.campaign_dir() / "artifacts" / "product.md").is_file())
        result = self.draft_input("demo", "architecture", ARCH_MD)
        self.assertEqual(result["source"], "input")
        arch_prompt = (self.campaign_dir() / "prompts" / "architecture.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("产品文档：演示", arch_prompt)
        self.assertIn("AC-1: 可以创建 campaign 并保存 brief", arch_prompt)
        self.assertIn("前置工件", arch_prompt)
        self.assertEqual(self.read_state()["stages"]["architecture"]["status"], "drafted")
        self.assertEqual(
            self.read_state()["artifacts"]["architecture"]["sha256"],
            sha256_file(self.campaign_dir() / "artifacts" / "architecture.md"),
        )

    def test_research_is_optional_and_included_as_prior_artifact(self) -> None:
        self.new_campaign()
        self.draft_input("demo", "research", RESEARCH_MD)
        self.draft_input("demo", "product", PRODUCT_MD)
        self.draft_input("demo", "architecture", ARCH_MD)
        prompt = (self.campaign_dir() / "prompts" / "product.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("调研记录：演示", prompt)
        arch_prompt = (self.campaign_dir() / "prompts" / "architecture.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("调研记录：演示", arch_prompt)
        self.assertIn("产品文档：演示", arch_prompt)
        research_prompt = (self.campaign_dir() / "prompts" / "research.md").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("产品文档：演示", research_prompt)
        self.assertEqual(self.read_state()["stages"]["research"]["status"], "drafted")

    def test_project_skill_override_then_builtin_fallback(self) -> None:
        self.new_campaign()
        self.json_cli("draft", "demo", "product")
        prompt_file = self.campaign_dir() / "prompts" / "product.md"
        self.assertIn(
            "角色技能：产品（product）", prompt_file.read_text(encoding="utf-8")
        )
        self.assertEqual(
            self.read_state()["prompts"]["product"]["skill"]["source"], "project"
        )
        skill_file = self.data("skills", "product.md")
        skill_file.write_text(
            "# 项目技能\n\nversion: 9.9.9\n\nPROJECT_SKILL_MARKER\n", encoding="utf-8"
        )
        result = self.json_cli("draft", "demo", "product")
        prompt = prompt_file.read_text(encoding="utf-8")
        self.assertIn("PROJECT_SKILL_MARKER", prompt)
        self.assertNotIn("角色技能：产品（product）", prompt)
        self.assertEqual(result["skill"]["version"], "9.9.9")
        self.assertEqual(result["skill"]["source"], "project")
        skill_file.unlink()
        result = self.json_cli("draft", "demo", "product")
        prompt = prompt_file.read_text(encoding="utf-8")
        self.assertIn("角色技能：产品（product）", prompt)
        self.assertEqual(result["skill"]["source"], "builtin")
        self.assertEqual(result["skill"]["version"], "0.2.0")

    def test_brief_manual_edits_are_preserved_and_injected(self) -> None:
        self.new_campaign()
        brief_file = self.campaign_dir() / "brief.md"
        with brief_file.open("a", encoding="utf-8") as handle:
            handle.write("\nHUMAN_BRIEF_MARKER\n")
        self.json_cli("draft", "demo", "product")
        prompt = (self.campaign_dir() / "prompts" / "product.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("HUMAN_BRIEF_MARKER", prompt)
        self.assertIn("HUMAN_BRIEF_MARKER", brief_file.read_text(encoding="utf-8"))
        self.draft_input("demo", "product", PRODUCT_MD)
        self.draft_input("demo", "architecture", ARCH_MD)
        self.approve()
        self.json_cli("handoff", "demo")
        self.assertIn("HUMAN_BRIEF_MARKER", brief_file.read_text(encoding="utf-8"))

    def test_missing_brief_and_empty_or_oversized_input_fail_cleanly(self) -> None:
        self.new_campaign()
        before = (self.campaign_dir() / "campaign.json").read_bytes()
        empty = self.write_input("inputs/empty.md", "   \n")
        self.fail_cli("draft", "demo", "product", "--input", str(empty), contains="为空")
        self.assertFalse((self.campaign_dir() / "prompts" / "product.md").exists())
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before)
        big = self.write_input("inputs/big.md", "x" * (1_048_576 + 10))
        self.fail_cli("draft", "demo", "product", "--input", str(big), contains="过大")
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before)
        optional_only = self.write_input("inputs/optional.md", "## 范围\nx\n")
        # missing brief is checked before writing any prompt
        (self.campaign_dir() / "brief.md").unlink()
        self.fail_cli(
            "draft", "demo", "product", "--input", str(optional_only), contains="brief.md"
        )
        self.assertFalse((self.campaign_dir() / "prompts" / "product.md").exists())
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before)

    def test_manual_artifact_files_can_be_approved(self) -> None:
        self.new_campaign()
        artifacts = self.campaign_dir() / "artifacts"
        (artifacts / "product.md").write_text(PRODUCT_MD, encoding="utf-8")
        (artifacts / "architecture.md").write_text(ARCH_MD, encoding="utf-8")
        status = self.json_cli("status", "demo")
        self.assertEqual(status["artifacts"][1]["status"], "drafted")
        self.assertEqual(status["artifacts"][2]["status"], "drafted")
        gate = self.approve()
        self.assertEqual(
            {item["role"] for item in gate["gate"]["artifacts"]},
            {"product", "architecture"},
        )
        self.json_cli("handoff", "demo")


class ApprovePlanTests(CliTestCase):
    def test_approve_requires_product_and_architecture_and_records_hashes(self) -> None:
        self.new_campaign()
        self.draft_input("demo", "product", PRODUCT_MD)
        self.fail_cli(
            "approve-plan", "demo", "--by", "Alice", contains="architecture"
        )
        self.fail_cli("handoff", "demo", contains="approve-plan")
        self.draft_input("demo", "architecture", ARCH_MD)
        self.fail_cli("handoff", "demo", contains="approve-plan")
        result = self.approve()
        self.assertEqual(result["gate"]["by"], "Alice")
        self.assertEqual(result["gate"]["approvedAt"], "2026-01-02T03:04:05Z")
        self.assertEqual(result["gate"]["note"], "test approval")
        gate = self.read_state()["gate"]
        self.assertEqual(
            {item["role"]: item["sha256"] for item in gate["artifacts"]},
            {
                "product": sha256_file(self.campaign_dir() / "artifacts" / "product.md"),
                "architecture": sha256_file(
                    self.campaign_dir() / "artifacts" / "architecture.md"
                ),
            },
        )
        status = self.json_cli("status", "demo")
        self.assertEqual(status["gate"]["status"], "approved")
        self.assertEqual(status["stages"]["product"]["status"], "approved")
        self.assertEqual(status["stages"]["architecture"]["status"], "approved")
        self.assertEqual(status["stages"]["build"]["status"], "pending")
        # Idempotent: same hashes do not create a new approval identity/time.
        again = self.json_cli("approve-plan", "demo", "--by", "Bob")
        self.assertTrue(again["alreadyApproved"])
        self.assertFalse(again["reapproved"])
        self.assertEqual(again["gate"]["by"], "Alice")
        self.assertEqual(self.read_state()["gate"]["by"], "Alice")

    def test_research_is_included_when_drafted(self) -> None:
        self.make_plan(research=True, handoff=False)
        gate = self.read_state()["gate"]
        self.assertEqual(
            [item["role"] for item in gate["artifacts"]],
            ["research", "product", "architecture"],
        )
        self.assertEqual(
            gate["artifacts"][0]["sha256"],
            sha256_file(self.campaign_dir("demo") / "artifacts" / "research.md"),
        )
        status = self.json_cli("status", "demo")
        self.assertEqual(status["stages"]["research"]["status"], "approved")
        self.assertEqual(status["artifacts"][0]["approved"], True)

    def test_research_prompt_only_is_not_an_approved_artifact(self) -> None:
        self.new_campaign()
        self.json_cli("draft", "demo", "research")
        self.draft_input("demo", "product", PRODUCT_MD)
        self.draft_input("demo", "architecture", ARCH_MD)
        self.approve()
        roles = [item["role"] for item in self.read_state()["gate"]["artifacts"]]
        self.assertEqual(roles, ["product", "architecture"])

    def test_manual_edit_after_approval_invalidates_gate_and_blocks_cli_rewrite(self) -> None:
        self.make_plan()
        product_file = self.campaign_dir() / "artifacts" / "product.md"
        product_file.write_text(PRODUCT_MD + "\nTAMPER_MARKER\n", encoding="utf-8")
        status = self.json_cli("status", "demo")
        self.assertEqual(status["gate"]["status"], "stale")
        self.assertIn("product", status["gate"]["reason"])
        self.assertTrue(any("门禁失效" in item for item in status["warnings"]))
        self.assertEqual(status["handoff"]["status"], "ready")
        self.fail_cli("handoff", "demo", contains="门禁已失效")
        replacement = self.write_input("inputs/replacement.md", PRODUCT_MD)
        self.fail_cli(
            "draft",
            "demo",
            "product",
            "--input",
            str(replacement),
            contains="已有 P 阶段审批门禁",
        )
        self.assertIn("TAMPER_MARKER", product_file.read_text(encoding="utf-8"))
        # Re-approval is allowed after human review, with the old gate retained.
        result = self.json_cli(
            "approve-plan", "demo", "--by", "Bob", "--note", "reviewed tamper"
        )
        self.assertFalse(result["alreadyApproved"])
        self.assertTrue(result["reapproved"])
        saved = self.read_state()["gate"]
        self.assertEqual(saved["by"], "Bob")
        self.assertEqual(saved["previous"][0]["by"], "Alice")
        self.assertEqual(saved["artifacts"][0]["sha256"], sha256_file(product_file))
        self.assertEqual(self.json_cli("status", "demo")["gate"]["status"], "approved")

    def test_packet_must_be_rebuilt_after_reapproval(self) -> None:
        self.make_plan()
        packet_file = self.campaign_dir() / "build-packet.md"
        old_packet = packet_file.read_text(encoding="utf-8")
        product_file = self.campaign_dir() / "artifacts" / "product.md"
        product_file.write_text(PRODUCT_MD + "\nNEW_CONSTRAINT_MARKER\n", encoding="utf-8")
        self.json_cli("approve-plan", "demo", "--by", "Bob")
        self.fail_cli("handoff", "demo", contains="旧计划")
        result = self.json_cli("handoff", "demo", "--force")
        self.assertTrue(result["generated"])
        self.assertNotEqual(result["packetSha256"], hashlib.sha256(old_packet.encode()).hexdigest())
        self.assertIn("NEW_CONSTRAINT_MARKER", packet_file.read_text(encoding="utf-8"))

    def test_by_is_required(self) -> None:
        self.make_plan(handoff=False, approve=False)
        with self.assertRaises(SystemExit) as caught:
            self.cli("approve-plan", "demo")
        self.assertEqual(caught.exception.code, 2)


class HandoffTests(CliTestCase):
    def test_handoff_packet_sections_provenance_and_manual_checklist(self) -> None:
        self.make_plan(handoff=False)
        result = self.json_cli("handoff", "demo")
        self.assertTrue(result["generated"])
        self.assertFalse(result["reused"])
        packet_file = self.campaign_dir() / "build-packet.md"
        self.assertTrue(packet_file.is_file())
        self.assertEqual(result["packetSha256"], sha256_file(packet_file))
        packet = packet_file.read_text(encoding="utf-8")
        for heading in (
            "## 范围",
            "## 验收标准",
            "## 架构约束",
            "## 风险",
            "## 来源",
            "## 人工确认清单（创建 Sinan 任务前）",
            "## 创建 Sinan 任务时需要人确认的要点（不自动创建）",
        ):
            self.assertIn(heading, packet)
        self.assertIn("交付一个离线可运行的交付工作流演示", packet)
        self.assertIn("AC-1: 可以创建 campaign 并保存 brief", packet)
        self.assertIn("只使用 Python 标准库", packet)
        self.assertIn("手工修改工件会使审批失效", packet)
        self.assertIn("范围漂移", packet)
        self.assertIn(sha256_file(self.campaign_dir() / "artifacts" / "product.md"), packet)
        self.assertIn("approve-plan by Alice at 2026-01-02T03:04:05Z", packet)
        self.assertIn("- brief.md（不纳入 P 门禁）", packet)
        self.assertGreaterEqual(len(result["checklist"]), 5)
        self.assertTrue(any("不会自动创建任务" in item for item in result["checklist"]))
        handoff_state = self.read_state()["handoff"]
        self.assertEqual(handoff_state["packetPath"], "build-packet.md")
        self.assertEqual(handoff_state["packetSha256"], result["packetSha256"])
        self.assertEqual(
            {item["role"]: item["sha256"] for item in handoff_state["planArtifacts"]},
            {item["role"]: item["sha256"] for item in self.read_state()["gate"]["artifacts"]},
        )
        status = self.json_cli("status", "demo")
        self.assertEqual(status["handoff"]["status"], "ready")
        self.assertEqual(status["stages"]["build"]["status"], "handoff_ready")
        self.assertTrue(any("link-task" in item for item in status["nextSteps"]))

    def test_handoff_preserves_manual_edits_until_forced(self) -> None:
        self.make_plan()
        packet_file = self.campaign_dir() / "build-packet.md"
        original_sha = sha256_file(packet_file)
        with packet_file.open("a", encoding="utf-8") as handle:
            handle.write("\nMANUAL_PACKET_MARKER\n")
        reused = self.json_cli("handoff", "demo")
        self.assertTrue(reused["reused"])
        self.assertFalse(reused["generated"])
        self.assertIn("MANUAL_PACKET_MARKER", packet_file.read_text(encoding="utf-8"))
        self.assertEqual(reused["packetSha256"], sha256_file(packet_file))
        self.assertTrue(any("人工编辑" in item for item in reused["warnings"]))
        status = self.json_cli("status", "demo")
        self.assertEqual(status["handoff"]["status"], "edited")
        self.assertTrue(status["handoff"]["edited"])
        forced = self.json_cli("handoff", "demo", "--force")
        self.assertTrue(forced["generated"])
        self.assertNotIn("MANUAL_PACKET_MARKER", packet_file.read_text(encoding="utf-8"))
        # The injected clock is fixed, so regeneration deterministically restores
        # the original generated packet once the manual marker is gone.
        self.assertEqual(forced["packetSha256"], original_sha)
        self.assertEqual(self.json_cli("status", "demo")["handoff"]["status"], "ready")

    def test_untracked_packet_requires_explicit_force(self) -> None:
        self.make_plan(handoff=False)
        packet_file = self.campaign_dir() / "build-packet.md"
        packet_file.write_text("# user-authored packet\n", encoding="utf-8")
        status = self.json_cli("status", "demo")
        self.assertEqual(status["handoff"]["status"], "untracked")
        self.fail_cli("handoff", "demo", contains="--force")
        result = self.json_cli("handoff", "demo", "--force")
        self.assertTrue(result["generated"])
        self.assertNotIn("user-authored packet", packet_file.read_text(encoding="utf-8"))

    def test_packet_has_required_sections_even_when_extraction_falls_back(self) -> None:
        self.new_campaign()
        self.draft_input("demo", "product", "# Plain product\n\nOnly narrative text.\n")
        self.draft_input("demo", "architecture", "# Plain architecture\n\nOnly narrative design.\n")
        self.approve()
        result = self.json_cli("handoff", "demo")
        packet = (self.campaign_dir() / "build-packet.md").read_text(encoding="utf-8")
        for heading in ("## 范围", "## 验收标准", "## 架构约束", "## 风险", "## 来源"):
            self.assertIn(heading, packet)
        self.assertTrue(result["warnings"])
        self.assertIn("Only narrative text", packet)  # appendix keeps full sources
        self.assertIn("Only narrative design", packet)

    def test_handoff_does_not_touch_network_or_create_tasks(self) -> None:
        self.make_plan(handoff=False)
        # A deliberately unreachable API in config proves handoff is offline.
        config_path = self.data("config.json")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["apiUrl"] = "http://127.0.0.1:9"
        config["projectId"] = "P1"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.json_cli("handoff", "demo")
        self.assertFalse(result.get("reused"))
        self.assertIsNone(self.read_state()["link"])
        self.assertFalse((self.campaign_dir() / "evidence" / "task.json").exists())


class RobustnessTests(CliTestCase):
    def test_corrupt_campaign_state_is_reported_and_not_rewritten(self) -> None:
        self.new_campaign()
        state_file = self.campaign_dir() / "campaign.json"
        state_file.write_text("{ definitely not json", encoding="utf-8")
        before = state_file.read_bytes()
        self.fail_cli("status", "demo", contains="损坏")
        self.fail_cli("status", contains="损坏")
        self.fail_cli("draft", "demo", "product", contains="损坏")
        self.fail_cli("approve-plan", "demo", "--by", "Alice", contains="损坏")
        self.fail_cli("handoff", "demo", contains="损坏")
        self.assertEqual(state_file.read_bytes(), before)

    def test_missing_campaign_file_is_reported(self) -> None:
        self.new_campaign("broken")
        (self.campaign_dir("broken") / "campaign.json").unlink()
        self.fail_cli("status", "broken", contains="缺失")
        self.fail_cli("status", contains="缺失")

    def test_missing_memory_files_are_tolerated_and_recreated_on_promote(self) -> None:
        self.new_campaign()
        self.data("memory", "decisions.md").unlink()
        self.data("memory", "lessons.md").unlink()
        self.draft_input("demo", "product", PRODUCT_MD)
        prompt = (self.campaign_dir() / "prompts" / "product.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("（暂无已批准共享记忆）", prompt)
        status = self.json_cli("status", "demo")
        self.assertTrue(
            any("共享记忆文件缺失: memory/decisions.md" in item for item in status["warnings"])
        )
        self.assertTrue(
            any("共享记忆文件缺失: memory/lessons.md" in item for item in status["warnings"])
        )
        candidate = self.json_cli(
            "remember",
            "demo",
            "--kind",
            "decision",
            "--title",
            "Recreate missing memory file",
            "--body",
            "RECREATED_MEMORY_BODY",
        )
        self.json_cli("promote", candidate["candidateId"], "--by", "Bob")
        self.assertTrue(self.data("memory", "decisions.md").is_file())
        self.assertIn(
            "RECREATED_MEMORY_BODY",
            self.data("memory", "decisions.md").read_text(encoding="utf-8"),
        )
