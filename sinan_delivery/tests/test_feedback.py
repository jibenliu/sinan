from __future__ import annotations

import unittest

from .support import (
    ARCH_MD,
    PRODUCT_MD,
    CliTestCase,
    MockSinan,
    bundles_payload,
    task_payload,
)


def product_with_change(marker: str) -> str:
    return PRODUCT_MD + f"\n## 关键假设\n\n- {marker}\n"


class FeedbackPlanTests(CliTestCase):
    def record(
        self,
        campaign_id: str = "demo",
        *,
        kind: str = "scope",
        text: str = "范围新增离线导出",
        by: str = "Alice",
        question: str | None = None,
    ) -> dict:
        args = ["feedback", campaign_id, "--kind", kind, "--by", by, "--text", text]
        if question is not None:
            args.extend(["--question", question])
        return self.json_cli(*args)

    def test_guidance_and_clarification_do_not_invalidate_the_gate(self) -> None:
        self.make_plan()
        before = self.json_cli("status", "demo")
        gate_before = self.read_state()["gate"]

        guidance = self.record(kind="guidance", text="实现时复用现有组件，不改变验收标准")
        clarification = self.record(
            kind="clarification",
            question="验收时使用哪个时区？",
            text="本功能按 UTC 验收；不改变验收标准。",
        )
        self.assertFalse(guidance["requiresReapproval"])
        self.assertFalse(clarification["requiresReapproval"])
        self.assertEqual(guidance["gateStatusAfter"], "approved")
        self.assertEqual(clarification["gateStatusAfter"], "approved")

        after = self.json_cli("status", "demo")
        self.assertEqual(after["gate"]["status"], "approved")
        self.assertEqual(after["openChangeIds"], [])
        self.assertEqual(self.read_state()["gate"], gate_before)
        self.assertEqual(
            [item["status"] for item in after["feedback"]],
            ["recorded", "recorded"],
        )
        self.assertEqual(before["link"], after["link"])
        # A non-impact note does not require rebuilding the already valid packet.
        reused = self.json_cli("handoff", "demo")
        self.assertTrue(reused["reused"])

    def test_scope_change_blocks_reapproval_until_artifacts_change(self) -> None:
        self.make_plan()
        result = self.record(kind="scope", text="增加 V2 只读导出和新的验收项")
        feedback_id = result["feedbackId"]
        self.assertTrue(result["requiresReapproval"])
        self.assertEqual(result["gateStatusAfter"], "stale")

        status = self.json_cli("status", "demo")
        self.assertEqual(status["gate"]["status"], "stale")
        self.assertIn(feedback_id, status["gate"]["reason"])
        self.assertEqual(status["openChangeIds"], [feedback_id])
        self.assertEqual(status["feedback"][0]["status"], "open")
        self.fail_cli("handoff", "demo", contains="门禁已失效")
        self.fail_cli(
            "approve-plan",
            "demo",
            "--by",
            "Bob",
            contains="product/architecture 工件与上一版哈希完全相同",
        )
        self.assertEqual(self.read_state()["gate"]["by"], "Alice")

        product_file = self.campaign_dir() / "artifacts" / "product.md"
        product_file.write_text(product_with_change("新增 V2 只读导出"), encoding="utf-8")
        reapproved = self.json_cli("approve-plan", "demo", "--by", "Bob", "--note", "已纳入变更")
        self.assertTrue(reapproved["reapproved"])
        self.assertEqual(reapproved["gate"]["acknowledgedChangeIds"], [feedback_id])
        self.assertTrue(any("修订后的" in item for item in reapproved.get("warnings", [])))
        saved = self.read_state()
        self.assertEqual(saved["gate"]["by"], "Bob")
        self.assertEqual(saved["gate"]["previous"][0]["by"], "Alice")
        self.assertEqual(saved["gate"]["acknowledgedChangeIds"], [feedback_id])
        self.assertEqual(saved["feedback"][0]["status"], "acknowledged")
        self.assertEqual(saved["feedback"][0]["acknowledgedBy"], "Bob")
        status = self.json_cli("status", "demo")
        self.assertEqual(status["gate"]["status"], "approved")
        self.assertEqual(status["openChangeIds"], [])
        self.fail_cli("handoff", "demo", contains="旧计划")
        rebuilt = self.json_cli("handoff", "demo", "--force")
        self.assertTrue(rebuilt["generated"])
        packet = (self.campaign_dir() / "build-packet.md").read_text(encoding="utf-8")
        self.assertIn(feedback_id, packet)
        self.assertIn("增加 V2 只读导出和新的验收项", packet)

    def test_change_before_first_approval_is_acknowledged_by_that_gate(self) -> None:
        self.new_campaign()
        self.draft_input("demo", "product", PRODUCT_MD)
        self.draft_input("demo", "architecture", ARCH_MD)
        result = self.record(
            kind="acceptance",
            text="FINAL 必须由人 ACCEPT；不得自动接受结果。",
        )
        self.assertEqual(result["gateStatusAfter"], "not_approved")
        approved = self.approve()
        self.assertEqual(approved["gate"]["acknowledgedChangeIds"], [result["feedbackId"]])
        self.assertTrue(approved.get("warnings"))
        saved = self.read_state()
        self.assertEqual(saved["feedback"][0]["status"], "acknowledged")
        self.assertIn(result["feedbackId"], saved["gate"]["feedbackAtApproval"])
        self.assertEqual(self.json_cli("status", "demo")["gate"]["status"], "approved")

    def test_feedback_is_included_in_next_drafting_prompt(self) -> None:
        self.new_campaign("prompt")
        self.draft_input("prompt", "product", PRODUCT_MD)
        result = self.record(
            "prompt",
            kind="clarification",
            question="机器人代提交如何归属？",
            text="以人工 Author 为准；机器人代提交仍归属原人工作者。",
            by="Alice",
        )
        self.json_cli("draft", "prompt", "architecture")
        prompt = (self.campaign_dir("prompt") / "prompts" / "architecture.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("用户补充信息与澄清记录", prompt)
        self.assertIn(result["feedbackId"], prompt)
        self.assertIn("机器人代提交如何归属", prompt)
        self.assertIn("以人工 Author 为准", prompt)
        product_skill = self.data("skills", "product.md").read_text(encoding="utf-8")
        architecture_skill = self.data("skills", "architecture.md").read_text(encoding="utf-8")
        self.assertIn("未知与待确认", product_skill)
        self.assertIn("关键假设", product_skill)
        self.assertIn("关键假设与未决问题", architecture_skill)

    def test_feedback_validation_and_text_file_input(self) -> None:
        self.new_campaign()
        text_file = self.write_input("inputs/feedback.txt", "需要新增权限边界\n")
        result = self.json_cli(
            "feedback",
            "demo",
            "--kind",
            "authority",
            "--by",
            "Alice",
            "--text-file",
            str(text_file),
        )
        self.assertTrue(result["requiresReapproval"])
        self.assertEqual(result["feedback"]["text"], "需要新增权限边界")
        self.fail_cli(
            "feedback", "demo", "--kind", "scope", "--by", "Alice", "--text", "   ",
            contains="不能为空",
        )
        with self.assertRaises(SystemExit) as caught:
            self.cli("feedback", "demo", "--kind", "unknown", "--by", "Alice", "--text", "x")
        self.assertEqual(caught.exception.code, 2)


class FeedbackLinkTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = MockSinan()
        self.addCleanup(self.server.close)
        self.server.set_route("/v1/tasks/task-1", task_payload())
        self.server.set_route("/v1/tasks/task-1/evidence-bundles", bundles_payload())

    def link(self, task_id: str = "task-1") -> dict:
        return self.json_cli(
            "link-task",
            "demo",
            task_id,
            "--api-url",
            self.server.base_url,
            "--project",
            "P1",
            "--actor",
            "actor:U7",
        )

    def record_scope_change(self) -> dict:
        return self.json_cli(
            "feedback",
            "demo",
            "--kind",
            "scope",
            "--by",
            "Alice",
            "--text",
            "范围变化：旧任务结果不能作为新计划验收证据",
        )

    def test_guidance_keeps_linked_task_current(self) -> None:
        self.make_plan()
        self.link()
        self.json_cli("sync", "demo")
        self.json_cli(
            "feedback", "demo", "--kind", "guidance", "--by", "Alice", "--text", "复用现有 API"
        )
        status = self.json_cli("status", "demo")
        self.assertEqual(status["gate"]["status"], "approved")
        self.assertTrue(status["link"]["currentPlan"])
        self.assertTrue(status["link"]["acceptedForCurrentPlan"])
        self.assertEqual(status["stages"]["acceptance"]["status"], "accepted")
        self.server.reset_requests()
        self.json_cli("sync", "demo")
        self.assertEqual({item["method"] for item in self.server.requests}, {"GET"})

    def test_scope_change_invalidates_link_and_requires_new_task(self) -> None:
        self.make_plan()
        linked = self.link()
        self.assertTrue(linked["task"]["accepted"])
        self.json_cli("sync", "demo")
        state = self.read_state()
        self.assertEqual(
            {item["role"]: item["sha256"] for item in state["link"]["planArtifacts"]},
            {item["role"]: item["sha256"] for item in state["gate"]["artifacts"]},
        )

        change = self.record_scope_change()
        status = self.json_cli("status", "demo")
        self.assertEqual(status["gate"]["status"], "stale")
        self.assertFalse(status["link"]["currentPlan"])
        self.assertEqual(status["link"]["acceptedForCurrentPlan"], False)
        self.assertEqual(status["stages"]["build"]["status"], "stale")
        self.assertEqual(status["stages"]["acceptance"]["status"], "stale")
        self.assertTrue(any("不属于当前计划" in item for item in status["warnings"]))
        requests_before = list(self.server.requests)
        self.fail_cli("sync", "demo", contains="旧任务")
        self.assertEqual(self.server.requests, requests_before)

        product_file = self.campaign_dir() / "artifacts" / "product.md"
        product_file.write_text(product_with_change("含新的范围与验收项"), encoding="utf-8")
        reapproved = self.json_cli("approve-plan", "demo", "--by", "Bob")
        self.assertEqual(reapproved["gate"]["acknowledgedChangeIds"], [change["feedbackId"]])
        self.json_cli("handoff", "demo", "--force")
        status = self.json_cli("status", "demo")
        self.assertEqual(status["gate"]["status"], "approved")
        self.assertFalse(status["link"]["currentPlan"])
        self.assertIn(change["feedbackId"], status["gate"]["acknowledgedChangeIds"])
        requests_before = list(self.server.requests)
        self.fail_cli("sync", "demo", contains="旧任务")
        self.assertEqual(self.server.requests, requests_before)

        self.server.set_route("/v1/tasks/task-2", task_payload(task_id="task-2"))
        self.server.set_route(
            "/v1/tasks/task-2/evidence-bundles", bundles_payload(task_id="task-2")
        )
        result = self.link("task-2")
        self.assertIsNotNone(result.get("archivedEvidence"))
        status = self.json_cli("status", "demo")
        self.assertTrue(status["link"]["currentPlan"])
        self.assertEqual(status["link"]["taskId"], "task-2")
        self.server.reset_requests()
        synced = self.json_cli("sync", "demo")
        self.assertTrue(synced["accepted"])

    def test_superseded_task_evidence_is_not_used_by_remember(self) -> None:
        self.make_plan()
        self.link()
        self.json_cli("sync", "demo")
        self.record_scope_change()
        memory_file = self.write_input("inputs/note.md", "旧任务证据不能作为新计划证据。")
        remembered = self.json_cli(
            "remember",
            "demo",
            "--kind",
            "lesson",
            "--title",
            "Scope change invalidates old task evidence",
            "--body-file",
            str(memory_file),
        )
        self.assertEqual(remembered["origin"], "manual_review")
        sources = remembered["candidate"]["sources"]
        self.assertIsNone(sources["task"])
        self.assertIsNone(sources["evidence"])
        self.assertIn("旧计划", sources["originNote"])


if __name__ == "__main__":
    unittest.main()
