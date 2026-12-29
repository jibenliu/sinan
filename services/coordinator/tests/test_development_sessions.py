"""Coordinator first-class DevelopmentSession registry, API and node reports."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from services.coordinator.api import CoordinatorApp
from services.coordinator.identity import (
    Principal,
    trusted_header_actor_resolver,
)
from services.coordinator.service import (
    SequenceIdGenerator,
    TaskService,
)
from services.coordinator.service.types import (
    Conflict,
    ServiceError,
    UuidIdGenerator,
    ValidationError,
)
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    FakeClock,
    create_task,
    make_service,
    p2_request,
)


def workspace_capability(**overrides):
    capability = {
        "mode": "auto",
        "allowedModes": ["isolated_copy", "git_worktree"],
        "providers": ["isolated_copy", "git_worktree"],
        "gitRoot": True,
        "gitDirty": False,
        "supportsDevelopmentSessions": True,
    }
    capability.update(overrides)
    return capability


def write_capability():
    return {
        "action": "write",
        "mode": "MANAGED_WRITE",
        "modes": ["MANAGED_WRITE", "IMPLEMENT"],
    }


def trusted_headers(subject="actor:U7", *, projects="P9"):
    result = {"X-Authenticated-Subject": subject}
    if projects is not None:
        result["X-Authenticated-Projects"] = projects
    return result


class DevelopmentSessionBase(unittest.TestCase):
    def setUp(self):
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.app = CoordinatorApp(self.service)
        self._counter = 0

    def next_key(self, prefix="key"):
        self._counter += 1
        return f"{prefix}-{self._counter}"

    def register_node(
        self,
        *,
        node_id="N3",
        project_id="P9",
        workspace=None,
    ):
        capabilities = [write_capability()]
        if workspace is not None:
            capabilities.append({"type": "workspace", **workspace})
        self.service.heartbeat(
            node_id,
            device_version="node@test",
            capabilities=capabilities,
            current_lease={},
            last_cursor="",
            project_id=project_id,
            harness="codex",
            capability_ref="K1",
        )

    def register_workspace_node(self, node_id="N3", *, project_id="P9", **overrides):
        self.register_node(
            node_id=node_id,
            project_id=project_id,
            workspace=workspace_capability(**overrides),
        )

    def new_task(self, *, project_id="P9", node_id="N3", **overrides):
        seq = self.next_key("task")
        overrides.setdefault("project_id", project_id)
        overrides.setdefault("node_id", node_id)
        overrides.setdefault("client_task_id", f"client-{seq}")
        overrides.setdefault("idempotency_key", f"idem-{seq}")
        return create_task(self.service, **overrides)

    def claim(self, created, *, node_id="N3"):
        return self.service.claim_command(
            created.command_id,
            node_id=node_id,
            capability_ref="K1",
        )

    def set_phase(self, task_id, phase):
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET phase = ? WHERE task_id = ?",
                (phase, task_id),
            )

    def report(
        self,
        session_id,
        task_id,
        run_id,
        *,
        node_id="N3",
        state="ACCEPTED",
        branch=None,
        base_ref=None,
        base_commit=None,
        head_commit=None,
        key=None,
        headers=None,
        app=None,
    ):
        body = {
            "sessionId": session_id,
            "taskId": task_id,
            "runId": run_id,
            "branch": branch or f"sinan/{session_id}",
            "state": state,
        }
        if base_ref is not None:
            body["baseRef"] = base_ref
        if base_commit is not None:
            body["baseCommit"] = base_commit
        if head_commit is not None:
            body["headCommit"] = head_commit
        request_headers = {"Idempotency-Key": key or self.next_key("report")}
        if headers:
            request_headers.update(headers)
        return (app or self.app).handle(
            "POST",
            f"/v1/nodes/{node_id}/development-sessions/reports",
            request_headers,
            json.dumps(body).encode(),
        )

    def get_session(self, session_id, *, project_id="P9", actor="actor:U7", app=None):
        return (app or self.app).handle(
            "GET",
            f"/v1/projects/{project_id}/development-sessions/{session_id}",
            {"X-Actor": actor},
            b"",
        )

    def list_sessions(self, *, project_id="P9", query="", actor="actor:U7", app=None):
        suffix = f"?{query}" if query else ""
        return (app or self.app).handle(
            "GET",
            f"/v1/projects/{project_id}/development-sessions{suffix}",
            {"X-Actor": actor},
            b"",
        )


class SessionVersionTests(DevelopmentSessionBase):
    def setUp(self):
        super().setUp()
        self.register_workspace_node(supportsSessionVersion=True)
        self.previous = self.new_task(development_session="feature")
        self.run = self.claim(self.previous)
        self.version = {
            "latestTaskId": self.previous.task_id,
            "baseCommit": "b" * 40,
            "headCommit": "a" * 40,
        }
        self.set_phase(self.previous.task_id, "DONE")
        status, detail = self.report(
            "feature", self.previous.task_id, self.run.run_id,
            base_commit=self.version["baseCommit"], head_commit=self.version["headCommit"],
        )
        self.assertEqual(status, 200, detail)

    def post(self, **overrides):
        body = {
            **p2_request(),
            "developmentSession": "feature",
            "expectedSessionVersion": self.version,
            **overrides,
        }
        return self.app.handle(
            "POST", "/v1/tasks",
            {"X-Actor": "actor:U7", "Idempotency-Key": body["clientTaskId"]},
            json.dumps(body).encode(),
        )

    def test_pin_is_durable_idempotent_and_keeps_team_approvals(self):
        policy = {"makerChecker": True, "requiredApprovals": 2}
        status, created = self.post(approvalPolicy=policy)
        self.assertEqual(status, 201, created)
        task = self.service.get_task(created["taskId"])
        self.assertEqual(task["expectedSessionVersion"], self.version)
        self.assertEqual(task["approvalPolicy"]["requiredApprovals"], 2)
        self.assertTrue(task["approvalPolicy"]["makerChecker"])
        self.assertEqual(self.post(approvalPolicy=policy), (201, created))
        status, error = self.post(
            approvalPolicy=policy,
            expectedSessionVersion={**self.version, "headCommit": "f" * 40},
        )
        self.assertEqual((status, error["code"]), (409, "KEY_REUSED"))
        status, error = self.post(clientTaskId="different")
        self.assertEqual((status, error["code"]), (409, "DEVELOPMENT_SESSION_BUSY"))

    def test_strict_version_and_required_session(self):
        for version in (None, [], {}, {**self.version, "headCommit": "partial"},
                        {**self.version, "baseCommit": "z" * 40}, {**self.version, "other": ""}):
            with self.subTest(version=version):
                status, body = self.post(expectedSessionVersion=version)
                self.assertEqual((status, body["code"]), (400, "INVALID_REQUEST"))
        self.assertEqual(self.post(developmentSession=None)[0], 400)
        self.assertEqual(self.post(workspaceMode="isolated_copy")[0], 400)
        self.assertEqual(self.post(deliveryType="analysis")[0], 400)
        self.assertEqual(self.get_session("feature")[1]["taskCount"], 1)

    def test_incomplete_stale_or_absent_never_registers(self):
        for field in self.version:
            with self.subTest(field=field):
                status, body = self.post(expectedSessionVersion={**self.version, field: "c" * 40})
                self.assertEqual((status, body["code"]), (409, "DEVELOPMENT_SESSION_VERSION_MISMATCH"))
        status, body = self.post(developmentSession="unknown")
        self.assertEqual((status, body["code"]), (409, "DEVELOPMENT_SESSION_VERSION_MISMATCH"))
        self.assertEqual(self.get_session("unknown")[0], 404)
        self.assertEqual(self.get_session("feature")[1]["taskCount"], 1)
        # DONE can precede the report. An old complete report must not be reused.
        pending = self.new_task(development_session="feature")
        self.set_phase(pending.task_id, "DONE")
        status, error = self.post()
        self.assertEqual((status, error["code"]), (409, "DEVELOPMENT_SESSION_VERSION_MISMATCH"))

    def test_pre_026_storage_allows_legacy_but_never_drops_the_pin(self):
        with self.store.transaction() as conn:
            conn.execute("ALTER TABLE tasks DROP COLUMN expected_session_version_json")
        status, body = self.post()
        self.assertEqual((status, body["code"]), (409, "WORKSPACE_SESSION_UNAVAILABLE"))
        self.assertEqual(self.get_session("feature")[1]["taskCount"], 1)
        legacy = self.new_task(development_session="feature")
        self.assertEqual(legacy.to_wire()["developmentSession"], "feature")
        self.assertNotIn("expectedSessionVersion", self.service.get_task(legacy.task_id))

    def test_version_claim_rechecks_capability_and_sync_before_lease(self):
        created = self.new_task(
            development_session="feature", expected_session_version=self.version,
        )
        self.register_workspace_node(supportsSessionVersion=True, mode="isolated_copy")
        with self.assertRaises(Conflict) as caught:
            self.claim(created)
        self.assertEqual(caught.exception.code, "WORKSPACE_SESSION_UNAVAILABLE")
        self.register_workspace_node(supportsSessionVersion=True)
        self.report("feature", self.previous.task_id, self.run.run_id, state="NEEDS_SYNC")
        with self.assertRaises(Conflict) as caught:
            self.claim(created)
        self.assertEqual(caught.exception.code, "DEVELOPMENT_SESSION_VERSION_MISMATCH")
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "QUEUED")
        self.assertIsNone(task["currentRunId"])

    def test_wrong_node_unsynced_and_unverified_worker(self):
        self.register_workspace_node("N4", supportsSessionVersion=True)
        status, body = self.post(nodeId="N4")
        self.assertEqual((status, body["code"]), (409, "DEVELOPMENT_SESSION_NODE_MISMATCH"))
        self.report("feature", self.previous.task_id, self.run.run_id, state="NEEDS_SYNC")
        status, body = self.post()
        self.assertEqual((status, body["code"]), (409, "DEVELOPMENT_SESSION_NEEDS_SYNC"))
        self.register_workspace_node()
        status, body = self.post()
        self.assertEqual((status, body["code"]), (409, "WORKSPACE_SESSION_UNAVAILABLE"))
        self.assertEqual(self.get_session("feature")[1]["taskCount"], 1)


class ExplicitSessionTests(DevelopmentSessionBase):
    def test_explicit_session_registers_and_continues(self):
        first = self.new_task(
            client_task_id="iter-a",
            idempotency_key="iter-a-key",
            delivery_type="code",
            workspace_mode="auto",
            development_session="iter-1",
        )
        wire = first.to_wire()
        self.assertEqual(wire["developmentSession"], "iter-1")
        self.assertEqual(self.service.get_task(first.task_id)["developmentSession"], "iter-1")

        status, detail = self.get_session("iter-1")
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["sessionId"], "iter-1")
        self.assertEqual(detail["projectId"], "P9")
        self.assertEqual(detail["nodeId"], "N3")
        self.assertEqual(detail["branch"], "sinan/iter-1")
        self.assertEqual(detail["state"], "ACTIVE")
        self.assertEqual(detail["creator"], "actor:U7")
        self.assertEqual(detail["taskCount"], 1)
        self.assertEqual(detail["activeTaskId"], first.task_id)
        self.assertIsNone(detail["latestTaskId"])
        self.assertIsNone(detail["latestTaskState"])
        self.assertEqual(
            [item["taskId"] for item in detail["tasks"]],
            [first.task_id],
        )
        self.assertEqual(detail["tasks"][0]["state"], "PENDING")
        self.assertEqual(detail["tasks"][0]["phase"], "QUEUED")

        second = self.new_task(
            client_task_id="iter-b",
            idempotency_key="iter-b-key",
            delivery_type="code",
            workspace_mode="auto",
            development_session="iter-1",
        )
        self.assertEqual(second.to_wire()["developmentSession"], "iter-1")
        status, detail = self.get_session("iter-1")
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["taskCount"], 2)
        # The first non-terminal task stays the active hint.
        self.assertEqual(detail["activeTaskId"], first.task_id)
        self.assertEqual(
            {item["taskId"] for item in detail["tasks"]},
            {first.task_id, second.task_id},
        )
        status, listing = self.list_sessions()
        self.assertEqual(status, 200, listing)
        self.assertEqual([item["sessionId"] for item in listing["items"]], ["iter-1"])
        self.assertEqual(listing["hasMore"], False)

    def test_legacy_task_response_has_no_session_field(self):
        created = self.new_task(client_task_id="plain-task", idempotency_key="plain-key")
        wire = created.to_wire()
        self.assertEqual(
            set(wire),
            {"taskId", "goalVersion", "taskRev", "phase", "commandId"},
        )
        task = self.service.get_task(created.task_id)
        self.assertNotIn("developmentSession", task)
        status, listing = self.list_sessions()
        self.assertEqual(status, 200, listing)
        self.assertEqual(listing["items"], [])

    def test_active_task_hint_derives_from_live_task_phase(self):
        first = self.new_task(
            client_task_id="hint-a",
            idempotency_key="hint-a-key",
            development_session="active-hint",
        )
        second = self.new_task(
            client_task_id="hint-b",
            idempotency_key="hint-b-key",
            development_session="active-hint",
        )
        status, detail = self.get_session("active-hint")
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["activeTaskId"], first.task_id)
        self.set_phase(first.task_id, "DONE")
        status, detail = self.get_session("active-hint")
        self.assertEqual(detail["activeTaskId"], second.task_id)
        status, listing = self.list_sessions()
        self.assertEqual(listing["items"][0]["activeTaskId"], second.task_id)
        self.set_phase(second.task_id, "FAILED")
        status, detail = self.get_session("active-hint")
        self.assertIsNone(detail["activeTaskId"])

    def test_cross_project_session_is_rejected_not_silently_recreated(self):
        original = self.new_task(
            project_id="P1",
            client_task_id="p1-task",
            idempotency_key="p1-key",
            development_session="shared-1",
        )
        with self.assertRaises(Conflict) as caught:
            self.new_task(
                node_id="N4",
                client_task_id="p9-task",
                idempotency_key="p9-key",
                development_session="shared-1",
            )
        self.assertEqual(caught.exception.code, "DEVELOPMENT_SESSION_PROJECT_MISMATCH")
        self.assertEqual(caught.exception.status, 409)
        p9_tasks = self.service.list_tasks(project_id="P9", actor="actor:U7")
        self.assertEqual(p9_tasks["items"], [])
        status, p1_detail = self.get_session("shared-1", project_id="P1")
        self.assertEqual(status, 200, p1_detail)
        self.assertEqual(p1_detail["taskCount"], 1)
        self.assertEqual(p1_detail["tasks"][0]["taskId"], original.task_id)
        # Detail is project-scoped: the same id is not visible under P9.
        status, missing = self.get_session("shared-1", project_id="P9")
        self.assertEqual(status, 404)
        self.assertEqual(missing["code"], "NOT_FOUND")
        status, listing = self.list_sessions(project_id="P9")
        self.assertEqual(listing["items"], [])

    def test_session_bound_to_node_rejects_other_node_continue(self):
        self.new_task(
            client_task_id="node-a-task",
            idempotency_key="node-a-key",
            development_session="node-bound",
        )
        self.register_workspace_node("N4")
        with self.assertRaises(Conflict) as caught:
            self.new_task(
                node_id="N4",
                client_task_id="node-b-task",
                idempotency_key="node-b-key",
                delivery_type="code",
                development_session="node-bound",
            )
        self.assertEqual(caught.exception.code, "DEVELOPMENT_SESSION_NODE_MISMATCH")
        self.assertEqual(caught.exception.status, 409)
        status, detail = self.get_session("node-bound")
        self.assertEqual(detail["taskCount"], 1)
        self.assertEqual(detail["nodeId"], "N3")

    def test_copy_only_node_rejects_explicit_session_and_tracks_nothing(self):
        self.register_workspace_node(
            allowedModes=["isolated_copy"],
            providers=["isolated_copy"],
            gitRoot=False,
            supportsDevelopmentSessions=False,
        )
        with self.assertRaises(Conflict) as caught:
            self.new_task(
                client_task_id="copy-session",
                idempotency_key="copy-session-key",
                delivery_type="code",
                development_session="iter-copy",
            )
        self.assertEqual(caught.exception.code, "WORKSPACE_SESSION_UNAVAILABLE")
        self.assertEqual(caught.exception.status, 409)
        status, listing = self.list_sessions()
        self.assertEqual(listing["items"], [])

    def test_needs_sync_session_blocks_continue_and_stays_sticky(self):
        self.register_workspace_node()
        created = self.new_task(
            client_task_id="sync-a",
            idempotency_key="sync-a-key",
            delivery_type="code",
            development_session="sync-1",
        )
        run = self.claim(created)
        self.set_phase(created.task_id, "DONE")
        status, body = self.report(
            "sync-1",
            created.task_id,
            run.run_id,
            state="NEEDS_SYNC",
            base_ref="HEAD",
            base_commit="base-1",
            head_commit="head-1",
            key="sync-report-1",
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["state"], "NEEDS_SYNC")
        self.assertEqual(body["latestTaskState"], "NEEDS_SYNC")
        self.assertEqual(body["tasks"][0]["state"], "NEEDS_SYNC")
        self.assertIsNone(body["activeTaskId"])

        with self.assertRaises(Conflict) as caught:
            self.new_task(
                client_task_id="sync-b",
                idempotency_key="sync-b-key",
                delivery_type="code",
                development_session="sync-1",
            )
        self.assertEqual(caught.exception.code, "DEVELOPMENT_SESSION_NEEDS_SYNC")
        self.assertEqual(caught.exception.status, 409)

        status, listing = self.list_sessions(query="state=NEEDS_SYNC")
        self.assertEqual([item["sessionId"] for item in listing["items"]], ["sync-1"])
        status, listing = self.list_sessions(query="state=ACTIVE")
        self.assertEqual(listing["items"], [])

        # A later ACCEPTED report cannot silently reopen a NEEDS_SYNC session.
        status, body = self.report(
            "sync-1",
            created.task_id,
            run.run_id,
            state="ACCEPTED",
            key="sync-report-2",
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["state"], "NEEDS_SYNC")
        self.assertEqual(body["headCommit"], "head-1")

    def test_explicit_analysis_or_copy_session_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.new_task(
                client_task_id="bad-session",
                idempotency_key="bad-session-key",
                development_session="bad session",
            )
        with self.assertRaises(ValidationError):
            self.new_task(
                client_task_id="analysis-session",
                idempotency_key="analysis-session-key",
                delivery_type="analysis",
                development_session="iter-a",
            )
        with self.assertRaises(ValidationError):
            self.new_task(
                client_task_id="copy-session-mode",
                idempotency_key="copy-session-mode-key",
                workspace_mode="isolated_copy",
                development_session="iter-c",
            )


class ServerSessionAllocationTests(DevelopmentSessionBase):
    def setUp(self):
        super().setUp()
        self.register_workspace_node()

    def test_code_task_gets_stable_server_assigned_session(self):
        created = self.new_task(client_task_id="auto-code", idempotency_key="auto-code-key")
        wire = created.to_wire()
        session_id = wire["developmentSession"]
        self.assertTrue(session_id.startswith("sess-"), session_id)
        self.assertEqual(
            self.service.get_task(created.task_id)["developmentSession"],
            session_id,
        )
        status, detail = self.get_session(session_id)
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["state"], "ACTIVE")
        self.assertEqual(detail["branch"], f"sinan/{session_id}")
        self.assertEqual(detail["nodeId"], "N3")
        self.assertEqual(detail["taskCount"], 1)
        self.assertEqual(detail["activeTaskId"], created.task_id)

        explicit_mode = self.new_task(
            client_task_id="auto-worktree",
            idempotency_key="auto-worktree-key",
            delivery_type="code",
            workspace_mode="git_worktree",
        )
        second_session = explicit_mode.to_wire()["developmentSession"]
        self.assertTrue(second_session.startswith("sess-"))
        self.assertNotEqual(second_session, session_id)
        status, listing = self.list_sessions()
        self.assertEqual(status, 200, listing)
        self.assertEqual(len(listing["items"]), 2)

    def test_production_id_generator_yields_sess_12hex(self):
        store = SqliteStore(":memory:")
        self.addCleanup(store.close)
        service = TaskService(
            store,
            clock=FakeClock(),
            ids=UuidIdGenerator(),
        )
        service.heartbeat(
            "N3",
            device_version="node@test",
            capabilities=[write_capability(), {"type": "workspace", **workspace_capability()}],
            current_lease={},
            last_cursor="",
            project_id="P9",
            harness="codex",
            capability_ref="K1",
        )
        created = create_task(
            service,
            client_task_id="uuid-session-task",
            idempotency_key="uuid-session-key",
        )
        session_id = created.to_wire()["developmentSession"]
        self.assertRegex(session_id, r"^sess-[0-9a-f]{12}$")
        detail = service.get_development_session(
            "P9", session_id, actor="actor:U7"
        )
        self.assertEqual(detail["taskCount"], 1)
        self.assertEqual(detail["nodeId"], "N3")

    def test_idempotent_replay_keeps_session_and_rejects_reuse(self):
        payload = p2_request()
        payload.update({"clientTaskId": "auto-idem"})
        headers = {"Idempotency-Key": "auto-idem-key", "X-Actor": "actor:U7"}
        status, first = self.app.handle(
            "POST", "/v1/tasks", headers, json.dumps(payload).encode()
        )
        self.assertEqual(status, 201, first)
        status, replay = self.app.handle(
            "POST", "/v1/tasks", headers, json.dumps(payload).encode()
        )
        self.assertEqual(status, 201, replay)
        self.assertEqual(replay, first)
        self.assertEqual(self.service.list_tasks(project_id="P9", actor="actor:U7")["items"].__len__(), 1)
        status, listing = self.list_sessions()
        self.assertEqual(len(listing["items"]), 1)
        self.assertEqual(listing["items"][0]["sessionId"], first["developmentSession"])

        status, duplicate = self.app.handle(
            "POST",
            "/v1/tasks",
            {"Idempotency-Key": "auto-idem-key-2", "X-Actor": "actor:U7"},
            json.dumps({**payload, "clientTaskId": "auto-idem"}).encode(),
        )
        self.assertEqual(status, 409)
        self.assertEqual(duplicate["code"], "TASK_EXISTS")
        status, listing = self.list_sessions()
        self.assertEqual(len(listing["items"]), 1)

        changed = {**payload, "deliveryType": "analysis", "workspaceMode": "auto"}
        status, reused = self.app.handle(
            "POST", "/v1/tasks", headers, json.dumps(changed).encode()
        )
        self.assertEqual(status, 409)
        self.assertEqual(reused["code"], "KEY_REUSED")
        status, listing = self.list_sessions()
        self.assertEqual(len(listing["items"]), 1)

    def test_analysis_copy_and_legacy_nodes_do_not_allocate(self):
        analysis = self.new_task(
            client_task_id="analysis-task",
            idempotency_key="analysis-task-key",
            delivery_type="analysis",
        )
        self.assertNotIn("developmentSession", analysis.to_wire())
        self.assertNotIn("developmentSession", self.service.get_task(analysis.task_id))

        copy_task = self.new_task(
            client_task_id="copy-task",
            idempotency_key="copy-task-key",
            delivery_type="code",
            workspace_mode="isolated_copy",
        )
        self.assertNotIn("developmentSession", copy_task.to_wire())

        goal = p2_request()["goal"]
        goal["allow"] = [
            {
                **goal["allow"][0],
                "sourceRef": "requirement#analysis-doc-profile",
            }
        ]
        analysis_goal = self.new_task(
            client_task_id="analysis-goal-task",
            idempotency_key="analysis-goal-key",
            goal=goal,
        )
        self.assertNotIn("developmentSession", analysis_goal.to_wire())

        status, listing = self.list_sessions()
        self.assertEqual(status, 200, listing)
        self.assertEqual(listing["items"], [])

        # Copy-only workspace-capable node.
        self.register_workspace_node(
            "N4",
            allowedModes=["isolated_copy"],
            providers=["isolated_copy"],
            gitRoot=False,
            supportsDevelopmentSessions=False,
        )
        copy_only = self.new_task(
            node_id="N4",
            client_task_id="copy-node-task",
            idempotency_key="copy-node-key",
            delivery_type="code",
        )
        self.assertNotIn("developmentSession", copy_only.to_wire())

        # Legacy node without any workspace capability.
        self.register_node(node_id="N5")
        legacy = self.new_task(
            node_id="N5",
            client_task_id="legacy-node-task",
            idempotency_key="legacy-node-key",
            delivery_type="code",
        )
        self.assertNotIn("developmentSession", legacy.to_wire())
        status, listing = self.list_sessions()
        self.assertEqual(listing["items"], [])

        # Worktree-only node still allocates for code delivery.
        self.register_workspace_node(
            "N6",
            allowedModes=["git_worktree"],
            providers=["git_worktree"],
        )
        worktree_only = self.new_task(
            node_id="N6",
            client_task_id="worktree-node-task",
            idempotency_key="worktree-node-key",
            delivery_type="code",
        )
        self.assertTrue(worktree_only.to_wire()["developmentSession"].startswith("sess-"))


class SessionReadApiTests(DevelopmentSessionBase):
    def setUp(self):
        super().setUp()
        self.register_workspace_node()
        self.alpha = self.new_task(
            client_task_id="alpha-a",
            idempotency_key="alpha-a-key",
            development_session="alpha",
        )
        self.beta = self.new_task(
            client_task_id="beta-a",
            idempotency_key="beta-a-key",
            development_session="beta",
        )
        self.register_workspace_node("N4")
        self.gamma = self.new_task(
            node_id="N4",
            client_task_id="gamma-a",
            idempotency_key="gamma-a-key",
            development_session="gamma",
        )
        self.beta_run = self.claim(self.beta)
        self.set_phase(self.beta.task_id, "DONE")
        status, body = self.report(
            "beta",
            self.beta.task_id,
            self.beta_run.run_id,
            state="NEEDS_SYNC",
            base_ref="HEAD",
            base_commit="bbase",
            head_commit="bhead",
            key="beta-sync-report",
        )
        self.assertEqual(status, 200, body)

    def test_list_filters_and_bounds(self):
        status, listing = self.list_sessions()
        self.assertEqual(status, 200, listing)
        self.assertEqual(
            {item["sessionId"] for item in listing["items"]},
            {"alpha", "beta", "gamma"},
        )
        status, listing = self.list_sessions(query="nodeId=N3")
        self.assertEqual({item["sessionId"] for item in listing["items"]}, {"alpha", "beta"})
        status, listing = self.list_sessions(query="nodeId=N4")
        self.assertEqual([item["sessionId"] for item in listing["items"]], ["gamma"])
        status, listing = self.list_sessions(query="state=NEEDS_SYNC")
        self.assertEqual([item["sessionId"] for item in listing["items"]], ["beta"])
        status, listing = self.list_sessions(query="state=ACTIVE")
        self.assertEqual({item["sessionId"] for item in listing["items"]}, {"alpha", "gamma"})
        status, listing = self.list_sessions(query="limit=1")
        self.assertEqual(status, 200, listing)
        self.assertEqual(len(listing["items"]), 1)
        self.assertTrue(listing["hasMore"])
        status, listing = self.list_sessions(project_id="P404")
        self.assertEqual(status, 200)
        self.assertEqual(listing["items"], [])

        for query in ("limit=0", "limit=101", "limit=abc", "state=BOGUS"):
            status, body = self.list_sessions(query=query)
            self.assertEqual(status, 400, (query, body))
            self.assertEqual(body["code"], "INVALID_REQUEST")

    def test_detail_projection_and_errors(self):
        status, detail = self.get_session("beta")
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["state"], "NEEDS_SYNC")
        self.assertEqual(detail["baseRef"], "HEAD")
        self.assertEqual(detail["baseCommit"], "bbase")
        self.assertEqual(detail["headCommit"], "bhead")
        self.assertEqual(detail["latestTaskId"], self.beta.task_id)
        self.assertEqual(detail["latestTaskState"], "NEEDS_SYNC")
        self.assertEqual(len(detail["tasks"]), 1)
        task = detail["tasks"][0]
        self.assertEqual(task["taskId"], self.beta.task_id)
        self.assertEqual(task["runId"], self.beta_run.run_id)
        self.assertEqual(task["state"], "NEEDS_SYNC")
        self.assertEqual(task["phase"], "DONE")
        self.assertEqual(task["branch"], "sinan/beta")

        status, body = self.get_session("does-not-exist")
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "NOT_FOUND")
        status, body = self.get_session("alpha", project_id="P1")
        self.assertEqual(status, 404)
        # Missing actor header is rejected before any lookup.
        status, body = self.app.handle(
            "GET",
            "/v1/projects/P9/development-sessions",
            {},
            b"",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")
        # Session reads are user endpoints; node markers are rejected.
        status, body = self.app.handle(
            "GET",
            "/v1/projects/P9/development-sessions",
            {"X-Actor": "actor:U7", "X-Node-Id": "N3"},
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "NODE_FORBIDDEN")
        status, body = self.app.handle(
            "POST",
            "/v1/projects/P9/development-sessions",
            {"X-Actor": "actor:U7"},
            b"{}",
        )
        self.assertEqual(status, 405)
        self.assertEqual(body["code"], "METHOD_NOT_ALLOWED")

    def test_project_access_control_for_session_reads(self):
        store = SqliteStore(":memory:")
        self.addCleanup(store.close)
        clock = FakeClock()
        service = TaskService(
            store,
            clock=clock,
            ids=SequenceIdGenerator(),
            enforce_device_scope=True,
        )
        app = CoordinatorApp(
            service,
            actor_resolver=trusted_header_actor_resolver(),
        )
        service.heartbeat(
            "N3",
            device_version="node@test",
            capabilities=[write_capability(), {"type": "workspace", **workspace_capability()}],
            current_lease={},
            last_cursor="",
            project_id="P9",
            harness="codex",
            capability_ref="K1",
        )
        payload = p2_request()
        payload.update({"clientTaskId": "trusted-session-task"})
        status, created = app.handle(
            "POST",
            "/v1/tasks",
            {
                **trusted_headers("actor:U7", projects="P9"),
                "Idempotency-Key": "trusted-session-key",
            },
            json.dumps(payload).encode(),
        )
        self.assertEqual(status, 201, created)
        session_id = created["developmentSession"]

        # Another project member can read shared session metadata.
        status, body = app.handle(
            "GET",
            f"/v1/projects/P9/development-sessions/{session_id}",
            trusted_headers("actor:U8", projects="P9"),
            b"",
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["sessionId"], session_id)

        # No project access -> 403.
        status, body = app.handle(
            "GET",
            "/v1/projects/P9/development-sessions",
            trusted_headers("actor:U8", projects="P1"),
            b"",
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "FORBIDDEN")
        status, body = app.handle(
            "GET",
            f"/v1/projects/P9/development-sessions/{session_id}",
            trusted_headers("actor:U8", projects="P1"),
            b"",
        )
        self.assertEqual(status, 403)

        # Unauthenticated request -> 401.
        status, body = app.handle(
            "GET",
            "/v1/projects/P9/development-sessions",
            {},
            b"",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["code"], "UNAUTHENTICATED")

        # Service-level device/approver authorization also fails closed.
        with self.assertRaises(ServiceError) as caught:
            service.list_development_sessions(
                "P9",
                actor="actor:U9",
                principal=Principal(
                    subject="actor:U9",
                    authorized_projects=frozenset({"P1"}),
                ),
            )
        self.assertEqual(caught.exception.status, 403)


class NodeReportTests(DevelopmentSessionBase):
    def test_report_updates_session_and_is_idempotent(self):
        created = self.new_task(
            client_task_id="report-a",
            idempotency_key="report-a-key",
            delivery_type="code",
            development_session="rep-1",
        )
        run = self.claim(created)
        status, body = self.report(
            "rep-1",
            created.task_id,
            run.run_id,
            state="ACCEPTED",
            base_ref="HEAD",
            base_commit="c0",
            head_commit="c1",
            key="report-key-a",
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["state"], "ACTIVE")
        self.assertEqual(body["branch"], "sinan/rep-1")
        self.assertEqual(body["baseRef"], "HEAD")
        self.assertEqual(body["baseCommit"], "c0")
        self.assertEqual(body["headCommit"], "c1")
        self.assertEqual(body["taskCount"], 1)
        self.assertEqual(body["latestTaskId"], created.task_id)
        self.assertEqual(body["latestTaskState"], "ACCEPTED")
        self.assertEqual(body["tasks"][0]["state"], "ACCEPTED")
        self.assertEqual(body["tasks"][0]["runId"], run.run_id)
        self.assertEqual(body["tasks"][0]["baseCommit"], "c0")
        self.assertEqual(body["tasks"][0]["headCommit"], "c1")
        self.assertEqual(body["activeTaskId"], created.task_id)

        status, replay = self.report(
            "rep-1",
            created.task_id,
            run.run_id,
            state="ACCEPTED",
            base_ref="HEAD",
            base_commit="c0",
            head_commit="c1",
            key="report-key-a",
        )
        self.assertEqual(status, 200)
        self.assertEqual(replay, body)

        # Same key with a different payload is rejected as key reuse.
        status, reused = self.report(
            "rep-1",
            created.task_id,
            run.run_id,
            state="NEEDS_SYNC",
            base_ref="HEAD",
            base_commit="c0",
            head_commit="c1",
            key="report-key-a",
        )
        self.assertEqual(status, 409)
        self.assertEqual(reused["code"], "KEY_REUSED")

        # A new key with the same values is naturally idempotent.
        status, again = self.report(
            "rep-1",
            created.task_id,
            run.run_id,
            state="ACCEPTED",
            base_ref="HEAD",
            base_commit="c0",
            head_commit="c1",
            key="report-key-a-2",
        )
        self.assertEqual(status, 200, again)
        self.assertEqual(again["taskCount"], 1)
        self.assertEqual(again["state"], "ACTIVE")

        # Once the task is DONE, reporting clears activeTaskId.
        self.set_phase(created.task_id, "DONE")
        status, done = self.report(
            "rep-1",
            created.task_id,
            run.run_id,
            state="ACCEPTED_NO_COMMIT",
            base_ref="HEAD",
            base_commit="c0",
            head_commit="c1",
            key="report-key-a-3",
        )
        self.assertEqual(status, 200, done)
        self.assertIsNone(done["activeTaskId"])
        self.assertEqual(done["latestTaskState"], "ACCEPTED_NO_COMMIT")
        self.assertEqual(done["tasks"][0]["phase"], "DONE")

    def test_report_tracks_active_task_across_tasks(self):
        first = self.new_task(
            client_task_id="handoff-a",
            idempotency_key="handoff-a-key",
            delivery_type="code",
            development_session="handoff",
        )
        second = self.new_task(
            client_task_id="handoff-b",
            idempotency_key="handoff-b-key",
            delivery_type="code",
            development_session="handoff",
        )
        first_run = self.claim(first)
        second_run = self.claim(second)
        status, detail = self.get_session("handoff")
        self.assertEqual(detail["activeTaskId"], first.task_id)
        self.assertEqual(detail["taskCount"], 2)

        self.set_phase(first.task_id, "DONE")
        status, body = self.report(
            "handoff",
            first.task_id,
            first_run.run_id,
            state="ACCEPTED",
            base_commit="h0",
            head_commit="h1",
            key="handoff-report-a",
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["activeTaskId"], second.task_id)
        self.assertEqual(body["headCommit"], "h1")
        self.assertEqual(body["baseCommit"], "h0")

        self.set_phase(second.task_id, "CANCELLED")
        status, body = self.report(
            "handoff",
            second.task_id,
            second_run.run_id,
            state="ABANDONED",
            base_commit="h1",
            head_commit="h1",
            key="handoff-report-b",
        )
        self.assertEqual(status, 200, body)
        self.assertIsNone(body["activeTaskId"])
        self.assertEqual(body["state"], "ACTIVE")
        self.assertEqual(body["headCommit"], "h1")
        states = {item["taskId"]: item["state"] for item in body["tasks"]}
        self.assertEqual(
            states,
            {first.task_id: "ACCEPTED", second.task_id: "ABANDONED"},
        )

    def test_report_validation_and_error_codes(self):
        created = self.new_task(
            client_task_id="report-errors",
            idempotency_key="report-errors-key",
            delivery_type="code",
            development_session="err-1",
        )
        run = self.claim(created)
        other = self.new_task(
            client_task_id="report-errors-other",
            idempotency_key="report-errors-other-key",
            delivery_type="code",
            development_session="err-2",
        )
        other_run = self.claim(other)

        # Missing required fields / missing idempotency key.
        status, body = self.app.handle(
            "POST",
            "/v1/nodes/N3/development-sessions/reports",
            {"Idempotency-Key": "missing-fields"},
            json.dumps({"sessionId": "err-1"}).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")
        status, body = self.app.handle(
            "POST",
            "/v1/nodes/N3/development-sessions/reports",
            {},
            json.dumps(
                {
                    "sessionId": "err-1",
                    "taskId": created.task_id,
                    "runId": run.run_id,
                    "branch": "sinan/err-1",
                    "state": "ACCEPTED",
                }
            ).encode(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")

        # Invalid state and unknown session/task.
        status, body = self.report(
            "err-1", created.task_id, run.run_id, state="DONE"
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")
        status, body = self.report(
            "nope", created.task_id, run.run_id, state="ACCEPTED"
        )
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "NOT_FOUND")
        status, body = self.report(
            "err-1", "task-does-not-exist", run.run_id, state="ACCEPTED"
        )
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "NOT_FOUND")

        # runId must belong to taskId.
        status, body = self.report(
            "err-1", created.task_id, other_run.run_id, state="ACCEPTED"
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_REQUEST")

        # Task bound to another session cannot be reported into this one.
        status, body = self.report(
            "err-1", other.task_id, other_run.run_id, state="ACCEPTED"
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "DEVELOPMENT_SESSION_MISMATCH")

        # Session bound to another node rejects reports from a different node.
        status, body = self.report(
            "err-1",
            created.task_id,
            run.run_id,
            node_id="N4",
            state="ACCEPTED",
            key="wrong-node-report",
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "DEVELOPMENT_SESSION_NODE_MISMATCH")

    def test_report_requires_node_token_when_configured(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        app = CoordinatorApp(service, node_token="shared-secret")
        created = create_task(
            service,
            client_task_id="token-task",
            idempotency_key="token-task-key",
            delivery_type="code",
            development_session="token-sess",
        )
        run = service.claim_command(
            created.command_id, node_id="N3", capability_ref="K1"
        )
        body = json.dumps(
            {
                "sessionId": "token-sess",
                "taskId": created.task_id,
                "runId": run.run_id,
                "branch": "sinan/token-sess",
                "state": "ACCEPTED",
            }
        ).encode()
        path = "/v1/nodes/N3/development-sessions/reports"

        status, error = app.handle(
            "POST", path, {"Idempotency-Key": "tok-1"}, body
        )
        self.assertEqual(status, 401)
        self.assertEqual(error["code"], "NODE_UNAUTHENTICATED")
        status, error = app.handle(
            "POST",
            path,
            {"Idempotency-Key": "tok-1", "X-Node-Token": "wrong"},
            body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "NODE_FORBIDDEN")
        status, ok = app.handle(
            "POST",
            path,
            {"Idempotency-Key": "tok-1", "X-Node-Token": "shared-secret"},
            body,
        )
        self.assertEqual(status, 200, ok)
        self.assertEqual(ok["sessionId"], "token-sess")

    def test_report_per_node_token_must_match_path_node(self):
        store, service, _ = make_service()
        self.addCleanup(store.close)
        app = CoordinatorApp(
            service,
            node_token_map={"N3": ["t3"], "N4": ["t4"]},
        )
        created = create_task(
            service,
            node_id="N4",
            client_task_id="per-node-task",
            idempotency_key="per-node-key",
            delivery_type="code",
            development_session="per-node-sess",
        )
        run = service.claim_command(
            created.command_id, node_id="N4", capability_ref="K1"
        )
        body = json.dumps(
            {
                "sessionId": "per-node-sess",
                "taskId": created.task_id,
                "runId": run.run_id,
                "branch": "sinan/per-node-sess",
                "state": "ACCEPTED",
            }
        ).encode()
        path = "/v1/nodes/N4/development-sessions/reports"
        status, error = app.handle(
            "POST",
            path,
            {
                "Idempotency-Key": "per-node-report",
                "X-Node-Token": "t3",
                "X-Node-Id": "N4",
            },
            body,
        )
        self.assertEqual(status, 403)
        self.assertEqual(error["code"], "NODE_FORBIDDEN")
        status, ok = app.handle(
            "POST",
            path,
            {
                "Idempotency-Key": "per-node-report",
                "X-Node-Token": "t4",
                "X-Node-Id": "N4",
            },
            body,
        )
        self.assertEqual(status, 200, ok)
        self.assertEqual(ok["sessionId"], "per-node-sess")


class DevelopmentSessionMigrationTests(unittest.TestCase):
    def test_migration_023_upgrades_022_db_and_keeps_old_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old-022.sqlite"
            old = SqliteStore(path, initialize=False)
            migrations = Path(__file__).resolve().parents[1] / "migrations"
            for migration in sorted(migrations.glob("*.sql")):
                version = int(migration.name.split("_", 1)[0])
                if version > 22:
                    break
                old.conn.executescript(migration.read_text())
                old.conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations VALUES (?, 'old')",
                    (version,),
                )
            old_service = TaskService(
                old,
                clock=FakeClock(),
                ids=SequenceIdGenerator(),
            )
            legacy = create_task(
                old_service,
                client_task_id="legacy-session-task",
                idempotency_key="legacy-session-key",
                delivery_type="code",
                development_session="legacy-sess",
            )
            self.assertEqual(
                old_service.get_task(legacy.task_id)["developmentSession"],
                "legacy-sess",
            )
            old.close()

            updated = SqliteStore(path)
            self.addCleanup(updated.close)
            tables = {
                row["name"]
                for row in updated.query_all(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertIn("development_sessions", tables)
            self.assertIn("development_session_tasks", tables)
            self.assertEqual(
                updated.query_one(
                    "SELECT MAX(version) v FROM schema_migrations"
                )["v"],
                max(int(path.name.split("_", 1)[0]) for path in migrations.glob("*.sql")),
            )
            self.assertEqual(updated.query_all("PRAGMA foreign_key_check"), [])
            service = TaskService(
                updated,
                clock=FakeClock(),
                ids=UuidIdGenerator(),
            )
            self.assertEqual(
                service.get_task(legacy.task_id)["phase"],
                "QUEUED",
            )
            self.assertEqual(
                service.get_task(legacy.task_id)["developmentSession"],
                "legacy-sess",
            )
            self.assertEqual(
                service.list_development_sessions(
                    "P9", actor="actor:U7"
                )["items"],
                [],
            )
            # A post-upgrade task with the same explicit session registers the
            # coordinator record; unlinked legacy tasks stay untouched.
            new_task = create_task(
                service,
                client_task_id="post-upgrade-task",
                idempotency_key="post-upgrade-key",
                delivery_type="code",
                development_session="legacy-sess",
            )
            detail = service.get_development_session(
                "P9", "legacy-sess", actor="actor:U7"
            )
            self.assertEqual(detail["taskCount"], 1)
            self.assertEqual(detail["tasks"][0]["taskId"], new_task.task_id)
            self.assertEqual(updated.query_all("PRAGMA foreign_key_check"), [])
            # Re-running the additive migration over existing tables is safe.
            migration = next(migrations.glob("023_*.sql"))
            updated.conn.executescript(migration.read_text())


if __name__ == "__main__":
    unittest.main()
