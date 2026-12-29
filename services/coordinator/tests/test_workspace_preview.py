"""Tests for the 1.1 WorkspacePreview contract and FINAL/A1 approval binding."""

from __future__ import annotations

import copy
import hashlib
import json
import unittest

from services.coordinator.api import CoordinatorApp
from services.coordinator.service import (
    Conflict,
    KeyReused,
    ServiceError,
    ValidationError,
)
from services.coordinator.tests.helpers import (
    assertion_result,
    correction_bound_facts,
    create_task,
    final_bound_facts,
    make_service,
    p2_request,
    run_event,
)


def _canonical(value) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _digest(value) -> str:
    return "sha256:" + hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def preview_digest(preview: dict) -> str:
    return _digest(
        {
            key: value
            for key, value in preview.items()
            if key not in {"generatedAt", "previewDigest"}
        }
    )


def finalize_preview(preview: dict) -> dict:
    result = copy.deepcopy(preview)
    result.pop("previewDigest", None)
    result["previewDigest"] = preview_digest(result)
    return result


def make_preview(
    workspace_rev: str = "W1",
    *,
    with_digest: bool = True,
    **overrides,
) -> dict:
    preview = {
        "schemaVersion": "1",
        "workspaceRev": workspace_rev,
        "baselineDigest": "sha256:baseline",
        "generatedAt": "2026-12-22T09:05:00Z",
        "files": [
            {
                "path": "web/index.html",
                "status": "MODIFIED",
                "additions": 3,
                "deletions": 1,
                "binary": False,
                "protected": False,
                "outsideAllow": False,
                "truncated": False,
                "diff": "@@ -1 +1 @@\n-old\n+new\n",
            },
            {
                "path": "docs/new.md",
                "status": "ADDED",
                "additions": 5,
                "deletions": 0,
                "binary": False,
                "protected": True,
                "outsideAllow": True,
            },
        ],
        "fileCount": 2,
        "truncated": False,
        "redactions": 2,
    }
    preview.update(overrides)
    if with_digest:
        preview = finalize_preview(preview)
    else:
        preview.pop("previewDigest", None)
    return preview


def all_pass_assertions() -> list[dict]:
    return [
        assertion_result(f"AC{index:02d}", "PASS")
        for index in range(1, 10)
    ]


def running_task(service):
    created = create_task(service)
    claim = service.claim_command(
        created.command_id,
        node_id="N3",
        capability_ref="K1",
    )
    service.submit_receipt(
        created.command_id,
        run_id=claim.run_id,
        epoch=claim.epoch,
        receipt_seq="1",
        status="APPLIED",
    )
    return created, claim


def submit_bundle(
    service,
    *,
    workspace_rev: str = "W1",
    workspace_preview: dict | None = None,
    assertions: list[dict] | None = None,
    idempotency_key: str = "bundle-preview-1",
    bundle_ref: str = "B1",
):
    return service.submit_bundle(
        "run-1",
        workspace_rev=workspace_rev,
        goal_version="1",
        plan_ref="S1",
        bundle_ref=bundle_ref,
        assertion_results=assertions if assertions is not None else all_pass_assertions(),
        artifact_ref="artifact:W1",
        idempotency_key=idempotency_key,
        workspace_preview=workspace_preview,
    )


