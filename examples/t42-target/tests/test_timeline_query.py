"""Unit tests for the read-only T42 timeline query module."""

from __future__ import annotations

import ast
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ac import engine, store
from ac.timeline_query import (
    DEFAULT_LIMIT,
    FILTER_UNAVAILABLE_NOTICE,
    STATE_EMPTY,
    STATE_FILTER_UNAVAILABLE,
    TimelineError,
    TimelineService,
)
from tests.support import ROOT, fingerprints, seed_custom_task, trusted_fixture
from tools import scenario


class TimelineQueryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.fixture = trusted_fixture()

    def golden_db(self, name: str = "golden.sqlite3") -> Path:
        path = self.root / name
        scenario.seed_golden_fixture(path, self.fixture)
        return path

    def q(
        self,
        service: TimelineService,
        task_id: str,
        *,
        viewer: str | None = "actor:U7",
        track: str = "execution",
        filter_name: str = "all",
        limit: int = DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> dict:
        return service.query(
            task_id,
            viewer=viewer,
            track=track,
            filter_name=filter_name,
            limit=limit,
            cursor=cursor,
        )

    def assertTimelineError(
        self,
        expected_code: str,
        expected_status: int,
        fn,
    ) -> TimelineError:
        with self.assertRaises(TimelineError) as caught:
            fn()
        error = caught.exception
        self.assertEqual(error.code, expected_code)
        self.assertEqual(error.status, expected_status)
        return error


class GoldenFixtureTests(TimelineQueryTestCase):
    def test_execution_and_audit_order_match_trusted_fixture(self) -> None:
        service = TimelineService(str(self.golden_db()))
        expected = self.fixture["expected"]

        execution = self.q(service, expected["task"])
        self.assertEqual(execution["state"], "OK")
        ordinals = [item["ordinal"] for item in execution["items"]]
        self.assertEqual(ordinals, expected["executionOrder"])
        self.assertEqual(
            [item["kind"] for item in execution["items"]],
            [event["kind"] for event in self.fixture["tasks"]["F7"]["events"]],
        )

        audit = self.q(service, expected["task"], track="audit")
        self.assertEqual(
            [item["ordinal"] for item in audit["items"]],
            expected["auditOrder"],
        )

    def test_failed_filter_only_contains_failed_result(self) -> None:
        service = TimelineService(str(self.golden_db()))
        result = self.q(service, "F7", filter_name="failed")
        self.assertEqual(result["state"], "OK")
        self.assertEqual(
            [item["ordinal"] for item in result["items"]],
            self.fixture["expected"]["failed"],
        )
        item = result["items"][0]
        self.assertEqual(item["outcome"], "failed")
        self.assertEqual(item["callRef"], 9)
        self.assertEqual(item["association"]["status"], "failed")
        self.assertEqual(item["association"]["callRef"], 9)

    def test_approval_filter_excludes_pause_and_resume(self) -> None:
        service = TimelineService(str(self.golden_db()))
        audit = self.q(service, "F7", track="audit")
        self.assertEqual(
            [(item["ordinal"], item["action"], item["isApproval"]) for item in audit["items"]],
            [(2, "pause", False), (3, "resume", False), (6, "approve", True)],
        )
        approval = self.q(service, "F7", track="audit", filter_name="approval")
        self.assertEqual(approval["state"], "OK")
        self.assertEqual([item["ordinal"] for item in approval["items"]], [6])
        self.assertTrue(approval["items"][0]["isApproval"])
        self.assertEqual(approval["items"][0]["kind"], "approval")
        self.assertEqual(approval["items"][0]["action"], "approve")

    def test_unknown_and_unauthorized_are_uniformly_invisible(self) -> None:
        service = TimelineService(str(self.golden_db()))
        unknown = self.assertTimelineError(
            "TASK_NOT_FOUND", 404, lambda: self.q(service, "F404")
        )
        unauthorized = self.assertTimelineError(
            "TASK_NOT_FOUND", 404, lambda: self.q(service, "F8")
        )
        anonymous = self.assertTimelineError(
            "TASK_NOT_FOUND",
            404,
            lambda: self.q(service, "F7", viewer=None),
        )
        self.assertEqual(unknown.to_dict(), unauthorized.to_dict())
        self.assertEqual(unknown.to_dict(), anonymous.to_dict())
        self.assertNotIn("F8", json.dumps(unauthorized.to_dict()))

    def test_access_boundary_is_per_task_owner(self) -> None:
        service = TimelineService(str(self.golden_db()))
        # F7 belongs to the T42 viewer; F8 belongs to another user.
        self.assertEqual(
            [item["ordinal"] for item in self.q(service, "F7")["items"]],
            [1, 4, 6, 9, 11, 14],
        )
        self.assertTimelineError("TASK_NOT_FOUND", 404, lambda: self.q(service, "F8"))
        self.assertTimelineError(
            "TASK_NOT_FOUND", 404, lambda: self.q(service, "F7", viewer="actor:U9")
        )
        f8 = self.q(service, "F8", viewer="actor:U8")
        self.assertEqual(f8["taskId"], "F8")
        self.assertEqual([item["ordinal"] for item in f8["items"]], [4])
        self.assertTimelineError(
            "TASK_NOT_FOUND", 404, lambda: self.q(service, "F7", viewer="actor:U8")
        )

    def test_f7_projection_never_contains_f8_event(self) -> None:
        service = TimelineService(str(self.golden_db()))
        execution = self.q(service, "F7")
        expected = self.fixture["expected"]["mustNotInclude"]
        keys = [item["eventKey"] for item in execution["items"]]
        summaries = [item["summary"] for item in execution["items"]]
        self.assertTrue(all(key.startswith("F7:") for key in keys))
        f8_summary = self.fixture["tasks"][expected["task"]]["events"][0]["summary"]
        self.assertNotIn(f8_summary, summaries)
        self.assertFalse(any(key.startswith(f"{expected['task']}:") for key in keys))
        self.assertNotIn(expected["task"], json.dumps(execution["items"], ensure_ascii=False))

    def test_item_fields_do_not_fabricate_missing_values(self) -> None:
        service = TimelineService(str(self.golden_db()))
        execution = self.q(service, "F7")
        by_ordinal = {item["ordinal"]: item for item in execution["items"]}
        for item in execution["items"]:
            self.assertEqual(item["track"], "execution")
            self.assertIsNone(item["displayTime"])
            self.assertEqual(item["timeBasis"], "unknown")
            self.assertIsNone(item["evidenceRef"])
            self.assertTrue(item["eventKey"].startswith("F7:"))
        self.assertEqual(by_ordinal[4]["kind"], "tool")
        self.assertIsNone(by_ordinal[4]["tool"])
        self.assertIsNone(by_ordinal[4]["outcome"])
        self.assertEqual(by_ordinal[6]["callRef"], 4)
        self.assertEqual(by_ordinal[6]["outcome"], "returned")
        self.assertEqual(by_ordinal[11]["callRef"], 9)
        self.assertEqual(by_ordinal[11]["outcome"], "failed")
        self.assertIsNone(by_ordinal[1]["callRef"])

        audit = self.q(service, "F7", track="audit")
        for item in audit["items"]:
            self.assertEqual(item["track"], "audit")
            self.assertIsNone(item["displayTime"])
            self.assertEqual(item["timeBasis"], "unknown")
            self.assertIsNone(item["callRef"])
            self.assertIsNone(item["evidenceRef"])
            self.assertIsInstance(item["rowLocator"], int)
            self.assertTrue(item["eventKey"].startswith("F7:audit:"))
        self.assertEqual(
            [item["kind"] for item in audit["items"]],
            ["audit", "audit", "approval"],
        )

    def test_no_approval_metadata_tasks(self) -> None:
        service = TimelineService(str(self.golden_db()))
        f8 = self.q(service, "F8", viewer="actor:U8", track="audit", filter_name="approval")
        self.assertEqual(f8["state"], STATE_FILTER_UNAVAILABLE)
        self.assertFalse(f8["filterAvailable"])
        self.assertEqual(f8["notice"], FILTER_UNAVAILABLE_NOTICE)
        self.assertEqual(f8["items"], [])
        self.assertFalse(f8["hasNewerData"])
        f7 = self.q(service, "F7", track="audit", filter_name="approval")
        self.assertEqual(f7["state"], "OK")
        self.assertTrue(f7["filterAvailable"])
        self.assertIsNone(f7["notice"])


class CallAssociationTests(TimelineQueryTestCase):
    def test_pairs_by_reference_not_adjacency_and_detects_orphans_and_pending(self) -> None:
        db_path = self.root / "calls.sqlite3"
        seed_custom_task(
            db_path,
            "T1",
            events=[
                {"n": 1, "kind": "user", "summary": "目标"},
                {"n": 10, "kind": "tool", "summary": "call A"},
                {"n": 12, "kind": "tool", "summary": "call B"},
                {"n": 13, "kind": "result", "summary": "B ok", "call_ref": 12, "outcome": "returned"},
                {"n": 14, "kind": "result", "summary": "A failed", "call_ref": 10, "outcome": "failed"},
                {"n": 20, "kind": "tool", "summary": "pending call"},
                {"n": 21, "kind": "result", "summary": "orphan ref", "call_ref": 99, "outcome": "returned"},
                {"n": 22, "kind": "result", "summary": "orphan no ref", "call_ref": None, "outcome": "returned"},
                {"n": 23, "kind": "result", "summary": "duplicate ref", "call_ref": 12, "outcome": "returned"},
            ],
        )
        service = TimelineService(str(db_path))
        result = self.q(service, "T1")
        self.assertEqual(
            result["callAssociations"],
            [
                {"callRef": 10, "resultRef": 14, "status": "failed"},
                {"callRef": 12, "resultRef": 13, "status": "returned"},
            ],
        )
        self.assertEqual(result["orphanResultCount"], 3)
        self.assertEqual(result["pendingCallCount"], 1)

        by_ordinal = {item["ordinal"]: item for item in result["items"]}
        # Reference pairing attaches call 10 to result 14 even though result 13
        # sits next to call 10 in the source order.
        self.assertEqual(by_ordinal[10]["association"]["resultRef"], 14)
        self.assertEqual(by_ordinal[10]["association"]["status"], "failed")
        self.assertEqual(by_ordinal[14]["association"], {
            "role": "result",
            "callRef": 10,
            "attached": True,
            "status": "failed",
        })
        self.assertEqual(by_ordinal[12]["association"]["resultRef"], 13)
        self.assertEqual(by_ordinal[20]["association"], {
            "role": "call",
            "callRef": 20,
            "resultRef": None,
            "status": "pending",
        })
        for ordinal in (21, 22, 23):
            self.assertFalse(by_ordinal[ordinal]["association"]["attached"])
            self.assertEqual(by_ordinal[ordinal]["association"]["status"], "orphan")
        self.assertEqual(by_ordinal[22]["association"]["callRef"], None)
        self.assertEqual(by_ordinal[23]["association"]["callRef"], 12)

    def test_failed_filter_keeps_pairing_context(self) -> None:
        db_path = self.root / "calls-failed.sqlite3"
        seed_custom_task(
            db_path,
            "T1",
            events=[
                {"n": 10, "kind": "tool", "summary": "call A"},
                {"n": 14, "kind": "result", "summary": "A failed", "call_ref": 10, "outcome": "failed"},
            ],
        )
        service = TimelineService(str(db_path))
        result = self.q(service, "T1", filter_name="failed")
        self.assertEqual([item["ordinal"] for item in result["items"]], [14])
        self.assertEqual(result["items"][0]["association"]["callRef"], 10)
        self.assertTrue(result["items"][0]["association"]["attached"])

    def test_association_does_not_cross_streams(self) -> None:
        db_path = self.root / "streams.sqlite3"
        seed_custom_task(
            db_path,
            "T2",
            events=[
                {"n": 4, "kind": "tool", "summary": "tool in A", "stream_id": "stream-A"},
                {
                    "n": 5,
                    "kind": "result",
                    "summary": "result in B",
                    "call_ref": 4,
                    "outcome": "returned",
                    "stream_id": "stream-B",
                },
            ],
        )
        service = TimelineService(str(db_path))
        result = self.q(service, "T2")
        self.assertEqual(result["callAssociations"], [])
        self.assertEqual(result["orphanResultCount"], 1)
        self.assertEqual(result["pendingCallCount"], 1)
        by_ordinal = {item["ordinal"]: item for item in result["items"]}
        self.assertEqual(by_ordinal[4]["association"]["status"], "pending")
        self.assertFalse(by_ordinal[5]["association"]["attached"])

    def test_duplicate_event_same_stream_is_rejected_by_datastore(self) -> None:
        db_path = self.root / "duplicates.sqlite3"
        seed_custom_task(
            db_path,
            "T3",
            events=[{"n": 4, "kind": "tool", "summary": "call"}],
        )
        with self.assertRaises(engine.EngineError):
            engine.append_event(db_path, "T3", 4, "tool", "duplicate")


class FilterAndLegacyTests(TimelineQueryTestCase):
    def test_unclassified_result_makes_failed_filter_unavailable(self) -> None:
        db_path = self.root / "legacy.sqlite3"
        scenario.seed_old_data_fixture(db_path)
        service = TimelineService(str(db_path))
        result = self.q(service, "F10", filter_name="failed")
        self.assertEqual(result["state"], STATE_FILTER_UNAVAILABLE)
        self.assertFalse(result["filterAvailable"])
        self.assertEqual(result["notice"], FILTER_UNAVAILABLE_NOTICE)
        self.assertEqual(result["items"], [])
        self.assertIsNone(result["page"]["nextCursor"])

    def test_audit_track_rejects_failed_filter_and_execution_rejects_approval(self) -> None:
        service = TimelineService(str(self.golden_db()))
        audit_failed = self.q(service, "F7", track="audit", filter_name="failed")
        self.assertEqual(audit_failed["state"], STATE_FILTER_UNAVAILABLE)
        self.assertEqual(audit_failed["notice"], FILTER_UNAVAILABLE_NOTICE)
        execution_approval = self.q(service, "F7", filter_name="approval")
        self.assertEqual(execution_approval["state"], STATE_FILTER_UNAVAILABLE)
        self.assertEqual(execution_approval["notice"], FILTER_UNAVAILABLE_NOTICE)

    def test_old_manual_actions_are_not_mapped_to_approvals(self) -> None:
        db_path = self.root / "manual.sqlite3"
        seed_custom_task(
            db_path,
            "T4",
            events=[{"n": 1, "kind": "user", "summary": "目标"}],
            audit=[
                {"rev": 1, "action": "pause", "detail": "人工暂停"},
                {"rev": 2, "action": "resume", "detail": "人工恢复"},
                {"rev": 3, "action": "pin", "actor": "actor:U7"},
            ],
        )
        service = TimelineService(str(db_path))
        audit = self.q(service, "T4", track="audit")
        self.assertEqual([item["action"] for item in audit["items"]], ["pause", "resume", "pin"])
        self.assertTrue(all(not item["isApproval"] for item in audit["items"]))
        approval = self.q(service, "T4", track="audit", filter_name="approval")
        self.assertEqual(approval["state"], STATE_FILTER_UNAVAILABLE)
        self.assertEqual(approval["notice"], FILTER_UNAVAILABLE_NOTICE)

    def test_explicit_approval_metadata_is_recognised(self) -> None:
        db_path = self.root / "approval-meta.sqlite3"
        seed_custom_task(
            db_path,
            "T5",
            events=[{"n": 1, "kind": "user", "summary": "目标"}],
            audit=[
                {
                    "rev": 1,
                    "action": "pin",
                    "approval_ref": "A1",
                    "approval_kind": "CORRECTION",
                },
                {"rev": 2, "action": "approve"},
            ],
        )
        service = TimelineService(str(db_path))
        approval = self.q(service, "T5", track="audit", filter_name="approval")
        self.assertEqual(approval["state"], "OK")
        self.assertEqual([item["ordinal"] for item in approval["items"]], [1, 2])
        self.assertTrue(all(item["isApproval"] for item in approval["items"]))
        self.assertEqual(approval["items"][0]["approval"]["approvalRef"], "A1")
        self.assertEqual(approval["items"][0]["approval"]["kind"], "CORRECTION")


class PaginationTests(TimelineQueryTestCase):
    def test_fixed_snapshot_hides_new_event_until_refresh(self) -> None:
        db_path = self.root / "pagination.sqlite3"
        scenario.seed_pagination_fixture(db_path, self.fixture)
        service = TimelineService(str(db_path))

        page1 = self.q(service, "F7", limit=2)
        self.assertEqual([item["ordinal"] for item in page1["items"]], [1, 4])
        snapshot1 = page1["snapshot"]["id"]
        cursor1 = page1["page"]["nextCursor"]
        self.assertTrue(cursor1)
        self.assertFalse(page1["hasNewerData"])

        engine.append_event(db_path, "F7", 15, "assistant", "后续补充事件")

        page2 = self.q(service, "F7", limit=2, cursor=cursor1)
        self.assertEqual([item["ordinal"] for item in page2["items"]], [6, 9])
        self.assertEqual(page2["snapshot"]["id"], snapshot1)
        self.assertTrue(page2["hasNewerData"])
        self.assertNotIn(15, [item["ordinal"] for item in page2["items"]])

        page3 = self.q(service, "F7", limit=2, cursor=page2["page"]["nextCursor"])
        self.assertEqual([item["ordinal"] for item in page3["items"]], [11, 14])
        self.assertEqual(page3["snapshot"]["id"], snapshot1)
        self.assertTrue(page3["hasNewerData"])
        self.assertIsNone(page3["page"]["nextCursor"], "fixed snapshot must end at 6 items")

        refreshed_pages = []
        page = self.q(service, "F7", limit=2)
        refreshed_pages.append([item["ordinal"] for item in page["items"]])
        while page["page"]["nextCursor"]:
            page = self.q(service, "F7", limit=2, cursor=page["page"]["nextCursor"])
            refreshed_pages.append([item["ordinal"] for item in page["items"]])
        self.assertEqual(refreshed_pages, [[1, 4], [6, 9], [11, 14], [15]])
        self.assertNotEqual(page["snapshot"]["id"], snapshot1)

    def test_cursor_is_bound_to_task_track_filter_limit_and_signature(self) -> None:
        db_path = self.golden_db()
        service = TimelineService(str(db_path))
        page1 = self.q(service, "F7", limit=2)
        cursor = page1["page"]["nextCursor"]
        self.assertTrue(cursor)

        self.assertTimelineError(
            "INVALID_CURSOR",
            400,
            lambda: self.q(service, "F8", viewer="actor:U8", limit=2, cursor=cursor),
        )
        self.assertTimelineError(
            "INVALID_CURSOR",
            400,
            lambda: self.q(service, "F7", filter_name="failed", limit=2, cursor=cursor),
        )
        self.assertTimelineError(
            "INVALID_CURSOR",
            400,
            lambda: self.q(service, "F7", track="audit", limit=2, cursor=cursor),
        )
        self.assertTimelineError(
            "INVALID_CURSOR",
            400,
            lambda: self.q(service, "F7", limit=3, cursor=cursor),
        )
        self.assertTimelineError(
            "INVALID_CURSOR",
            400,
            lambda: self.q(service, "F7", limit=2, cursor=cursor + "x"),
        )
        self.assertTimelineError(
            "INVALID_CURSOR",
            400,
            lambda: self.q(service, "F7", limit=2, cursor="not-a-cursor"),
        )
        # Another service instance has a different signing key.
        other_service = TimelineService(str(db_path))
        self.assertTimelineError(
            "INVALID_CURSOR",
            400,
            lambda: self.q(other_service, "F7", limit=2, cursor=cursor),
        )
        # The original cursor still works on its own binding.
        page2 = self.q(service, "F7", limit=2, cursor=cursor)
        self.assertEqual([item["ordinal"] for item in page2["items"]], [6, 9])

    def test_snapshot_expires_when_data_within_snapshot_changes(self) -> None:
        db_path = self.root / "expire.sqlite3"
        seed_custom_task(
            db_path,
            "T1",
            events=[
                {"n": 1, "kind": "user", "summary": "one"},
                {"n": 2, "kind": "user", "summary": "two"},
                {"n": 3, "kind": "user", "summary": "three"},
            ],
        )
        service = TimelineService(str(db_path))
        page1 = self.q(service, "T1", limit=2)
        cursor = page1["page"]["nextCursor"]
        self.assertTrue(cursor)

        connection = store.connect_rw(db_path)
        try:
            connection.execute("UPDATE events SET summary = 'tampered' WHERE n = 1")
            connection.commit()
        finally:
            connection.close()

        self.assertTimelineError(
            "SNAPSHOT_EXPIRED",
            410,
            lambda: self.q(service, "T1", limit=2, cursor=cursor),
        )

    def test_snapshot_expires_when_rows_are_deleted(self) -> None:
        db_path = self.root / "expire-delete.sqlite3"
        seed_custom_task(
            db_path,
            "T1",
            events=[
                {"n": 1, "kind": "user", "summary": "one"},
                {"n": 2, "kind": "user", "summary": "two"},
                {"n": 3, "kind": "user", "summary": "three"},
            ],
        )
        service = TimelineService(str(db_path))
        page1 = self.q(service, "T1", limit=2)
        cursor = page1["page"]["nextCursor"]
        connection = store.connect_rw(db_path)
        try:
            connection.execute("DELETE FROM events WHERE n = 1")
            connection.commit()
        finally:
            connection.close()
        self.assertTimelineError(
            "SNAPSHOT_EXPIRED",
            410,
            lambda: self.q(service, "T1", limit=2, cursor=cursor),
        )

    def test_snapshot_registry_eviction_expires_cursor(self) -> None:
        db_path = self.root / "evict.sqlite3"
        scenario.seed_golden_fixture(db_path, self.fixture)
        service = TimelineService(str(db_path), max_snapshots=1)
        cursor_f7 = self.q(service, "F7", limit=2)["page"]["nextCursor"]
        self.assertTrue(cursor_f7)
        self.q(service, "F8", viewer="actor:U8", limit=2)  # evicts F7 snapshot
        self.assertTimelineError(
            "SNAPSHOT_EXPIRED",
            410,
            lambda: self.q(service, "F7", limit=2, cursor=cursor_f7),
        )

    def test_audit_pagination_orders_rev_then_stable_row_locator(self) -> None:
        db_path = self.root / "audit-pages.sqlite3"
        seed_custom_task(
            db_path,
            "T1",
            events=[{"n": 1, "kind": "user", "summary": "目标"}],
            audit=[
                {"rev": 2, "action": "pause"},
                {"rev": 5, "action": "resume"},
                {"rev": 5, "action": "pin"},
                {"rev": 6, "action": "approve"},
            ],
        )
        service = TimelineService(str(db_path))
        page1 = self.q(service, "T1", track="audit", limit=2)
        self.assertEqual([item["ordinal"] for item in page1["items"]], [2, 5])
        locators1 = [item["rowLocator"] for item in page1["items"]]
        self.assertEqual(locators1, sorted(locators1))
        cursor1 = page1["page"]["nextCursor"]

        engine.append_audit(db_path, "T1", 7, "approve", detail="new approval")

        page2 = self.q(service, "T1", track="audit", limit=2, cursor=cursor1)
        self.assertEqual([item["ordinal"] for item in page2["items"]], [5, 6])
        self.assertEqual(page2["snapshot"]["id"], page1["snapshot"]["id"])
        self.assertTrue(page2["hasNewerData"])
        self.assertIsNone(page2["page"]["nextCursor"])
        self.assertEqual(
            [item["rowLocator"] for item in page2["items"]],
            [locators1[1] + 1, locators1[1] + 2],
        )

        refreshed = self.q(service, "T1", track="audit", limit=10)
        self.assertEqual(
            [item["ordinal"] for item in refreshed["items"]],
            [2, 5, 5, 6, 7],
        )
        self.assertTrue(refreshed["items"][-1]["isApproval"])

    def test_limit_validation_and_whitelisted_arguments(self) -> None:
        service = TimelineService(str(self.golden_db()))
        self.assertEqual(self.q(service, "F7", limit=1)["limit"], 1)
        self.assertEqual(self.q(service, "F7", limit=100)["limit"], 100)
        self.assertEqual(self.q(service, "F7")["limit"], DEFAULT_LIMIT)
        for bad_limit in (0, 101, -1, "5", True, None, 1.5):
            self.assertTimelineError(
                "INVALID_ARGUMENT",
                400,
                lambda bad_limit=bad_limit: self.q(service, "F7", limit=bad_limit),
            )
        self.assertTimelineError(
            "INVALID_ARGUMENT", 400, lambda: self.q(service, "F7", track="both")
        )
        self.assertTimelineError(
            "INVALID_ARGUMENT", 400, lambda: self.q(service, "F7", filter_name="all,approval")
        )
        self.assertTimelineError(
            "INVALID_ARGUMENT", 400, lambda: self.q(service, "")
        )
        self.assertTimelineError(
            "INVALID_ARGUMENT", 400, lambda: self.q(service, "   ")
        )
        self.assertTimelineError(
            "INVALID_ARGUMENT", 400, lambda: self.q(service, 123)  # type: ignore[arg-type]
        )


class OldDataTests(TimelineQueryTestCase):
    def test_empty_task_state_and_old_data_projection(self) -> None:
        db_path = self.root / "old.sqlite3"
        scenario.seed_old_data_fixture(db_path)
        service = TimelineService(str(db_path))

        empty = self.q(service, "F9")
        self.assertEqual(empty["state"], STATE_EMPTY)
        self.assertEqual(empty["items"], [])
        self.assertIsNone(empty["notice"])
        self.assertIsNone(empty["page"]["nextCursor"])
        empty_approval = self.q(service, "F9", track="audit", filter_name="approval")
        self.assertEqual(empty_approval["state"], STATE_EMPTY)

        old = self.q(service, "F10")
        self.assertEqual([item["ordinal"] for item in old["items"]], [1, 5, 7, 9])
        by_ordinal = {item["ordinal"]: item for item in old["items"]}
        self.assertEqual(by_ordinal[1]["displayTime"], None)
        self.assertEqual(by_ordinal[1]["timeBasis"], "unknown")
        self.assertEqual(by_ordinal[5]["displayTime"], "+0ms")
        self.assertEqual(by_ordinal[5]["timeBasis"], "relative")
        self.assertIsNone(by_ordinal[5]["tool"])
        self.assertEqual(
            by_ordinal[5]["evidenceRef"],
            "evidence://legacy/old-data#call-5",
        )
        self.assertEqual(by_ordinal[7]["displayTime"], "+1500ms")
        self.assertEqual(by_ordinal[7]["timeBasis"], "relative")
        self.assertIsNone(by_ordinal[7]["outcome"])
        self.assertEqual(by_ordinal[9]["displayTime"], None)
        self.assertEqual(by_ordinal[9]["timeBasis"], "unknown")
        self.assertEqual(by_ordinal[9]["kind"], "legacy_sync")
        self.assertEqual(
            old["callAssociations"],
            [{"callRef": 5, "resultRef": 7, "status": "returned"}],
        )
        self.assertEqual(old["orphanResultCount"], 0)
        self.assertEqual(old["pendingCallCount"], 0)

        audit = self.q(service, "F10", track="audit")
        self.assertEqual([item["ordinal"] for item in audit["items"]], [1, 2])
        self.assertTrue(
            all(item["timeBasis"] == "unknown" and item["displayTime"] is None for item in audit["items"])
        )
        self.assertTrue(all(not item["isApproval"] for item in audit["items"]))

        # F11 carries legacy pending call and orphan result data.
        legacy_calls = self.q(service, "F11")
        self.assertEqual([item["ordinal"] for item in legacy_calls["items"]], [1, 2])
        self.assertEqual(legacy_calls["callAssociations"], [])
        self.assertEqual(legacy_calls["orphanResultCount"], 1)
        self.assertEqual(legacy_calls["pendingCallCount"], 1)
        legacy_by_ordinal = {
            item["ordinal"]: item for item in legacy_calls["items"]
        }
        self.assertEqual(
            legacy_by_ordinal[1]["association"],
            {"role": "call", "callRef": 1, "resultRef": None, "status": "pending"},
        )
        self.assertEqual(
            legacy_by_ordinal[2]["association"],
            {"role": "result", "callRef": 99, "attached": False, "status": "orphan"},
        )

    def test_invalid_or_partial_timestamps_stay_unknown(self) -> None:
        db_path = self.root / "timestamps.sqlite3"
        seed_custom_task(
            db_path,
            "T1",
            events=[
                {"n": 1, "kind": "user", "summary": "naive date", "occurred_at": "2026-12-23"},
                {"n": 2, "kind": "user", "summary": "garbage", "occurred_at": "not-a-time"},
                {
                    "n": 3,
                    "kind": "user",
                    "summary": "trusted utc",
                    "occurred_at": "2026-12-23T03:00:00Z",
                },
                {"n": 4, "kind": "user", "summary": "relative", "dt_ms": 250},
            ],
            audit=[
                {"rev": 1, "action": "pause", "stamp": "2026-12-23"},
                {"rev": 2, "action": "pause", "stamp": "2026-12-23T03:00:00Z"},
            ],
        )
        service = TimelineService(str(db_path))
        execution = self.q(service, "T1")
        by_ordinal = {item["ordinal"]: item for item in execution["items"]}
        self.assertIsNone(by_ordinal[1]["displayTime"])
        self.assertEqual(by_ordinal[1]["timeBasis"], "unknown")
        self.assertIsNone(by_ordinal[2]["displayTime"])
        self.assertEqual(by_ordinal[2]["timeBasis"], "unknown")
        self.assertEqual(by_ordinal[3]["displayTime"], "2026-12-23T03:00:00Z")
        self.assertEqual(by_ordinal[3]["timeBasis"], "absolute")
        self.assertEqual(by_ordinal[4]["displayTime"], "+250ms")
        self.assertEqual(by_ordinal[4]["timeBasis"], "relative")

        audit = self.q(service, "T1", track="audit")
        self.assertIsNone(audit["items"][0]["displayTime"])
        self.assertEqual(audit["items"][0]["timeBasis"], "unknown")
        self.assertEqual(audit["items"][1]["displayTime"], "2026-12-23T03:00:00Z")
        self.assertEqual(audit["items"][1]["timeBasis"], "absolute")


class ReadOnlyTests(TimelineQueryTestCase):
    def test_queries_leave_rows_schema_and_file_unchanged(self) -> None:
        db_path = self.golden_db()
        before = fingerprints(db_path)
        service = TimelineService(str(db_path))
        page = self.q(service, "F7", limit=2)
        while page["page"]["nextCursor"]:
            page = self.q(service, "F7", limit=2, cursor=page["page"]["nextCursor"])
        self.q(service, "F7", filter_name="failed")
        self.q(service, "F7", track="audit", filter_name="approval")
        self.q(service, "F7", track="audit", limit=1)
        self.q(service, "F8", viewer="actor:U8")
        for _ in range(3):
            self.q(service, "F7")
        after = fingerprints(db_path)
        self.assertEqual(before["businessDigest"], after["businessDigest"])
        self.assertEqual(before["schemaDigest"], after["schemaDigest"])
        self.assertEqual(before["fileSha256"], after["fileSha256"])

    def test_read_only_connection_rejects_dml_and_ddl(self) -> None:
        db_path = self.golden_db()
        before = fingerprints(db_path)
        connection = store.connect_ro(db_path)
        try:
            statements = (
                "INSERT INTO tasks (task_id, project_id, owner, title) VALUES ('X','P9','actor:U7','x')",
                "UPDATE events SET summary = 'x' WHERE task_id = 'F7'",
                "DELETE FROM audit_rows WHERE task_id = 'F7'",
                "CREATE TABLE IF NOT EXISTS injected (id INTEGER)",
                "DROP TABLE events",
                "ALTER TABLE events ADD COLUMN injected TEXT",
            )
            for statement in statements:
                with self.subTest(statement=statement.split()[0]):
                    with self.assertRaises(sqlite3.DatabaseError):
                        connection.execute(statement)
                    connection.rollback()
        finally:
            connection.close()
        after = fingerprints(db_path)
        self.assertEqual(before["businessDigest"], after["businessDigest"])
        self.assertEqual(before["schemaDigest"], after["schemaDigest"])
        self.assertEqual(before["fileSha256"], after["fileSha256"])

    def test_read_only_product_modules_do_not_import_the_writer(self) -> None:
        for relative in ("ac/timeline_query.py", "platform_app.py"):
            tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
            imported: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    imported.append(module)
                    imported.extend(
                        f"{module}.{alias.name}" if module else alias.name
                        for alias in node.names
                    )
            self.assertNotIn(
                "ac.engine",
                imported,
                f"{relative} must not import the protected writer",
            )
            self.assertNotIn("engine", imported, f"{relative} must not import engine")
            self.assertNotIn(
                "ac.engine.EngineError",
                imported,
                f"{relative} must not import engine symbols",
            )


if __name__ == "__main__":
    unittest.main()
