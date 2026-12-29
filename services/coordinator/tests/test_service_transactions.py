"""Check the service transaction boundary against real SQLite failures."""

import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from services.coordinator.service import Conflict
from services.coordinator.tests.helpers import (
    assertion_result,
    create_task,
    goal_with_acceptance_refs,
    hold_for_decision,
    make_service,
)


class ServiceTransactionTests(unittest.TestCase):
    def setUp(self):
        self.store, self.service, _ = make_service()
        self.addCleanup(self.store.close)

    @contextmanager
    def fail_at_idempotency_record(self):
        # Fail late, after the domain changes and related outbox writes.
        # RAISE(ABORT) cancels only this INSERT. The transaction owner must
        # roll back every previous statement, including any nested operation.
        conn = self.store.conn
        conn.execute(
            """
            CREATE TEMP TRIGGER block_idempotency
            BEFORE INSERT ON idempotency_keys
            BEGIN
                SELECT RAISE(ABORT, 'injected failure');
            END
            """
        )
        before = tuple(conn.iterdump())
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected failure"):
            yield
        self.assertFalse(conn.in_transaction)
        self.assertEqual(tuple(conn.iterdump()), before)

    def test_task_creation_rolls_back_plan_command_and_outbox(self):
        with self.fail_at_idempotency_record():
            create_task(self.service)

    def test_goal_revision_rolls_back_run_lease_plan_and_outbox(self):
        task = create_task(self.service)
        _, rev = hold_for_decision(self.service, task)
        with self.fail_at_idempotency_record():
            self.service.revise_goal(
                task.task_id,
                expected_task_rev=int(rev),
                parent_goal_version=task.goal_version,
                goal=goal_with_acceptance_refs("AC01"),
                reason="revise the acceptance criteria",
                actor="actor:U7",
                idempotency_key="revise",
            )

    def running_task(self):
        task = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
            approval_policy={"makerChecker": True, "requiredApprovals": 2},
        )
        claim = self.service.claim_command(
            task.command_id, node_id="N3", capability_ref="K1"
        )
        self.service.submit_receipt(
            task.command_id,
            run_id=claim.run_id,
            epoch=claim.epoch,
            receipt_seq="1",
            status="APPLIED",
        )
        return claim.run_id

    def submit_bundle(self, run_id):
        return self.service.submit_bundle(
            run_id,
            workspace_rev="W1",
            goal_version="1",
            plan_ref="S1",
            bundle_ref="B1",
            assertion_results=[assertion_result("AC01", "PASS")],
            artifact_ref="artifact:W1",
            idempotency_key="evidence",
        )

    def test_evidence_rolls_back_final_approval_task_and_both_outbox_events(self):
        run_id = self.running_task()
        with self.fail_at_idempotency_record():
            self.submit_bundle(run_id)

    def test_concurrent_final_votes_count_once_per_revision_and_replay(self):
        run_id = self.running_task()
        bundle = self.submit_bundle(run_id)
        self.assertEqual(self.submit_bundle(run_id), bundle)
        approval = self.service.get_approval(bundle["approvalId"])
        self.assertEqual(approval["kind"], "FINAL")

        def vote(actor, rev):
            return self.service.decide_approval(
                approval_id=approval["approvalId"],
                choice="ACCEPT",
                expected_task_rev=int(approval["taskRev"]),
                expected_approval_rev=rev,
                bound_digest=approval["boundDigest"],
                actor=actor,
                idempotency_key=f"vote-{actor}-{rev}",
            )

        ready = threading.Barrier(2, timeout=5)

        def race(actor):
            ready.wait()
            try:
                return vote(actor, 1)["approvalState"]
            except Conflict as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            votes = dict(zip(("a", "b"), pool.map(race, ("a", "b"))))
        self.assertCountEqual(votes.values(), ["PENDING", "REV_CONFLICT"])
        second = next(actor for actor, state in votes.items() if state == "REV_CONFLICT")
        final = vote(second, 2)
        self.assertEqual(final["taskPhase"], "DONE")
        self.assertEqual(vote(second, 2), final)
        decisions = self.store.query_all("SELECT actor FROM approval_decisions")
        self.assertCountEqual([row["actor"] for row in decisions], ["a", "b"])
        events = self.store.query_all(
            "SELECT event_type FROM outbox WHERE aggregate_type IN ('approval', 'bundle')"
        )
        self.assertCountEqual(
            [row["event_type"] for row in events],
            ["BundleSubmitted", "ApprovalOpened", "ApprovalDecisionRecorded", "ApprovalDecided"],
        )
