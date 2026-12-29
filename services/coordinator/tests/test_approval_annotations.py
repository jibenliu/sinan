"""Stage 15A (5B v0): structured A3 annotations persistence/visibility."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from services.coordinator import service as service_module
from services.coordinator.api import CoordinatorApp
from services.coordinator.approval_annotations import (
    InvalidApprovalAnnotation,
    canonical_annotation_json,
    normalize_approval_annotations,
    stored_annotations,
)
from services.coordinator.audit_export import (
    SCHEMA as AUDIT_SCHEMA,
    export_audit_bundle,
    verify_bundle_digest,
)
from services.coordinator.service import (
    SequenceIdGenerator,
    TaskService,
    _digest,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    correction_bound_facts,
    create_task,
    hold_for_decision,
    make_service,
)
from services.coordinator.tests.test_workspace_preview import make_preview


_OMIT = object()
EXPIRES = "2026-12-22T09:30:00Z"
BODY_MARKER = "ANNOTATION_BODY_MARKER_5B"


def annotation(**overrides):
    item = {
        "path": "web/index.html",
        "side": "new",
        "line": 12,
        "body": "Keep the footer wording consistent.",
    }
    item.update(overrides)
    return item


def preview_file(
    path,
    status,
    diff=None,
    *,
    additions=0,
    deletions=0,
    binary=False,
    truncated=None,
):
    item = {
        "path": path,
        "status": status,
        "additions": additions,
        "deletions": deletions,
        "binary": binary,
        "protected": False,
        "outsideAllow": False,
    }
    if diff is not None:
        item["diff"] = diff
    if truncated is not None:
        item["truncated"] = truncated
    return item


class AnnotationNormalizationTests(unittest.TestCase):
    def test_normalizes_defaults_and_text(self):
        result = normalize_approval_annotations(
            [
                {
                    "path": "  web/index.html  ",
                    "side": "new",
                    "line": 12,
                    "hunk": " @@ -10,3 +10,4 @@ ",
                    "body": "  First\r\nline\x00\x07 and tab\there  ",
                }
            ]
        )
        self.assertEqual(
            result,
            [
                {
                    "path": "web/index.html",
                    "side": "new",
                    "line": 12,
                    "endLine": 12,
                    "hunk": "@@ -10,3 +10,4 @@",
                    "body": "First\nline and tab\there",
                    "previewDigest": None,
                }
            ],
        )
        self.assertEqual(
            normalize_approval_annotations([]), []
        )
        self.assertEqual(
            normalize_approval_annotations(None), []
        )
        # endLine explicit, hunk null/blank -> None, previewDigest null.
        result = normalize_approval_annotations(
            [
                annotation(
                    endLine=14,
                    hunk=None,
                    previewDigest=None,
                )
            ]
        )
        self.assertEqual(result[0]["endLine"], 14)
        self.assertIsNone(result[0]["hunk"])
        self.assertIsNone(result[0]["previewDigest"])

    def test_limits_and_shape_rejections(self):
        with self.assertRaises(InvalidApprovalAnnotation):
            normalize_approval_annotations("not-an-array")
        with self.assertRaises(InvalidApprovalAnnotation):
            normalize_approval_annotations([annotation()] * 21)
        normalize_approval_annotations([annotation()] * 20)
        # body exactly 500 accepted, 501 rejected (after normalization).
        normalize_approval_annotations([annotation(body="x" * 500)])
        with self.assertRaises(InvalidApprovalAnnotation):
            normalize_approval_annotations([annotation(body="x" * 501)])
        for bad in (
            annotation(body="   "),
            annotation(body=None),
            annotation(body=5),
            annotation(extra=1),
            annotation(side="both"),
            annotation(side="NEW"),
            annotation(line=0),
            annotation(line=True),
            annotation(line="12"),
            annotation(line=1_000_001),
            annotation(line=12, endLine=11),
            annotation(line=12, endLine=None),
            annotation(line=12, endLine=1_000_001),
            annotation(hunk="h" * 513),
            annotation(hunk=5),
            annotation(path=""),
            annotation(path="/abs/path"),
            annotation(path="../escape"),
            annotation(path="a/../b"),
            annotation(path="a//b"),
            annotation(path="a\\b"),
            annotation(path="a\x00b"),
            annotation(path="p" * 513),
            annotation(previewDigest="not-a-digest"),
            annotation(previewDigest="sha256:" + "A" * 64),
            annotation(previewDigest=5),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidApprovalAnnotation):
                    normalize_approval_annotations([bad])

    def test_canonical_size_bound_counts_utf8_bytes(self):
        entries = [
            annotation(body="注" * 500, line=index + 1)
            for index in range(20)
        ]
        with self.assertRaises(InvalidApprovalAnnotation) as cm:
            normalize_approval_annotations(entries)
        self.assertIn("16384", str(cm.exception))
        compact = [annotation(body="x" * 20, line=index + 1) for index in range(20)]
        normalized = normalize_approval_annotations(compact)
        self.assertLessEqual(
            len(canonical_annotation_json(normalized).encode("utf-8")),
            16384,
        )

    def test_stored_annotations_is_defensive(self):
        self.assertEqual(stored_annotations(None), [])
        self.assertEqual(stored_annotations(""), [])
        self.assertEqual(stored_annotations("not-json"), [])
        self.assertEqual(stored_annotations("{}"), [])
        # Lone-surrogate stored rows (corrupt legacy/DB text) read as [].
        self.assertEqual(
            stored_annotations(json.dumps([annotation(body="\ud800")])),
            [],
        )
        normalized = normalize_approval_annotations([annotation()])
        self.assertEqual(
            stored_annotations(canonical_annotation_json(normalized)),
            normalized,
        )

    def test_lone_surrogates_are_rejected_as_validation_errors(self):
        """JSON \\ud800 escapes must not escape as 500 UnicodeEncodeError."""
        for field in ("body", "path", "hunk"):
            with self.subTest(field=field):
                bad = annotation(**{field: "\ud800"})
                with self.assertRaises(InvalidApprovalAnnotation) as cm:
                    normalize_approval_annotations([bad])
                self.assertIn("valid UTF-8", str(cm.exception))
                self.assertEqual(
                    stored_annotations(json.dumps([bad])),
                    [],
                )


class ApprovalAnnotationApiTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.app = CoordinatorApp(self.service)

    def _open_a1(self, key, *, required=1, preview=None):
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
        bound_facts = correction_bound_facts(
            run_id,
            task_id=created.task_id,
            expires_at=EXPIRES,
        )
        if preview is not None:
            bound_facts["preview"] = preview
        approval = self.service.open_approval(
            run_id=run_id,
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=bound_facts,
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

    def _preview(
        self,
        files,
        *,
        truncated=False,
        file_count=None,
        with_digest=True,
    ):
        return make_preview(
            workspace_rev="W0",
            with_digest=with_digest,
            files=files,
            fileCount=len(files) if file_count is None else file_count,
            truncated=truncated,
        )

    def _post(
        self,
        approval,
        *,
        actor="actor:U8",
        key="decision",
        choice="CORRECT",
        task_rev=5,
        approval_rev=1,
        annotations=_OMIT,
    ):
        payload = {
            "choice": choice,
            "expectedTaskRev": str(task_rev),
            "expectedApprovalRev": str(approval_rev),
            "boundDigest": approval["boundDigest"],
        }
        if annotations is not _OMIT:
            payload["annotations"] = annotations
        return self.app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {"X-Actor": actor, "Idempotency-Key": key},
            json.dumps(payload).encode(),
        )

    def _decision_rows(self, approval_id):
        return self.store.query_all(
            "SELECT * FROM approval_decisions WHERE approval_id = ? "
            "ORDER BY decision_seq",
            (approval_id,),
        )

    def test_annotations_persist_in_all_views_and_storage(self):
        created, _run, approval = self._open_a1("ann-views")
        submitted = [
            annotation(
                path="web/index.html",
                side="new",
                line=12,
                endLine=14,
                hunk="@@ -10,3 +10,4 @@",
                body=f"  {BODY_MARKER}\r\nline two  ",
            ),
            annotation(
                path="src/app.js",
                side="old",
                line=3,
                body="Old-side note.",
                hunk=None,
            ),
        ]
        status, response = self._post(
            approval,
            key="ann-views-decision",
            annotations=submitted,
        )
        self.assertEqual(status, 200, response)
        # A3 response shape is unchanged (no annotations field).
        self.assertNotIn("annotations", response)

        stored_first = {
            "path": "web/index.html",
            "side": "new",
            "line": 12,
            "endLine": 14,
            "hunk": "@@ -10,3 +10,4 @@",
            "body": f"{BODY_MARKER}\nline two",
            "previewDigest": None,
        }
        stored_second = {
            "path": "src/app.js",
            "side": "old",
            "line": 3,
            "endLine": 3,
            "hunk": None,
            "body": "Old-side note.",
            "previewDigest": None,
        }
        # Stage 18B: view entries add confirmed actor + 1..N seq; stored JSON
        # keeps exactly the seven contract fields.
        expected_first = {**stored_first, "actor": "actor:U8", "seq": 1}
        expected_second = {**stored_second, "actor": "actor:U8", "seq": 2}
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["decisions"][0]["annotations"], [expected_first, expected_second])
        self.assertEqual(view["decisions"][0]["actor"], "actor:U8")
        task_view = self.service.get_task(created.task_id)
        self.assertEqual(
            task_view["approvals"][0]["decisions"][0]["annotations"],
            [expected_first, expected_second],
        )
        status, http_view = self.app.handle(
            "GET",
            f"/v1/approvals/{approval['approvalId']}",
            {"X-Actor": "actor:U8"},
            b"",
        )
        self.assertEqual(status, 200, http_view)
        self.assertEqual(
            http_view["decisions"][0]["annotations"],
            [expected_first, expected_second],
        )
        status, http_task = self.app.handle(
            "GET",
            f"/v1/tasks/{created.task_id}",
            {"X-Actor": "actor:U7"},
            b"",
        )
        self.assertEqual(status, 200, http_task)
        self.assertEqual(
            http_task["approvals"][0]["decisions"][0]["annotations"],
            [expected_first, expected_second],
        )
        row = self._decision_rows(approval["approvalId"])[0]
        stored = json.loads(row["annotations_json"])
        self.assertEqual(
            stored,
            [stored_first, stored_second],
        )
        self.assertEqual(
            [set(entry) for entry in stored],
            [
                {
                    "path",
                    "side",
                    "line",
                    "endLine",
                    "hunk",
                    "body",
                    "previewDigest",
                }
            ]
            * 2,
        )

    def test_invalid_annotations_are_422_without_writes(self):
        created, _run, approval = self._open_a1("ann-invalid")
        too_many = [annotation(line=index + 1) for index in range(21)]
        big_cjk = [annotation(body="注" * 500, line=index + 1) for index in range(20)]
        surrogate_unknown = annotation()
        surrogate_unknown["\ud800"] = 1
        invalid_payloads = [
            "not-an-array",
            too_many,
            [annotation(unknown=1)],
            [annotation(body="   ")],
            [annotation(body="x" * 501)],
            [annotation(side="both")],
            [annotation(line=0)],
            [annotation(line=True)],
            [annotation(line=12, endLine=11)],
            [annotation(line=12, endLine=None)],
            [annotation(hunk="h" * 513)],
            [annotation(path="/abs/path")],
            [annotation(path="../escape")],
            [annotation(path="a\\b")],
            [annotation(path="a\x00b")],
            [annotation(previewDigest="not-a-digest")],
            [annotation(previewDigest="sha256:" + "0" * 64)],  # no preview
            [annotation(body="\ud800")],
            [annotation(path="\ud800")],
            [annotation(hunk="\ud800")],
            [surrogate_unknown],
            big_cjk,
        ]
        for index, bad in enumerate(invalid_payloads):
            with self.subTest(index=index):
                status, body = self._post(
                    approval,
                    key=f"invalid-{index}",
                    annotations=bad,
                )
                self.assertEqual(status, 422, body)
                self.assertEqual(body["code"], "VALIDATION_ERROR")
                self.assertNotIn("details", body)
                # Error messages must remain UTF-8 encodable (no lone
                # surrogate echo from unknown field names).
                body["message"].encode("utf-8")
        self.assertEqual(self.service.get_approval(approval["approvalId"])["decisions"], [])
        self.assertEqual(self._decision_rows(approval["approvalId"]), [])
        self.assertEqual(
            self.store.query_one(
                "SELECT count(*) AS n FROM idempotency_keys "
                "WHERE scope = 'A3:decision'"
            )["n"],
            0,
        )
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        # The approval is still decidable, and no invalid request poisoned it.
        status, ok = self._post(
            approval,
            key="after-invalid",
            annotations=[annotation()],
        )
        self.assertEqual(status, 200, ok)

    def test_corrupted_stored_surrogate_annotations_read_as_empty(self):
        created, _run, approval = self._open_a1("ann-stored-surrogate")
        status, body = self._post(
            approval,
            key="ann-stored-surrogate-key",
            annotations=[annotation()],
        )
        self.assertEqual(status, 200, body)
        # Simulate a corrupt/hand-edited row containing a lone surrogate.
        raw = json.dumps([annotation(body="\ud800")])
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE approval_decisions SET annotations_json = ? "
                "WHERE approval_id = ?",
                (raw, approval["approvalId"]),
            )
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])[
                "decisions"
            ][0]["annotations"],
            [],
        )
        self.assertEqual(
            self.service.get_task(created.task_id)["approvals"][0][
                "decisions"
            ][0]["annotations"],
            [],
        )

    def test_preview_digest_binding(self):
        preview = make_preview(workspace_rev="W0")
        digest = preview["previewDigest"]
        created, _run, approval = self._open_a1("ann-preview", preview=preview)
        # Matching previewDigest passes and is stored.
        status, body = self._post(
            approval,
            key="ann-preview-match",
            annotations=[
                annotation(
                    line=1,
                    hunk="@@ -1 +1 @@",
                    previewDigest=digest,
                )
            ],
        )
        self.assertEqual(status, 200, body)
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(
            view["decisions"][0]["annotations"][0]["previewDigest"],
            digest,
        )
        # Omitted previewDigest skips digest binding validation, but the
        # Stage 18 preview anchor membership check still applies.
        created2, _run2, approval2 = self._open_a1("ann-preview-omit", preview=preview)
        status, body = self._post(
            approval2,
            key="ann-preview-omit-key",
            annotations=[annotation(line=1)],
        )
        self.assertEqual(status, 200, body)
        self.assertIsNone(
            self.service.get_approval(approval2["approvalId"])[
                "decisions"
            ][0]["annotations"][0]["previewDigest"]
        )
        # Mismatched digest fails closed, no decision written.
        created3, _run3, approval3 = self._open_a1("ann-preview-mismatch", preview=preview)
        wrong = "sha256:" + "0" * 64
        status, body = self._post(
            approval3,
            key="ann-preview-mismatch-key",
            annotations=[annotation(line=1, previewDigest=wrong)],
        )
        self.assertEqual(status, 422, body)
        self.assertEqual(body["code"], "VALIDATION_ERROR")
        self.assertEqual(self.service.get_approval(approval3["approvalId"])["decisions"], [])
        # Supplied digest with no preview on the approval fails closed too.
        created4, _run4, approval4 = self._open_a1("ann-preview-none")
        status, body = self._post(
            approval4,
            key="ann-preview-none-key",
            annotations=[annotation(previewDigest=wrong)],
        )
        self.assertEqual(status, 422, body)
        self.assertEqual(body["code"], "VALIDATION_ERROR")
        self.assertEqual(self.service.get_approval(approval4["approvalId"])["decisions"], [])

    def test_preview_anchor_membership_happy_path_and_view_actor_seq(self):
        modified = preview_file(
            "src/app.js",
            "MODIFIED",
            (
                "@@ -10,3 +10,4 @@ function demo() {\n"
                " context line\n"
                "-removed line\n"
                "+added one\n"
                "+added two\n"
                " context end\n"
            ),
            additions=2,
            deletions=1,
        )
        added = preview_file(
            "docs/new.md",
            "ADDED",
            "@@ -0,0 +1,2 @@\n+one\n+two\n",
            additions=2,
        )
        deleted = preview_file(
            "docs/old.md",
            "DELETED",
            "@@ -1,2 +0,0 @@\n-one\n-two\n",
            deletions=2,
        )
        preview = self._preview([modified, added, deleted])
        digest = preview["previewDigest"]
        created, _run, approval = self._open_a1(
            "ann-preview-anchors", preview=preview
        )
        submitted = [
            annotation(
                path="src/app.js",
                side="new",
                line=11,
                endLine=12,
                hunk="@@ -10,3 +10,4 @@",
                body="new-side added range",
                previewDigest=digest,
            ),
            annotation(
                path="src/app.js",
                side="old",
                line=11,
                hunk="@@ -10,3 +10,4 @@ function demo() {",
                body="old-side removed line",
            ),
            annotation(
                path="src/app.js",
                side="new",
                line=13,
                hunk="@@ -10,3 +10,4 @@",
                body="new-side context line",
            ),
            annotation(
                path="docs/new.md",
                side="new",
                line=1,
                endLine=2,
                hunk="@@ -0,0 +1,2 @@",
                body="added file lines",
            ),
            annotation(
                path="docs/old.md",
                side="old",
                line=1,
                endLine=2,
                hunk="@@ -1,2 +0,0 @@",
                body="deleted file lines",
            ),
        ]
        status, body = self._post(
            approval,
            key="ann-preview-anchors-key",
            annotations=submitted,
        )
        self.assertEqual(status, 200, body)
        view = self.service.get_approval(approval["approvalId"])
        annotations = view["decisions"][0]["annotations"]
        self.assertEqual(len(annotations), 5)
        self.assertEqual(
            [entry["seq"] for entry in annotations], [1, 2, 3, 4, 5]
        )
        self.assertEqual(
            [entry["actor"] for entry in annotations],
            ["actor:U8"] * 5,
        )
        self.assertEqual(
            [entry["body"] for entry in annotations],
            [item["body"] for item in submitted],
        )
        self.assertEqual(annotations[0]["previewDigest"], digest)
        for entry in annotations:
            self.assertEqual(
                set(entry),
                {
                    "path",
                    "side",
                    "line",
                    "endLine",
                    "hunk",
                    "body",
                    "previewDigest",
                    "actor",
                    "seq",
                },
            )
        # Per-annotation actor/seq are a view-only projection: the stored JSON
        # (and therefore the idempotency digest) keeps exactly seven fields.
        row = self._decision_rows(approval["approvalId"])[0]
        stored = json.loads(row["annotations_json"])
        self.assertEqual(len(stored), 5)
        for entry in stored:
            self.assertEqual(
                set(entry),
                {
                    "path",
                    "side",
                    "line",
                    "endLine",
                    "hunk",
                    "body",
                    "previewDigest",
                },
            )
            self.assertNotIn("actor", entry)
            self.assertNotIn("seq", entry)
        task_view = self.service.get_task(created.task_id)
        self.assertEqual(
            task_view["approvals"][0]["decisions"][0]["annotations"],
            annotations,
        )

    def test_preview_anchor_failures_are_422_without_writes(self):
        two_hunk = (
            "@@ -10,2 +10,2 @@\n"
            " line ten\n"
            "-old eleven\n"
            "+new eleven\n"
            "@@ -30,2 +30,2 @@\n"
            " line thirty\n"
            "-old thirtyone\n"
            "+new thirtyone\n"
        )
        expand = "@@ -10,2 +10,3 @@\n ctx\n-old\n+new a\n+new b\n"
        preview = self._preview(
            [
                preview_file(
                    "src/two.js", "MODIFIED", two_hunk,
                    additions=2, deletions=2,
                ),
                preview_file(
                    "src/expand.js", "MODIFIED", expand,
                    additions=2, deletions=1,
                ),
                preview_file(
                    "docs/added.md", "ADDED",
                    "@@ -0,0 +1,2 @@\n+one\n+two\n",
                    additions=2,
                ),
                preview_file(
                    "docs/deleted.md", "DELETED",
                    "@@ -1,2 +0,0 @@\n-one\n-two\n",
                    deletions=2,
                ),
                preview_file("assets/pic.png", "MODIFIED", binary=True),
                preview_file(
                    "src/trunc.js", "MODIFIED",
                    "@@ -1 +1 @@\n-old\n+new\n",
                    truncated=True,
                ),
                preview_file("src/nodiff.js", "MODIFIED"),
                preview_file(
                    "src/malformed.js", "MODIFIED", "this is not a diff"
                ),
            ]
        )
        created, _run, approval = self._open_a1(
            "ann-preview-bad", preview=preview
        )
        invalid_cases = [
            (
                annotation(path="src/missing.js", side="new", line=10),
                "path",
            ),
            (
                annotation(path="src/expand.js", side="old", line=12),
                "line/endLine",
            ),
            (
                annotation(
                    path="src/two.js", side="new", line=10, endLine=12
                ),
                "line/endLine",
            ),
            (
                annotation(
                    path="src/two.js", side="old", line=11, endLine=30
                ),
                "line/endLine",
            ),
            (
                annotation(
                    path="src/two.js",
                    side="new",
                    line=10,
                    hunk="@@ -10,2 +99,2 @@",
                ),
                "hunk",
            ),
            (
                annotation(path="docs/added.md", side="old", line=1),
                "ADDED",
            ),
            (
                annotation(path="docs/deleted.md", side="new", line=1),
                "DELETED",
            ),
            (
                annotation(path="assets/pic.png", side="new", line=1),
                "binary",
            ),
            (
                annotation(path="src/trunc.js", side="new", line=1),
                "truncated",
            ),
            (
                annotation(path="src/nodiff.js", side="new", line=1),
                "no diff",
            ),
            (
                annotation(path="src/malformed.js", side="new", line=1),
                "malformed",
            ),
        ]
        for index, (bad, expected_message) in enumerate(invalid_cases):
            with self.subTest(index=index, expected=expected_message):
                status, body = self._post(
                    approval,
                    key=f"ann-preview-bad-{index}",
                    annotations=[bad],
                )
                self.assertEqual(status, 422, body)
                self.assertEqual(body["code"], "VALIDATION_ERROR")
                self.assertIn(expected_message, body["message"])
                self.assertNotIn("details", body)
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])["decisions"],
            [],
        )
        self.assertEqual(self._decision_rows(approval["approvalId"]), [])
        self.assertEqual(
            self.store.query_one(
                "SELECT count(*) AS n FROM idempotency_keys "
                "WHERE scope = 'A3:decision'"
            )["n"],
            0,
        )
        self.assertEqual(
            self.service.get_task(created.task_id)["phase"],
            "WAITING_DECISION",
        )
        # A real anchor in the same preview still succeeds afterwards.
        status, ok = self._post(
            approval,
            key="ann-preview-bad-then-good",
            annotations=[
                annotation(
                    path="src/two.js",
                    side="new",
                    line=10,
                    endLine=11,
                    hunk="@@ -10,2 +10,2 @@",
                )
            ],
        )
        self.assertEqual(status, 200, ok)
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])[
                "decisions"
            ][0]["annotations"][0]["seq"],
            1,
        )

    def test_preview_truncated_top_level_and_missing_digest_membership(self):
        preview = self._preview(
            [
                preview_file(
                    "src/trunc-preview.js", "MODIFIED",
                    "@@ -1 +1 @@\n-old\n+new\n",
                )
            ],
            truncated=True,
            file_count=2,
        )
        _created, _run, approval = self._open_a1(
            "ann-preview-top-truncated", preview=preview
        )
        status, body = self._post(
            approval,
            key="ann-preview-top-truncated-key",
            annotations=[annotation(path="src/trunc-preview.js", line=1)],
        )
        self.assertEqual(status, 422, body)
        self.assertEqual(body["code"], "VALIDATION_ERROR")
        self.assertIn("preview is truncated", body["message"])
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])["decisions"],
            [],
        )

        # A preview without previewDigest (legacy A1 optional digest) still
        # gets anchor membership validation when present.
        no_digest = self._preview(
            [
                preview_file(
                    "src/a.js", "MODIFIED",
                    "@@ -1 +1 @@\n-old\n+new\n",
                )
            ],
            with_digest=False,
        )
        self.assertNotIn("previewDigest", no_digest)
        _c2, _r2, approval2 = self._open_a1(
            "ann-preview-no-digest", preview=no_digest
        )
        status, ok = self._post(
            approval2,
            key="ann-preview-no-digest-ok",
            annotations=[
                annotation(path="src/a.js", side="new", line=1)
            ],
        )
        self.assertEqual(status, 200, ok)
        _c3, _r3, approval3 = self._open_a1(
            "ann-preview-no-digest-bad", preview=no_digest
        )
        status, bad = self._post(
            approval3,
            key="ann-preview-no-digest-bad-key",
            annotations=[
                annotation(path="src/a.js", side="new", line=2)
            ],
        )
        self.assertEqual(status, 422, bad)
        self.assertEqual(bad["code"], "VALIDATION_ERROR")
        self.assertEqual(
            self.service.get_approval(approval3["approvalId"])["decisions"],
            [],
        )

    def test_idempotency_and_pre_5b_digest_compatibility(self):
        created, _run, approval = self._open_a1("ann-idem")
        pre_5b_digest = _digest(
            {
                "approvalId": approval["approvalId"],
                "choice": "CORRECT",
                "expectedTaskRev": 5,
                "expectedApprovalRev": 1,
                "boundDigest": approval["boundDigest"],
                "reason": None,
                "actor": "actor:U8",
            }
        )
        # Golden pre-5B A3 digest (approval-1 / task-1 / standard helpers).
        self.assertEqual(
            pre_5b_digest,
            "sha256:2faf22f8c51838ce535fccfaec3ec852ccc4bc55bfd44256c073186d1a63a247",
        )
        status, first = self._post(approval, key="no-ann-key")
        self.assertEqual(status, 200, first)
        stored = self.store.query_one(
            "SELECT request_digest FROM idempotency_keys "
            "WHERE scope = 'A3:decision' AND idempotency_key = ?",
            ("no-ann-key",),
        )
        self.assertEqual(stored["request_digest"], pre_5b_digest)
        # Omitted / [] / null are equivalent and replay under the same key.
        for annotations in ([], None):
            status, replay = self._post(
                approval,
                key="no-ann-key",
                annotations=annotations,
            )
            self.assertEqual(status, 200, replay)
            self.assertEqual(replay["decisionId"], first["decisionId"])
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])["decisions"][0]["annotations"],
            [],
        )

        # Non-empty annotations participate in the digest and replay after
        # normalization; changed annotations with the same key -> KEY_REUSED.
        created2, _run2, approval2 = self._open_a1("ann-idem-two")
        submitted = [annotation(body="  first\r\nnote  ", line=12)]
        status, first2 = self._post(
            approval2,
            key="ann-key",
            annotations=submitted,
        )
        self.assertEqual(status, 200, first2)
        status, replay2 = self._post(
            approval2,
            key="ann-key",
            annotations=[annotation(body="first\nnote", line=12)],
        )
        self.assertEqual(status, 200, replay2)
        self.assertEqual(replay2["decisionId"], first2["decisionId"])
        self.assertEqual(
            self.service.get_approval(approval2["approvalId"])["decisions"][0]["annotations"][0]["body"],
            "first\nnote",
        )
        status, conflict = self._post(
            approval2,
            key="ann-key",
            annotations=[annotation(body="changed", line=12)],
        )
        self.assertEqual(status, 409, conflict)
        self.assertEqual(conflict["code"], "KEY_REUSED")
        self.assertEqual(
            len(self.service.get_approval(approval2["approvalId"])["decisions"]),
            1,
        )
        # The non-empty digest differs from the pre-5B/no-annotation digest.
        stored2 = self.store.query_one(
            "SELECT request_digest FROM idempotency_keys "
            "WHERE scope = 'A3:decision' AND idempotency_key = ?",
            ("ann-key",),
        )
        self.assertNotEqual(stored2["request_digest"], pre_5b_digest)

    def test_second_approver_sees_first_annotations_and_audit(self):
        created, _run, approval = self._open_a1("ann-quorum", required=2)
        first_ann = [
            annotation(
                path="web/index.html",
                side="new",
                line=12,
                endLine=14,
                body=f"{BODY_MARKER} first approver",
            )
        ]
        status, partial = self._post(
            approval,
            actor="actor:U8",
            key="ann-quorum-first",
            annotations=first_ann,
        )
        self.assertEqual(status, 200, partial)
        self.assertEqual(partial["approvalState"], "PENDING")
        # Second approver (not the first) reads the partial PENDING approval.
        status, second_view = self.app.handle(
            "GET",
            f"/v1/approvals/{approval['approvalId']}",
            {"X-Actor": "actor:U9"},
            b"",
        )
        self.assertEqual(status, 200, second_view)
        self.assertEqual(second_view["decisionCount"], 1)
        self.assertEqual(second_view["decisions"][0]["actor"], "actor:U8")
        self.assertEqual(
            second_view["decisions"][0]["annotations"][0]["body"],
            f"{BODY_MARKER} first approver",
        )
        # Task approvals / Q1 agrees.
        status, task_http = self.app.handle(
            "GET",
            f"/v1/tasks/{created.task_id}",
            {"X-Actor": "actor:U9"},
            b"",
        )
        self.assertEqual(status, 200, task_http)
        self.assertEqual(
            task_http["approvals"][0]["decisions"][0]["annotations"][0]["body"],
            f"{BODY_MARKER} first approver",
        )
        # Second approver records a final decision with own annotations.
        status, final = self._post(
            approval,
            actor="actor:U9",
            key="ann-quorum-second",
            approval_rev=2,
            annotations=[annotation(body="second approver note", path="src/app.js", line=3)],
        )
        self.assertEqual(status, 200, final)
        self.assertEqual(final["approvalState"], "DECIDED")
        final_view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(len(final_view["decisions"]), 2)
        self.assertEqual(
            final_view["decisions"][0]["annotations"][0]["body"],
            f"{BODY_MARKER} first approver",
        )
        self.assertEqual(
            final_view["decisions"][1]["annotations"][0]["body"],
            "second approver note",
        )
        # Audit export includes annotations; overvie w and outbox do not gain
        # annotation bodies (notifier reads the outbox).
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ann-audit.sqlite3"
            store = SqliteStore(db_path)
            self.addCleanup(store.close)
            clock = FakeClock()
            service = TaskService(store, clock=clock, ids=SequenceIdGenerator())
            app = CoordinatorApp(service)
            created_a = create_task(
                service,
                client_task_id="ann-audit",
                idempotency_key="ann-audit-task",
                approval_policy={"makerChecker": True, "requiredApprovals": 2},
            )
            run_a, _ = hold_for_decision(service, created_a)
            approval_a = service.open_approval(
                run_id=run_a,
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=correction_bound_facts(
                    run_a,
                    task_id=created_a.task_id,
                    expires_at=EXPIRES,
                ),
                choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                expires_at=EXPIRES,
                idempotency_key="ann-audit-open",
            )
            for index, actor in enumerate(("actor:U8", "actor:U9"), start=1):
                status, decision = app.handle(
                    "POST",
                    f"/v1/approvals/{approval_a['approvalId']}/decisions",
                    {"X-Actor": actor, "Idempotency-Key": f"ann-audit-{index}"},
                    json.dumps(
                        {
                            "choice": "CORRECT",
                            "expectedTaskRev": "5",
                            "expectedApprovalRev": str(index),
                            "boundDigest": approval_a["boundDigest"],
                            "annotations": [
                                annotation(body=f"{BODY_MARKER} {index}")
                            ],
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
                if entry["task"]["taskId"] == created_a.task_id
            )
            audit_decisions = task_bundle["approvals"][0]["decisions"]
            self.assertEqual(
                [entry["annotations"][0]["body"] for entry in audit_decisions],
                [f"{BODY_MARKER} 1", f"{BODY_MARKER} 2"],
            )
            self.assertEqual(
                [entry["annotations"][0]["actor"] for entry in audit_decisions],
                ["actor:U8", "actor:U9"],
            )
            self.assertEqual(
                [entry["annotations"][0]["seq"] for entry in audit_decisions],
                [1, 1],
            )
            # Overview does not expose annotations (or decision objects);
            # outbox/notifier events must not gain annotation bodies.
            status, overview = app.handle(
                "GET", "/v1/projects/P9/overview", {"X-Actor": "actor:U7"}, b""
            )
            self.assertEqual(status, 200, overview)
            serialized = json.dumps(overview, ensure_ascii=False)
            self.assertNotIn(BODY_MARKER, serialized)
            self.assertNotIn("annotations", serialized)
            outbox = store.query_all("SELECT payload_json FROM outbox")
            self.assertNotIn(
                BODY_MARKER, "\n".join(row["payload_json"] or "" for row in outbox)
            )
            task_events = json.dumps(task_bundle.get("taskEvents", []), ensure_ascii=False)
            self.assertNotIn(BODY_MARKER, task_events)

    def test_non_positive_choice_annotations_keep_semantics(self):
        created, _run, approval = self._open_a1("ann-cancel")
        status, body = self._post(
            approval,
            key="ann-cancel-key",
            choice="CANCEL",
            annotations=[annotation(body=f"{BODY_MARKER} cancel note")],
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["approvalState"], "DECIDED")
        self.assertEqual(body["taskPhase"], "STOPPING")
        self.assertIn("commandId", body)
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["choice"], "CANCEL")
        self.assertEqual(
            view["decisions"][0]["annotations"][0]["body"],
            f"{BODY_MARKER} cancel note",
        )
        command = self.service.get_command(body["commandId"])
        self.assertEqual(command["kind"], "CANCEL_RUN")
        self.assertEqual(
            self.service.get_task(created.task_id)["phase"], "STOPPING"
        )

    def test_atomic_rollback_on_mid_write_failure(self):
        _created, _run, approval = self._open_a1("ann-atomic")
        original = service_module._insert_outbox

        def fail_on_approval_decided(conn, target_type, target_id, event_type, payload, now):
            if event_type == "ApprovalDecided":
                raise RuntimeError("injected annotation write failure")
            return original(conn, target_type, target_id, event_type, payload, now)

        with mock.patch.object(
            service_module,
            "_insert_outbox",
            side_effect=fail_on_approval_decided,
        ):
            status, body = self._post(
                approval,
                key="ann-atomic-key",
                annotations=[annotation(body=f"{BODY_MARKER} atomic")],
            )
        self.assertEqual(status, 500, body)
        # Transaction rolled back: no decision/annotation/idempotency row, task
        # and approval remain PENDING/WAITING_DECISION.
        view = self.service.get_approval(approval["approvalId"])
        self.assertEqual(view["state"], "PENDING")
        self.assertEqual(view["decisions"], [])
        self.assertEqual(self._decision_rows(approval["approvalId"]), [])
        self.assertEqual(
            self.store.query_one(
                "SELECT count(*) AS n FROM idempotency_keys "
                "WHERE scope = 'A3:decision'"
            )["n"],
            0,
        )
        self.assertEqual(
            self.service.get_task(_created.task_id)["phase"],
            "WAITING_DECISION",
        )
        # Retry same key after the transient failure succeeds with annotations.
        status, ok = self._post(
            approval,
            key="ann-atomic-key",
            annotations=[annotation(body=f"{BODY_MARKER} atomic")],
        )
        self.assertEqual(status, 200, ok)
        self.assertEqual(
            self.service.get_approval(approval["approvalId"])[
                "decisions"
            ][0]["annotations"][0]["body"],
            f"{BODY_MARKER} atomic",
        )

    def test_old_019_db_upgrades_and_audit_is_old_db_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ann-old.sqlite3"
            store = SqliteStore(db_path)
            clock = FakeClock()
            service = TaskService(store, clock=clock, ids=SequenceIdGenerator())
            app = CoordinatorApp(service)
            created = create_task(
                service,
                client_task_id="ann-old",
                idempotency_key="ann-old-task",
                approval_policy={"makerChecker": True, "requiredApprovals": 1},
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
                choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                expires_at=EXPIRES,
                idempotency_key="ann-old-open",
            )
            status, body = app.handle(
                "POST",
                f"/v1/approvals/{approval['approvalId']}/decisions",
                {"X-Actor": "actor:U8", "Idempotency-Key": "ann-old-key"},
                json.dumps(
                    {
                        "choice": "CORRECT",
                        "expectedTaskRev": "5",
                        "expectedApprovalRev": "1",
                        "boundDigest": approval["boundDigest"],
                    }
                ).encode(),
            )
            self.assertEqual(status, 200, body)
            store.close()

            # Simulate a 019 DB: rebuild approval_decisions without the 020
            # annotations_json column and remove later tables and migration markers.
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                DROP TABLE acceptance_decision_details;
                DROP TABLE verification_actions;
                DROP TABLE verification_attempts;
                DROP TABLE acceptance_lease_bindings;
                DROP TABLE acceptance_contracts;
                CREATE TABLE approval_decisions_old (
                    decision_id TEXT PRIMARY KEY,
                    approval_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    decision_seq INTEGER NOT NULL CHECK (decision_seq >= 1),
                    actor TEXT NOT NULL,
                    choice TEXT NOT NULL,
                    reason TEXT,
                    task_rev INTEGER NOT NULL,
                    approval_rev INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (approval_id, decision_seq),
                    UNIQUE (approval_id, actor)
                );
                INSERT INTO approval_decisions_old
                    SELECT decision_id, approval_id, task_id, decision_seq,
                           actor, choice, reason, task_rev, approval_rev,
                           created_at
                    FROM approval_decisions;
                DROP TABLE approval_decisions;
                ALTER TABLE approval_decisions_old RENAME TO approval_decisions;
                CREATE INDEX idx_approval_decisions_approval
                    ON approval_decisions(approval_id, decision_seq);
                CREATE INDEX idx_approval_decisions_task
                    ON approval_decisions(task_id);
                DELETE FROM schema_migrations WHERE version >= 20;
                ALTER TABLE tasks DROP COLUMN delivery_type;
                ALTER TABLE tasks DROP COLUMN workspace_mode;
                ALTER TABLE tasks DROP COLUMN development_session;
                ALTER TABLE tasks DROP COLUMN output_receipt_json;
                ALTER TABLE tasks DROP COLUMN output_apply_json;
                ALTER TABLE tasks DROP COLUMN expected_session_version_json;
                ALTER TABLE goal_versions DROP COLUMN required_checks_json;
                ALTER TABLE goal_versions DROP COLUMN requirement_plan_json;
                """
            )
            conn.commit()
            columns = [
                row[1]
                for row in conn.execute("PRAGMA table_info(approval_decisions)")
            ]
            self.assertNotIn("annotations_json", columns)
            conn.close()

            # Audit export on the old 019 DB is safe and returns [] annotations.
            old_bundle = export_audit_bundle(db_path)
            self.assertTrue(verify_bundle_digest(old_bundle))
            old_task_bundle = next(
                entry
                for entry in old_bundle["tasks"]
                if entry["task"]["taskId"] == created.task_id
            )
            old_decisions = old_task_bundle["approvals"][0]["decisions"]
            self.assertEqual(old_decisions[0]["annotations"], [])

            # Opening with current SqliteStore applies 020; old rows -> [].
            reopened = SqliteStore(db_path)
            self.addCleanup(reopened.close)
            versions = [
                row["version"]
                for row in reopened.query_all(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )
            ]
            self.assertEqual(versions[-11:], list(range(20, 31)))
            self.assertIn(20, versions)
            columns = [
                row["name"]
                for row in reopened.query_all(
                    "PRAGMA table_info(approval_decisions)"
                )
            ]
            self.assertIn("annotations_json", columns)
            old_row = reopened.query_one(
                "SELECT annotations_json FROM approval_decisions "
                "WHERE approval_id = ?",
                (approval["approvalId"],),
            )
            self.assertEqual(old_row["annotations_json"], "[]")
            reopened_service = TaskService(
                reopened, clock=FakeClock(), ids=SequenceIdGenerator()
            )
            view = reopened_service.get_approval(approval["approvalId"])
            self.assertEqual(view["decisions"][0]["annotations"], [])
            task_view = reopened_service.get_task(created.task_id)
            self.assertEqual(
                task_view["approvals"][0]["decisions"][0]["annotations"],
                [],
            )

    def test_legacy_synthesized_decision_annotations_everywhere(self):
        created, _run, approval = self._open_a1("ann-legacy")
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE approvals SET state='DECIDED', actor='actor:U8', "
                "choice='CORRECT', approval_rev=2, "
                "updated_at='2026-12-22T09:10:00Z' WHERE approval_id = ?",
                (approval["approvalId"],),
            )
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ann-legacy.sqlite3"
            # Copy the same logical record into a file DB via backup-like
            # export of the in-memory fixture is unnecessary: audit old-row
            # handling is covered below with a direct export on a file DB.
            store = SqliteStore(db_path)
            self.addCleanup(store.close)
            clock = FakeClock()
            service = TaskService(store, clock=clock, ids=SequenceIdGenerator())
            created2 = create_task(
                service,
                client_task_id="ann-legacy-file",
                idempotency_key="ann-legacy-file-task",
                approval_policy={"makerChecker": True, "requiredApprovals": 1},
            )
            run2, _ = hold_for_decision(service, created2)
            legacy = service.open_approval(
                run_id=run2,
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=correction_bound_facts(
                    run2,
                    task_id=created2.task_id,
                    expires_at=EXPIRES,
                ),
                choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                expires_at=EXPIRES,
                idempotency_key="ann-legacy-file-open",
            )
            with store.transaction() as conn:
                conn.execute(
                    "UPDATE approvals SET state='DECIDED', actor='actor:U8', "
                    "choice='CORRECT', approval_rev=2, "
                    "updated_at='2026-12-22T09:10:00Z' WHERE approval_id = ?",
                    (legacy["approvalId"],),
                )
            app = CoordinatorApp(service)
            status, http_view = app.handle(
                "GET",
                f"/v1/approvals/{legacy['approvalId']}",
                {"X-Actor": "actor:U7"},
                b"",
            )
            self.assertEqual(status, 200, http_view)
            self.assertEqual(
                http_view["decisions"][0]["annotations"], []
            )
            task_view = service.get_task(created2.task_id)
            self.assertEqual(
                task_view["approvals"][0]["decisions"][0]["annotations"],
                [],
            )
            bundle = export_audit_bundle(db_path)
            task_bundle = next(
                entry
                for entry in bundle["tasks"]
                if entry["task"]["taskId"] == created2.task_id
            )
            self.assertEqual(
                task_bundle["approvals"][0]["decisions"][0]["annotations"],
                [],
            )


if __name__ == "__main__":
    unittest.main()