class WorkspacePreviewServiceTests(unittest.TestCase):
    def make_service(self):
        store, service, clock = make_service()
        self.addCleanup(store.close)
        return store, service, clock

    def test_e2_preview_binds_final_approval_and_return_a4_recheck(self):
        store, service, clock = self.make_service()
        running_task(service)
        preview = make_preview("W1")
        result = submit_bundle(service, workspace_preview=preview)
        self.assertTrue(result["acceptanceEligible"])
        self.assertEqual(result["approvalId"], "approval-1")
        self.assertEqual(
            set(result),
            {
                "bundleId",
                "acceptanceEligible",
                "unresolvedEffects",
                "missingAssertionIds",
                "approvalId",
            },
        )
        approval = service.get_approval("approval-1")
        self.assertEqual(approval["kind"], "FINAL")
        self.assertEqual(approval["state"], "PENDING")
        bound = approval["boundFacts"]
        self.assertEqual(
            set(bound),
            {
                "taskId",
                "runId",
                "artifactRef",
                "bundleId",
                "workspaceRev",
                "goalVersion",
                "verifierVersion",
                "expiresAt",
                "preview",
            },
        )
        self.assertEqual(bound["preview"], preview)
        self.assertEqual(bound["workspaceRev"], "W1")
        self.assertEqual(approval["boundDigest"], _digest(bound))
        without_preview = {
            key: value for key, value in bound.items() if key != "preview"
        }
        self.assertNotEqual(approval["boundDigest"], _digest(without_preview))
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(task["rev"], "5")
        self.assertEqual(task["approvals"][0]["boundFacts"]["preview"], preview)
        self.assertEqual(
            task["approvals"][0]["boundDigest"],
            approval["boundDigest"],
        )
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM evidence_bundles")["n"],
            1,
        )

        # Same key + same preview replays; same key + different preview is
        # rejected as KEY_REUSED without new rows.
        replay = submit_bundle(service, workspace_preview=preview)
        self.assertEqual(replay, result)
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM evidence_bundles")["n"],
            1,
        )
        other_preview = make_preview(
            "W1",
            generatedAt="2026-12-22T09:06:00Z",
        )
        with self.assertRaises(KeyReused):
            submit_bundle(service, workspace_preview=other_preview)
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM evidence_bundles")["n"],
            1,
        )

        # FINAL RETURN creates an approval-bound command; A4 still enforces
        # boundDigest and observedWorkspaceRev despite the advisory preview.
        decision = service.decide_approval(
            approval_id="approval-1",
            choice="RETURN",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="preview-return-1",
        )
        self.assertEqual(decision["taskPhase"], "RUNNING")
        command_id = decision["commandId"]
        service.claim_command(
            command_id,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        with self.assertRaises(ServiceError) as workspace_changed:
            service.consume_command(
                command_id,
                run_id="run-1",
                epoch=1,
                observed_workspace_rev="W2",
                bound_digest=approval["boundDigest"],
                capability_ref="K1",
                idempotency_key="preview-consume-wrong-ws",
            )
        self.assertEqual(workspace_changed.exception.code, "WORKSPACE_CHANGED")
        self.assertEqual(workspace_changed.exception.status, 412)
        with self.assertRaises(ServiceError) as bound_mismatch:
            service.consume_command(
                command_id,
                run_id="run-1",
                epoch=1,
                observed_workspace_rev="W1",
                bound_digest=_digest(without_preview),
                capability_ref="K1",
                idempotency_key="preview-consume-wrong-digest",
            )
        self.assertEqual(bound_mismatch.exception.code, "BOUND_DIGEST_MISMATCH")
        self.assertEqual(bound_mismatch.exception.status, 412)
        self.assertIsNone(
            store.query_one(
                "SELECT consumed_at FROM commands WHERE command_id = ?",
                (command_id,),
            )["consumed_at"]
        )
        consumption = service.consume_command(
            command_id,
            run_id="run-1",
            epoch=1,
            observed_workspace_rev="W1",
            bound_digest=approval["boundDigest"],
            capability_ref="K1",
            idempotency_key="preview-consume-ok",
        )
        self.assertIn("consumptionId", consumption)
        after = service.get_approval("approval-1")
        self.assertEqual(after["state"], "DECIDED")
        self.assertEqual(after["choice"], "RETURN")
        self.assertEqual(after["boundFacts"]["preview"], preview)

    def test_e2_without_preview_and_noneligible_preview(self):
        store, service, clock = self.make_service()
        running_task(service)
        result = submit_bundle(service, workspace_preview=None)
        self.assertTrue(result["acceptanceEligible"])
        approval = service.get_approval(result["approvalId"])
        self.assertEqual(
            set(approval["boundFacts"]),
            {
                "taskId",
                "runId",
                "artifactRef",
                "bundleId",
                "workspaceRev",
                "goalVersion",
                "verifierVersion",
                "expiresAt",
            },
        )
        self.assertNotIn("preview", approval["boundFacts"])
        self.assertEqual(approval["boundDigest"], _digest(approval["boundFacts"]))

        store2, service2, clock2 = self.make_service()
        running_task(service2)
        preview = make_preview("W1")
        noneligible = submit_bundle(
            service2,
            workspace_preview=preview,
            assertions=[assertion_result("AC01", "PASS")],
            idempotency_key="noneligible-preview",
        )
        self.assertFalse(noneligible["acceptanceEligible"])
        self.assertNotIn("approvalId", noneligible)
        self.assertEqual(
            store2.query_one("SELECT COUNT(*) AS n FROM approvals")["n"],
            0,
        )
        self.assertEqual(
            store2.query_one("SELECT COUNT(*) AS n FROM evidence_bundles")["n"],
            1,
        )
        self.assertEqual(service2.get_task("task-1")["phase"], "VERIFYING")
        # Preview is still validated for a non-eligible bundle.
        with self.assertRaises(ValidationError):
            submit_bundle(
                service2,
                workspace_preview={"schemaVersion": "1"},
                assertions=[assertion_result("AC01", "PASS")],
                idempotency_key="noneligible-bad-preview",
            )
        self.assertEqual(
            store2.query_one("SELECT COUNT(*) AS n FROM evidence_bundles")["n"],
            1,
        )

    def test_e2_preview_validation_rejects_without_side_effects(self):
        store, service, clock = self.make_service()
        running_task(service)
        valid = make_preview("W1")
        outbox_before = store.query_one(
            "SELECT COUNT(*) AS n FROM outbox"
        )["n"]

        def mutated(change, *, recompute: bool = True):
            preview = copy.deepcopy(valid)
            change(preview)
            return finalize_preview(preview) if recompute else preview

        cases: list[tuple[str, object]] = [
            ("non-object-string", "not-an-object"),
            ("non-object-list", []),
            ("non-object-int", 5),
            ("unknown-top-field", mutated(lambda p: p.update({"prompt": "x"}))),
            ("schema-version", mutated(lambda p: p.update({"schemaVersion": "2"}))),
            (
                "workspace-rev-mismatch",
                mutated(lambda p: p.update({"workspaceRev": "W2"})),
            ),
            (
                "generated-at-invalid",
                mutated(lambda p: p.update({"generatedAt": "not-a-date"})),
            ),
            (
                "baseline-empty",
                mutated(lambda p: p.update({"baselineDigest": ""})),
            ),
            (
                "baseline-type",
                mutated(lambda p: p.update({"baselineDigest": 5})),
            ),
            (
                "baseline-too-long",
                mutated(lambda p: p.update({"baselineDigest": "x" * 257})),
            ),
            (
                "redactions-negative",
                mutated(lambda p: p.update({"redactions": -1})),
            ),
            (
                "redactions-bool",
                mutated(lambda p: p.update({"redactions": True})),
            ),
            (
                "redactions-string",
                mutated(lambda p: p.update({"redactions": "2"})),
            ),
            (
                "redactions-bad-list",
                mutated(lambda p: p.update({"redactions": ["ok", 3]})),
            ),
            (
                "redactions-too-long",
                mutated(lambda p: p.update({"redactions": ["x" * 129]})),
            ),
            (
                "redactions-too-many",
                mutated(
                    lambda p: p.update(
                        {"redactions": [f"r{index}" for index in range(17)]}
                    )
                ),
            ),
            (
                "redactions-object",
                mutated(lambda p: p.update({"redactions": {"count": 1}})),
            ),
            (
                "files-not-list",
                mutated(lambda p: p.update({"files": {"path": "x"}})),
            ),
            (
                "too-many-files",
                mutated(
                    lambda p: p.update(
                        {
                            "files": [copy.deepcopy(valid["files"][0])] * 65,
                            "fileCount": 65,
                        }
                    )
                ),
            ),
            (
                "file-not-object",
                mutated(lambda p: p.update({"files": ["file"], "fileCount": 1})),
            ),
            (
                "file-unknown-field",
                mutated(lambda p: p["files"][0].update({"oldPath": "x"})),
            ),
            (
                "file-status",
                mutated(lambda p: p["files"][0].update({"status": "UPDATED"})),
            ),
            (
                "file-status-list",
                mutated(lambda p: p["files"][0].update({"status": ["ADDED"]})),
            ),
            (
                "file-path-empty",
                mutated(lambda p: p["files"][0].update({"path": ""})),
            ),
            (
                "file-path-absolute",
                mutated(lambda p: p["files"][0].update({"path": "/etc/passwd"})),
            ),
            (
                "file-path-traversal",
                mutated(lambda p: p["files"][0].update({"path": "../secret"})),
            ),
            (
                "file-path-inner-traversal",
                mutated(lambda p: p["files"][0].update({"path": "a/../b"})),
            ),
            (
                "file-path-backslash",
                mutated(lambda p: p["files"][0].update({"path": "a\\b"})),
            ),
            (
                "file-path-newline",
                mutated(lambda p: p["files"][0].update({"path": "a\nb"})),
            ),
            (
                "file-path-nul",
                mutated(lambda p: p["files"][0].update({"path": "a\x00b"})),
            ),
            (
                "file-path-too-long",
                mutated(lambda p: p["files"][0].update({"path": "x" * 513})),
            ),
            (
                "file-additions-negative",
                mutated(lambda p: p["files"][0].update({"additions": -1})),
            ),
            (
                "file-additions-bool",
                mutated(lambda p: p["files"][0].update({"additions": True})),
            ),
            (
                "file-deletions-string",
                mutated(lambda p: p["files"][0].update({"deletions": "1"})),
            ),
            (
                "file-binary-int",
                mutated(lambda p: p["files"][0].update({"binary": 1})),
            ),
            (
                "file-protected-missing",
                mutated(lambda p: p["files"][0].pop("protected")),
            ),
            (
                "file-outside-allow-null",
                mutated(lambda p: p["files"][0].update({"outsideAllow": None})),
            ),
            (
                "file-truncated-string",
                mutated(lambda p: p["files"][0].update({"truncated": "yes"})),
            ),
            (
                "file-diff-int",
                mutated(lambda p: p["files"][0].update({"diff": 12})),
            ),
            (
                "file-count-negative",
                mutated(lambda p: p.update({"fileCount": -1})),
            ),
            (
                "file-count-bool",
                mutated(lambda p: p.update({"fileCount": True})),
            ),
            (
                "file-count-string",
                mutated(lambda p: p.update({"fileCount": "2"})),
            ),
            (
                "file-count-too-small",
                mutated(lambda p: p.update({"fileCount": 1})),
            ),
            (
                "file-count-too-large-untruncated",
                mutated(
                    lambda p: p.update({"fileCount": 3, "truncated": False})
                ),
            ),
            (
                "truncated-string",
                mutated(lambda p: p.update({"truncated": "false"})),
            ),
            (
                "digest-format",
                mutated(
                    lambda p: p.update({"previewDigest": "deadbeef"}),
                    recompute=False,
                ),
            ),
            (
                "digest-mismatch",
                mutated(
                    lambda p: p.update({"previewDigest": "sha256:" + "0" * 64}),
                    recompute=False,
                ),
            ),
        ]
        for field in (
            "schemaVersion",
            "workspaceRev",
            "generatedAt",
            "files",
            "fileCount",
            "truncated",
            "previewDigest",
        ):
            cases.append(
                (
                    f"missing-{field}",
                    mutated(lambda p, field=field: p.pop(field), recompute=False),
                )
            )
        oversize_preview = copy.deepcopy(valid)
        oversize_preview["files"][0]["diff"] = "x" * 70000
        cases.append(("oversize", finalize_preview(oversize_preview)))

        for key, preview in cases:
            with self.subTest(key=key):
                with self.assertRaises(ValidationError):
                    submit_bundle(
                        service,
                        workspace_preview=preview,
                        idempotency_key=f"invalid-{key}",
                    )
        self.assertEqual(service.get_task("task-1")["phase"], "RUNNING")
        self.assertEqual(service.get_task("task-1")["rev"], "3")
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM evidence_bundles")["n"],
            0,
        )
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM approvals")["n"],
            0,
        )
        self.assertEqual(
            store.query_one(
                "SELECT COUNT(*) AS n FROM idempotency_keys "
                "WHERE scope = 'E2:submit_bundle'"
            )["n"],
            0,
        )
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM outbox")["n"],
            outbox_before,
        )

        # Near-cap preview is accepted, and a failed request key was not
        # stored in idempotency.
        large = make_preview(
            "W1",
            files=[
                {
                    "path": "big.txt",
                    "status": "MODIFIED",
                    "additions": 1000,
                    "deletions": 1000,
                    "binary": False,
                    "protected": False,
                    "outsideAllow": False,
                    "diff": "x" * 50000,
                }
            ],
            fileCount=1,
        )
        self.assertLessEqual(
            len(_canonical(large).encode("utf-8")),
            64 * 1024,
        )
        accepted = submit_bundle(
            service,
            workspace_preview=large,
            idempotency_key="invalid-non-object-string",
        )
        self.assertTrue(accepted["acceptanceEligible"])
        self.assertEqual(
            service.get_approval(accepted["approvalId"])["boundFacts"]["preview"],
            large,
        )

    def test_e2_preview_optional_fields_truncation_and_generated_at_exclusion(self):
        valid_cases = [
            (
                "empty-preview",
                {
                    "schemaVersion": "1",
                    "workspaceRev": "W1",
                    "generatedAt": "2026-12-22T09:05:00Z",
                    "files": [],
                    "fileCount": 0,
                    "truncated": False,
                },
            ),
            (
                "truncated-file-count",
                make_preview(
                    "W1",
                    files=[
                        {
                            "path": "large.bin",
                            "status": "ADDED",
                            "additions": 0,
                            "deletions": 0,
                            "binary": True,
                            "protected": False,
                            "outsideAllow": False,
                        }
                    ],
                    fileCount=5,
                    truncated=True,
                    redactions=["credential redacted"],
                ),
            ),
            (
                "renamed-no-baseline-no-redactions",
                make_preview(
                    "W1",
                    files=[
                        {
                            "path": "new/name.py",
                            "status": "RENAMED",
                            "additions": 1,
                            "deletions": 1,
                            "binary": False,
                            "protected": False,
                            "outsideAllow": False,
                            "truncated": True,
                            "diff": "",
                        }
                    ],
                    fileCount=1,
                    redactions=None,
                    baselineDigest=None,
                ),
            ),
        ]
        for label, preview in valid_cases:
            with self.subTest(case=label):
                preview = finalize_preview(preview)
                _, service, _ = self.make_service()
                running_task(service)
                result = submit_bundle(service, workspace_preview=preview)
                self.assertTrue(result["acceptanceEligible"])
                approval = service.get_approval(result["approvalId"])
                self.assertEqual(approval["boundFacts"]["preview"], preview)

        # previewDigest excludes generatedAt: changing generatedAt without
        # recomputing the digest is accepted, while boundDigest changes because
        # generatedAt is still covered by boundFacts.
        base = make_preview("W1", generatedAt="2026-12-22T09:05:00Z")
        second_generated = copy.deepcopy(base)
        second_generated["generatedAt"] = "2026-12-22T09:10:00Z"
        self.assertEqual(
            second_generated["previewDigest"],
            preview_digest(second_generated),
        )
        _, service_a, _ = self.make_service()
        running_task(service_a)
        first = submit_bundle(service_a, workspace_preview=base)
        first_approval = service_a.get_approval(first["approvalId"])
        _, service_b, _ = self.make_service()
        running_task(service_b)
        second = submit_bundle(
            service_b,
            workspace_preview=second_generated,
        )
        second_approval = service_b.get_approval(second["approvalId"])
        self.assertEqual(
            second_approval["boundFacts"]["preview"],
            second_generated,
        )
        self.assertEqual(
            second_approval["boundFacts"]["preview"]["generatedAt"],
            "2026-12-22T09:10:00Z",
        )
        self.assertNotEqual(
            first_approval["boundDigest"],
            second_approval["boundDigest"],
        )
        # Changing a digested field without updating previewDigest fails.
        broken = copy.deepcopy(base)
        broken["files"][0]["additions"] = 99
        _, service_c, _ = self.make_service()
        running_task(service_c)
        with self.assertRaises(ValidationError):
            submit_bundle(service_c, workspace_preview=broken)

    def test_a1_correction_preview_binding_and_a4_revalidation(self):
        store, service, clock = self.make_service()
        running_task(service)
        service.hold_task("task-1", expected_rev=3, reason="preview approval")
        expires_at = "2026-12-22T09:15:00Z"
        bound_facts = correction_bound_facts(
            "run-1",
            task_id="task-1",
            expires_at=expires_at,
        )
        preview = make_preview("W0")
        bound_facts["preview"] = preview
        approval = service.open_approval(
            run_id="run-1",
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=bound_facts,
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="correction-preview-1",
        )
        self.assertEqual(approval["boundFacts"]["preview"], preview)
        self.assertEqual(approval["boundDigest"], _digest(bound_facts))
        self.assertNotEqual(
            approval["boundDigest"],
            _digest(
                {key: value for key, value in bound_facts.items() if key != "preview"}
            ),
        )
        task = service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["approvals"][0]["boundFacts"]["preview"], preview)
        self.assertEqual(
            service.get_approval("approval-1")["boundFacts"]["preview"],
            preview,
        )
        replay = service.open_approval(
            run_id="run-1",
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=bound_facts,
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="correction-preview-1",
        )
        self.assertEqual(replay, approval)
        different = copy.deepcopy(bound_facts)
        different["preview"] = make_preview(
            "W0",
            generatedAt="2026-12-22T09:06:00Z",
        )
        with self.assertRaises(KeyReused):
            service.open_approval(
                run_id="run-1",
                kind="CORRECTION",
                decision_ref="D1",
                expected_task_rev=4,
                bound_facts=different,
                choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
                expires_at=expires_at,
                idempotency_key="correction-preview-1",
            )

        decision = service.decide_approval(
            approval_id="approval-1",
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="correction-preview-decision",
        )
        self.assertEqual(decision["taskPhase"], "CORRECTING")
        command_id = decision["commandId"]
        service.claim_command(
            command_id,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        with self.assertRaises(ServiceError) as workspace_changed:
            service.consume_command(
                command_id,
                run_id="run-1",
                epoch=1,
                observed_workspace_rev="W1",
                bound_digest=approval["boundDigest"],
                capability_ref="K1",
                idempotency_key="correction-preview-wrong-ws",
            )
        self.assertEqual(workspace_changed.exception.code, "WORKSPACE_CHANGED")
        wrong_bound = _digest(
            {key: value for key, value in bound_facts.items() if key != "preview"}
        )
        with self.assertRaises(ServiceError) as bound_mismatch:
            service.consume_command(
                command_id,
                run_id="run-1",
                epoch=1,
                observed_workspace_rev="W0",
                bound_digest=wrong_bound,
                capability_ref="K1",
                idempotency_key="correction-preview-wrong-digest",
            )
        self.assertEqual(bound_mismatch.exception.code, "BOUND_DIGEST_MISMATCH")
        self.assertIsNone(
            store.query_one(
                "SELECT consumed_at FROM commands WHERE command_id = ?",
                (command_id,),
            )["consumed_at"]
        )
        consumption = service.consume_command(
            command_id,
            run_id="run-1",
            epoch=1,
            observed_workspace_rev="W0",
            bound_digest=approval["boundDigest"],
            capability_ref="K1",
            idempotency_key="correction-preview-ok",
        )
        self.assertIn("consumptionId", consumption)
        receipt = service.submit_receipt(
            command_id,
            run_id="run-1",
            epoch=1,
            receipt_seq="1",
            status="APPLIED",
        )
        self.assertEqual(receipt.task_phase, "RUNNING")

    def test_a1_preview_digest_optional_and_invalid_previews(self):
        # A1 boundFacts.preview may omit previewDigest.
        _, service, _ = self.make_service()
        running_task(service)
        service.hold_task("task-1", expected_rev=3)
        expires_at = "2026-12-22T09:15:00Z"
        bound_facts = correction_bound_facts(
            "run-1",
            task_id="task-1",
            expires_at=expires_at,
        )
        preview_without_digest = make_preview("W0", with_digest=False)
        self.assertNotIn("previewDigest", preview_without_digest)
        bound_facts["preview"] = preview_without_digest
        approval = service.open_approval(
            run_id="run-1",
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=bound_facts,
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="a1-no-digest",
        )
        self.assertEqual(
            approval["boundFacts"]["preview"],
            preview_without_digest,
        )
        self.assertNotIn("previewDigest", approval["boundFacts"]["preview"])
        self.assertEqual(approval["boundDigest"], _digest(bound_facts))

        # A1 preview:null is treated as absent and preserved in boundFacts.
        _, service_null, _ = self.make_service()
        running_task(service_null)
        service_null.hold_task("task-1", expected_rev=3)
        null_bound = correction_bound_facts(
            "run-1",
            task_id="task-1",
            expires_at=expires_at,
        )
        null_bound["preview"] = None
        null_approval = service_null.open_approval(
            run_id="run-1",
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=null_bound,
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="a1-null-preview",
        )
        self.assertIsNone(null_approval["boundFacts"]["preview"])
        self.assertEqual(null_approval["boundDigest"], _digest(null_bound))

        # A1 preview failures reject without side effects.
        store, service2, _ = self.make_service()
        running_task(service2)
        service2.hold_task("task-1", expected_rev=3)
        base_bound = correction_bound_facts(
            "run-1",
            task_id="task-1",
            expires_at=expires_at,
        )
        bad_previews: list[object] = [
            make_preview("W1"),  # workspaceRev does not match boundFacts W0
            {"schemaVersion": "1"},  # malformed shape
            "not-an-object",
            {
                **make_preview("W0"),
                "previewDigest": "sha256:" + "0" * 64,
            },
            {
                **make_preview("W0"),
                "previewDigest": "not-a-digest",
            },
            {
                **make_preview("W0"),
                "unknownField": "x",
            },
            finalize_preview(
                {
                    **make_preview("W0"),
                    "files": [
                        {
                            **make_preview("W0")["files"][0],
                            "diff": "x" * 70000,
                        }
                    ],
                    "fileCount": 1,
                }
            ),
        ]
        for index, preview in enumerate(bad_previews):
            with self.subTest(index=index, preview_type=type(preview).__name__):
                bound = copy.deepcopy(base_bound)
                bound["preview"] = preview
                with self.assertRaises(ValidationError):
                    service2.open_approval(
                        run_id="run-1",
                        kind="CORRECTION",
                        decision_ref="D1",
                        expected_task_rev=4,
                        bound_facts=bound,
                        choices=[
                            "CORRECT",
                            "REPLAN",
                            "REQUEST_REVISION",
                            "CANCEL",
                        ],
                        expires_at=expires_at,
                        idempotency_key=f"a1-invalid-{index}",
                    )
        self.assertEqual(service2.get_task("task-1")["phase"], "HOLDING")
        self.assertEqual(service2.get_task("task-1")["rev"], "4")
        self.assertEqual(
            store.query_one("SELECT COUNT(*) AS n FROM approvals")["n"],
            0,
        )
        # Reusing an invalid request's key for a valid request succeeds.
        good_bound = copy.deepcopy(base_bound)
        good_bound["preview"] = make_preview("W0")
        accepted = service2.open_approval(
            run_id="run-1",
            kind="CORRECTION",
            decision_ref="D1",
            expected_task_rev=4,
            bound_facts=good_bound,
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at=expires_at,
            idempotency_key="a1-invalid-0",
        )
        self.assertEqual(accepted["boundFacts"]["preview"], good_bound["preview"])

    def test_a1_final_preview_and_final_return_a4_revalidation(self):
        store, service, clock = self.make_service()
        running_task(service)
        with store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = 'AWAITING_ACCEPTANCE', rev = 9 "
                "WHERE task_id = ?",
                ("task-1",),
            )
        expires_at = "2026-12-22T09:15:00Z"
        bound_facts = final_bound_facts(
            "run-1",
            task_id="task-1",
            expires_at=expires_at,
        )
        preview = make_preview("W1")
        bound_facts["preview"] = preview
        approval = service.open_approval(
            run_id="run-1",
            kind="FINAL",
            decision_ref="B1",
            expected_task_rev=9,
            bound_facts=bound_facts,
            choices=["ACCEPT", "RETURN"],
            expires_at=expires_at,
            idempotency_key="a1-final-preview",
        )
        self.assertEqual(approval["boundFacts"]["preview"], preview)
        self.assertEqual(approval["boundDigest"], _digest(bound_facts))
        decision = service.decide_approval(
            approval_id=approval["approvalId"],
            choice="RETURN",
            expected_task_rev=9,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="a1-final-preview-return",
        )
        command_id = decision["commandId"]
        service.claim_command(
            command_id,
            node_id="N3",
            capability_ref="K1",
            expected_epoch=1,
        )
        with self.assertRaises(ServiceError) as workspace_changed:
            service.consume_command(
                command_id,
                run_id="run-1",
                epoch=1,
                observed_workspace_rev="W2",
                bound_digest=approval["boundDigest"],
                capability_ref="K1",
                idempotency_key="final-preview-ws",
            )
        self.assertEqual(workspace_changed.exception.code, "WORKSPACE_CHANGED")
        wrong_bound = _digest(
            {key: value for key, value in bound_facts.items() if key != "preview"}
        )
        with self.assertRaises(ServiceError) as bound_mismatch:
            service.consume_command(
                command_id,
                run_id="run-1",
                epoch=1,
                observed_workspace_rev="W1",
                bound_digest=wrong_bound,
                capability_ref="K1",
                idempotency_key="final-preview-digest",
            )
        self.assertEqual(bound_mismatch.exception.code, "BOUND_DIGEST_MISMATCH")
        consumption = service.consume_command(
            command_id,
            run_id="run-1",
            epoch=1,
            observed_workspace_rev="W1",
            bound_digest=approval["boundDigest"],
            capability_ref="K1",
            idempotency_key="final-preview-ok",
        )
        self.assertIn("consumptionId", consumption)


