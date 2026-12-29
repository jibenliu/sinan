"""A-2 through A-4. No network, external models or user workspaces."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from node.core.application.runtime import NodeRuntime
from node.exploration import ProjectExplorer
from node.storage.sqlite.store import LocalNodeStore
from ..api import CoordinatorApp
from ..service import Principal, SequenceIdGenerator, TaskService
from ..service.types import Conflict, Forbidden
from ..store import SqliteStore
from .acceptance_fixture import creation, example, heartbeat, project, request
from .helpers import (
    FakeClock, assertion_result, correction_bound_facts, create_task, final_bound_facts,
    hold_for_decision, p2_request,
)


class AcceptanceCreationTests(unittest.TestCase):
    def setup_project(self, config, *, advertise=True):
        self.store = SqliteStore()
        self.addCleanup(self.store.close)
        self.clock = FakeClock()
        self.service = TaskService(self.store, clock=self.clock, ids=SequenceIdGenerator(),
                                   acceptance_projects={"P9": config})
        self.api = CoordinatorApp(self.service)
        self.settings = self.service.acceptance.projects["P9"]
        if advertise:
            self.call("nodes/N3/heartbeat", heartbeat(config), method="PUT")

    def call(self, path, data, expected=200, *, actor="alice", key="save", method="POST"):
        headers = {"X-Actor": actor, "Idempotency-Key": key}
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        status, result = self.api.handle(method, "/v1/" + path, headers, body)
        self.assertEqual(status, expected, result)
        if expected >= 400 and path.startswith("acceptance/"):
            self.assertTrue(result["traceId"])
        return result

    def count(self, table):
        return self.store.query_one(f"SELECT COUNT(*) n FROM {table}")["n"]

    def test_three_requirements_to_atomic_p2_and_concurrent_retry(self):
        for name in ("paid-export", "wheel", "pagination"):
            with self.subTest(name=name):
                self.setup_project(project(name))
                preview = self.call("acceptance/preview", request(name))
                self.assertEqual(preview["previewState"], "READY", preview["unresolved"])
                self.assertEqual(self.count("tasks") + self.count("commands"), 0)
                body = creation(preview)
                with ThreadPoolExecutor(2) as executor:
                    replies = list(executor.map(lambda _: self.call("acceptance/tasks", body, 201), range(2)))
                self.assertEqual(replies[0], replies[1])
                for table in ("tasks", "commands", "goal_versions", "plans", "acceptance_contracts", "idempotency_keys"):
                    self.assertEqual(self.count(table), 1, table)
                task = self.service.get_task(replies[0]["taskId"])
                self.assertEqual(task["acceptanceMode"], "ACCEPTANCE_V1")
                self.assertEqual(task["contractDigest"], replies[0]["contractDigest"])
                self.assertIsNone(task["reportRef"])
                self.clock.advance(600)
                self.assertEqual(self.call("acceptance/tasks", body, 201), replies[0])
                self.assertEqual(self.call("acceptance/tasks", {**body, "mode": "other"}, 409)["code"], "KEY_REUSED")
                with self.assertRaises(Forbidden):
                    self.service.acceptance.create(Principal("alice", frozenset()), body, "save")

    def test_rollback_at_last_write_includes_p2_idempotency_and_outbox(self):
        self.setup_project(project())
        body = creation(self.call("acceptance/preview", request()))
        conn = self.store.conn
        conn.execute("""CREATE TEMP TRIGGER refuse_contract BEFORE INSERT ON acceptance_contracts
                        BEGIN SELECT RAISE(ABORT,'write fault'); END""")
        before = list(conn.iterdump())
        with self.assertRaisesRegex(sqlite3.IntegrityError, "write fault"):
            self.service.acceptance.create(Principal("alice"), body, "intent")
        self.assertEqual(list(conn.iterdump()), before)
        conn.execute("DROP TRIGGER refuse_contract")
        self.call("acceptance/tasks", body, 201, key="intent")

    def test_inferred_semantic_gaps_block_creation_even_when_a_method_is_supplied(self):
        self.setup_project(project())
        ready = self.call("acceptance/preview", request())
        for text in ("导出全部未付款订单", "禁止批量导出所有订单", "导出已付款订单并支持标签打印",
                     "Export all paid orders with today's date in the filename", "导出已付款订单。还要打印标签。"):
            with self.subTest(text=text):
                preview = self.call("acceptance/preview", {
                    **request(), "requirement": text, "methodProposal": ready["methodProposal"],
                })
                self.assertEqual(preview["previewState"], "PLAN_ONLY")
                self.assertFalse(preview["canCreate"])
                self.assertTrue(preview["unresolved"])
                self.assertEqual(self.call("acceptance/tasks", creation(preview), 422)["code"], "ACCEPTANCE_GAPS")
        for table in ("tasks", "commands", "acceptance_contracts", "idempotency_keys"):
            self.assertEqual(self.count(table), 0, table)
        defaults = self.call("acceptance/preview", {**request(), "requirement": "导出订单"})
        self.assertTrue(defaults["canCreate"])
        self.assertIn("已付款", defaults["contract"]["criteria"][0]["description"])

    def test_stale_preview_and_cross_subject_are_noops(self):
        self.setup_project(project())
        preview = self.call("acceptance/preview", request())
        body = creation(preview)
        for field, value in (("requirementRef", "changed"), ("nodeId", "other"), ("harness", "claude"),
                             ("contract", {}), ("methodProposal", {}), ("goal", {})):
            with self.subTest(field=field):
                self.assertEqual(self.call("acceptance/tasks", {**body, field: value}, 409)["code"], "PREVIEW_STALE")
        self.call("acceptance/tasks", body, 409, actor="bob")
        ctx = {**request(), "contextRef": preview["contextRef"]}
        self.call("acceptance/preview", ctx, 403, actor="bob")
        self.call("acceptance/preview", {**ctx, "requirement": "编辑后"}, 409)
        self.settings["effectivePolicy"]["policyVersion"] = "changed@2"
        self.call("acceptance/tasks", body, 409)
        self.settings["effectivePolicy"]["policyVersion"] = preview["effectivePolicy"]["policyVersion"]
        self.call("nodes/N3/heartbeat", {**heartbeat(self.settings), "deviceVersion": "v2"}, method="PUT")
        self.call("acceptance/tasks", body, 409)
        self.clock.advance(310)
        self.call("nodes/N3/heartbeat", heartbeat(self.settings), method="PUT")
        self.call("acceptance/preview", ctx, 410)
        self.call("acceptance/tasks", body, 409)
        self.assertEqual(self.count("tasks") + self.count("commands"), 0)

    def test_explicit_automation_consent_is_bounded_and_confirmed(self):
        settings = project("pagination")
        settings["isolatedAutomation"] = True
        settings["effectivePolicy"].update(allowAutoRework=True, maxReworks=2, maxReverifies=1)
        self.setup_project(settings)
        base = request("pagination")
        preview = self.call("acceptance/preview", base)
        policy = preview["effectivePolicy"]
        self.assertFalse(policy["allowAutoRework"])
        self.assertEqual((policy["maxReworks"], policy["maxReverifies"]), (0, 0))
        for budget, status in (({"toolCalls": 41}, 403), ({"durationMs": False}, 400)):
            self.call("acceptance/preview", {**base, "requestedPolicy": {"budget": budget}}, status)
        small = self.call("acceptance/preview", {**base, "requestedPolicy": {"budget": {"toolCalls": 2}}})
        self.assertFalse(small["canCreate"])
        opted = {"allowAutoRework": True, "maxReworks": 1, "budget": {"toolCalls": 18}}
        consent = self.call("acceptance/preview", {**base, "requestedPolicy": opted})
        self.assertNotEqual(preview["previewDigest"], consent["previewDigest"])
        self.call("acceptance/tasks", creation(consent), 409)
        for invalid in ({"maxReworks": 3}, {"maxReverifies": True}, {"allowAutoFinal": True}):
            self.call("acceptance/preview", {**base, "requestedPolicy": invalid}, 403)
        self.call("acceptance/preview", {**base, "requestedPolicy": {"maxReworks": 1}}, 400)
        self.call("acceptance/tasks", {**creation(consent), "requestedPolicy": opted}, 201)
        frozen = json.loads(self.store.query_one("SELECT policy_json FROM acceptance_contracts")["policy_json"])
        self.assertEqual(frozen["budget"]["toolCalls"], 18)
        self.assertTrue(frozen["allowAutoRework"])
        self.assertFalse(frozen["allowAutoFinal"])
        self.assertEqual((frozen["maxReworks"], frozen["maxReverifies"]), (1, 0))

    def test_disabled_and_mandatory_projects(self):
        self.setup_project({"mode": "OFF"}, advertise=False)
        self.call("acceptance/preview", request(), 403)
        self.call("tasks", p2_request(), 201)
        self.assertNotIn("acceptanceMode", self.service.get_task("task-1"))
        self.setup_project({**project(), "mode": "REQUIRED"})
        result = self.call("tasks", {**p2_request(), "projectId": "P9"}, 409)
        self.assertEqual(result["code"], "ACCEPTANCE_CONTRACT_REQUIRED")
        self.assertEqual(self.count("tasks"), 0)

    def test_missing_parser_and_untrusted_or_out_of_budget_proposals(self):
        self.setup_project(project())
        preview = self.call("acceptance/preview", request())
        bad = deepcopy(preview["methodProposal"])
        bad["steps"][0]["actionRef"] = "run.command@1"
        trial = self.call("acceptance/preview", {**request(), "methodProposal": bad})
        self.assertFalse(trial["canCreate"])
        self.assertEqual(trial["previewState"], "PLAN_ONLY")
        self.settings["nodes"]["N3"]["availableActions"] = [
            a for a in preview["effectivePolicy"]["allowedActions"] if "parseCsv" not in a
        ]
        self.assertNotIn("file.parseCsv@1", self.service.list_nodes("P9")[0]["acceptanceCapabilities"]["availableActions"])
        gap = self.call("acceptance/preview", request())
        self.assertTrue(gap["unresolved"])
        self.call("acceptance/tasks", creation(gap), 422)
        self.setup_project(project("wheel"))
        self.settings["effectivePolicy"]["budget"]["toolCalls"] = 1
        result = self.call("acceptance/preview", request("wheel"))
        self.assertFalse(result["canCreate"])
        self.call("acceptance/tasks", creation(result), 422)
        self.assertEqual(self.count("tasks") + self.count("commands"), 0)

    def test_strict_fields_limits_and_required_scope(self):
        self.setup_project(project())
        path = "acceptance/preview"
        self.call(path, b'{"projectId":"P9","projectId":"P9"}', 400)
        self.call(path, b'{"projectId":"P9","requirement":NaN}', 400)
        self.call(path, "验".encode() * 45000, 413)
        self.call(path, {**request(), "effectivePolicy": {}}, 400)
        self.call(path, {**request(), "requestedPolicy": {"allowAutoFinal": True}}, 403)
        self.call(path, {**request(), "criteria": []}, 400)
        criterion = example()["contract"]["criteria"][0]
        self.call(path, {**request(), "criteria": [criterion, criterion]}, 400)
        other = {**criterion, "id": "more"}
        self.assertEqual(self.call(path, {**request(), "criteria": [criterion, other]}, 400)["code"], "DUPLICATE_CHECK")
        self.call(path, {**request(), "criteria": [{**criterion, "source": "PROJECT_POLICY"}]}, 403)
        self.call(path, {**request(), "goal": example()["goal"]}, 403)
        policy = {**criterion, "source": "PROJECT_POLICY", "sourceRef": "org@1"}
        self.settings["mandatoryCriteria"] = [policy]
        self.call(path, {**request(), "criteria": [criterion]}, 400)
        self.assertEqual(self.count("commands"), 0)

    def test_legacy_routes_cannot_change_accepted_contract_or_bypass_verification(self):
        self.setup_project(project())
        task = self.call("acceptance/tasks", creation(self.call("acceptance/preview", request())), 201)
        tid = task["taskId"]
        run, rev = hold_for_decision(self.service, SimpleNamespace(task_id=tid, command_id="cmd-1"))
        with self.assertRaisesRegex(Conflict, "验收"):
            self.service.revise_goal(tid, expected_task_rev=int(rev), parent_goal_version="1",
                                     goal=p2_request()["goal"], reason="rewrite", actor="alice", idempotency_key="g")
        with self.assertRaisesRegex(Conflict, "验收"):
            self.service.submit_bundle(run, workspace_rev="W1", goal_version="1", plan_ref="S1",
                                       bundle_ref="B1", assertion_results=[assertion_result("AC01")],
                                       artifact_ref="F", idempotency_key="bundle")
        with self.assertRaisesRegex(Conflict, "验收"):
            self.service.open_approval(run_id=run, kind="FINAL", decision_ref="D", expected_task_rev=int(rev),
                                       bound_facts=final_bound_facts(run), choices=["ACCEPT", "RETURN"],
                                       expires_at="2026-12-22T09:15:00Z", idempotency_key="final")
        approval = self.service.open_approval(
            run_id=run, kind="CORRECTION", decision_ref="D", expected_task_rev=int(rev),
            bound_facts=correction_bound_facts(run, expires_at="2026-12-22T09:15:00Z"),
            choices=["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
            expires_at="2026-12-22T09:15:00Z", idempotency_key="correct",
        )
        with self.assertRaisesRegex(Conflict, "验收"):
            self.service.decide_approval(approval_id=approval["approvalId"], choice="CORRECT", actor="bob",
                                         expected_task_rev=5, expected_approval_rev=1,
                                         bound_digest=approval["boundDigest"], idempotency_key="decision")
        self.assertEqual(self.count("evidence_bundles"), 0)
        self.assertEqual(self.count("approval_decisions"), 0)
        self.store.conn.execute("UPDATE tasks SET goal_version='2' WHERE task_id=?", (tid,))
        with self.assertLogs(level="ERROR"), self.assertRaisesRegex(Conflict, "缺失"):
            self.service.get_task(tid)

    def test_readonly_roundtrip_poll_deduplication_and_conflicting_scope(self):
        self.setup_project(project(explore=True), advertise=False)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "docs/design.md").write_text("订单导出范围为全部筛选结果。")
            (root / "docs/help.md").write_text("导出当前页。")
            explorer = ProjectExplorer(root=root, project_id="P9", version="docs@1", allowed_paths=["docs"],
                                       capabilities=self.settings["effectivePolicy"]["allowedActions"])
            local = LocalNodeStore()
            self.addCleanup(local.close)
            explorer.explore = Mock(wraps=explorer.explore)
            runtime = NodeRuntime(node_id="N3", capability_ref="K1", coordinator=self.service, project_id="P9",
                                  harness_name="codex", store=local, project_explorer=explorer)
            runtime.heartbeat()
            for text, expected in (("导出订单", "NEEDS_INPUT"), (request()["requirement"], "READY")):
                intent = {**request(), "requirement": text}
                first = self.call("acceptance/preview", intent)
                self.assertEqual(first["previewState"], "EXPLORING")
                intent["contextRef"] = first["contextRef"]
                self.assertEqual(self.call("acceptance/preview", intent), first)
                self.assertIn("explorationRequest", runtime.heartbeat())
                self.assertNotIn("explorationRequest", runtime.heartbeat())
                result = self.call("acceptance/preview", intent)
                self.assertEqual(result["previewState"], expected, result)
                self.assertTrue(result["conflicts"])
                self.assertTrue(result["sources"])
                self.assertEqual(self.call("acceptance/preview", intent), result)
            self.assertEqual(explorer.explore.call_count, 2)
            self.assertEqual(self.count("commands"), 0)


class MigrationTests(unittest.TestCase):
    def test_upgrade_copy_restore_old_data_and_foreign_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = SqliteStore(base / "020.sqlite", initialize=False)
            migrations = Path(__file__).resolve().parents[1] / "migrations"
            for path in sorted(migrations.glob("*.sql")):
                version = int(path.name.split("_")[0])
                if version > 20:
                    break
                source.conn.executescript(path.read_text())
                source.conn.execute("INSERT OR IGNORE INTO schema_migrations VALUES (?, 'old')", (version,))
            original = create_task(TaskService(source, clock=FakeClock()))
            before = list(source.conn.iterdump())
            for name in ("upgrade", "recovery"):
                with sqlite3.connect(base / name) as copy:
                    source.conn.backup(copy)
                copy.close()
            source.close()
            updated = SqliteStore(base / "upgrade")
            updated.initialize()
            self.addCleanup(updated.close)
            self.assertEqual(updated.query_one("SELECT MAX(version) v FROM schema_migrations")["v"], 29)
            self.assertFalse(updated.query_all("PRAGMA foreign_key_check"))
            service = TaskService(updated, clock=FakeClock())
            self.assertEqual(service.get_task(original.task_id)["phase"], "QUEUED")
            hold_for_decision(service, original)
            self.assertEqual(service.get_task(original.task_id)["phase"], "HOLDING")
            with sqlite3.connect(base / "recovery") as rollback:
                self.assertEqual(list(rollback.iterdump()), before)
                self.assertEqual(rollback.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            rollback.close()
