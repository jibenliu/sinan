from __future__ import annotations

import hashlib
import json
import socket
import unittest

from sinan_delivery.errors import DeliveryError
from sinan_delivery.sinan import default_transport, summarize_bundles, summarize_task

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


def json_raw(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def closed_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class SinanServerTestCase(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = MockSinan()
        self.addCleanup(self.server.close)

    def link_args(
        self,
        campaign_id: str = "demo",
        task_id: str = "task-1",
        *,
        api_url: str | None = None,
        project: str = "P1",
        actor: str | None = "actor:U7",
        extra: list[str] | None = None,
    ) -> list[str]:
        args = [
            "link-task",
            campaign_id,
            task_id,
            "--api-url",
            api_url or self.server.base_url,
            "--project",
            project,
        ]
        if actor is not None:
            args.extend(["--actor", actor])
        if extra:
            args.extend(extra)
        return args

    def link(
        self,
        campaign_id: str = "demo",
        task_id: str = "task-1",
        *,
        api_url: str | None = None,
        project: str = "P1",
        actor: str | None = "actor:U7",
        extra: list[str] | None = None,
    ) -> dict:
        return self.json_cli(
            *self.link_args(
                campaign_id,
                task_id,
                api_url=api_url,
                project=project,
                actor=actor,
                extra=extra,
            )
        )

    def sync(self, campaign_id: str = "demo") -> dict:
        return self.json_cli("sync", campaign_id)

    def assert_only_get(self) -> None:
        self.assertEqual({item["method"] for item in self.server.requests}, {"GET"})


class LinkTaskTests(SinanServerTestCase):
    def test_link_requires_approval_handoff_then_reads_only(self) -> None:
        task = task_payload()
        self.server.set_route("/v1/tasks/task-1", task)
        self.new_campaign()
        self.draft_input("demo", "product", PRODUCT_MD)
        self.draft_input("demo", "architecture", ARCH_MD)
        self.fail_cli(
            *self.link_args(), contains="approve-plan"
        )
        self.assertEqual(self.server.requests, [])
        self.approve()
        self.fail_cli(*self.link_args(), contains="handoff")
        self.assertEqual(self.server.requests, [])
        self.assertFalse((self.campaign_dir() / "evidence" / "task.json").exists())
        self.json_cli("handoff", "demo")

        result = self.link()
        self.assertEqual(result["taskId"], "task-1")
        self.assertEqual(result["projectId"], "P1")
        self.assertEqual(result["actor"], "actor:U7")
        self.assertEqual(result["apiUrl"], self.server.base_url)
        self.assertEqual(result["evidencePath"], "evidence/task.json")
        self.assertEqual(result["evidenceSha256"], hashlib.sha256(json_raw(task)).hexdigest())
        self.assertIn("只读 GET", result["note"])
        saved = self.campaign_dir() / "evidence" / "task.json"
        self.assertEqual(saved.read_bytes(), json_raw(task))
        self.assertFalse((self.campaign_dir() / "evidence" / "evidence-bundles.json").exists())
        self.assertFalse((self.campaign_dir() / "evidence" / "summary.json").exists())
        self.assertEqual(len(self.server.requests), 1)
        request = self.server.requests[0]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["path"], "/v1/tasks/task-1")
        self.assertEqual(request["headers"].get("x-actor"), "actor:U7")
        self.assertNotIn("authorization", request["headers"])
        self.assertNotIn("cookie", request["headers"])

        state = self.read_state()
        link = state["link"]
        self.assertEqual(link["taskId"], "task-1")
        self.assertEqual(link["projectId"], "P1")
        self.assertEqual(link["actor"], "actor:U7")
        self.assertIsNone(link["sync"])
        self.assertIsNone(link["lastSyncedAt"])
        self.assertEqual(link["raw"]["task"]["path"], "evidence/task.json")
        self.assertEqual(link["raw"]["task"]["sha256"], result["evidenceSha256"])
        self.assertEqual(link["task"]["phase"], "DONE")
        self.assertTrue(link["task"]["accepted"])
        status = self.json_cli("status", "demo")
        self.assertTrue(status["link"]["linked"])
        self.assertFalse(status["link"]["synced"])
        self.assertIsNone(status["link"]["accepted"])
        self.assertEqual(status["stages"]["build"]["status"], "linked")
        self.assertEqual(status["stages"]["acceptance"]["status"], "waiting_for_sync")
        self.assertTrue(any("sync demo" in item for item in status["nextSteps"]))
        self.assert_only_get()

    def test_sync_saves_raw_evidence_and_accepts_done_final_accept(self) -> None:
        task = task_payload()
        bundles = bundles_payload()
        self.server.set_route("/v1/tasks/task-1", task)
        self.server.set_route("/v1/tasks/task-1/evidence-bundles", bundles)
        self.make_plan()
        self.link()
        result = self.sync()
        self.assertTrue(result["accepted"])
        self.assertEqual(result["task"]["phase"], "DONE")
        final = result["finalApproval"]
        self.assertEqual(final["kind"], "FINAL")
        self.assertEqual(final["state"], "DECIDED")
        self.assertEqual(final["choice"], "ACCEPT")
        self.assertEqual(final["decidedBy"], "reviewer")
        self.assertIn("DONE", result["acceptanceReason"])
        self.assertTrue(result["task"]["accepted"])
        evidence_dir = self.campaign_dir() / "evidence"
        self.assertEqual((evidence_dir / "task.json").read_bytes(), json_raw(task))
        self.assertEqual(
            (evidence_dir / "evidence-bundles.json").read_bytes(), json_raw(bundles)
        )
        summary = json.loads((evidence_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary, result["summary"])
        self.assertEqual(
            result["summarySha256"], hashlib.sha256((evidence_dir / "summary.json").read_bytes()).hexdigest()
        )
        self.assertEqual(result["evidence"]["bundleCount"], 1)
        self.assertEqual(result["evidence"]["assertions"]["PASS"], 2)
        self.assertEqual(result["evidence"]["assertions"]["UNKNOWN"], 1)
        self.assertEqual(result["evidence"]["assertions"]["total"], 3)
        self.assertEqual(result["evidence"]["acceptanceEligibleCount"], 1)
        self.assertFalse(result["evidence"]["truncated"])
        state = self.read_state()
        link = state["link"]
        self.assertEqual(link["lastSyncedAt"], "2026-01-02T03:04:05Z")
        self.assertEqual(link["sync"]["summaryPath"], "evidence/summary.json")
        self.assertEqual(link["sync"]["summarySha256"], result["summarySha256"])
        self.assertTrue(link["sync"]["summary"]["task"]["accepted"])
        self.assertEqual(
            link["raw"]["evidenceBundles"]["sha256"],
            hashlib.sha256(json_raw(bundles)).hexdigest(),
        )
        status = self.json_cli("status", "demo")
        self.assertTrue(status["link"]["synced"])
        self.assertTrue(status["link"]["accepted"])
        self.assertEqual(status["stages"]["build"]["status"], "completed")
        self.assertEqual(status["stages"]["acceptance"]["status"], "accepted")
        self.assertEqual(status["warnings"], [])
        # Re-running sync refreshes the same evidence; all calls remain GETs.
        self.sync()
        paths = [request["path"] for request in self.server.requests]
        self.assertIn("/v1/tasks/task-1", paths)
        self.assertIn("/v1/tasks/task-1/evidence-bundles", paths)
        self.assertEqual(paths.count("/v1/tasks/task-1/evidence-bundles"), 2)
        self.assert_only_get()
        self.assertTrue(all(r["headers"].get("x-actor") == "actor:U7" for r in self.server.requests))

    def test_sync_pending_acceptance_is_not_accepted_then_becomes_accepted(self) -> None:
        self.server.set_route("/v1/tasks/task-1", task_payload())
        self.server.set_route("/v1/tasks/task-1/evidence-bundles", bundles_payload())
        self.make_plan()
        self.link()
        self.server.set_route(
            "/v1/tasks/task-1",
            task_payload(
                phase="AWAITING_ACCEPTANCE", final_state="PENDING", final_choice=None
            ),
        )
        result = self.sync()
        self.assertFalse(result["accepted"])
        self.assertEqual(result["task"]["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(result["finalApproval"]["state"], "PENDING")
        self.assertIsNone(result["finalApproval"]["choice"])
        self.assertIn("等待人工 FINAL", result["acceptanceReason"])
        status = self.json_cli("status", "demo")
        self.assertFalse(status["link"]["accepted"])
        self.assertEqual(status["stages"]["build"]["status"], "in_progress")
        self.assertEqual(status["stages"]["acceptance"]["status"], "pending_human")
        self.assertTrue(any("FINAL" in item for item in status["nextSteps"]))

        self.server.set_route("/v1/tasks/task-1", task_payload())
        result = self.sync()
        self.assertTrue(result["accepted"])
        status = self.json_cli("status", "demo")
        self.assertEqual(status["stages"]["acceptance"]["status"], "accepted")
        self.assert_only_get()

    def test_sync_done_with_final_return_or_no_final_is_not_accepted(self) -> None:
        self.server.set_route(
            "/v1/tasks/task-1",
            task_payload(phase="DONE", final_state="DECIDED", final_choice="RETURN"),
        )
        self.server.set_route("/v1/tasks/task-1/evidence-bundles", bundles_payload())
        self.make_plan()
        self.link()
        result = self.sync()
        self.assertFalse(result["accepted"])
        self.assertIn("不是 DECIDED/ACCEPT", result["acceptanceReason"])
        status = self.json_cli("status", "demo")
        self.assertEqual(status["stages"]["build"]["status"], "completed")
        self.assertEqual(status["stages"]["acceptance"]["status"], "not_accepted")
        self.assertTrue(any("phase=DONE，但未判定为已接受" in item for item in status["warnings"]))

        # Missing FINAL entirely: phase alone must not imply acceptance.
        self.server.set_route(
            "/v1/tasks/task-1", task_payload(phase="DONE", with_final=False)
        )
        result = self.sync()
        self.assertFalse(result["accepted"])
        self.assertIn("没有 FINAL", result["acceptanceReason"])
        self.assert_only_get()

    def test_sync_http_and_parse_errors_do_not_overwrite_previous_success(self) -> None:
        self.server.set_route("/v1/tasks/task-1", task_payload())
        self.server.set_route("/v1/tasks/task-1/evidence-bundles", bundles_payload())
        self.make_plan()
        self.link()
        first = self.sync()
        self.assertTrue(first["accepted"])
        evidence_dir = self.campaign_dir() / "evidence"
        before_files = {
            name: (evidence_dir / name).read_bytes()
            for name in ("task.json", "evidence-bundles.json", "summary.json")
        }
        before_state = (self.campaign_dir() / "campaign.json").read_bytes()

        self.server.remove_route("/v1/tasks/task-1/evidence-bundles")
        code, out, err = self.cli("sync", "demo")
        self.assertNotEqual(code, 0)
        self.assertIn("404", err)
        self.assertEqual(out, "")
        self.assertEqual(
            {name: (evidence_dir / name).read_bytes() for name in before_files}, before_files
        )
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before_state)

        self.server.set_route(
            "/v1/tasks/task-1/evidence-bundles",
            raw=b'{"error":"no"}',
            status=401,
        )
        self.fail_cli("sync", "demo", contains="401")
        self.assertEqual(
            {name: (evidence_dir / name).read_bytes() for name in before_files}, before_files
        )
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before_state)

        self.server.set_route(
            "/v1/tasks/task-1", raw=b"this is not json", status=200
        )
        self.fail_cli("sync", "demo", contains="JSON")
        self.assertEqual(
            {name: (evidence_dir / name).read_bytes() for name in before_files}, before_files
        )
        self.assertEqual((self.campaign_dir() / "campaign.json").read_bytes(), before_state)

        # Error responses must not be mistaken for a new successful summary.
        self.assert_only_get()
        self.assertEqual(self.json_cli("status", "demo")["link"]["accepted"], True)

    def test_link_errors_do_not_save_evidence_or_link(self) -> None:
        self.server.set_route("/v1/tasks/task-1", task_payload())
        self.make_plan()
        self.server.remove_route("/v1/tasks/task-1")
        self.fail_cli(*self.link_args(), contains="404")
        self.assertFalse((self.campaign_dir() / "evidence" / "task.json").exists())
        self.assertIsNone(self.read_state()["link"])

        self.server.set_route("/v1/tasks/task-1", raw=b"{}", status=401)
        code, out, err = self.cli(*self.link_args())
        self.assertNotEqual(code, 0)
        self.assertIn("401", err)
        self.assertIn("X-Actor", err)
        self.assertEqual(out, "")
        self.assertFalse((self.campaign_dir() / "evidence" / "task.json").exists())

        self.server.set_route("/v1/tasks/task-1", raw=b"{}", status=403)
        self.fail_cli(*self.link_args(), contains="403")
        self.server.set_route("/v1/tasks/task-1", raw=b"not json", status=200)
        self.fail_cli(*self.link_args(), contains="JSON")
        self.assertFalse((self.campaign_dir() / "evidence" / "task.json").exists())
        self.assertIsNone(self.read_state()["link"])

        # Network failure against an unused local port.
        port = closed_port()
        self.fail_cli(
            *self.link_args(api_url=f"http://127.0.0.1:{port}"),
            contains="网络错误",
        )
        self.assertFalse((self.campaign_dir() / "evidence" / "task.json").exists())
        self.assertIsNone(self.read_state()["link"])
        self.assert_only_get()

    def test_link_validates_response_project_and_task_id(self) -> None:
        self.make_plan()
        self.server.set_route(
            "/v1/tasks/task-1", task_payload(task_id="task-1", project_id="P2")
        )
        self.fail_cli(*self.link_args(), contains="projectId")
        self.assertFalse((self.campaign_dir() / "evidence" / "task.json").exists())
        self.assertIsNone(self.read_state()["link"])

        self.server.set_route(
            "/v1/tasks/task-1", task_payload(task_id="task-2", project_id="P1")
        )
        self.fail_cli(*self.link_args(), contains="taskId")
        self.assertFalse((self.campaign_dir() / "evidence" / "task.json").exists())
        self.assertIsNone(self.read_state()["link"])

        # projectId is checked only when the response contains it.
        task = task_payload(task_id="task-1", project_id="P1")
        del task["projectId"]
        self.server.set_route("/v1/tasks/task-1", task)
        result = self.link()
        self.assertEqual(result["taskId"], "task-1")
        self.assertIsNone(result["task"]["projectId"])
        self.assertTrue((self.campaign_dir() / "evidence" / "task.json").is_file())
        self.assert_only_get()

    def test_link_rejects_credential_urls_without_echoing_or_sending(self) -> None:
        self.make_plan()
        code, out, err = self.cli(
            *self.link_args(api_url="http://user:TOPSECRET@127.0.0.1:9/?token=LEAK")
        )
        self.assertNotEqual(code, 0)
        self.assertIn("apiUrl", err)
        self.assertNotIn("TOPSECRET", out + err)
        self.assertNotIn("LEAK", out + err)
        self.assertEqual(self.server.requests, [])
        self.assertFalse((self.campaign_dir() / "evidence" / "task.json").exists())

    def test_link_uses_env_and_config_fallback_actor_is_optional(self) -> None:
        self.server.set_route("/v1/tasks/task-1", task_payload())
        self.server.set_route(
            "/v1/tasks/task-1/evidence-bundles", bundles_payload()
        )
        self.make_plan("envcamp")
        code, out, err = self.cli(
            "link-task",
            "envcamp",
            "task-1",
            env={
                "SINAN_API_URL": self.server.base_url,
                "SINAN_PROJECT_ID": "P1",
                "SINAN_ACTOR": "actor:ENV",
            },
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(self.server.requests[-1]["headers"].get("x-actor"), "actor:ENV")
        self.assertEqual(self.read_state("envcamp")["link"]["actor"], "actor:ENV")
        # sync uses the actor stored at link time even without the environment.
        self.json_cli("sync", "envcamp")
        self.assertEqual(self.server.requests[-1]["headers"].get("x-actor"), "actor:ENV")

        self.make_plan("noactor")
        self.server.reset_requests()
        result = self.link("noactor", "task-1", actor=None)
        self.assertIsNone(result["actor"])
        self.assertNotIn("x-actor", self.server.requests[0]["headers"])
        self.assertNotIn("authorization", self.server.requests[0]["headers"])
        self.assert_only_get()

    def test_sync_without_link_fails_clearly(self) -> None:
        self.make_plan()
        self.fail_cli("sync", "demo", contains="尚未 link-task")
        self.assertEqual(self.server.requests, [])

    def test_status_warns_when_saved_evidence_is_missing_or_modified(self) -> None:
        self.server.set_route("/v1/tasks/task-1", task_payload())
        self.server.set_route("/v1/tasks/task-1/evidence-bundles", bundles_payload())
        self.make_plan()
        self.link()
        self.sync()
        evidence_dir = self.campaign_dir() / "evidence"
        (evidence_dir / "evidence-bundles.json").unlink()
        status = self.json_cli("status", "demo")
        self.assertTrue(
            any("证据文件缺失: evidence/evidence-bundles.json" in item for item in status["warnings"])
        )
        self.assertTrue(status["link"]["accepted"], "status must not silently change acceptance from missing raw files")
        (evidence_dir / "task.json").write_text("manually changed evidence", encoding="utf-8")
        status = self.json_cli("status", "demo")
        self.assertTrue(
            any("证据文件与记录不一致: evidence/task.json" in item for item in status["warnings"])
        )
        self.assert_only_get()

    def test_relink_archives_previous_evidence_and_resets_sync(self) -> None:
        task1 = task_payload(task_id="task-1")
        task2 = task_payload(
            task_id="task-2",
            phase="AWAITING_ACCEPTANCE",
            final_state="PENDING",
            final_choice=None,
        )
        self.server.set_route("/v1/tasks/task-1", task1)
        self.server.set_route("/v1/tasks/task-2", task2)
        self.server.set_route("/v1/tasks/task-1/evidence-bundles", bundles_payload())
        self.make_plan()
        self.link()
        self.sync()
        old_task_raw = (self.campaign_dir() / "evidence" / "task.json").read_bytes()
        old_bundles_raw = (
            self.campaign_dir() / "evidence" / "evidence-bundles.json"
        ).read_bytes()
        result = self.link("demo", "task-2")
        archived = result["archivedEvidence"]
        self.assertIsNotNone(archived)
        self.assertTrue(any(item.endswith("/task.json") for item in archived["files"]))
        archive_dir = self.campaign_dir() / archived["directory"]
        self.assertEqual((archive_dir / "task.json").read_bytes(), old_task_raw)
        self.assertEqual(
            (archive_dir / "evidence-bundles.json").read_bytes(), old_bundles_raw
        )
        self.assertEqual(
            (self.campaign_dir() / "evidence" / "task.json").read_bytes(), json_raw(task2)
        )
        self.assertFalse(
            (self.campaign_dir() / "evidence" / "evidence-bundles.json").exists()
        )
        state = self.read_state()
        self.assertEqual(state["link"]["taskId"], "task-2")
        self.assertIsNone(state["link"]["sync"])
        status = self.json_cli("status", "demo")
        self.assertFalse(status["link"]["synced"])
        self.assertEqual(status["stages"]["acceptance"]["status"], "waiting_for_sync")
        self.assert_only_get()


class AcceptanceRuleUnitTests(unittest.TestCase):
    def test_done_with_final_decided_accept_is_accepted(self) -> None:
        summary, warnings = summarize_task(task_payload())
        self.assertTrue(summary["accepted"])
        self.assertEqual(summary["finalApproval"]["choice"], "ACCEPT")
        self.assertEqual(warnings, [])

    def test_phase_alone_never_implies_acceptance(self) -> None:
        summary, warnings = summarize_task(task_payload(phase="DONE", with_final=False))
        self.assertFalse(summary["accepted"])
        self.assertIn("没有 FINAL", summary["acceptanceReason"])
        self.assertEqual(summary["phase"], "DONE")

    def test_pending_final_is_not_accepted(self) -> None:
        summary, _ = summarize_task(
            task_payload(phase="AWAITING_ACCEPTANCE", final_state="PENDING", final_choice=None)
        )
        self.assertFalse(summary["accepted"])
        self.assertEqual(summary["finalApproval"]["state"], "PENDING")
        self.assertIn("等待人工 FINAL", summary["acceptanceReason"])

    def test_non_accept_final_choice_is_not_accepted(self) -> None:
        summary, _ = summarize_task(
            task_payload(phase="DONE", final_state="DECIDED", final_choice="RETURN")
        )
        self.assertFalse(summary["accepted"])
        self.assertIn("不是 DECIDED/ACCEPT", summary["acceptanceReason"])

    def test_decided_accept_before_phase_done_is_not_accepted(self) -> None:
        summary, _ = summarize_task(
            task_payload(phase="AWAITING_ACCEPTANCE", final_state="DECIDED", final_choice="ACCEPT")
        )
        self.assertFalse(summary["accepted"])
        self.assertIn("非 DONE", summary["acceptanceReason"])

    def test_newest_final_governs_even_if_older_final_was_accepted(self) -> None:
        payload = task_payload()
        newer_pending = {
            "approvalId": "approval-new",
            "kind": "FINAL",
            "state": "PENDING",
            "choice": None,
            "decisions": [],
        }
        payload["approvals"] = [newer_pending] + payload["approvals"]
        summary, _ = summarize_task(payload)
        self.assertFalse(summary["accepted"])
        self.assertEqual(summary["finalApproval"]["approvalId"], "approval-new")

    def test_missing_approvals_field_and_missing_phase(self) -> None:
        payload = task_payload()
        del payload["approvals"]
        summary, warnings = summarize_task(payload)
        self.assertFalse(summary["accepted"])
        self.assertTrue(any("approvals" in item for item in warnings))
        payload = task_payload()
        del payload["phase"]
        with self.assertRaises(DeliveryError):
            summarize_task(payload)

    def test_quorum_choice_and_decided_by_can_be_derived_from_decisions(self) -> None:
        payload = task_payload()
        final = payload["approvals"][0]
        final["choice"] = None
        final["decidedBy"] = None
        final["actor"] = None
        summary, _ = summarize_task(payload)
        self.assertTrue(summary["accepted"])
        self.assertEqual(summary["finalApproval"]["choice"], "ACCEPT")
        self.assertEqual(summary["finalApproval"]["decidedBy"], "reviewer")

    def test_bundle_summary_counts_flags_and_task_mismatch(self) -> None:
        summary, warnings = summarize_bundles(
            bundles_payload(with_fail=True, truncated=True, content_truncated=True),
            "task-1",
        )
        self.assertEqual(summary["bundleCount"], 1)
        self.assertEqual(summary["assertions"]["PASS"], 1)
        self.assertEqual(summary["assertions"]["FAIL"], 1)
        self.assertEqual(summary["assertions"]["UNKNOWN"], 1)
        self.assertTrue(summary["truncated"])
        self.assertTrue(summary["contentTruncated"])
        self.assertTrue(any("truncated=true" in item for item in warnings))
        self.assertTrue(any("contentTruncated=true" in item for item in warnings))
        with self.assertRaises(DeliveryError):
            summarize_bundles(bundles_payload(task_id="task-2"), "task-1")

    def test_transport_refuses_anything_but_get(self) -> None:
        with self.assertRaises(DeliveryError) as caught:
            default_transport("POST", "http://127.0.0.1:9/v1/approvals", {}, 1.0, 100)
        self.assertIn("只读", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
