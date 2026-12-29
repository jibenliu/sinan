"""Node takeover execution tests (task-74).

A user takeover (P6) closes run-1 and queues a START_RUN with
``takeoverFromRunId``. The node must fork run-1's workspace (candidate edits
plus original baseline), run the new run/thread in that fork, keep the run
handoff as P1 context, and fail closed (BLOCKED, no fresh source fallback)
when the prior workspace cannot be forked.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.request import ProxyHandler, Request, build_opener

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.workspace import WorkspaceError
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)

NO_PROXY_OPENER = build_opener(ProxyHandler({}))


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TakeoverHarness:
    """Fake managed-write harness appending a run/kind marker to the page."""

    def __init__(self) -> None:
        self.kinds: list[str] = []
        self.prompts: list[str | None] = []
        self.workspaces: list[str] = []
        self.run_ids: list[str] = []
        self.befores: list[str | None] = []
        self.contents: list[str] = []

    def guard_profile(self):
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=True,
            supported=True,
            native_policy="takeover test fake",
        )

    def execute(self, *, command, claim, workspace, prompt=None):
        kind = str(command.get("kind") or "")
        run_id = str(claim.get("runId") or "")
        target = Path(workspace.working_copy) / "web/index.html"
        before = target.read_text(encoding="utf-8") if target.exists() else None
        content = (before or "") + f"{run_id}:{kind}\n"
        target.write_text(content, encoding="utf-8")
        self.kinds.append(kind)
        self.prompts.append(prompt)
        self.workspaces.append(workspace.workspace_id)
        self.run_ids.append(run_id)
        self.befores.append(before)
        self.contents.append(content)
        return HarnessResult(
            status="APPLIED",
            native_ref=f"turn-{len(self.kinds)}",
            observed_at="2026-12-22T09:00:00Z",
        )


class TakeoverHTTPTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "web").mkdir(parents=True)
        (self.repo / "ac").mkdir()
        (self.repo / "web" / "index.html").write_text(
            "baseline page\n",
            encoding="utf-8",
        )
        (self.repo / "ac" / "store.py").write_text(
            "protected baseline\n",
            encoding="utf-8",
        )
        (self.repo / "ac" / "engine.py").write_text(
            "engine baseline\n",
            encoding="utf-8",
        )
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.local_store = LocalNodeStore(":memory:")
        self.addCleanup(self.local_store.close)
        self.server = create_server(
            CoordinatorApp(self.service),
            host="127.0.0.1",
            port=0,
        )
        self.server_thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05),
            daemon=True,
        )
        self.server_thread.start()
        self.addCleanup(self.server_thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.user = CoordinatorHttpClient(self.base_url)
        self.node_http = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
        )
        self.harness = TakeoverHarness()
        self.runner = NodeRunner(
            coordinator=self.node_http,
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            harness=self.harness,
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            clock=self.clock.now,
            poll_seconds=0,
            project_id="P9",
            harness_name="codex",
        )
        self.addCleanup(self.runner.close)
        self.created = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _workspace_root(self) -> Path:
        return Path(self.runner.workspace_root)

    def _workspace_dirs(self) -> list[str]:
        root = self._workspace_root()
        if not root.exists():
            return []
        return sorted(path.name for path in root.iterdir())

    def _takeover(
        self,
        task: dict,
        *,
        key: str = "takeover-1",
        reason: str = "  operator takeover  ",
    ) -> tuple[int, dict]:
        body = json.dumps(
            {
                "expectedTaskRev": int(task["rev"]),
                "runId": task["currentRunId"],
                "epoch": int(task["currentRunEpoch"]),
                "reason": reason,
            }
        ).encode("utf-8")
        request = Request(
            self.base_url + "/v1/tasks/task-1/takeover",
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Actor": "actor:U7",
                "Idempotency-Key": key,
            },
            method="POST",
        )
        with NO_PROXY_OPENER.open(request, timeout=10) as response:
            return int(response.status), json.loads(response.read())

    def _approvals(self, task_id: str = "task-1") -> list[dict]:
        return self.service.get_task(task_id)["approvals"]

    def _approval(
        self,
        *,
        run_id: str | None = None,
        kind: str | None = None,
        state: str | None = None,
    ) -> dict:
        for approval in self._approvals():
            if run_id is not None and approval.get("runId") != run_id:
                continue
            if kind is not None and approval.get("kind") != kind:
                continue
            if state is not None and approval.get("state") != state:
                continue
            return approval
        raise AssertionError(
            f"approval not found: run={run_id} kind={kind} state={state}"
        )

    def _decide(
        self,
        approval: dict,
        choice: str,
        *,
        key: str,
    ) -> dict:
        return self.user.decide_approval(
            approval_id=approval["approvalId"],
            choice=choice,
            expected_task_rev=int(approval["taskRev"]),
            expected_approval_rev=int(approval["approvalRev"]),
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key=key,
        )

    def _events(self, event_type: str) -> list[dict]:
        return [
            event
            for event in self.local_store.events()
            if event["eventType"] == event_type
        ]

    def _manifests(self) -> list[dict]:
        return self.user.list_context_manifests("task-1")["items"]

    def _source_digests(self) -> dict[str, str]:
        return {
            "index": file_digest(self.repo / "web" / "index.html"),
            "store": file_digest(self.repo / "ac" / "store.py"),
            "engine": file_digest(self.repo / "ac" / "engine.py"),
        }

    def _setup_holding(self) -> dict:
        tick = self.runner.runtime.tick()
        self.assertEqual(tick["claimed"], ["cmd-1"])
        self.assertEqual(tick["executed"], ["cmd-1"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "RUNNING")
        held = self.user.hold_task(
            "task-1",
            expected_task_rev=int(task["rev"]),
            reason="holding before takeover",
            actor="actor:U7",
            idempotency_key="takeover-hold-setup",
        )
        self.assertEqual(held["phase"], "HOLDING")
        self.assertEqual(self.local_store.get_current_lease()["runId"], "run-1")
        return self.service.get_task("task-1")

    def _setup_waiting_decision(self) -> dict:
        first = self.runner.step()
        self.assertEqual(first["tick"]["claimed"], ["cmd-1"])
        self.assertEqual(first["actions"], ["approval-opened"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(len(task["approvals"]), 1)
        self.assertEqual(task["approvals"][0]["kind"], "CORRECTION")
        self.assertEqual(task["approvals"][0]["state"], "PENDING")
        return task

    def _setup_awaiting_acceptance(self) -> dict:
        task = self._setup_waiting_decision()
        correction = self._approval(
            run_id="run-1",
            kind="CORRECTION",
            state="PENDING",
        )
        self._decide(correction, "CORRECT", key="takeover-run1-correct")
        second = self.runner.step()
        self.assertEqual(second["actions"], ["verified"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        final = self._approval(
            run_id="run-1",
            kind="FINAL",
            state="PENDING",
        )
        self.assertEqual(final["kind"], "FINAL")
        self.assertEqual(self.local_store.get_current_lease()["runId"], "run-1")
        return task


class TakeoverE2ETests(TakeoverHTTPTestBase):
    def test_normal_start_run_without_takeover_is_unchanged(self) -> None:
        first = self.runner.step()
        self.assertEqual(first["tick"]["claimed"], ["cmd-1"])
        self.assertEqual(first["tick"]["executed"], ["cmd-1"])
        self.assertEqual(first["actions"], ["approval-opened"])
        self.assertEqual(self.harness.kinds, ["START_RUN"])
        self.assertNotIn("PRIOR-RUN HANDOFF SUMMARY", self.harness.prompts[0])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(task["currentRunId"], "run-1")
        self.assertIsNone(task["latestHandoff"])
        self.assertEqual(len(self._events("WorkspacePrepared")), 1)
        self.assertEqual(self._events("WorkspaceTakeoverPrepared"), [])
        self.assertEqual(self._events("WorkspaceTakeoverFailed"), [])
        self.assertEqual(self._events("TakeoverLeaseCleared"), [])
        workspace = self.local_store.get_workspace("run-1")
        self.assertIsNotNone(workspace)
        content = (Path(workspace.working_copy) / "web" / "index.html").read_text(
            encoding="utf-8"
        )
        self.assertEqual(
            content,
            "baseline page\nrun-1:START_RUN\n",
        )
        manifest = self._manifests()[0]["manifest"]
        self.assertFalse(
            any(
                entry["ref"].startswith("handoff:")
                for entry in manifest["includedEvidence"]
            )
        )

    def test_queued_takeover_stale_lease_reconcile_fallback(self) -> None:
        task = self._setup_waiting_decision()
        status, takeover = self._takeover(
            task,
            key="takeover-reconcile-fallback",
        )
        self.assertEqual(status, 202)
        # Reconciling before the next tick clears the superseded local lease
        # without requiring a REQUEST_REVISION approval.
        self.assertEqual(self.runner._reconcile(), ["lease-cleared"])
        self.assertEqual(self.local_store.get_current_lease(), {})
        released = self._events("RevisionLeaseReleased")
        self.assertEqual(len(released), 1)
        self.assertIn("QUEUED", released[0]["payload"]["reason"])
        self.assertIsNone(released[0]["payload"]["approvalId"])

        step = self.runner.step()
        self.assertEqual(step["tick"]["claimed"], [takeover["commandId"]])
        self.assertEqual(step["tick"]["executed"], [takeover["commandId"]])
        self.assertEqual(step["actions"], ["approval-opened"])
        after = self.service.get_task("task-1")
        self.assertEqual(after["currentRunId"], "run-2")
        self.assertEqual(after["phase"], "WAITING_DECISION")
        self.assertEqual(after["latestHandoff"]["handoffId"], "handoff-1")

    def _run_success_scenario(self, phase: str) -> None:
        if phase == "HOLDING":
            task_before = self._setup_holding()
            expected_old_kinds = ["START_RUN"]
        elif phase == "WAITING_DECISION":
            task_before = self._setup_waiting_decision()
            expected_old_kinds = ["START_RUN"]
        elif phase == "AWAITING_ACCEPTANCE":
            task_before = self._setup_awaiting_acceptance()
            expected_old_kinds = ["START_RUN", "CORRECT"]
        else:  # pragma: no cover - test helper only
            raise AssertionError(f"unknown phase {phase}")
        self.assertEqual(self.harness.kinds, expected_old_kinds)
        self.assertNotIn("PRIOR-RUN HANDOFF SUMMARY", self.harness.prompts[0])

        prior = self.local_store.get_workspace("run-1")
        self.assertIsNotNone(prior)
        prior_work = Path(prior.working_copy)
        prior_snapshot = self.runner.workspace_manager.snapshot(prior)
        prior_diff = self.runner.workspace_manager.diff(prior)
        prior_baseline = self.runner.workspace_manager.baseline_snapshot(prior)
        prior_file_before = (prior_work / "web" / "index.html").read_text(
            encoding="utf-8"
        )
        expected_prior_markers = [
            f"run-1:{kind}\n" for kind in expected_old_kinds
        ]
        for marker in expected_prior_markers:
            self.assertIn(marker, prior_file_before)
        source_before = self._source_digests()
        workspace_dirs_before = self._workspace_dirs()
        old_approvals_before = {
            approval["approvalId"]: dict(approval)
            for approval in self._approvals()
        }
        pending_before = [
            approval["approvalId"]
            for approval in old_approvals_before.values()
            if approval["state"] == "PENDING"
        ]

        # P6 takeover request (user only) -> QUEUED + new START_RUN.
        status, takeover = self._takeover(task_before)
        self.assertEqual(status, 202)
        self.assertEqual(takeover["taskId"], "task-1")
        self.assertEqual(takeover["fromRunId"], "run-1")
        self.assertEqual(takeover["targetNodeId"], "N3")
        self.assertEqual(takeover["phase"], "QUEUED")
        self.assertEqual(takeover["goalVersion"], task_before["goalVersion"])
        self.assertEqual(
            takeover["taskRev"],
            str(int(task_before["rev"]) + 1),
        )
        self.assertEqual(takeover["reason"], "operator takeover")
        command_id = takeover["commandId"]
        queued_command = self.service.get_command(command_id)
        self.assertEqual(queued_command["kind"], "START_RUN")
        self.assertEqual(queued_command["status"], "PENDING")
        self.assertEqual(queued_command["expectedPhase"], "QUEUED")
        self.assertEqual(queued_command["targetNodeId"], "N3")
        self.assertEqual(queued_command["takeoverFromRunId"], "run-1")
        self.assertIsNone(queued_command["runId"])
        self.assertIsNone(queued_command["epoch"])

        queued = self.service.get_task("task-1")
        self.assertEqual(queued["phase"], "QUEUED")
        self.assertIsNone(queued["currentRunId"])
        self.assertIsNone(queued["currentRunEpoch"])
        self.assertEqual(queued["goalVersion"], task_before["goalVersion"])
        self.assertIsNone(queued["latestHandoff"])
        for approval in self._approvals():
            if approval["approvalId"] in pending_before:
                self.assertEqual(approval["state"], "SUPERSEDED")
                self.assertEqual(
                    approval["approvalRev"],
                    str(
                        int(old_approvals_before[approval["approvalId"]][
                            "approvalRev"
                        ])
                        + 1
                    ),
                )
            else:
                self.assertEqual(
                    approval["state"],
                    old_approvals_before[approval["approvalId"]]["state"],
                )
        old_run = self.service.store.query_one(
            "SELECT state FROM runs WHERE run_id = 'run-1'"
        )
        self.assertEqual(old_run["state"], "CLOSED")
        self.assertEqual(
            self.service.store.query_one(
                "SELECT COUNT(*) AS n FROM leases WHERE task_id = 'task-1'"
            )["n"],
            0,
        )

        # One runner step clears the stale local lease, claims run-2, forks
        # run-1's workspace, runs the new turn, and opens a new A1.
        step = self.runner.step()
        self.assertEqual(step["tick"]["claimed"], [command_id])
        self.assertEqual(step["tick"]["executed"], [command_id])
        self.assertEqual(step["actions"], ["approval-opened"])
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "WAITING_DECISION")
        self.assertEqual(task_after["currentRunId"], "run-2")
        self.assertEqual(task_after["currentRunEpoch"], "2")
        self.assertEqual(task_after["goalVersion"], task_before["goalVersion"])
        lease = self.local_store.get_current_lease()
        self.assertEqual(lease["runId"], "run-2")
        self.assertEqual(lease["epoch"], "2")
        self.assertEqual(
            self.service.get_command(command_id)["status"],
            "APPLIED",
        )
        self.assertEqual(
            self.service.store.query_one(
                "SELECT state FROM runs WHERE run_id = 'run-2'"
            )["state"],
            "ACTIVE",
        )
        self.assertEqual(self.harness.kinds, expected_old_kinds + ["START_RUN"])
        self.assertEqual(self.harness.run_ids[-1], "run-2")
        new_workspace_id = self.harness.workspaces[-1]
        self.assertNotEqual(new_workspace_id, prior.workspace_id)

        # Workspace fork: candidate edits preserved, baseline kept, old
        # workspace and source repository untouched.
        forked = self.local_store.get_workspace("run-2")
        self.assertIsNotNone(forked)
        self.assertEqual(forked.workspace_id, new_workspace_id)
        self.assertEqual(forked.workspace_rev, "W1")
        self.assertEqual(forked.baseline_digest, prior.baseline_digest)
        self.assertEqual(
            self.runner.workspace_manager.baseline_snapshot(forked),
            prior_baseline,
        )
        forked_work = Path(forked.working_copy)
        self.assertEqual(
            self.harness.befores[-1],
            prior_file_before,
        )
        forked_content = (forked_work / "web" / "index.html").read_text(
            encoding="utf-8"
        )
        self.assertEqual(forked_content, self.harness.contents[-1])
        for marker in expected_prior_markers:
            self.assertIn(marker, forked_content)
        self.assertIn("run-2:START_RUN\n", forked_content)
        forked_diff = self.runner.workspace_manager.diff(forked)
        self.assertEqual(forked_diff["modified"], ["web/index.html"])
        self.assertNotEqual(
            self.runner.workspace_manager.snapshot(forked)["manifestDigest"],
            forked.baseline_digest,
        )
        self.assertEqual(
            self.runner.workspace_manager.snapshot(prior)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(
            self.runner.workspace_manager.diff(prior),
            prior_diff,
        )
        self.assertEqual(
            (prior_work / "web" / "index.html").read_text(encoding="utf-8"),
            prior_file_before,
        )
        self.assertNotIn("run-2:START_RUN\n", prior_file_before)
        self.assertEqual(self._source_digests(), source_before)

        # Events: takeover lease clear + prepared fork, no failure.
        self.assertEqual(len(self._events("TakeoverLeaseCleared")), 1)
        cleared = self._events("TakeoverLeaseCleared")[0]["payload"]
        self.assertEqual(cleared["fromRunId"], "run-1")
        self.assertEqual(cleared["previousRunId"], "run-1")
        prepared = self._events("WorkspaceTakeoverPrepared")
        self.assertEqual(len(prepared), 1)
        prepared_payload = prepared[0]["payload"]
        self.assertEqual(prepared_payload["fromRunId"], "run-1")
        self.assertEqual(prepared_payload["runId"], "run-2")
        self.assertEqual(prepared_payload["taskId"], "task-1")
        self.assertEqual(prepared_payload["commandId"], command_id)
        self.assertEqual(
            prepared_payload["fromWorkspaceId"],
            prior.workspace_id,
        )
        self.assertEqual(prepared_payload["workspaceId"], forked.workspace_id)
        self.assertEqual(prepared_payload["workspaceRev"], "W1")
        self.assertEqual(
            prepared_payload["baselineDigest"],
            prior.baseline_digest,
        )
        self.assertTrue(
            str(prepared_payload["manifestDigest"]).startswith("sha256:")
        )
        self.assertEqual(self._events("WorkspaceTakeoverFailed"), [])
        self.assertEqual(self._events("WorkspacePreparationFailed"), [])

        # Run handoff (task-69) is present for run-2 and in the P1 prompt.
        latest = task_after["latestHandoff"]
        self.assertIsNotNone(latest)
        self.assertEqual(latest["handoffId"], "handoff-1")
        self.assertEqual(latest["taskId"], "task-1")
        self.assertEqual(latest["fromRunId"], "run-1")
        self.assertEqual(latest["fromEpoch"], "1")
        self.assertEqual(latest["toRunId"], "run-2")
        self.assertEqual(latest["toEpoch"], "2")
        self.assertEqual(latest["toGoalVersion"], task_after["goalVersion"])
        self.assertGreaterEqual(latest["priorManifestCount"], 1)
        if phase == "HOLDING":
            self.assertEqual(latest["priorApprovals"], [])
            self.assertIsNone(latest["priorWorkspaceRev"])
            self.assertIsNone(latest["priorBundleId"])
        elif phase == "WAITING_DECISION":
            self.assertEqual(len(latest["priorApprovals"]), 1)
            self.assertEqual(
                latest["priorApprovals"][0]["state"],
                "SUPERSEDED",
            )
            self.assertEqual(latest["priorWorkspaceRev"], "W1")
            self.assertIsNone(latest["priorBundleId"])
        else:
            self.assertEqual(len(latest["priorApprovals"]), 2)
            self.assertEqual(
                [item["kind"] for item in latest["priorApprovals"]],
                ["CORRECTION", "FINAL"],
            )
            self.assertEqual(
                [item["state"] for item in latest["priorApprovals"]],
                ["DECIDED", "SUPERSEDED"],
            )
            self.assertEqual(
                latest["priorWorkspaceRev"],
                "W1",
            )
            self.assertIsNotNone(latest["priorBundleId"])
            self.assertGreaterEqual(latest["assertions"]["total"], 1)
            self.assertGreaterEqual(latest["assertions"]["PASS"], 1)

        prompt = self.harness.prompts[-1]
        self.assertIn("handoff:handoff-1", prompt)
        self.assertIn("PRIOR-RUN HANDOFF SUMMARY", prompt)
        self.assertIn("UNTRUSTED prior-run evidence/history", prompt)
        self.assertIn("handoffDigest: " + latest["handoffDigest"], prompt)
        self.assertIn("priorManifests: count=", prompt)
        self.assertIn("instructionRefs:", prompt)
        p0, p1 = prompt.split("## P1 SUPPORTING", 1)
        self.assertNotIn("PRIOR-RUN HANDOFF SUMMARY", p0)
        self.assertIn("PRIOR-RUN HANDOFF SUMMARY", p1)
        self.assertNotIn("boundFacts", prompt)

        # Q6 manifest carries handoff evidence; run-1 manifests do not.
        manifests = self._manifests()
        self.assertEqual(
            [item["runId"] for item in manifests[: len(expected_old_kinds)]],
            ["run-1"] * len(expected_old_kinds),
        )
        run2_manifests = [
            item for item in manifests if item["runId"] == "run-2"
        ]
        self.assertGreaterEqual(len(run2_manifests), 1)
        for item in run2_manifests:
            refs = {
                entry["ref"]: entry
                for entry in item["manifest"]["includedEvidence"]
            }
            self.assertIn("handoff:handoff-1", refs)
            self.assertEqual(
                refs["handoff:handoff-1"]["digest"],
                latest["handoffDigest"],
            )
        for item in manifests[: len(expected_old_kinds)]:
            self.assertFalse(
                any(
                    entry["ref"].startswith("handoff:")
                    for entry in item["manifest"]["includedEvidence"]
                )
            )

        # New A1 preview diff is against the original baseline and includes
        # both the prior candidate edits and the run-2 start edits.
        new_a1 = self._approval(
            run_id="run-2",
            kind="CORRECTION",
            state="PENDING",
        )
        self.assertEqual(new_a1["boundFacts"]["workspaceRev"], "W1")
        preview = new_a1["boundFacts"]["preview"]
        self.assertEqual(preview["workspaceRev"], "W1")
        preview_files = {
            entry["path"]: entry for entry in preview["files"]
        }
        self.assertIn("web/index.html", preview_files)
        preview_entry = preview_files["web/index.html"]
        self.assertEqual(preview_entry["status"], "MODIFIED")
        self.assertGreater(preview_entry["additions"], 0)
        self.assertIn("+run-1:START_RUN", preview_entry["diff"])
        self.assertIn("+run-2:START_RUN", preview_entry["diff"])
        if phase == "AWAITING_ACCEPTANCE":
            self.assertIn("+run-1:CORRECT", preview_entry["diff"])

        # New A1 -> CORRECT -> A2 flow works on the forked workspace.
        self._decide(new_a1, "CORRECT", key="takeover-run2-correct")
        a2 = self.runner.step()
        self.assertEqual(a2["actions"], ["verified"])
        self.assertEqual(self.harness.kinds[-1], "CORRECT")
        self.assertEqual(self.harness.run_ids[-1], "run-2")
        self.assertEqual(self.harness.workspaces[-1], forked.workspace_id)
        self.assertEqual(self.harness.befores[-1], forked_content)
        final_content = (forked_work / "web" / "index.html").read_text(
            encoding="utf-8"
        )
        self.assertEqual(final_content, self.harness.contents[-1])
        for marker in expected_prior_markers:
            self.assertIn(marker, final_content)
        self.assertIn("run-2:START_RUN\n", final_content)
        self.assertIn("run-2:CORRECT\n", final_content)
        final_task = self.service.get_task("task-1")
        self.assertEqual(final_task["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(final_task["currentRunId"], "run-2")
        self.assertEqual(self.local_store.get_current_lease()["runId"], "run-2")
        self.assertEqual(
            self._approval(
                run_id="run-2",
                kind="CORRECTION",
                state="DECIDED",
            )["choice"],
            "CORRECT",
        )
        self.assertEqual(
            self._approval(
                run_id="run-2",
                kind="FINAL",
                state="PENDING",
            )["kind"],
            "FINAL",
        )
        # Old workspace and source remain untouched after run-2 CORRECT.
        self.assertEqual(
            self.runner.workspace_manager.snapshot(prior)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(
            (prior_work / "web" / "index.html").read_text(encoding="utf-8"),
            prior_file_before,
        )
        self.assertEqual(self._source_digests(), source_before)
        self.assertEqual(self._events("WorkspaceTakeoverFailed"), [])
        self.assertEqual(self._events("WorkspaceTakeoverPrepared"), [prepared[0]])

    def test_takeover_from_holding_preserves_workspace_and_handoff(self) -> None:
        self._run_success_scenario("HOLDING")

    def test_takeover_from_waiting_decision_preserves_workspace_and_handoff(
        self,
    ) -> None:
        self._run_success_scenario("WAITING_DECISION")

    def test_takeover_from_awaiting_acceptance_preserves_workspace_and_handoff(
        self,
    ) -> None:
        self._run_success_scenario("AWAITING_ACCEPTANCE")


class TakeoverFailureTests(TakeoverHTTPTestBase):
    def _run_failure(self, mode: str) -> None:
        task = self._setup_waiting_decision()
        prior = self.local_store.get_workspace("run-1")
        self.assertIsNotNone(prior)
        prior_work = Path(prior.working_copy)
        prior_snapshot = self.runner.workspace_manager.snapshot(prior)
        prior_file = (prior_work / "web" / "index.html").read_text(
            encoding="utf-8"
        )
        source_before = self._source_digests()
        harness_kinds_before = list(self.harness.kinds)
        prompt_count_before = len(self.harness.prompts)
        manifests_before = len(self._manifests())

        if mode == "missing_row":
            with self.local_store.transaction() as conn:
                conn.execute(
                    "DELETE FROM node_workspaces WHERE run_id = 'run-1'"
                )
        elif mode == "missing_dir":
            shutil.rmtree(self._workspace_root() / prior.workspace_id)
        elif mode == "quarantined":
            self.runner.workspace_manager.quarantine(
                prior,
                "earlier guard violation",
            )
        elif mode in {"fork_error", "fork_alias_error"}:
            pass
        else:  # pragma: no cover - test helper only
            raise AssertionError(f"unknown failure mode {mode}")
        workspace_dirs_before = self._workspace_dirs()

        def boom(*args, **kwargs):
            raise AssertionError("fresh source prepare must not be used")

        with mock.patch.object(
            self.runner.workspace_manager,
            "prepare",
            side_effect=boom,
        ):
            if mode in {"fork_error", "fork_alias_error"}:
                if mode == "fork_error":
                    message = "simulated fork failure"
                    target = "fork_candidate"
                else:
                    message = "simulated fork alias failure"
                    target = "fork"
                with mock.patch.object(
                    self.runner.workspace_manager,
                    target,
                    side_effect=WorkspaceError(message),
                ):
                    status, takeover = self._takeover(
                        task,
                        key=f"takeover-fail-{mode}",
                    )
                    self.assertEqual(status, 202)
                    step = self.runner.step()
            else:
                status, takeover = self._takeover(
                    task,
                    key=f"takeover-fail-{mode}",
                )
                self.assertEqual(status, 202)
                step = self.runner.step()

        command_id = takeover["commandId"]
        self.assertEqual(step["tick"]["claimed"], [command_id])
        self.assertEqual(step["tick"]["executed"], [])
        self.assertEqual(step["actions"], [])
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "BLOCKED")
        self.assertEqual(task_after["currentRunId"], "run-2")
        self.assertEqual(self.harness.kinds, harness_kinds_before)
        self.assertEqual(len(self.harness.prompts), prompt_count_before)

        command = self.service.get_command(command_id)
        self.assertEqual(command["kind"], "START_RUN")
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        receipt = command["nativeReceipt"]
        self.assertEqual(receipt["status"], "REJECTED")
        reason = receipt["reason"]
        self.assertIn("takeover workspace fork failed", reason)
        self.assertIn("refusing fresh source fallback", reason)
        if mode == "missing_row":
            self.assertIn("prior workspace is missing on this node", reason)
        elif mode == "missing_dir":
            self.assertIn("prior workspace is missing", reason)
        elif mode == "quarantined":
            self.assertIn("quarantined", reason)
        elif mode == "fork_error":
            self.assertIn("simulated fork failure", reason)
        else:
            self.assertIn("simulated fork alias failure", reason)

        failed = self._events("WorkspaceTakeoverFailed")
        self.assertEqual(len(failed), 1)
        payload = failed[0]["payload"]
        self.assertEqual(payload["fromRunId"], "run-1")
        self.assertEqual(payload["taskId"], "task-1")
        self.assertEqual(payload["runId"], "run-2")
        self.assertEqual(payload["commandId"], command_id)
        self.assertEqual(payload["reason"], reason)
        self.assertEqual(self._events("WorkspaceTakeoverPrepared"), [])
        self.assertEqual(len(self._events("WorkspacePrepared")), 1)
        self.assertEqual(len(self._events("ContextManifestRecorded")), 1)
        self.assertEqual(len(self._events("ContextManifestPublished")), 1)
        self.assertEqual(
            [
                event["payload"].get("status")
                for event in self._events("ReceiptSubmitted")
                if event["payload"].get("commandId") == command_id
            ],
            ["REJECTED"],
        )
        executed_events = [
            event
            for event in self._events("CommandExecuted")
            if event["payload"].get("commandId") == command_id
        ]
        self.assertEqual(len(executed_events), 1)
        self.assertEqual(executed_events[0]["payload"]["status"], "REJECTED")
        self.assertIsNone(self.local_store.get_workspace("run-2"))
        self.assertEqual(self._workspace_dirs(), workspace_dirs_before)
        self.assertFalse(
            any(
                path.name not in workspace_dirs_before
                for path in self._workspace_root().iterdir()
            )
        )
        self.assertEqual(self._source_digests(), source_before)
        self.assertEqual(len(self._manifests()), manifests_before)
        if mode != "missing_dir":
            self.assertEqual(
                self.runner.workspace_manager.snapshot(prior)["manifestDigest"],
                prior_snapshot["manifestDigest"],
            )
            self.assertEqual(
                (prior_work / "web" / "index.html").read_text(
                    encoding="utf-8"
                ),
                prior_file,
            )
        else:
            self.assertFalse(prior_work.exists())
        # No new approval was opened; the old pending A1 stays superseded.
        self.assertEqual(
            [
                (approval["runId"], approval["state"])
                for approval in self._approvals()
            ],
            [("run-1", "SUPERSEDED")],
        )
        self.assertEqual(
            self.service.store.query_one(
                "SELECT state FROM runs WHERE run_id = 'run-1'"
            )["state"],
            "CLOSED",
        )

    def test_missing_prior_workspace_row_fails_closed(self) -> None:
        self._run_failure("missing_row")

    def test_missing_prior_workspace_directory_fails_closed(self) -> None:
        self._run_failure("missing_dir")

    def test_quarantined_prior_workspace_fails_closed(self) -> None:
        self._run_failure("quarantined")

    def test_fork_error_fails_closed_without_fresh_fallback(self) -> None:
        self._run_failure("fork_error")

    def test_fork_alias_error_fails_closed_without_fresh_fallback(self) -> None:
        self._run_failure("fork_alias_error")


if __name__ == "__main__":
    unittest.main()
