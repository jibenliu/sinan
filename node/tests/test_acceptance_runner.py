"""Contract task lifecycle on a synthetic node, without a verifier credential."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from node.adapters.sync.http import CoordinatorHttpClient, CoordinatorHttpError
from node.core.application.verifier import AssertionSpec
from node.export_result import ExportError, export_accepted_result
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_runner import FakeHarness
from node.verification.candidates import CandidateError, CandidateStore
from node.verification.dispatch import enqueue_attempt
from services.coordinator.tests.helpers import goal_with_acceptance_refs


CONTRACT = "sha256:" + "a" * 64
REPORT = "sha256:" + "b" * 64
LEASE = {"taskId": "task", "runId": "run", "epoch": "2", "activationRef": "start",
         "expiresAt": "2026-12-29T09:00:45Z"}
NOW = datetime(2026, 12, 29, 9, tzinfo=timezone.utc)


class Writer(FakeHarness):
    def execute(self, *, command, claim, workspace, prompt=None):
        result = super().execute(command=command, claim=claim, workspace=workspace, prompt=prompt)
        (Path(workspace.working_copy) / "web/index.html").write_text(command["kind"] + "\n")
        return result


class AcceptanceRunnerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "source"
        (self.source / "web").mkdir(parents=True)
        (self.source / "web/index.html").write_text("baseline\n")
        self.db = self.root / "node.sqlite"
        self.workspaces = self.root / "workspaces"
        self.queue = self.workspaces / ".acceptance-queue"
        self.writer = Writer()
        self.task = {
            "taskId": "task", "goalVersion": "G1", "rev": "7", "phase": "PREPARING",
            "currentRunId": "run", "currentRunEpoch": "2", "currentRunNodeId": "node",
            "goal": goal_with_acceptance_refs("AC01"), "approvals": [],
            "acceptanceMode": "ACCEPTANCE_V1", "contractDigest": CONTRACT,
            "acceptanceRequirement": "Update the main page.", "acceptanceMethod": {"actions": []},
        }
        self.coordinator = Mock(spec=CoordinatorHttpClient)
        self.coordinator.get_task.side_effect = lambda _: self.task.copy()
        self.coordinator.heartbeat.side_effect = lambda _, **kw: {
            "leaseRenewal": dict(kw["current_lease"], renewed=True) if kw["current_lease"] else {},
        }
        self.coordinator.claim_command.side_effect = self.claim
        self.coordinator.store_context_manifest.return_value = {"manifestId": "id"}
        self.coordinator.hold_task.return_value = {"rev": "8"}
        self.coordinator.open_approval.side_effect = self.approve
        self.coordinator.consume_command.return_value = {"consumptionId": "grant"}
        self.coordinator.submit_receipt.side_effect = self.receipt
        self.coordinator.register_attempt.side_effect = self.register
        self.start_node()

    def start_node(self):
        self.store = LocalNodeStore(self.db)
        self.addCleanup(self.store.close)
        self.runner = NodeRunner(
            coordinator=self.coordinator, node_id="node", capability_ref="K1",
            workspace_source=str(self.source), workspace_root=str(self.workspaces),
            store=self.store, harness=self.writer, clock=lambda: NOW, poll_seconds=0,
            assertion_specs=[AssertionSpec("AC01", "file_exists", path="web/index.html")],
        )
        self.addCleanup(self.runner.close)
        self.archive = CandidateStore(self.store, self.runner.workspace_manager)

    def claim(self, command_id, **kwargs):
        lease = dict(LEASE, activationRef="recover" if command_id == "again" else "start")
        if command_id == "repair":
            lease.update(activationRef=command_id, expiresAt="2026-12-29T09:02:00Z")
        return dict(lease, commandId=command_id, lease=lease)

    def approve(self, **kw):
        approval = {
            "approvalId": "decision", "kind": "CORRECTION", "taskId": "task", "runId": "run",
            "state": "PENDING", "boundDigest": "digest", "choices": kw["choices"],
            "boundFacts": kw["bound_facts"], "expiresAt": kw["expires_at"],
        }
        self.coordinator.get_approval.return_value = approval
        self.task.update(phase="WAITING_DECISION", approvals=[approval])
        return approval

    def receipt(self, command_id, **kw):
        if kw["status"] == "APPLIED" and command_id != "again":
            self.task.update(phase="RUNNING")
        return {"commandId": command_id, "commandStatus": kw["status"]}

    def register(self, run_id, *, body, idempotency_key):
        attempt = ("first", "second")[self.coordinator.register_attempt.call_count - 1]
        self.task.update(phase="VERIFYING", activeAttempt={
            "state": "ACTIVE", "attemptId": attempt, "actionId": body["actionId"],
            "artifactRef": body["artifactRef"], "activationRef": body["activationRef"],
        })
        return {"attemptId": attempt, "deadline": "2026-12-29T09:05:00Z"}

    def step(self, *commands):
        self.coordinator.pull_commands.return_value = {"commands": list(commands), "nextCursor": "1"}
        return self.runner.step()

    def start(self):
        self.step({"commandId": "start", "kind": "START_RUN"})
        self.assertEqual(self.writer.kinds, ["START_RUN"])
        self.assertEqual(self.task["phase"], "WAITING_DECISION")
        self.coordinator.register_attempt.assert_not_called()
        self.task["approvals"][0].update(state="DECIDED", choice="CORRECT")

    def correct(self):
        self.start()
        result = self.step({"commandId": "correct", "kind": "CORRECT", "runId": "run"})
        self.assertEqual(result["actions"], ["verification-dispatched"])
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT"])
        return self.coordinator.register_attempt.call_args.kwargs["body"]

    def fail_verification(self):
        body = self.correct()
        self.task.update(activeAttempt=None, reportRef="first")
        self.assertEqual(self.step()["actions"], ["lease-cleared-verifying"])
        self.assertEqual(self.store.get_current_lease(), {})
        command = {**body, "commandId": "again", "kind": "REVERIFY_CANDIDATE",
                   "taskId": "task", "runId": "run", "attemptId": "first", "actionId": "retry"}
        self.coordinator.get_command.return_value = dict(command, status="ACCEPTED", claimedBy="node")
        return command

    def rework(self):
        prior = self.fail_verification()
        self.task["activeAttempt"] = {
            "state": "CLOSED", "attemptId": "first", "artifactRef": prior["artifactRef"],
        }
        command = dict(
            prior, commandId="repair", kind="REWORK_CANDIDATE", actionId="rewrite",
            grantDigest=REPORT, payloadDigest=REPORT, epoch="2", deadline="2026-12-29T09:05:00Z",
            remainingBudget={"toolCalls": 1}, feedback=[{"actual": "untrusted observation"}],
        )
        remote = dict(command, status="ACCEPTED", claimedBy="node", consumedAt=None)
        self.coordinator.get_command.return_value = remote
        self.writer.supports_isolated_rework = True

        def consume(command_id, **kwargs):
            self.task.update(phase="RUNNING")
            remote.update(consumptionId="one", consumedAt="2026-12-29T09:00:00Z",
                          validUntil="2026-12-29T09:01:00Z")
            return dict(remote)

        self.coordinator.consume_command.side_effect = consume
        return command

    def restart(self):
        self.runner.close()
        self.store.close()
        self.start_node()
        return self.step()

    def test_restart_after_d3_uses_the_durable_claim_and_sealed_origin(self):
        command = self.rework()
        prior = self.store.get_workspace("run")
        self.coordinator.get_command.side_effect = TimeoutError()
        self.step(command)
        self.assertEqual(self.store.claimed_reverifications()[0]["commandId"], "repair")
        self.coordinator.consume_command.assert_called_once()  # CORRECT only
        self.coordinator.get_command.side_effect = None
        self.store.set_current_lease({})  # D3 was saved before the local lease
        self.assertEqual(self.restart()["actions"], ["verification-dispatched"])
        self.assertEqual(self.coordinator.claim_command.call_count, 3)
        self.assertEqual(self.coordinator.consume_command.call_count, 2)
        self.assertEqual(self.coordinator.consume_command.call_args.kwargs["bound_digest"], REPORT)
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT", "REWORK_CANDIDATE"])
        self.assertIn("untrusted observation", self.writer.prompts[-1])
        self.assertNotIn("No A1 approval decision applies", self.writer.prompts[-1])
        body = self.coordinator.register_attempt.call_args.kwargs["body"]
        self.assertEqual((body["actionId"], body["activationRef"]), ("rewrite", "repair"))
        self.assertEqual(body["baselineDigest"], command["baselineDigest"])
        self.assertNotEqual(body["artifactRef"], command["artifactRef"])
        self.assertEqual((Path(prior.working_copy) / "web/index.html").read_text(), "CORRECT\n")
        self.assertNotEqual(self.store.get_workspace("run").workspace_id, prior.workspace_id)

    def test_consumed_a4_lost_response_is_unknown_and_never_replayed(self):
        command = self.rework()
        consume = self.coordinator.consume_command.side_effect

        def lost(*args, **kwargs):
            consume(*args, **kwargs)
            raise TimeoutError()

        self.coordinator.consume_command.side_effect = lost
        self.step(command)
        self.store.set_current_lease({})
        with patch(f"{__name__}.NOW", NOW + timedelta(minutes=5)):
            self.restart()
        self.step(command)
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT"])
        self.assertEqual(self.coordinator.consume_command.call_count, 2)
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["status"], "UNKNOWN")
        self.coordinator.register_attempt.assert_called_once()
        self.assertFalse(self.store.claimed_reverifications())

    def test_restart_with_completed_write_only_resubmits_missing_d4(self):
        command = self.rework()
        self.coordinator.submit_receipt.side_effect = TimeoutError()
        self.step(command)
        self.coordinator.register_attempt.assert_called_once()
        receipt = self.coordinator.submit_receipt.call_args
        self.coordinator.submit_receipt.side_effect = self.receipt
        self.assertEqual(self.restart()["actions"], ["verification-dispatched"])
        self.assertEqual(self.coordinator.submit_receipt.call_args, receipt)
        self.step(command)
        self.assertEqual(self.writer.kinds.count("REWORK_CANDIDATE"), 1)
        self.assertEqual(self.coordinator.consume_command.call_count, 2)
        self.assertEqual(self.coordinator.register_attempt.call_count, 2)
        self.assertFalse(self.store.claimed_reverifications())

    def test_restart_with_lost_d4_response_only_reconciles_the_confirmed_command(self):
        command = self.rework()
        self.coordinator.submit_receipt.side_effect = TimeoutError()
        self.step(command)
        self.coordinator.get_command.return_value.update(status="APPLIED", nativeReceipt={"nativeRef": "turn-3"})
        self.assertEqual(self.restart()["actions"], ["verification-dispatched"])
        self.assertEqual(self.coordinator.submit_receipt.call_count, 3)
        self.assertEqual(self.writer.kinds.count("REWORK_CANDIDATE"), 1)

    def test_rework_requires_the_matching_applied_receipt_before_registration(self):
        command = self.rework()
        self.coordinator.submit_receipt.side_effect = None
        self.coordinator.submit_receipt.return_value = {"commandId": "repair", "commandStatus": "EXPIRED"}
        self.step(command)
        self.coordinator.register_attempt.assert_called_once()
        self.coordinator.get_command.return_value.update(status="EXPIRED")
        self.restart()
        self.assertFalse(self.store.claimed_reverifications())
        self.assertEqual(self.writer.kinds.count("REWORK_CANDIDATE"), 1)
        self.assertFalse(self.store.get_current_lease())

    def test_rework_event_recovery_is_idempotent_and_never_replays_the_turn(self):
        command = self.rework()
        self.coordinator.ingest_events.side_effect = TimeoutError()
        self.step(command)
        lost = self.coordinator.ingest_events.call_args
        self.coordinator.register_attempt.assert_called_once()
        self.coordinator.get_command.return_value.update(status="APPLIED", nativeReceipt={"nativeRef": "turn-3"})
        self.coordinator.ingest_events.side_effect = None
        self.assertEqual(self.restart()["actions"], ["verification-dispatched"])
        self.assertEqual(self.coordinator.ingest_events.call_args, lost)
        self.assertEqual(self.coordinator.submit_receipt.call_count, 3)
        self.assertEqual(self.writer.kinds.count("REWORK_CANDIDATE"), 1)

    def test_rework_launch_window_is_rechecked_after_context_assembly(self):
        command = self.rework()

        def delayed(*args, **kwargs):
            self.runner.runtime.clock = lambda: NOW + timedelta(seconds=60)
            return {"manifestId": "id"}

        self.coordinator.store_context_manifest.side_effect = delayed
        self.step(command)
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT"])
        self.assertEqual(self.coordinator.consume_command.call_count, 2)
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["status"], "REJECTED")
        self.assertIn("window expired", self.coordinator.submit_receipt.call_args.kwargs["reason"])
        self.coordinator.register_attempt.assert_called_once()

    def test_cancellation_during_rework_setup_does_not_launch_the_harness(self):
        command = self.rework()

        def cancel(*args, **kwargs):
            self.task.update(phase="STOPPING")
            return {"manifestId": "id"}

        self.coordinator.store_context_manifest.side_effect = cancel
        self.step(command)
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT"])
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["status"], "REJECTED")
        self.coordinator.register_attempt.assert_called_once()

    def test_sealed_candidate_mismatch_rejects_rework_before_a4(self):
        command = self.rework()
        command["candidateDigest"] = REPORT
        self.coordinator.get_command.return_value.update(candidateDigest=REPORT)
        self.step(command)
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT"])
        self.coordinator.consume_command.assert_called_once()
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["status"], "REJECTED")
        self.coordinator.register_attempt.assert_called_once()

    def test_rework_requires_a_locally_opted_in_isolated_harness(self):
        command = self.rework()
        del self.writer.supports_isolated_rework
        self.step(command)
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT"])
        self.coordinator.consume_command.assert_called_once()
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["status"], "REJECTED")

    def test_write_approval_seal_and_active_lease(self):
        body = self.correct()
        self.assertEqual(body, {
            "contractDigest": CONTRACT, "epoch": 2, "expectedTaskRev": 7, "activationRef": "start",
            "goalVersion": "G1", "planRef": "S1", "actionId": None, "workspaceRev": "W1",
            "methodProposal": self.task["acceptanceMethod"], "artifactRef": body["artifactRef"],
            "baselineDigest": body["baselineDigest"], "candidateDigest": body["candidateDigest"],
        })
        self.assertIn("Update the main page.", self.writer.prompts[0])
        item = self.archive.load(
            "run", body["artifactRef"], contract_digest=CONTRACT,
            baseline_digest=body["baselineDigest"], candidate_digest=body["candidateDigest"],
        )
        self.assertEqual((item.baseline_dir / "web/index.html").read_text(), "baseline\n")
        self.assertEqual((item.candidate_dir / "web/index.html").read_text(), "CORRECT\n")
        message = self.queue / "first.json"
        self.assertEqual(json.loads(message.read_text()), {
            "attemptId": "first", "runId": "run", "artifactRef": body["artifactRef"],
        })
        message.unlink()  # verifier took ownership
        self.step()
        self.assertFalse(message.exists())
        self.assertEqual(self.store.get_current_lease()["activationRef"], "start")
        self.coordinator.register_attempt.assert_called_once()
        self.coordinator.submit_bundle.assert_not_called()
        self.coordinator.open_approval.assert_called_once()

    def test_reverification_never_consumes_or_writes_even_after_lease_release(self):
        command = self.fail_verification()
        self.step(command)
        self.assertEqual(self.coordinator.claim_command.call_args.kwargs["expected_epoch"], 2)
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT"])
        self.coordinator.consume_command.assert_called_once()
        registered = self.coordinator.register_attempt.call_args.kwargs["body"]
        for key in ("artifactRef", "baselineDigest", "candidateDigest", "contractDigest", "actionId"):
            self.assertEqual(registered[key], command[key])
        self.assertEqual(registered["activationRef"], "recover")
        self.assertTrue((self.queue / "second.json").exists())
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["native_ref"], "second")
        self.assertEqual(self.store.get_current_lease()["activationRef"], "recover")
        self.step(command)
        self.assertEqual(self.coordinator.register_attempt.call_count, 2)

    def test_lost_registration_recovers_from_active_attempt_without_reregistering(self):
        command = self.fail_verification()
        with patch("node.core.application.acceptance.enqueue_attempt", side_effect=OSError("offline")):
            with self.assertLogs("agentconsistency.node", "ERROR"):
                self.step(command)
        self.assertFalse((self.queue / "second.json").exists())
        self.store.close()
        self.start_node()
        self.step()
        self.assertTrue((self.queue / "second.json").exists())
        self.assertEqual(self.coordinator.register_attempt.call_count, 2)
        self.assertFalse(self.store.claimed_reverifications())
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["status"], "APPLIED")

    def test_lost_d4_response_is_reconciled_without_another_dispatch_or_receipt(self):
        command = self.fail_verification()
        self.coordinator.submit_receipt.side_effect = TimeoutError()
        self.step(command)
        (self.queue / "second.json").unlink()
        self.coordinator.get_command.return_value["status"] = "APPLIED"
        self.step()
        self.assertFalse((self.queue / "second.json").exists())
        self.assertEqual(self.coordinator.submit_receipt.call_count, 3)
        self.assertFalse(self.store.claimed_reverifications())
        self.assertEqual(self.coordinator.register_attempt.call_count, 2)

    def test_rejected_registration_releases_failed_attempt_without_retry(self):
        command = self.fail_verification()
        self.coordinator.register_attempt.side_effect = CoordinatorHttpError(409, code="STALE_ATTEMPT")
        self.step(command)
        self.step()
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["status"], "REJECTED")
        self.assertFalse(self.store.claimed_reverifications())
        self.assertFalse(self.store.get_current_lease())
        self.assertEqual(self.coordinator.register_attempt.call_count, 2)

    def test_broken_replay_binding_is_rejected_without_touching_the_workspace(self):
        command = self.fail_verification()
        self.step({**command, "candidateDigest": REPORT})
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["status"], "REJECTED")
        self.coordinator.register_attempt.assert_called_once()
        self.coordinator.consume_command.assert_called_once()
        self.assertFalse(self.store.get_current_lease())

    def test_pending_write_and_missing_event_are_not_acceptance_evidence(self):
        self.start()
        self.task["phase"] = "RUNNING"
        self.step()
        self.coordinator.register_attempt.assert_not_called()
        self.coordinator.ingest_events.side_effect = TimeoutError()
        self.step({"commandId": "correct", "kind": "CORRECT", "runId": "run"})
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT"])
        self.coordinator.register_attempt.assert_not_called()
        self.coordinator.submit_bundle.assert_not_called()
        self.assertFalse(self.queue.exists())

    def test_return_forks_without_changing_the_approved_snapshot(self):
        prior = self.correct()
        original = self.store.get_workspace("run")
        final = dict(
            self.task["approvals"][0], approvalId="final", kind="FINAL",
            choice="RETURN", boundFacts=prior, boundDigest="final-binding",
        )
        self.task.update(phase="RUNNING", activeAttempt=None)
        self.task["approvals"].insert(0, final)
        self.coordinator.get_approval.return_value = final
        self.step()
        self.coordinator.register_attempt.assert_called_once()
        self.step({"commandId": "return", "kind": "RETURN_FOR_REVISION", "runId": "run"})
        self.assertEqual(self.writer.kinds, ["START_RUN", "CORRECT", "RETURN_FOR_REVISION"])
        registered = self.coordinator.register_attempt.call_args.kwargs["body"]
        self.assertNotEqual(registered["artifactRef"], prior["artifactRef"])
        self.assertEqual(registered["baselineDigest"], prior["baselineDigest"])
        self.assertEqual((Path(original.working_copy) / "web/index.html").read_text(), "CORRECT\n")
        self.assertNotEqual(self.store.get_workspace("run").workspace_id, original.workspace_id)

    def test_unavailable_w0_stops_before_harness(self):
        with patch.object(CandidateStore, "save_baseline", side_effect=CandidateError("missing W0")):
            self.step({"commandId": "start", "kind": "START_RUN"})
        self.assertFalse(self.writer.kinds)
        self.assertEqual(self.coordinator.submit_receipt.call_args.kwargs["status"], "REJECTED")
        self.coordinator.register_attempt.assert_not_called()

    def test_late_heartbeat_cannot_restore_or_supersede_the_lease(self):
        for latest in ({}, dict(LEASE, activationRef="next")):
            with self.subTest(latest=latest):
                self.store.set_current_lease(LEASE)

                def stale(*args, **kwargs):
                    self.store.set_current_lease(latest)
                    return {"leaseRenewal": dict(LEASE, renewed=True)}

                self.coordinator.heartbeat.side_effect = stale
                self.runner.runtime.heartbeat()
                self.assertEqual(self.store.get_current_lease(), latest)

    def test_http_attempt_registration_marks_node_identity_and_queue_rejects_paths(self):
        client = CoordinatorHttpClient("http://localhost", node_id="node")
        with patch.object(client, "_request") as request:
            client.register_attempt("run/1", body={"epoch": 2}, idempotency_key="once")
            request.assert_called_once_with(
                "POST", "/v1/acceptance/runs/run%2F1/attempts", body={"epoch": 2},
                node_protocol=True, idempotency_key="once",
            )
        with self.assertRaises(ValueError):
            enqueue_attempt(self.root, run_id="run", attempt_id="../escape", artifact_ref="id")
        self.assertFalse((self.root / "escape.json").exists())

    def test_export_uses_confirmed_candidate_even_with_another_w1(self):
        body = self.correct()
        accepted = {key: body[key] for key in (
            "baselineDigest", "candidateDigest", "contractDigest", "workspaceRev", "artifactRef",
        )}
        accepted.update(runId="run", attemptId="first", reportDigest=REPORT)
        self.task.update(phase="DONE", reportRef="first", acceptedCandidate=accepted)
        prior = self.store.get_workspace("run")
        new = self.runner.workspace_manager.fork_candidate(prior, from_run_id="run")
        (Path(new.working_copy) / "web/index.html").write_text("other W1\n")
        self.store.save_workspace("task", "run", new, now="later")
        self.archive.seal("run", new, contract_digest=CONTRACT)

        def export(folder, **overrides):
            return export_accepted_result(
                task_id="task", run_id=None, store_path=self.db, workspace_root=self.workspaces,
                source_path=self.source, out_path=self.root / folder, coordinator="unused",
                node_id="node", node_token=None, task_state={**self.task, **overrides},
            )

        result = export("out")
        self.assertEqual(result["workspace"]["workspaceId"], prior.workspace_id)
        self.assertEqual(result["acceptedCandidate"], accepted)
        self.assertIn("+CORRECT", (self.root / "out/result.patch").read_text())
        for invalid in (None, {}, dict(accepted, candidateDigest=REPORT),
                        dict(accepted, runId="other"), dict(accepted, attemptId="other"),
                        dict(accepted, reportDigest="bad"), dict(accepted, contractDigest=REPORT)):
            with self.subTest(invalid=invalid), self.assertRaises(ExportError):
                export("invalid", acceptedCandidate=invalid)
        with self.assertRaises(ExportError):
            export("invalid", approvals=[{
                "kind": "FINAL", "choice": "ACCEPT", "boundFacts": {"reportDigest": CONTRACT},
            }])
        self.assertFalse((self.root / "invalid").exists())
