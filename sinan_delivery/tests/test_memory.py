from __future__ import annotations

import hashlib
import json

from sinan_delivery import memory

from .support import (
    ARCH_MD,
    PRODUCT_MD,
    CliTestCase,
    MockSinan,
    bundles_payload,
    task_payload,
)


def sha256_file(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class MemoryCandidateTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.new_campaign()
        self.decisions = self.data("memory", "decisions.md")
        self.lessons = self.data("memory", "lessons.md")

    def remember(
        self,
        *,
        kind: str = "decision",
        title: str = "Use only the standard library",
        body: str = "PENDING_MEMORY_BODY_XYZ",
        tags: list[str] | None = None,
        time: str | None = None,
    ) -> dict:
        args = [
            "remember",
            "demo",
            "--kind",
            kind,
            "--title",
            title,
            "--body",
            body,
        ]
        if tags:
            args.extend(["--tags", *tags])
        if time is not None:
            return self.json_cli(*args, time=time)
        return self.json_cli(*args)

    def test_remember_creates_candidate_only_and_marks_manual_review(self) -> None:
        user_memory = self.decisions.read_text(encoding="utf-8")
        result = self.remember(tags=["python", "offline,python"])
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["origin"], "manual_review")
        self.assertEqual(result["note"], "候选不会进入 decisions.md/lessons.md，也不会被注入提示词；需显式 promote 才晋升。")
        candidate_id = result["candidateId"]
        self.assertRegex(candidate_id, r"^cand-\d{8}T\d{6}Z-[0-9a-f]{8}$")
        path = self.data("memory", "candidates", candidate_id + ".json")
        candidate = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(candidate["status"], "pending")
        self.assertEqual(candidate["kind"], "decision")
        self.assertEqual(candidate["title"], "Use only the standard library")
        self.assertEqual(candidate["body"], "PENDING_MEMORY_BODY_XYZ")
        self.assertEqual(candidate["tags"], ["python", "offline"])
        self.assertEqual(candidate["campaign"], {"id": "demo", "title": "Demo Campaign"})
        self.assertEqual(candidate["sources"]["origin"], "manual_review")
        self.assertIn("手工回顾", candidate["sources"]["originNote"])
        self.assertEqual(self.decisions.read_text(encoding="utf-8"), user_memory)
        self.assertNotIn("PENDING_MEMORY_BODY_XYZ", self.decisions.read_text(encoding="utf-8"))
        self.assertNotIn("PENDING_MEMORY_BODY_XYZ", self.lessons.read_text(encoding="utf-8"))
        listing = self.json_cli("candidates")
        self.assertEqual(listing["counts"], {"pending": 1, "promoted": 0, "rejected": 0, "total": 1})
        self.assertEqual(listing["candidates"][0]["id"], candidate_id)
        self.assertEqual(self.read_state()["stages"]["learn"]["status"], "candidate_pending")

        # The pending candidate is not injected into prompts.
        self.json_cli("draft", "demo", "product")
        prompt = (self.campaign_dir() / "prompts" / "product.md").read_text(encoding="utf-8")
        self.assertNotIn("PENDING_MEMORY_BODY_XYZ", prompt)
        self.assertNotIn("Use only the standard library", prompt)
        self.assertIn("（暂无已批准共享记忆）", prompt)

        # Promote is a separate, explicit human action; its time is the promotion time.
        skills_before = {
            path.name: sha256_file(path) for path in self.data("skills").iterdir() if path.is_file()
        }
        promoted = self.json_cli(
            "promote",
            candidate_id,
            "--by",
            "Bob",
            "--note",
            "human reviewed",
            time="2026-01-03T00:00:00Z",
        )
        self.assertEqual(promoted["status"], "promoted")
        self.assertEqual(promoted["memoryPath"], "memory/decisions.md")
        self.assertTrue(promoted["appended"])
        self.assertIn("PENDING_MEMORY_BODY_XYZ", self.decisions.read_text(encoding="utf-8"))
        content = self.decisions.read_text(encoding="utf-8")
        self.assertIn("Use only the standard library", content)
        self.assertIn("- 批准人: Bob", content)
        self.assertIn("- 批准时间: 2026-01-03T00:00:00Z", content)
        self.assertIn("- 来源活动: demo — Demo Campaign", content)
        self.assertIn(f"memory/candidates/{candidate_id}.json", content)
        self.assertIn("来源类型: 手工回顾", content)
        self.assertIn("human reviewed", content)
        candidate = json.loads(
            self.data("memory", "candidates", candidate_id + ".json").read_text(encoding="utf-8")
        )
        self.assertTrue(candidate["review"]["at"] == "2026-01-03T00:00:00Z")
        self.assertEqual(candidate["review"]["destination"], "memory/decisions.md")
        self.assertEqual(
            skills_before,
            {path.name: sha256_file(path) for path in self.data("skills").iterdir() if path.is_file()},
        )

        # Now (and only now) the approved memory appears in a newly built prompt.
        self.json_cli("draft", "demo", "product")
        prompt = (self.campaign_dir() / "prompts" / "product.md").read_text(encoding="utf-8")
        self.assertIn("PENDING_MEMORY_BODY_XYZ", prompt)
        self.assertIn("Use only the standard library", prompt)
        self.assertEqual(self.json_cli("status", "demo")["stages"]["learn"]["status"], "promoted")
        # Already promoted: second promote is rejected and does not duplicate memory.
        self.fail_cli("promote", candidate_id, "--by", "Carol", contains="已经晋升")

    def test_reject_never_enters_memory_or_prompts(self) -> None:
        before = self.lessons.read_text(encoding="utf-8")
        result = self.remember(kind="lesson", title="Avoid network calls in unit tests", body="REJECTED_LESSON_BODY")
        candidate_id = result["candidateId"]
        rejected = self.json_cli(
            "reject",
            candidate_id,
            "--by",
            "Bob",
            "--reason",
            "not a durable lesson",
            time="2026-01-04T00:00:00Z",
        )
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["reason"], "not a durable lesson")
        self.assertEqual(self.lessons.read_text(encoding="utf-8"), before)
        self.assertNotIn("REJECTED_LESSON_BODY", self.decisions.read_text(encoding="utf-8"))
        self.assertNotIn("REJECTED_LESSON_BODY", self.lessons.read_text(encoding="utf-8"))
        listing = self.json_cli("candidates")
        self.assertEqual(listing["counts"]["rejected"], 1)
        self.assertEqual(listing["candidates"][0]["status"], "rejected")
        self.fail_cli("promote", candidate_id, "--by", "Carol", contains="已被拒绝")
        self.fail_cli(
            "reject", candidate_id, "--by", "Carol", "--reason", "again", contains="已被拒绝"
        )
        self.json_cli("draft", "demo", "product")
        prompt = (self.campaign_dir() / "prompts" / "product.md").read_text(encoding="utf-8")
        self.assertNotIn("REJECTED_LESSON_BODY", prompt)
        # A promoted candidate cannot be rejected afterwards.
        promoted = self.remember(kind="decision", title="A durable decision", body="DURABLE_BODY")
        self.json_cli("promote", promoted["candidateId"], "--by", "Bob")
        self.fail_cli(
            "reject",
            promoted["candidateId"],
            "--by",
            "Carol",
            "--reason",
            "too late",
            contains="已经晋升",
        )

    def test_manual_memory_content_is_preserved_when_promoting(self) -> None:
        with self.decisions.open("a", encoding="utf-8") as handle:
            handle.write("\n## HUMAN_ENTRY\n\nMANUAL_MEMORY_KEEP\n")
        before = self.decisions.read_text(encoding="utf-8")
        result = self.remember()
        self.json_cli("promote", result["candidateId"], "--by", "Bob")
        after = self.decisions.read_text(encoding="utf-8")
        self.assertTrue(after.startswith(before.rstrip()))
        self.assertIn("MANUAL_MEMORY_KEEP", after)
        self.assertIn("PENDING_MEMORY_BODY_XYZ", after)

    def test_body_file_tags_and_size_validation(self) -> None:
        body_file = self.write_input("inputs/body.md", "BODY_FROM_FILE_中文\n")
        result = self.json_cli(
            "remember",
            "demo",
            "--kind",
            "lesson",
            "--title",
            "Body file candidate",
            "--body-file",
            str(body_file),
            "--tags",
            "alpha",
            "beta,gamma",
        )
        self.assertEqual(result["candidate"]["body"], "BODY_FROM_FILE_中文")
        self.assertEqual(result["candidate"]["tags"], ["alpha", "beta", "gamma"])
        self.fail_cli(
            "remember", "demo", "--kind", "decision", "--title", "Empty", "--body", "  ",
            contains="不能为空",
        )
        big = self.write_input("inputs/too-big-body.md", "x" * 65_537)
        self.fail_cli(
            "remember",
            "demo",
            "--kind",
            "lesson",
            "--title",
            "Too big",
            "--body-file",
            str(big),
            contains="过大",
        )
        self.fail_cli(
            "remember", "demo", "--kind", "lesson", "--title", "   ", "--body", "x",
            contains="标题",
        )
        self.fail_cli(
            "remember",
            "demo",
            "--kind",
            "lesson",
            "--title",
            "Bad tags",
            "--body",
            "x",
            "--tags",
            "a" * 41,
            contains="tag 过长",
        )

    def test_candidate_ids_are_deterministic_and_duplicate_same_second_is_rejected(self) -> None:
        first = self.remember(time="2026-02-03T04:05:06Z")
        self.assertTrue(first["candidateId"].startswith("cand-20260203T040506Z-"))
        code, out, err = self.cli(
            "remember",
            "demo",
            "--kind",
            "decision",
            "--title",
            "Use only the standard library",
            "--body",
            "PENDING_MEMORY_BODY_XYZ",
            time="2026-02-03T04:05:06Z",
        )
        self.assertNotEqual(code, 0)
        self.assertIn("候选已存在", err)
        second = self.remember(time="2026-02-03T04:05:07Z")
        self.assertNotEqual(first["candidateId"], second["candidateId"])
        self.assertIn("20260203T040507Z", second["candidateId"])

    def test_corrupt_candidate_handling(self) -> None:
        result = self.remember()
        candidate_id = result["candidateId"]
        bad = self.data("memory", "candidates", candidate_id + ".json")
        bad.write_text("{broken", encoding="utf-8")
        self.fail_cli("candidates", contains="损坏")
        self.fail_cli("promote", candidate_id, "--by", "Bob", contains="损坏")
        # Status remains usable and reports the damaged candidate as a warning.
        status = self.json_cli("status", "demo")
        self.assertTrue(any("候选文件" in item for item in status["warnings"]))

    def test_promote_requires_human_identity_and_reject_requires_reason(self) -> None:
        result = self.remember()
        with self.assertRaises(SystemExit) as caught:
            self.cli("promote", result["candidateId"])
        self.assertEqual(caught.exception.code, 2)
        with self.assertRaises(SystemExit) as caught:
            self.cli("reject", result["candidateId"], "--by", "Bob")
        self.assertEqual(caught.exception.code, 2)
        self.fail_cli(
            "reject", result["candidateId"], "--by", "  ", "--reason", "x", contains="--by"
        )

    def test_memory_selection_prefers_keyword_relevance_then_recency_and_is_bounded(self) -> None:
        self.decisions.write_text(
            "# 共享决策记忆（测试）\n\n"
            "## Older relevant\n"
            "- 批准时间: 2026-01-01T00:00:00Z\n\n"
            "alpha keyword old body\n\n"
            "## Newer unrelated\n"
            "- 批准时间: 2026-02-01T00:00:00Z\n\n"
            "nothing matching here\n\n"
            "## Newest relevant\n"
            "- 批准时间: 2026-03-01T00:00:00Z\n\n"
            "alpha keyword new body\n",
            encoding="utf-8",
        )
        result = memory.build_memory_section(self.root, "alpha keyword", limit_chars=100_000)
        text = result["text"]
        self.assertLess(text.index("alpha keyword new body"), text.index("alpha keyword old body"))
        self.assertLess(text.index("alpha keyword old body"), text.index("nothing matching here"))
        self.assertEqual(result["selected"], 3)
        self.assertFalse(result["truncated"])
        bounded = memory.build_memory_section(self.root, "alpha keyword", limit_chars=120)
        self.assertTrue(bounded["truncated"])
        self.assertEqual(bounded["selected"], 1)
        self.assertIn("未注入", bounded["text"])
        too_small = memory.build_memory_section(self.root, "alpha", limit_chars=10)
        self.assertEqual(too_small["selected"], 0)
        self.assertIn("超出本次注入上限", too_small["text"])
        # Candidates are never read by the memory selector.
        candidate = self.remember(title="Candidate keyword only", body="CANDIDATE_ONLY_BODY")
        result = memory.build_memory_section(
            self.root, "Candidate keyword only", limit_chars=100_000
        )
        self.assertNotIn("CANDIDATE_ONLY_BODY", result["text"])
        self.assertEqual(result["selected"], 3)


