"""Cross-node takeover export/import E2E tests (task-78).

Two real node runners (source N3, target N4) share one real coordinator HTTP
server. The source exports/uploads a safe tar.gz workspace bundle through an
EXPORT_WORKSPACE command; the target claims START_RUN (takeoverId +
takeoverFromRunId), downloads/imports the bundle, runs the new turn with the
P1 run handoff, and completes A1 -> CORRECT -> FINAL. Failure paths fail
closed with REJECTED/BLOCKED and no fresh-source fallback.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.request import ProxyHandler, Request, build_opener

from node.adapters.sync import CoordinatorHttpClient, CoordinatorHttpError
from node.core.application.verifier import AssertionSpec
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_takeover import TakeoverHarness, file_digest
from node.tests.test_workspace_bundle import (
    _build_archive,
    _sha,
    _tar_entry,
)
from node.workspace import WorkspaceError
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)

NO_PROXY_OPENER = build_opener(ProxyHandler({}))


class CrossNodeTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo3 = self._make_repo("source-repo")
        self.repo4 = self._make_repo("target-repo")
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.local3 = LocalNodeStore(":memory:")
        self.local4 = LocalNodeStore(":memory:")
        self.addCleanup(self.local3.close)
        self.addCleanup(self.local4.close)
        self.server = create_server(
            CoordinatorApp(
                self.service,
                node_token_map={
                    "N3": "cross-node-n3-token",
                    "N4": "cross-node-n4-token",
                },
            ),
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
        self.node3 = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
            node_token="cross-node-n3-token",
        )
        self.node4 = CoordinatorHttpClient(
            self.base_url,
            node_id="N4",
            node_token="cross-node-n4-token",
        )
        self.harness3 = TakeoverHarness()
        self.harness4 = TakeoverHarness()
        self.runner3 = NodeRunner(
            coordinator=self.node3,
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo3),
            workspace_root=str(self.root / "workspaces-source"),
            store=self.local3,
            harness=self.harness3,
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            clock=self.clock.now,
            poll_seconds=0,
            project_id="P9",
            harness_name="codex",
        )
        self.runner4 = NodeRunner(
            coordinator=self.node4,
            node_id="N4",
            capability_ref="K1",
            workspace_source=str(self.repo4),
            workspace_root=str(self.root / "workspaces-target"),
            store=self.local4,
            harness=self.harness4,
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            clock=self.clock.now,
            poll_seconds=0,
            project_id="P9",
            harness_name="codex",
        )
        self.addCleanup(self.runner3.close)
        self.addCleanup(self.runner4.close)
        self.created = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )
        # Target node N4 must be registered/online before a cross-node P6.
        self.runner4.runtime.heartbeat()

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _make_repo(self, name: str) -> Path:
        repo = self.root / name
        (repo / "web").mkdir(parents=True)
        (repo / "ac").mkdir()
        (repo / "web" / "index.html").write_text(
            "baseline page\n",
            encoding="utf-8",
        )
        (repo / "ac" / "store.py").write_text(
            "protected baseline\n",
            encoding="utf-8",
        )
        return repo

    def _source_digests(self) -> dict[str, str]:
        return {
            "index": file_digest(self.repo3 / "web" / "index.html"),
            "store": file_digest(self.repo3 / "ac" / "store.py"),
        }

    def _target_source_digests(self) -> dict[str, str]:
        return {
            "index": file_digest(self.repo4 / "web" / "index.html"),
            "store": file_digest(self.repo4 / "ac" / "store.py"),
        }

    def _workspace_dirs(self, runner: NodeRunner) -> list[str]:
        root = Path(runner.workspace_root)
        if not root.exists():
            return []
        return sorted(path.name for path in root.iterdir())

    def _takeover(
        self,
        task: dict,
        *,
        target_node_id: str | None,
        key: str,
        reason: str = "  cross-node takeover  ",
    ) -> tuple[int, dict]:
        payload = {
            "expectedTaskRev": int(task["rev"]),
            "runId": task["currentRunId"],
            "epoch": int(task["currentRunEpoch"]),
            "reason": reason,
        }
        if target_node_id is not None:
            payload["targetNodeId"] = target_node_id
        request = Request(
            self.base_url + "/v1/tasks/task-1/takeover",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Actor": "actor:U7",
                "Idempotency-Key": key,
            },
            method="POST",
        )
        with NO_PROXY_OPENER.open(request, timeout=10) as response:
            return int(response.status), json.loads(response.read())

    def _approvals(self) -> list[dict]:
        return self.service.get_task("task-1")["approvals"]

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

    def _decide(self, approval: dict, choice: str, *, key: str) -> dict:
        return self.user.decide_approval(
            approval_id=approval["approvalId"],
            choice=choice,
            expected_task_rev=int(approval["taskRev"]),
            expected_approval_rev=int(approval["approvalRev"]),
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key=key,
        )

    def _events(self, local_store: LocalNodeStore, event_type: str) -> list[dict]:
        return [
            event
            for event in local_store.events()
            if event["eventType"] == event_type
        ]

    def _manifests(self) -> list[dict]:
        return self.user.list_context_manifests("task-1")["items"]

    def _setup_source_phase(self, phase: str) -> dict:
        if phase == "HOLDING":
            tick = self.runner3.runtime.tick()
            self.assertEqual(tick["claimed"], ["cmd-1"])
            self.assertEqual(tick["executed"], ["cmd-1"])
            task = self.service.get_task("task-1")
            self.assertEqual(task["phase"], "RUNNING")
            held = self.user.hold_task(
                "task-1",
                expected_task_rev=int(task["rev"]),
                reason="holding before cross-node takeover",
                actor="actor:U7",
                idempotency_key="cross-hold-setup",
            )
            self.assertEqual(held["phase"], "HOLDING")
            return self.service.get_task("task-1")
        if phase == "WAITING_DECISION":
            first = self.runner3.step()
            self.assertEqual(first["tick"]["claimed"], ["cmd-1"])
            self.assertEqual(first["actions"], ["approval-opened"])
            task = self.service.get_task("task-1")
            self.assertEqual(task["phase"], "WAITING_DECISION")
            return task
        if phase == "AWAITING_ACCEPTANCE":
            self._setup_source_phase("WAITING_DECISION")
            correction = self._approval(
                run_id="run-1",
                kind="CORRECTION",
                state="PENDING",
            )
            self._decide(correction, "CORRECT", key="cross-run1-correct")
            second = self.runner3.step()
            self.assertEqual(second["actions"], ["verified"])
            task = self.service.get_task("task-1")
            self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
            return task
        raise AssertionError(f"unknown phase {phase}")  # pragma: no cover

    def _export_ready(self) -> dict:
        """Run source WAITING_DECISION -> P6 N4 -> source export upload."""
        source_task = self._setup_source_phase("WAITING_DECISION")
        status, takeover = self._takeover(
            source_task,
            target_node_id="N4",
            key="cross-ready-takeover",
        )
        self.assertEqual(status, 202)
        source_step = self.runner3.step()
        self.assertEqual(source_step["tick"]["claimed"], [takeover["commandId"]])
        self.assertEqual(source_step["tick"]["executed"], [])
        self.assertEqual(source_step["actions"], [])
        ready = self.service.get_task("task-1")
        self.assertEqual(ready["phase"], "QUEUED")
        self.assertEqual(ready["latestTakeover"]["state"], "READY")
        self.assertEqual(ready["latestTakeover"]["takeoverId"], takeover["takeoverId"])
        return {"takeover": takeover, "ready": ready, "source_step": source_step}

    def _assert_target_failure(
        self,
        *,
        takeover_id: str,
        export_command_id: str,
        target_step: dict,
        expected_substring: str,
        expected_stage: str,
        prior_archive: bytes | None = None,
    ) -> None:
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "BLOCKED")
        self.assertEqual(task["currentRunId"], "run-2")
        self.assertEqual(task["currentRunNodeId"], "N4")
        self.assertEqual(task["latestTakeover"]["state"], "FAILED")
        self.assertIn(expected_substring, task["latestTakeover"]["error"])
        self.assertEqual(self.harness4.kinds, [])
        self.assertEqual(self.harness4.prompts, [])
        self.assertEqual(self._workspace_dirs(self.runner4), [])
        self.assertIsNone(self.local4.get_workspace("run-2"))
        self.assertEqual(self._events(self.local4, "WorkspaceTakeoverImported"), [])
        self.assertEqual(self._events(self.local4, "WorkspaceTakeoverPrepared"), [])
        self.assertEqual(self._events(self.local4, "WorkspacePrepared"), [])
        self.assertEqual(self._events(self.local4, "ContextManifestRecorded"), [])
        self.assertEqual(self._events(self.local4, "ContextManifestPublished"), [])
        failed = self._events(self.local4, "WorkspaceTakeoverFailed")
        self.assertEqual(len(failed), 1)
        payload = failed[0]["payload"]
        self.assertEqual(payload["takeoverId"], takeover_id)
        self.assertEqual(payload["fromRunId"], "run-1")
        self.assertEqual(payload["runId"], "run-2")
        self.assertEqual(payload["stage"], expected_stage)
        self.assertIn("refusing fresh source fallback", payload["reason"])
        self.assertIn(expected_substring, payload["reason"])
        start_command = self.service.store.query_one(
            "SELECT * FROM commands WHERE takeover_id = ? AND kind = 'START_RUN'",
            (takeover_id,),
        )
        self.assertIsNotNone(start_command)
        self.assertEqual(
            target_step["tick"]["claimed"],
            [start_command["command_id"]],
        )
        self.assertEqual(target_step["tick"]["executed"], [])
        self.assertEqual(target_step["actions"], [])
        self.assertEqual(
            start_command["command_id"],
            task["latestTakeover"]["startCommandId"],
        )
        self.assertEqual(start_command["status"], "REJECTED")
        receipt = json.loads(start_command["native_receipt_json"])
        self.assertEqual(receipt["status"], "REJECTED")
        self.assertIn("refusing fresh source fallback", receipt["reason"])
        self.assertIn(expected_substring, receipt["reason"])
        # Bundle archive is cleared by the terminal START_RUN receipt.
        bundle = self.service.store.query_one(
            "SELECT * FROM takeover_bundles WHERE takeover_id = ?",
            (takeover_id,),
        )
        self.assertIsNotNone(bundle)
        self.assertIsNone(bundle["archive"])
        self.assertIsNotNone(bundle["cleared_at"])
        # No fresh-source workspace and the bundle cannot be downloaded now.
        self.assertEqual(self._source_digests(), self._source_before)
        self.assertEqual(self._target_source_digests(), self._target_source_before)
        with self.assertRaises(CoordinatorHttpError) as caught:
            self.node4.download_takeover_bundle(takeover_id)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "TAKEOVER_STATE")
        self.assertEqual(self._events(self.local3, "WorkspaceExportFailed"), [])
        self.assertIsNotNone(export_command_id)


class CrossNodeTakeoverE2ETests(CrossNodeTestBase):
    def _run_success(self, phase: str) -> None:
        source_task = self._setup_source_phase(phase)
        if phase == "HOLDING":
            expected_source_kinds = ["START_RUN"]
        elif phase == "WAITING_DECISION":
            expected_source_kinds = ["START_RUN"]
        else:
            expected_source_kinds = ["START_RUN", "CORRECT"]
        self.assertEqual(self.harness3.kinds, expected_source_kinds)
        self.assertEqual(self.harness4.kinds, [])

        prior = self.local3.get_workspace("run-1")
        self.assertIsNotNone(prior)
        prior_work = Path(prior.working_copy)
        prior_snapshot = self.runner3.workspace_manager.snapshot(prior)
        prior_diff = self.runner3.workspace_manager.diff(prior)
        prior_baseline = self.runner3.workspace_manager.baseline_snapshot(prior)
        prior_content = (prior_work / "web" / "index.html").read_text(
            encoding="utf-8"
        )
        expected_prior_markers = [
            f"run-1:{kind}\n" for kind in expected_source_kinds
        ]
        for marker in expected_prior_markers:
            self.assertIn(marker, prior_content)
        source_before = self._source_digests()
        target_source_before = self._target_source_digests()
        source_dirs_before = self._workspace_dirs(self.runner3)
        target_dirs_before = self._workspace_dirs(self.runner4)
        old_approvals = {
            approval["approvalId"]: dict(approval)
            for approval in self._approvals()
        }
        pending_before = [
            approval["approvalId"]
            for approval in old_approvals.values()
            if approval["state"] == "PENDING"
        ]

        # Cross-node P6: existing fields + takeoverId + state EXPORT_PENDING.
        status, takeover = self._takeover(
            source_task,
            target_node_id="N4",
            key=f"cross-takeover-{phase.lower()}",
        )
        self.assertEqual(status, 202)
        self.assertEqual(takeover["taskId"], "task-1")
        self.assertEqual(takeover["fromRunId"], "run-1")
        self.assertEqual(takeover["targetNodeId"], "N4")
        self.assertEqual(takeover["phase"], "QUEUED")
        self.assertEqual(takeover["state"], "EXPORT_PENDING")
        self.assertEqual(takeover["reason"], "cross-node takeover")
        self.assertEqual(
            takeover["taskRev"],
            str(int(source_task["rev"]) + 1),
        )
        self.assertEqual(takeover["goalVersion"], source_task["goalVersion"])
        self.assertTrue(takeover["takeoverId"].startswith("takeover-"))
        export_command_id = takeover["commandId"]
        takeover_id = takeover["takeoverId"]
        self.assertNotEqual(export_command_id, "")

        queued = self.service.get_task("task-1")
        self.assertEqual(queued["phase"], "QUEUED")
        self.assertIsNone(queued["currentRunId"])
        self.assertIsNone(queued["currentRunNodeId"])
        self.assertIsNone(queued["latestHandoff"])
        queued_takeover = queued["latestTakeover"]
        self.assertEqual(queued_takeover["takeoverId"], takeover_id)
        self.assertEqual(queued_takeover["state"], "EXPORT_PENDING")
        self.assertEqual(queued_takeover["sourceNodeId"], "N3")
        self.assertEqual(queued_takeover["targetNodeId"], "N4")
        self.assertEqual(queued_takeover["exportCommandId"], export_command_id)
        self.assertIsNone(queued_takeover["startCommandId"])
        self.assertIsNone(queued_takeover["toRunId"])
        self.assertIsNone(queued_takeover["bundleDigest"])
        self.assertEqual(
            self.service.store.query_one(
                "SELECT state FROM runs WHERE run_id = 'run-1'"
            )["state"],
            "CLOSED",
        )
        self.assertEqual(
            self.service.store.query_one(
                "SELECT COUNT(*) AS n FROM leases WHERE task_id = 'task-1'"
            )["n"],
            0,
        )
        self.assertEqual(
            self.service.store.query_one(
                "SELECT COUNT(*) AS n FROM runs WHERE task_id = 'task-1'"
            )["n"],
            1,
        )
        for approval in self._approvals():
            if approval["approvalId"] in pending_before:
                self.assertEqual(approval["state"], "SUPERSEDED")
            else:
                self.assertEqual(
                    approval["state"],
                    old_approvals[approval["approvalId"]]["state"],
                )
        export_command = self.service.get_command(export_command_id)
        self.assertEqual(export_command["kind"], "EXPORT_WORKSPACE")
        self.assertEqual(export_command["status"], "PENDING")
        self.assertEqual(export_command["runId"], "run-1")
        self.assertEqual(export_command["epoch"], "1")
        self.assertEqual(export_command["takeoverId"], takeover_id)
        self.assertIsNone(export_command["takeoverFromRunId"])
        self.assertEqual(export_command["expectedPhase"], "QUEUED")
        nodes = self.user.list_nodes("P9")["nodes"]
        self.assertEqual(
            {node["nodeId"]: node["online"] for node in nodes},
            {"N3": True, "N4": True},
        )

        # Source node processes EXPORT_WORKSPACE in one step, lease-less.
        source_step = self.runner3.step()
        self.assertEqual(source_step["tick"]["claimed"], [export_command_id])
        self.assertEqual(source_step["tick"]["executed"], [])
        self.assertEqual(source_step["actions"], [])
        self.assertEqual(self.harness3.kinds, expected_source_kinds)
        self.assertEqual(self.local3.get_current_lease(), {})
        self.assertEqual(
            self.service.get_command(export_command_id)["status"],
            "APPLIED",
        )
        export_receipt = self.service.get_command(export_command_id)[
            "nativeReceipt"
        ]
        self.assertEqual(export_receipt["status"], "APPLIED")
        self.assertIn("exported and uploaded", export_receipt["reason"])
        self.assertEqual(
            len(self._events(self.local3, "WorkspaceExportPrepared")),
            1,
        )
        self.assertEqual(
            len(self._events(self.local3, "WorkspaceExportApplied")),
            1,
        )
        self.assertEqual(self._events(self.local3, "WorkspaceExportFailed"), [])
        self.assertEqual(
            self._events(self.local4, "WorkspaceTakeoverImported"),
            [],
        )
        export_event = self._events(
            self.local3,
            "WorkspaceExportPrepared",
        )[0]["payload"]
        self.assertEqual(export_event["takeoverId"], takeover_id)
        self.assertEqual(export_event["fromRunId"], "run-1")
        self.assertEqual(export_event["targetNodeId"], "N4")
        self.assertNotIn("archiveBase64", json.dumps(export_event))
        self.assertNotIn("archive", export_event)
        self.assertIn("bundleDigest", export_event)
        self.assertIn("bundleSize", export_event)
        self.assertEqual(
            self.runner3.workspace_manager.snapshot(prior)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(
            (prior_work / "web" / "index.html").read_text(encoding="utf-8"),
            prior_content,
        )
        self.assertEqual(self._source_digests(), source_before)
        self.assertEqual(self._workspace_dirs(self.runner3), source_dirs_before)

        ready = self.service.get_task("task-1")
        self.assertEqual(ready["phase"], "QUEUED")
        self.assertIsNone(ready["currentRunId"])
        self.assertIsNone(ready["currentRunNodeId"])
        self.assertIsNone(ready["latestHandoff"])
        ready_takeover = ready["latestTakeover"]
        self.assertEqual(ready_takeover["state"], "READY")
        start_command_id = ready_takeover["startCommandId"]
        self.assertIsNotNone(start_command_id)
        self.assertTrue(
            ready_takeover["bundleDigest"].startswith("sha256:")
        )
        self.assertGreater(ready_takeover["bundleSize"], 0)
        self.assertEqual(
            self.service.store.query_one(
                "SELECT COUNT(*) AS n FROM runs WHERE task_id = 'task-1'"
            )["n"],
            1,
        )
        start_command = self.service.get_command(start_command_id)
        self.assertEqual(start_command["kind"], "START_RUN")
        self.assertEqual(start_command["status"], "PENDING")
        self.assertEqual(start_command["targetNodeId"], "N4")
        self.assertEqual(start_command["takeoverId"], takeover_id)
        self.assertEqual(start_command["takeoverFromRunId"], "run-1")
        self.assertEqual(start_command["expectedPhase"], "QUEUED")
        self.assertIsNone(start_command["runId"])
        self.assertIsNone(start_command["epoch"])

        # Download permissions and READY availability.
        with self.assertRaises(CoordinatorHttpError) as foreign:
            self.node3.download_takeover_bundle(takeover_id)
        self.assertEqual(foreign.exception.status, 403)
        self.assertEqual(foreign.exception.code, "NODE_FORBIDDEN")
        with self.assertRaises(CoordinatorHttpError) as user_download:
            self.user.download_takeover_bundle(takeover_id)
        self.assertIn(user_download.exception.status, {401, 403})
        target_download = self.node4.download_takeover_bundle(takeover_id)
        self.assertEqual(target_download["format"], "tar.gz")
        self.assertEqual(
            target_download["digest"],
            ready_takeover["bundleDigest"],
        )
        self.assertEqual(
            target_download["size"],
            ready_takeover["bundleSize"],
        )
        self.assertEqual(
            "sha256:" + hashlib.sha256(
                base64.b64decode(target_download["archiveBase64"])
            ).hexdigest(),
            target_download["digest"],
        )

        # Target node claims START_RUN, downloads/imports and runs the turn.
        target_step = self.runner4.step()
        self.assertEqual(target_step["tick"]["claimed"], [start_command_id])
        self.assertEqual(target_step["tick"]["executed"], [start_command_id])
        self.assertEqual(target_step["actions"], ["approval-opened"])
        self.assertEqual(self.harness4.kinds, ["START_RUN"])
        self.assertEqual(self.harness4.run_ids, ["run-2"])
        self.assertEqual(
            self.local4.get_current_lease()["runId"],
            "run-2",
        )
        self.assertEqual(
            self.service.get_command(start_command_id)["status"],
            "APPLIED",
        )
        self.assertIsNone(self.local4.get_workspace("run-1"))
        imported = self.local4.get_workspace("run-2")
        self.assertIsNotNone(imported)
        self.assertEqual(imported.workspace_rev, "W1")
        self.assertEqual(imported.baseline_digest, prior.baseline_digest)
        self.assertEqual(
            Path(imported.source_path).resolve(),
            (
                Path(self.runner4.workspace_root)
                / imported.workspace_id
                / "baseline-source"
            ).resolve(),
        )
        self.assertNotIn(str(self.repo3.resolve()), imported.source_path)
        self.assertEqual(
            (
                Path(imported.source_path) / "web" / "index.html"
            ).read_text(encoding="utf-8"),
            "baseline page\n",
        )
        self.assertEqual(
            self.runner4.workspace_manager.baseline_snapshot(imported),
            prior_baseline,
        )
        imported_work = Path(imported.working_copy)
        self.assertEqual(self.harness4.befores[-1], prior_content)
        imported_content = (
            imported_work / "web" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertEqual(imported_content, self.harness4.contents[-1])
        for marker in expected_prior_markers:
            self.assertIn(marker, imported_content)
        self.assertIn("run-2:START_RUN\n", imported_content)
        self.assertEqual(
            self.runner4.workspace_manager.diff(imported)["modified"],
            ["web/index.html"],
        )
        imported_meta = json.loads(
            (
                Path(self.runner4.workspace_root)
                / imported.workspace_id
                / "meta.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(imported_meta["takeoverId"], takeover_id)
        self.assertEqual(imported_meta["importedFromRunId"], "run-1")
        self.assertEqual(
            imported_meta["sourcePath"],
            imported.source_path,
        )
        self.assertEqual(
            imported_meta["bundleDigest"],
            ready_takeover["bundleDigest"],
        )
        self.assertEqual(
            imported_meta["bundleSize"],
            ready_takeover["bundleSize"],
        )
        imported_events = self._events(
            self.local4,
            "WorkspaceTakeoverImported",
        )
        self.assertEqual(len(imported_events), 1)
        imported_event = imported_events[0]["payload"]
        self.assertEqual(imported_event["takeoverId"], takeover_id)
        self.assertEqual(imported_event["fromRunId"], "run-1")
        self.assertEqual(imported_event["runId"], "run-2")
        self.assertEqual(imported_event["workspaceId"], imported.workspace_id)
        self.assertEqual(
            imported_event["bundleDigest"],
            ready_takeover["bundleDigest"],
        )
        self.assertNotIn("archiveBase64", json.dumps(imported_event))
        self.assertNotIn("archive", imported_event)
        self.assertEqual(self._events(self.local4, "WorkspaceTakeoverFailed"), [])
        self.assertEqual(self._events(self.local4, "WorkspaceTakeoverPrepared"), [])
        self.assertEqual(self._events(self.local4, "WorkspacePrepared"), [])

        # Source workspace/source untouched by target import/run.
        self.assertEqual(
            self.runner3.workspace_manager.snapshot(prior)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(self.runner3.workspace_manager.diff(prior), prior_diff)
        self.assertEqual(
            (prior_work / "web" / "index.html").read_text(encoding="utf-8"),
            prior_content,
        )
        self.assertEqual(self._source_digests(), source_before)
        self.assertEqual(self._target_source_digests(), target_source_before)
        self.assertEqual(self._workspace_dirs(self.runner3), source_dirs_before)
        self.assertEqual(
            self._workspace_dirs(self.runner4),
            target_dirs_before + [imported.workspace_id],
        )

        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "WAITING_DECISION")
        self.assertEqual(task_after["currentRunId"], "run-2")
        self.assertEqual(task_after["currentRunEpoch"], "2")
        self.assertEqual(task_after["currentRunNodeId"], "N4")
        self.assertEqual(task_after["goalVersion"], source_task["goalVersion"])
        target_takeover = task_after["latestTakeover"]
        self.assertEqual(target_takeover["state"], "CLAIMED")
        self.assertEqual(target_takeover["toRunId"], "run-2")
        self.assertEqual(target_takeover["takeoverId"], takeover_id)
        self.assertEqual(target_takeover["sourceNodeId"], "N3")
        self.assertEqual(target_takeover["targetNodeId"], "N4")
        self.assertEqual(target_takeover["exportCommandId"], export_command_id)
        self.assertEqual(target_takeover["startCommandId"], start_command_id)
        self.assertEqual(
            target_takeover["bundleDigest"],
            ready_takeover["bundleDigest"],
        )
        self.assertIsNone(target_takeover["error"])

        latest = task_after["latestHandoff"]
        self.assertIsNotNone(latest)
        self.assertEqual(latest["handoffId"], "handoff-1")
        self.assertEqual(latest["fromRunId"], "run-1")
        self.assertEqual(latest["toRunId"], "run-2")
        self.assertEqual(latest["fromEpoch"], "1")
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
            self.assertEqual(
                [item["kind"] for item in latest["priorApprovals"]],
                ["CORRECTION", "FINAL"],
            )
            self.assertEqual(
                [item["state"] for item in latest["priorApprovals"]],
                ["DECIDED", "SUPERSEDED"],
            )
            self.assertEqual(latest["priorWorkspaceRev"], "W1")
            self.assertIsNotNone(latest["priorBundleId"])
            self.assertGreaterEqual(latest["assertions"]["PASS"], 1)

        prompt = self.harness4.prompts[-1]
        p0, p1 = prompt.split("## P1 SUPPORTING", 1)
        self.assertNotIn("PRIOR-RUN HANDOFF SUMMARY", p0)
        self.assertIn("handoff:handoff-1", p1)
        self.assertIn("PRIOR-RUN HANDOFF SUMMARY", p1)
        self.assertIn("UNTRUSTED prior-run evidence/history", p1)
        self.assertIn("handoffDigest: " + latest["handoffDigest"], p1)
        self.assertNotIn("boundFacts", prompt)
        self.assertNotIn("archiveBase64", prompt)

        manifests = self._manifests()
        self.assertEqual(
            [item["runId"] for item in manifests[: len(expected_source_kinds)]],
            ["run-1"] * len(expected_source_kinds),
        )
        run2_manifests = [
            item for item in manifests if item["runId"] == "run-2"
        ]
        self.assertEqual(len(run2_manifests), 1)
        evidence = {
            entry["ref"]: entry
            for entry in run2_manifests[0]["manifest"]["includedEvidence"]
        }
        self.assertIn("handoff:handoff-1", evidence)
        self.assertEqual(
            evidence["handoff:handoff-1"]["digest"],
            latest["handoffDigest"],
        )
        for item in manifests[: len(expected_source_kinds)]:
            self.assertFalse(
                any(
                    entry["ref"].startswith("handoff:")
                    for entry in item["manifest"]["includedEvidence"]
                )
            )

        # A1 preview on the target shows prior candidate edits + run-2 edits.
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
        self.assertIn("+run-1:START_RUN", preview_entry["diff"])
        self.assertIn("+run-2:START_RUN", preview_entry["diff"])
        if phase == "AWAITING_ACCEPTANCE":
            self.assertIn("+run-1:CORRECT", preview_entry["diff"])

        # Archive cleared after START_RUN APPLIED; metadata kept.
        bundle = self.service.store.query_one(
            "SELECT * FROM takeover_bundles WHERE takeover_id = ?",
            (takeover_id,),
        )
        self.assertIsNotNone(bundle)
        self.assertIsNone(bundle["archive"])
        self.assertIsNotNone(bundle["cleared_at"])
        with self.assertRaises(CoordinatorHttpError) as cleared:
            self.node4.download_takeover_bundle(takeover_id)
        self.assertEqual(cleared.exception.status, 409)
        self.assertEqual(
            cleared.exception.code,
            "TAKEOVER_BUNDLE_UNAVAILABLE",
        )

        # Target A1 -> CORRECT -> A2/FINAL on the imported workspace.
        self._decide(new_a1, "CORRECT", key=f"cross-run2-correct-{phase}")
        a2 = self.runner4.step()
        self.assertEqual(a2["actions"], ["verified"])
        self.assertEqual(self.harness4.kinds[-1], "CORRECT")
        self.assertEqual(self.harness4.run_ids[-1], "run-2")
        self.assertEqual(
            self.harness4.workspaces[-1],
            imported.workspace_id,
        )
        self.assertEqual(self.harness4.befores[-1], imported_content)
        final_content = (
            imported_work / "web" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertEqual(final_content, self.harness4.contents[-1])
        for marker in expected_prior_markers:
            self.assertIn(marker, final_content)
        self.assertIn("run-2:START_RUN\n", final_content)
        self.assertIn("run-2:CORRECT\n", final_content)
        final_task = self.service.get_task("task-1")
        self.assertEqual(final_task["phase"], "AWAITING_ACCEPTANCE")
        self.assertEqual(final_task["currentRunId"], "run-2")
        self.assertEqual(final_task["currentRunNodeId"], "N4")
        self.assertEqual(final_task["latestTakeover"]["state"], "CLAIMED")
        self.assertEqual(final_task["latestTakeover"]["toRunId"], "run-2")
        final_approval = self._approval(
            run_id="run-2",
            kind="FINAL",
            state="PENDING",
        )
        self.assertEqual(
            self._approval(
                run_id="run-2",
                kind="CORRECTION",
                state="DECIDED",
            )["choice"],
            "CORRECT",
        )
        # Old workspace/source remain untouched through the whole flow.
        self.assertEqual(
            self.runner3.workspace_manager.snapshot(prior)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(
            (prior_work / "web" / "index.html").read_text(encoding="utf-8"),
            prior_content,
        )
        self.assertEqual(self._source_digests(), source_before)
        self.assertEqual(self._target_source_digests(), target_source_before)

        # FINAL ACCEPT -> DONE; latestTakeover persists as CLAIMED.
        decided_final = self._decide(
            final_approval,
            "ACCEPT",
            key=f"cross-run2-accept-{phase}",
        )
        self.assertEqual(decided_final["taskPhase"], "DONE")
        self.runner4.step()
        done = self.service.get_task("task-1")
        self.assertEqual(done["phase"], "DONE")
        self.assertEqual(done["latestTakeover"]["state"], "CLAIMED")
        self.assertEqual(done["latestTakeover"]["takeoverId"], takeover_id)
        self.assertEqual(done["latestTakeover"]["toRunId"], "run-2")
        self.assertEqual(self.local4.get_current_lease(), {})
        self.assertEqual(self._source_digests(), source_before)
        self.assertEqual(self._target_source_digests(), target_source_before)

    def test_cross_node_takeover_from_holding(self) -> None:
        self._run_success("HOLDING")

    def test_cross_node_takeover_from_waiting_decision(self) -> None:
        self._run_success("WAITING_DECISION")

    def test_cross_node_takeover_from_awaiting_acceptance(self) -> None:
        self._run_success("AWAITING_ACCEPTANCE")


class CrossNodeFailureTests(CrossNodeTestBase):
    def _run_source_failure(self, mode: str) -> None:
        source_task = self._setup_source_phase("WAITING_DECISION")
        prior = self.local3.get_workspace("run-1")
        self.assertIsNotNone(prior)
        prior_work = Path(prior.working_copy)
        prior_before = (prior_work / "web" / "index.html").read_text(
            encoding="utf-8"
        )
        prior_snapshot = self.runner3.workspace_manager.snapshot(prior)
        self._source_before = self._source_digests()
        self._target_source_before = self._target_source_digests()
        target_dirs_before = self._workspace_dirs(self.runner4)
        status, takeover = self._takeover(
            source_task,
            target_node_id="N4",
            key=f"cross-src-fail-{mode}",
        )
        self.assertEqual(status, 202)
        takeover_id = takeover["takeoverId"]
        export_command_id = takeover["commandId"]
        if mode == "missing_row":
            with self.local3.transaction() as conn:
                conn.execute(
                    "DELETE FROM node_workspaces WHERE run_id = 'run-1'"
                )
        elif mode == "quarantined":
            self.runner3.workspace_manager.quarantine(
                prior,
                "earlier guard violation",
            )
        elif mode == "oversize":
            self.runner3.runtime.takeover_bundle_max_bytes = 200
        elif mode == "upload_error":
            pass
        else:  # pragma: no cover - test helper only
            raise AssertionError(f"unknown source failure mode {mode}")
        source_dirs_before = self._workspace_dirs(self.runner3)

        upload_error = CoordinatorHttpError(
            503,
            code="UNAVAILABLE",
            message="takeover upload unavailable",
        )
        if mode == "upload_error":
            upload_patch = mock.patch.object(
                self.runner3.coordinator,
                "upload_takeover_bundle",
                side_effect=upload_error,
            )
        else:
            upload_patch = mock.patch.object(
                self.runner3.coordinator,
                "upload_takeover_bundle",
                wraps=self.runner3.coordinator.upload_takeover_bundle,
            )
        with upload_patch as upload_mock:
            source_step = self.runner3.step()
        if mode == "upload_error":
            self.assertEqual(upload_mock.call_count, 1)
        else:
            upload_mock.assert_not_called()

        self.assertEqual(source_step["tick"]["claimed"], [export_command_id])
        self.assertEqual(source_step["tick"]["executed"], [])
        self.assertEqual(source_step["actions"], [])
        self.assertEqual(self.harness3.kinds, ["START_RUN"])
        self.assertEqual(self.local3.get_current_lease(), {})
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "BLOCKED")
        # Export failure happens before any target claim: no new run exists.
        self.assertIsNone(task["currentRunId"])
        self.assertIsNone(task["currentRunNodeId"])
        latest_takeover = task["latestTakeover"]
        self.assertEqual(latest_takeover["takeoverId"], takeover_id)
        self.assertEqual(latest_takeover["state"], "FAILED")
        self.assertIsNone(latest_takeover["startCommandId"])
        self.assertIsNone(latest_takeover["toRunId"])
        self.assertIsNone(latest_takeover["bundleDigest"])
        self.assertIsNone(latest_takeover["bundleSize"])
        error = latest_takeover["error"]
        self.assertIn("workspace export failed", error)
        if mode == "missing_row":
            self.assertIn("prior workspace is missing on this node", error)
        elif mode == "quarantined":
            self.assertIn("quarantined", error)
        elif mode == "oversize":
            self.assertIn("exceeds maximum allowed size", error)
        else:
            self.assertIn("upload to coordinator failed", error)
            self.assertIn("unavailable", error)

        export_command = self.service.get_command(export_command_id)
        self.assertEqual(export_command["status"], "REJECTED")
        receipt = export_command["nativeReceipt"]
        self.assertEqual(receipt["status"], "REJECTED")
        self.assertEqual(receipt["reason"], error)
        self.assertEqual(
            self.service.store.query_one(
                "SELECT COUNT(*) AS n FROM commands "
                "WHERE task_id = 'task-1' AND kind = 'START_RUN'"
            )["n"],
            1,
        )
        self.assertEqual(
            self.service.store.query_one(
                "SELECT COUNT(*) AS n FROM runs WHERE task_id = 'task-1'"
            )["n"],
            1,
        )
        self.assertEqual(
            self.service.store.query_one(
                "SELECT COUNT(*) AS n FROM takeover_bundles "
                "WHERE takeover_id = ?",
                (takeover_id,),
            )["n"],
            0,
        )
        self.assertEqual(self.harness4.kinds, [])
        self.assertEqual(self._events(self.local4, "WorkspaceTakeoverImported"), [])
        self.assertEqual(self._events(self.local4, "WorkspaceTakeoverFailed"), [])
        self.assertEqual(self._workspace_dirs(self.runner4), target_dirs_before)
        self.assertEqual(self._source_digests(), self._source_before)
        self.assertEqual(self._target_source_digests(), self._target_source_before)
        self.assertEqual(
            len(self._events(self.local3, "WorkspaceExportFailed")),
            1,
        )
        self.assertEqual(
            len(self._events(self.local3, "WorkspaceExportRejected")),
            1,
        )
        self.assertEqual(
            self._events(self.local3, "WorkspaceExportPrepared"),
            [],
        )
        self.assertEqual(
            self._events(self.local3, "WorkspaceExportApplied"),
            [],
        )
        failed_payload = self._events(
            self.local3,
            "WorkspaceExportFailed",
        )[0]["payload"]
        self.assertEqual(failed_payload["takeoverId"], takeover_id)
        self.assertEqual(failed_payload["fromRunId"], "run-1")
        self.assertEqual(failed_payload["reason"], error)
        self.assertNotIn("archiveBase64", json.dumps(failed_payload))
        self.assertEqual(
            self._workspace_dirs(self.runner3),
            source_dirs_before,
        )
        if mode != "missing_row":
            self.assertEqual(
                self.runner3.workspace_manager.snapshot(prior)[
                    "manifestDigest"
                ],
                prior_snapshot["manifestDigest"],
            )
            self.assertEqual(
                (prior_work / "web" / "index.html").read_text(
                    encoding="utf-8"
                ),
                prior_before,
            )
        # No START_RUN can be claimed; bundle download is not available.
        target_step = self.runner4.step()
        self.assertEqual(target_step["tick"]["claimed"], [])
        self.assertEqual(target_step["tick"]["executed"], [])
        with self.assertRaises(CoordinatorHttpError) as caught:
            self.node4.download_takeover_bundle(takeover_id)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "TAKEOVER_STATE")

    def test_source_missing_workspace_blocks_task_without_start_run(self) -> None:
        self._run_source_failure("missing_row")

    def test_source_quarantined_workspace_blocks_task(self) -> None:
        self._run_source_failure("quarantined")

    def test_source_oversized_bundle_blocks_task(self) -> None:
        self._run_source_failure("oversize")

    def test_source_upload_error_blocks_task(self) -> None:
        self._run_source_failure("upload_error")

    def _run_target_failure(self, mode: str) -> None:
        ready = self._export_ready()
        takeover_id = ready["takeover"]["takeoverId"]
        export_command_id = ready["takeover"]["commandId"]
        self._source_before = self._source_digests()
        self._target_source_before = self._target_source_digests()
        prior = self.local3.get_workspace("run-1")
        prior_work = Path(prior.working_copy)
        prior_before = (prior_work / "web" / "index.html").read_text(
            encoding="utf-8"
        )
        prior_snapshot = self.runner3.workspace_manager.snapshot(prior)
        target_dirs_before = self._workspace_dirs(self.runner4)
        self.assertEqual(target_dirs_before, [])

        prepare_patch = mock.patch.object(
            self.runner4.workspace_manager,
            "prepare",
            side_effect=AssertionError("fresh source fallback must not be used"),
        )
        with prepare_patch as prepare_mock:
            if mode == "tampered_download":
                bundle_row = self.service.store.query_one(
                    "SELECT archive FROM takeover_bundles "
                    "WHERE takeover_id = ?",
                    (takeover_id,),
                )
                original = bytes(bundle_row["archive"])
                tampered = b"X" * len(original)
                with self.service.store.transaction() as conn:
                    conn.execute(
                        "UPDATE takeover_bundles SET archive = ? "
                        "WHERE takeover_id = ?",
                        (tampered, takeover_id),
                    )
                target_step = self.runner4.step()
                expected_substring = "bundle digest does not match"
                expected_stage = "verify"
            elif mode == "download_error":
                with mock.patch.object(
                    self.runner4.coordinator,
                    "download_takeover_bundle",
                    side_effect=CoordinatorHttpError(
                        503,
                        code="UNAVAILABLE",
                        message="bundle download unavailable",
                    ),
                ):
                    target_step = self.runner4.step()
                expected_substring = "bundle download failed"
                expected_stage = "download"
            elif mode == "import_error":
                with mock.patch.object(
                    self.runner4.workspace_manager,
                    "import_bundle",
                    side_effect=WorkspaceError("simulated import failure"),
                ):
                    target_step = self.runner4.step()
                expected_substring = "simulated import failure"
                expected_stage = "import"
            elif mode == "unsafe_archive":
                malicious = _build_archive(
                    [
                        (
                            _tar_entry(
                                "baseline.json",
                                data=b"[]",
                            ),
                            b"[]",
                        ),
                        (
                            _tar_entry(
                                "work/../../escape.txt",
                                data=b"evil\n",
                            ),
                            b"evil\n",
                        ),
                    ]
                )
                with self.service.store.transaction() as conn:
                    conn.execute(
                        "UPDATE takeover_bundles SET archive = ?, "
                        "digest = ?, size = ? WHERE takeover_id = ?",
                        (
                            malicious,
                            _sha(malicious),
                            len(malicious),
                            takeover_id,
                        ),
                    )
                target_step = self.runner4.step()
                expected_substring = "traversal"
                expected_stage = "import"
            else:  # pragma: no cover - test helper only
                raise AssertionError(f"unknown target failure mode {mode}")
        prepare_mock.assert_not_called()

        # START_RUN was claimed and then failed; target_step claimed/executed
        # the START_RUN command id.
        start_command_id = self.service.get_task("task-1")[
            "latestTakeover"
        ]["startCommandId"]
        self.assertIsNotNone(start_command_id)
        self._assert_target_failure(
            takeover_id=takeover_id,
            export_command_id=export_command_id,
            target_step=target_step,
            expected_substring=expected_substring,
            expected_stage=expected_stage,
        )
        self.assertEqual(
            self._source_digests(),
            self._source_before,
        )
        if mode == "unsafe_archive":
            self.assertFalse(
                (Path(self.runner4.workspace_root) / "escape.txt").exists()
            )
            self.assertFalse(
                (Path(self.runner4.workspace_root).parent / "escape.txt").exists()
            )
            self.assertFalse((self.root / "escape.txt").exists())
        self.assertEqual(
            self.runner3.workspace_manager.snapshot(prior)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(
            (prior_work / "web" / "index.html").read_text(encoding="utf-8"),
            prior_before,
        )
        self.assertEqual(
            self.service.store.query_one(
                "SELECT state FROM runs WHERE run_id = 'run-1'"
            )["state"],
            "CLOSED",
        )
        self.assertEqual(
            self.local3.get_current_lease(),
            {},
        )

    def test_target_tampered_bundle_blocks_task(self) -> None:
        self._run_target_failure("tampered_download")

    def test_target_download_error_blocks_task(self) -> None:
        self._run_target_failure("download_error")

    def test_target_import_error_blocks_task_without_fresh_fallback(self) -> None:
        self._run_target_failure("import_error")

    def test_target_unsafe_archive_blocks_task(self) -> None:
        self._run_target_failure("unsafe_archive")


if __name__ == "__main__":
    unittest.main()