class WorkspacePreviewApiTests(unittest.TestCase):
    def setUp(self):
        store, self.service, self.clock = make_service()
        self.addCleanup(store.close)
        self.store = store
        self.app = CoordinatorApp(self.service)
        self.headers = {
            "Idempotency-Key": "preview-task-1",
            "X-Actor": "actor:U7",
        }

    def _post(self, path, payload, headers=None):
        return self.app.handle(
            "POST",
            path,
            headers if headers is not None else self.headers,
            json.dumps(payload).encode("utf-8"),
        )

    def _start_running(self):
        status, created = self._post(
            "/v1/tasks",
            p2_request(),
            self.headers,
        )
        self.assertEqual(status, 201)
        status, claim = self._post(
            f"/v1/commands/{created['commandId']}/claim",
            {"nodeId": "N3", "capabilityRef": "K1"},
            {"Idempotency-Key": "preview-claim-1"},
        )
        self.assertEqual(status, 200)
        status, receipt = self._post(
            f"/v1/commands/{created['commandId']}/receipts",
            {
                "runId": claim["runId"],
                "epoch": "1",
                "receiptSeq": "1",
                "status": "APPLIED",
            },
            {"Idempotency-Key": "preview-receipt-1"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(receipt["taskPhase"], "RUNNING")
        return created, claim

    def _bundle_payload(self, **overrides):
        payload = {
            "workspaceRev": "W1",
            "goalVersion": "1",
            "planRef": "S1",
            "bundleRef": "B1",
            "assertionResults": all_pass_assertions(),
            "artifactRef": "artifact:W1",
        }
        payload.update(overrides)
        return payload

    def test_api_e2_preview_final_approval_and_decision(self):
        self._start_running()
        preview = make_preview("W1")
        payload = self._bundle_payload(workspacePreview=preview)
        status, result = self._post(
            "/v1/runs/run-1/bundles",
            payload,
            {"Idempotency-Key": "preview-bundle-1"},
        )
        self.assertEqual(status, 201)
        self.assertTrue(result["acceptanceEligible"])
        approval_id = result["approvalId"]
        status, task = self.app.handle("GET", "/v1/tasks/task-1", {}, b"")
        self.assertEqual(status, 200)
        approval = task["approvals"][0]
        self.assertEqual(approval["boundFacts"]["preview"], preview)
        self.assertEqual(
            approval["boundDigest"],
            _digest(approval["boundFacts"]),
        )
        status, approval_view = self.app.handle(
            "GET",
            f"/v1/approvals/{approval_id}",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(approval_view["boundFacts"]["preview"], preview)

        # Same key + same preview replays.
        status, replay = self._post(
            "/v1/runs/run-1/bundles",
            payload,
            {"Idempotency-Key": "preview-bundle-1"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(replay, result)

        # Decide ACCEPT with the preview-bound digest; preview survives.
        status, decision = self._post(
            f"/v1/approvals/{approval_id}/decisions",
            {
                "choice": "ACCEPT",
                "expectedTaskRev": approval["taskRev"],
                "expectedApprovalRev": approval["approvalRev"],
                "boundDigest": approval["boundDigest"],
            },
            {"Idempotency-Key": "preview-accept-1", "X-Actor": "actor:U7"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(decision["taskPhase"], "DONE")
        status, approval_after = self.app.handle(
            "GET",
            f"/v1/approvals/{approval_id}",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertEqual(approval_after["boundFacts"]["preview"], preview)
        self.assertEqual(approval_after["state"], "DECIDED")

    def test_api_e2_preview_validation_and_a1_a4_preview(self):
        self._start_running()
        valid = make_preview("W1")
        invalid_cases = [
            ("bad-shape", {"schemaVersion": "1"}),
            (
                "workspace-mismatch",
                finalize_preview({**copy.deepcopy(valid), "workspaceRev": "W2"}),
            ),
            (
                "digest-mismatch",
                {
                    **copy.deepcopy(valid),
                    "previewDigest": "sha256:" + "0" * 64,
                },
            ),
            (
                "oversize",
                finalize_preview(
                    {
                        **copy.deepcopy(valid),
                        "files": [
                            {
                                **copy.deepcopy(valid["files"][0]),
                                "diff": "x" * 70000,
                            }
                        ],
                        "fileCount": 1,
                    }
                ),
            ),
        ]
        for key, preview in invalid_cases:
            with self.subTest(case=key):
                status, body = self._post(
                    "/v1/runs/run-1/bundles",
                    self._bundle_payload(workspacePreview=preview),
                    {"Idempotency-Key": f"bad-bundle-{key}"},
                )
                self.assertEqual(status, 400)
                self.assertEqual(body["code"], "INVALID_REQUEST")
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM evidence_bundles")["n"],
            0,
        )
        self.assertEqual(
            self.store.query_one("SELECT COUNT(*) AS n FROM approvals")["n"],
            0,
        )
        self.assertEqual(self.service.get_task("task-1")["phase"], "RUNNING")

        # Valid E2 without preview remains accepted; failed preview keys were
        # not persisted, so reusing one of them works and yields no preview.
        status, no_preview = self._post(
            "/v1/runs/run-1/bundles",
            self._bundle_payload(),
            {"Idempotency-Key": "bad-bundle-bad-shape"},
        )
        self.assertEqual(status, 201)
        self.assertTrue(no_preview["acceptanceEligible"])
        status, no_preview_approval = self.app.handle(
            "GET",
            f"/v1/approvals/{no_preview['approvalId']}",
            {},
            b"",
        )
        self.assertEqual(status, 200)
        self.assertNotIn("preview", no_preview_approval["boundFacts"])

        # A1 CORRECTION with boundFacts.preview over HTTP, then A4 recheck.
        store, service, _ = make_service()
        self.addCleanup(store.close)
        app = CoordinatorApp(service)
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {"Idempotency-Key": "api-a1-task", "X-Actor": "actor:U7"},
            json.dumps(p2_request()).encode(),
        )
        self.assertEqual(status, 201)
        status, claim = app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/claim",
            {"Idempotency-Key": "api-a1-claim"},
            json.dumps({"nodeId": "N3", "capabilityRef": "K1"}).encode(),
        )
        self.assertEqual(status, 200)
        status, _ = app.handle(
            "POST",
            f"/v1/commands/{created['commandId']}/receipts",
            {"Idempotency-Key": "api-a1-receipt"},
            json.dumps(
                {
                    "runId": claim["runId"],
                    "epoch": "1",
                    "receiptSeq": "1",
                    "status": "APPLIED",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        service.hold_task("task-1", expected_rev=3, reason="api preview hold")
        expires_at = "2026-12-22T09:15:00Z"
        bound_facts = correction_bound_facts(
            "run-1",
            task_id="task-1",
            expires_at=expires_at,
        )
        preview = make_preview("W0")
        bound_facts["preview"] = preview
        status, approval = app.handle(
            "POST",
            "/v1/runs/run-1/approvals",
            {"Idempotency-Key": "api-a1-preview"},
            json.dumps(
                {
                    "kind": "CORRECTION",
                    "decisionRef": "D1",
                    "expectedTaskRev": "4",
                    "boundFacts": bound_facts,
                    "choices": [
                        "CORRECT",
                        "REPLAN",
                        "REQUEST_REVISION",
                        "CANCEL",
                    ],
                    "expiresAt": expires_at,
                }
            ).encode(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(approval["boundFacts"]["preview"], preview)
        self.assertEqual(approval["boundDigest"], _digest(bound_facts))
        status, decision = app.handle(
            "POST",
            f"/v1/approvals/{approval['approvalId']}/decisions",
            {"Idempotency-Key": "api-a1-decision", "X-Actor": "actor:U7"},
            json.dumps(
                {
                    "choice": "CORRECT",
                    "expectedTaskRev": approval["taskRev"],
                    "expectedApprovalRev": approval["approvalRev"],
                    "boundDigest": approval["boundDigest"],
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        command_id = decision["commandId"]
        status, _ = app.handle(
            "POST",
            f"/v1/commands/{command_id}/claim",
            {"Idempotency-Key": "api-a1-claim-correct"},
            json.dumps(
                {
                    "nodeId": "N3",
                    "capabilityRef": "K1",
                    "expectedEpoch": "1",
                }
            ).encode(),
        )
        self.assertEqual(status, 200)
        consume_body = {
            "runId": "run-1",
            "epoch": "1",
            "observedWorkspaceRev": "W1",
            "boundDigest": approval["boundDigest"],
            "capabilityRef": "K1",
        }
        status, error = app.handle(
            "POST",
            f"/v1/commands/{command_id}/consume",
            {"Idempotency-Key": "api-a1-consume-wrong-ws"},
            json.dumps(consume_body).encode(),
        )
        self.assertEqual(status, 412)
        self.assertEqual(error["code"], "WORKSPACE_CHANGED")
        consume_body["observedWorkspaceRev"] = "W0"
        status, consumption = app.handle(
            "POST",
            f"/v1/commands/{command_id}/consume",
            {"Idempotency-Key": "api-a1-consume-ok"},
            json.dumps(consume_body).encode(),
        )
        self.assertEqual(status, 200)
        self.assertIn("consumptionId", consumption)


if __name__ == "__main__":
    unittest.main()