class MemoryWithSinanEvidenceTests(CliTestCase):
    def test_candidate_captures_approved_artifacts_task_and_evidence(self) -> None:
        with MockSinan() as server:
            server.set_route("/v1/tasks/task-1", task_payload())
            server.set_route(
                "/v1/tasks/task-1/evidence-bundles",
                bundles_payload(truncated=True, with_fail=True),
            )
            self.make_plan()
            self.json_cli(
                "link-task",
                "demo",
                "task-1",
                "--api-url",
                server.base_url,
                "--project",
                "P1",
                "--actor",
                "actor:U7",
            )
            self.json_cli("sync", "demo")
            decisions_before = self.data("memory", "decisions.md").read_text(encoding="utf-8")
            result = self.json_cli(
                "remember",
                "demo",
                "--kind",
                "decision",
                "--title",
                "FINAL acceptance is the only acceptance signal",
                "--body",
                "EVIDENCE_MEMORY_BODY",
                "--tags",
                "acceptance",
                "sinan",
            )
            self.assertEqual(result["origin"], "sinan_evidence")
            candidate = result["candidate"]
            sources = candidate["sources"]
            self.assertEqual(sources["origin"], "sinan_evidence")
            self.assertIn("人工回顾", sources["originNote"])
            self.assertEqual(sources["approvedPlan"]["status"], "approved")
            self.assertEqual(sources["approvedPlan"]["by"], "Alice")
            approved = {
                item["role"]: item["sha256"] for item in sources["approvedPlan"]["artifacts"]
            }
            self.assertEqual(
                approved["product"],
                sha256_file(self.campaign_dir() / "artifacts" / "product.md"),
            )
            self.assertEqual(
                approved["architecture"],
                sha256_file(self.campaign_dir() / "artifacts" / "architecture.md"),
            )
            self.assertEqual(sources["task"]["taskId"], "task-1")
            self.assertEqual(sources["task"]["phase"], "DONE")
            self.assertTrue(sources["task"]["accepted"])
            self.assertEqual(sources["task"]["finalApproval"]["choice"], "ACCEPT")
            evidence = sources["evidence"]
            for key, filename in (
                ("taskJson", "task.json"),
                ("bundlesJson", "evidence-bundles.json"),
                ("summaryJson", "summary.json"),
            ):
                self.assertEqual(evidence[key]["path"], f"evidence/{filename}")
                self.assertEqual(
                    evidence[key]["sha256"],
                    sha256_file(self.campaign_dir() / "evidence" / filename),
                )
            self.assertEqual(evidence["bundleSummary"]["bundleCount"], 1)
            self.assertTrue(evidence["bundleSummary"]["truncated"])
            self.assertEqual(evidence["bundleSummary"]["assertions"]["PASS"], 1)
            self.assertEqual(evidence["bundleSummary"]["assertions"]["FAIL"], 1)
            self.assertIn("未独立验证", evidence["note"])
            self.assertEqual(
                self.data("memory", "decisions.md").read_text(encoding="utf-8"),
                decisions_before,
            )
            # Promotion keeps source artifacts and raw evidence references.
            promoted = self.json_cli("promote", result["candidateId"], "--by", "Reviewer")
            self.assertTrue(promoted["appended"])
            content = self.data("memory", "decisions.md").read_text(encoding="utf-8")
            self.assertIn("EVIDENCE_MEMORY_BODY", content)
            for expected in (
                "- 已批准计划: 批准人 Alice",
                "sha256:" + approved["product"],
                "sha256:" + approved["architecture"],
                "- 任务摘要: taskId=task-1，phase=DONE，是否已接受=是",
                "FINAL/DECIDED/ACCEPT by reviewer",
                "evidence/task.json sha256:" + evidence["taskJson"]["sha256"],
                "evidence/evidence-bundles.json sha256:" + evidence["bundlesJson"]["sha256"],
                "evidence/summary.json sha256:" + evidence["summaryJson"]["sha256"],
                "来源类型: Sinan 任务与已保存证据",
            ):
                self.assertIn(expected, content)
            self.assertEqual(
                {item["method"] for item in server.requests}, {"GET"}
            )

    def test_candidate_falls_back_to_manual_review_if_saved_evidence_is_missing(self) -> None:
        with MockSinan() as server:
            server.set_route("/v1/tasks/task-1", task_payload())
            server.set_route(
                "/v1/tasks/task-1/evidence-bundles", bundles_payload()
            )
            self.make_plan()
            self.json_cli(
                "link-task",
                "demo",
                "task-1",
                "--api-url",
                server.base_url,
                "--project",
                "P1",
                "--actor",
                "actor:U7",
            )
            self.json_cli("sync", "demo")
            (self.campaign_dir() / "evidence" / "task.json").unlink()
            result = self.json_cli(
                "remember",
                "demo",
                "--kind",
                "lesson",
                "--title",
                "Evidence disappeared",
                "--body",
                "MANUAL_FALLBACK_BODY",
            )
            self.assertEqual(result["origin"], "manual_review")
            self.assertIn("手工回顾", result["candidate"]["sources"]["originNote"])
            self.assertIsNone(result["candidate"]["sources"]["evidence"]["taskJson"])
