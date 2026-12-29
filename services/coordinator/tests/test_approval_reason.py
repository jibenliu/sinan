"""Stage 7B: A3 reviewer reason normalization, visibility and exclusions."""

import json
import tempfile
import unittest
from pathlib import Path

from services.coordinator.api import CoordinatorApp
from services.coordinator.audit_export import (
    SCHEMA as AUDIT_SCHEMA,
    export_audit_bundle,
    verify_bundle_digest,
)
from services.coordinator.service import (
    SequenceIdGenerator,
    TaskService,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    correction_bound_facts,
    create_task,
    hold_for_decision,
    make_service,
)


_OMIT = object()
EXPIRES = "2026-12-22T09:30:00Z"


class ApprovalReasonTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.app = CoordinatorApp(self.service)

    def _open_a1(self, key, *, required=1):
        created = create_task(
            self.service,
            client_task_id=f"{key}-draft",
            idempotency_key=f"{key}-task",
            approval_policy={
                "makerChecker": True,
                "requiredApprovals": required,
            },
        )
        run_id, _ = hold_for_decision(self.service, created)
        approval = self.service.open_approval(
            run_id=run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=correction_bound_facts(
                run_id,
                task_id=created.task_id,
                expires_at=EXPIRES,
            ),
            choices=[
                "CORRECT",
                "REPLAN",
                "REQUEST_REVISION",
                "CANCEL",
            ],
            expires_at=EXPIRES,
            idempotency_key=f"{key}-open",
        )
        return created, run_id, approval

    def _post(
        self,
        approval,
        *,
        actor="actor:U8",
        key="decision",
        choice="CORRECT",
        reason=_OMIT,
        task_rev=5,
        approval_rev=1,
    ):
        payload = {
            "choice": choice,
            "expectedTaskRev": str(task_rev),
            "expectedApprovalRev": str(approval_rev),
            "boundDigest": approval["boundDigest"],
        }
        if reason is not _OMIT:
            payload["reason"] = reason
        return self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {"X-Actor": actor, "Idempotency-Key": key},
            json.dumps(payload).encode(),
        )

    def _decision_row(self, approval_id):
        return self.store.query_one(
            "SELECT * FROM approval_decisions WHERE approval_id = ? "
            "ORDER BY decision_seq DESC LIMIT 1",
            (approval_id,),
        )

    def test_reason_normalization_and_validation(self):
        # Four-field body (reason omitted) remains valid; reason is null.
        created, _run_id, approval = self._open_a1("reason-omitted")
        status, body = self._post(
            approval,
            key="omitted-key",
        )
        self.assertEqual(status, 200, body)
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["decisions"][0]["reason"], None)
        self.assertIsNone(view["decisionReason"])
        self.assertIsNone(
            self._decision_row(approval["approvalId"])["reason"]
        )

        # null and blank/control-only reasons normalize to None.
        for index, raw_reason in enumerate(
            [None, "", "   \n\t  ", "\x00\x07\x7f"]
        ):
            created_case, _run, approval_case = self._open_a1(
                f"reason-empty-{index}",
            )
            status, body = self._post(
                approval_case,
                key=f"empty-key-{index}",
                reason=raw_reason,
            )
            self.assertEqual(status, 200, body)
            view_case = self.service.get_approval(
                approval_case["approvalId"]
            )
            self.assertIsNone(view_case["decisions"][0]["reason"])
            self.assertIsNone(view_case["decisionReason"])

        # Non-string reasons are 422 VALIDATION_ERROR with no side effects.
        created_bad, _run_bad, approval_bad = self._open_a1("reason-bad")
        for index, raw_reason in enumerate([123, True, ["x"], {"a": 1}]):
            status, error = self._post(
                approval_bad,
                key=f"bad-key-{index}",
                reason=raw_reason,
            )
            self.assertEqual(status, 422, error)
            self.assertEqual(error["code"], "VALIDATION_ERROR")
            self.assertIn("reason must be a string", error["message"])
            self.assertNotIn("details", error)
        view_bad = self.service.get_approval(approval_bad["approvalId"])
        self.assertEqual(view_bad["state"], "PENDING")
        self.assertEqual(view_bad["decisions"], [])
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM approval_decisions "
                "WHERE approval_id = ?",
                (approval_bad["approvalId"],),
            )["n"],
            0,
        )

        # Over 2000 normalized chars -> 422 VALIDATION_ERROR; exactly 2000 ok.
        status, error = self._post(
            approval_bad,
            key="too-long-key",
            reason="x" * 2001,
        )
        self.assertEqual(status, 422, error)
        self.assertEqual(error["code"], "VALIDATION_ERROR")
        self.assertIn("at most 2000", error["message"])
        self.assertEqual(
            self.service.get_approval(approval_bad["approvalId"])["state"],
            "PENDING",
        )
        status, accepted_2000 = self._post(
            approval_bad,
            key="exact-2000-key",
            reason="y" * 2000,
        )
        self.assertEqual(status, 200, accepted_2000)
        exact_view = self.service.get_approval(approval_bad["approvalId"])
        self.assertEqual(len(exact_view["decisionReason"]), 2000)
        self.assertEqual(exact_view["decisions"][0]["reason"], "y" * 2000)

        # CRLF/CR -> LF, NUL/control stripped except \n/\t, trimmed.
        created_norm, _run_norm, approval_norm = self._open_a1(
            "reason-norm",
        )
        raw = "  line1\r\nline2\rline3\tkeep\x00\x07\u0085  "
        status, body = self._post(
            approval_norm,
            key="norm-key",
            reason=raw,
        )
        self.assertEqual(status, 200, body)
        expected = "line1\nline2\nline3\tkeep"
        self.assertEqual(
            self._decision_row(approval_norm["approvalId"])["reason"],
            expected,
        )
        norm_view = self.service.get_approval(approval_norm["approvalId"])
        self.assertEqual(norm_view["decisions"][0]["reason"], expected)
        self.assertEqual(norm_view["decisionReason"], expected)

        # Normalization happens before the 2000 limit: raw >2000 controlled
        # input that normalizes to <=2000 is accepted (pinned validation order).
        created_raw, _run_raw, approval_raw = self._open_a1("reason-raw")
        raw_long = ("\x00" * 700) + ("z" * 2000) + "\r\n" * 200
        self.assertGreater(len(raw_long), 2000)
        status, body = self._post(
            approval_raw,
            key="raw-long-key",
            reason=raw_long,
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(
            self.service.get_approval(approval_raw["approvalId"])[
                "decisionReason"
            ],
            "z" * 2000,
        )

    def test_reason_idempotency_and_digest_semantics(self):
        # Same key + normalized-same reason replays; different reason -> 409.
        _created, _run, approval = self._open_a1("reason-idem")
        status, first = self._post(
            approval,
            key="idem-key",
            reason="first\r\nreason",
        )
        self.assertEqual(status, 200, first)
        # Same normalized reason (LF vs CRLF) with same key replays.
        status, replay = self._post(
            approval,
            key="idem-key",
            reason="first\nreason",
        )
        self.assertEqual(status, 200, replay)
        self.assertEqual(replay["decisionId"], first["decisionId"])
        self.assertEqual(
            self.store.query_one(
                "SELECT COUNT(*) AS n FROM approval_decisions "
                "WHERE approval_id = ?",
                (approval["approvalId"],),
            )["n"],
            1,
        )
        status, reused = self._post(
            approval,
            key="idem-key",
            reason="second reason",
        )
        self.assertEqual(status, 409, reused)
        self.assertEqual(reused["code"], "KEY_REUSED")
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])[
                "decisionReason"
            ],
            "first\nreason",
        )

        # Reason participates in the digest: same key, changed reason conflicts.
        _created2, _run2, approval2 = self._open_a1("reason-digest")
        status, first2 = self._post(
            approval2,
            key="digest-key",
            reason="alpha",
        )
        self.assertEqual(status, 200, first2)
        status, conflict = self._post(
            approval2,
            key="digest-key",
            reason="beta",
        )
        self.assertEqual(status, 409, conflict)
        self.assertEqual(conflict["code"], "KEY_REUSED")

        # Omitted/null/empty all normalize to None and replay under one key.
        _created3, _run3, approval3 = self._open_a1("reason-null-idem")
        status, first3 = self._post(
            approval3,
            key="null-key",
        )
        self.assertEqual(status, 200, first3)
        for raw in (None, "", "   "):
            status, replay3 = self._post(
                approval3,
                key="null-key",
                reason=raw,
            )
            self.assertEqual(status, 200, replay3)
            self.assertEqual(replay3["decisionId"], first3["decisionId"])

    def test_reason_visibility_partial_quorum_and_latest_selection(self):
        created, _run, approval = self._open_a1(
            "reason-quorum",
            required=2,
        )
        status, partial = self._post(
            approval,
            actor="actor:U8",
            key="quorum-carol",
            reason="  first\r\nreview  ",
        )
        self.assertEqual(status, 200, partial)
        self.assertEqual(partial["approvalState"], "PENDING")
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(
            view["decisions"][0]["reason"],
            "first\nreview",
        )
        self.assertEqual(view["decisionReason"], "first\nreview")
        task_view = self.service.get_task(created.task_id)
        self.assertEqual(
            task_view["approvals"][0]["decisions"][0]["reason"],
            "first\nreview",
        )
        self.assertEqual(
            task_view["approvals"][0]["decisionReason"],
            "first\nreview",
        )
        status, task_http = self.app.handle(
            "GET",
            f"/v1/tasks/{created.task_id}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200, task_http)
        self.assertEqual(
            task_http["approvals"][0]["decisions"][0]["reason"],
            "first\nreview",
        )
        self.assertEqual(
            task_http["approvals"][0]["decisionReason"],
            "first\nreview",
        )
        status, http_view = self.app.handle(
            "GET",
            f"/v1/approvals/{approval['approvalId']}",
            {},
            b"",
        )
        self.assertEqual(status, 200, http_view)
        self.assertEqual(http_view["decisionReason"], "first\nreview")
        self.assertEqual(
            http_view["decisions"][0]["reason"],
            "first\nreview",
        )

        # Final decision with no reason: decisionReason follows the latest
        # decision (null), while the earlier partial reason remains visible.
        status, final = self._post(
            approval,
            actor="actor:U12",
            key="quorum-erin",
            approval_rev=2,
        )
        self.assertEqual(status, 200, final)
        self.assertEqual(final["approvalState"], "DECIDED")
        final_view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(
            [entry["reason"] for entry in final_view["decisions"]],
            ["first\nreview", None],
        )
        self.assertIsNone(final_view["decisionReason"])
        task_final = self.service.get_task(created.task_id)
        self.assertIsNone(
            task_final["approvals"][0]["decisionReason"]
        )
        self.assertEqual(
            [entry["reason"] for entry in task_final["approvals"][0]["decisions"]],
            ["first\nreview", None],
        )
        http_final = self.app.handle(
            "GET",
            f"/v1/approvals/{approval['approvalId']}",
            {},
            b"",
        )[1]
        self.assertIsNone(http_final["decisionReason"])

        # Latest non-null reason wins when both decisions carry reasons.
        created2, _run2, approval2 = self._open_a1(
            "reason-quorum-two",
            required=2,
        )
        self.assertEqual(
            self._post(
                approval2,
                actor="actor:U8",
                key="quorum2-first",
                reason="first reason",
            )[0],
            200,
        )
        self.assertEqual(
            self._post(
                approval2,
                actor="actor:U9",
                key="quorum2-second",
                approval_rev=2,
                reason="second reason",
            )[0],
            200,
        )
        both = self.service.get_approval(approval2["approvalId"])
        self.assertEqual(
            [entry["reason"] for entry in both["decisions"]],
            ["first reason", "second reason"],
        )
        self.assertEqual(both["decisionReason"], "second reason")
        task_both = self.service.get_task(created2.task_id)
        self.assertEqual(
            task_both["approvals"][0]["decisionReason"],
            "second reason",
        )
        http_both = self.app.handle(
            "GET",
            f"/v1/approvals/{approval2['approvalId']}",
            {},
            b"",
        )[1]
        self.assertEqual(http_both["decisionReason"], "second reason")
        self.assertEqual(
            [entry["reason"] for entry in http_both["decisions"]],
            ["first reason", "second reason"],
        )

    def test_reason_audit_export_overview_and_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "reason.sqlite3"
            store = SqliteStore(db_path)
            self.addCleanup(store.close)
            clock = FakeClock()
            service = TaskService(
                store,
                clock=clock,
                ids=SequenceIdGenerator(),
            )
            app = CoordinatorApp(service)
            created = create_task(
                service,
                client_task_id="reason-audit",
                idempotency_key="reason-audit-task",
                approval_policy={
                    "makerChecker": True,
                    "requiredApprovals": 2,
                },
            )
            run_id, _ = hold_for_decision(service, created)
            approval = service.open_approval(
                run_id=run_id,
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=correction_bound_facts(
                    run_id,
                    task_id=created.task_id,
                    expires_at=EXPIRES,
                ),
                choices=[
                    "CORRECT",
                    "REPLAN",
                    "REQUEST_REVISION",
                    "CANCEL",
                ],
                expires_at=EXPIRES,
                idempotency_key="reason-audit-open",
            )
            for index, (actor, reason) in enumerate(
                [
                    ("actor:U8", "audit first\r\nreason"),
                    ("actor:U9", "audit second reason"),
                ],
                start=1,
            ):
                status, decision = app.handle(
                    "POST",
                    f"/v1/approvals/{approval['approvalId']}/decisions",
                    {
                        "X-Actor": actor,
                        "Idempotency-Key": f"reason-audit-{index}",
                    },
                    json.dumps(
                        {
                            "choice": "CORRECT",
                            "expectedTaskRev": "5",
                            "expectedApprovalRev": str(index),
                            "boundDigest": approval["boundDigest"],
                            "reason": reason,
                        }
                    ).encode(),
                )
                self.assertEqual(status, 200, decision)

            bundle = export_audit_bundle(db_path)
            self.assertEqual(bundle["manifest"]["schema"], AUDIT_SCHEMA)
            self.assertTrue(verify_bundle_digest(bundle))
            task_bundle = next(
                entry
                for entry in bundle["tasks"]
                if entry["task"]["taskId"] == created.task_id
            )
            audit_approval = task_bundle["approvals"][0]
            self.assertEqual(
                [entry["reason"] for entry in audit_approval["decisions"]],
                ["audit first\nreason", "audit second reason"],
            )
            self.assertEqual(
                audit_approval["decisionReason"],
                "audit second reason",
            )

            # Overview/needs projections exclude reviewer reason text.
            status, overview = app.handle(
                "GET",
                "/v1/projects/P9/overview",
                {"X-Actor": "actor:U7"},
                b"",
            )
            self.assertEqual(status, 200, overview)
            serialized = json.dumps(overview, ensure_ascii=False)
            self.assertNotIn("audit first", serialized)
            self.assertNotIn("audit second reason", serialized)
            self.assertNotIn("decisionReason", serialized)

            # Legacy DECIDED without decision rows: synthesized decision has
            # reason null and top-level decisionReason null (service/API/audit).
            legacy_task = create_task(
                service,
                client_task_id="reason-audit-legacy",
                idempotency_key="reason-audit-legacy-task",
                approval_policy={
                    "makerChecker": True,
                    "requiredApprovals": 1,
                },
            )
            legacy_run, _ = hold_for_decision(service, legacy_task)
            legacy = service.open_approval(
                run_id=legacy_run,
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=correction_bound_facts(
                    legacy_run,
                    task_id=legacy_task.task_id,
                    expires_at=EXPIRES,
                ),
                choices=[
                    "CORRECT",
                    "REPLAN",
                    "REQUEST_REVISION",
                    "CANCEL",
                ],
                expires_at=EXPIRES,
                idempotency_key="reason-audit-legacy-open",
            )
            with store.transaction() as conn:
                conn.execute(
                    "UPDATE approvals SET state='DECIDED', "
                    "actor='actor:U8', choice='CORRECT', approval_rev=2, "
                    "updated_at='2026-12-22T09:10:00Z' "
                    "WHERE approval_id = ?",
                    (legacy["approvalId"],),
                )
            legacy_view = service.get_approval(legacy["approvalId"])
            self.assertEqual(
                legacy_view["decisions"],
                [
                    {
                        "decisionId": f"{legacy['approvalId']}:decision:1",
                        "actor": "actor:U8",
                        "choice": "CORRECT",
                        "reason": None,
                        # Stage 15A: decision views always expose annotations
                        # (legacy/synthesized decisions -> []).
                        "annotations": [],
                        "decidedAt": "2026-12-22T09:10:00Z",
                    }
                ],
            )
            self.assertIsNone(legacy_view["decisionReason"])
            legacy_audit = export_audit_bundle(db_path)
            task_legacy = next(
                entry
                for entry in legacy_audit["tasks"]
                if entry["task"]["taskId"] == legacy_task.task_id
            )
            audit_legacy = next(
                entry
                for entry in task_legacy["approvals"]
                if entry["approvalId"] == legacy["approvalId"]
            )
            self.assertEqual(
                audit_legacy["decisions"][0]["reason"], None
            )
            self.assertIsNone(audit_legacy["decisionReason"])


if __name__ == "__main__":
    unittest.main()
