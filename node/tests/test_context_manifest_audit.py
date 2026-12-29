"""Central ContextManifest audit publication tests (E3 / Q6).

A managed turn builds a deterministic ContextManifest locally and publishes it
to the coordinator audit registry before any harness execution. Audit failure
is fail-closed: the turn is rejected and the harness is never invoked.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from node.adapters.sync import CoordinatorHttpClient
from node.adapters.sync.http import CoordinatorHttpError
from node.core.application.context import (
    ContextPolicy,
    manifest_digest,
)
from node.core.application.runtime import (
    NodeRuntime,
    _validate_context_manifest_audit_response,
    context_manifest_idempotency_key,
)
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.storage.sqlite.store import LocalNodeStore
from node.workspace import LocalWorkspaceManager
from node.tests.test_node_runtime import ServiceCoordinator
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)

NODE_TOKEN = "audit-node-token-123"


class RecordingCoordinatorApp:
    """Delegate to the real CoordinatorApp while recording request headers."""

    def __init__(self, app: CoordinatorApp):
        self.app = app
        self.requests: list[dict] = []

    def handle(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        body: bytes = b"",
    ) -> tuple[int, dict]:
        normalized = {
            str(key).lower(): str(value) for key, value in headers.items()
        }
        self.requests.append(
            {
                "method": method,
                "path": path.split("?", 1)[0],
                "headers": normalized,
            }
        )
        return self.app.handle(method, path, headers, body)


class AuditFakeHarness:
    """Harness that records how many audit rows exist when it is invoked."""

    def __init__(self, service):
        self.service = service
        self.calls: list[str] = []
        self.prompts: list[str | None] = []
        self.audit_rows_at_execution: list[int] = []

    def guard_profile(self):
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=True,
            supported=True,
            native_policy="audit test fake",
        )

    def execute(self, *, command, claim, workspace, prompt=None):
        self.calls.append(str(command.get("kind") or ""))
        self.prompts.append(prompt)
        self.audit_rows_at_execution.append(
            len(
                self.service.list_context_manifests(
                    str(claim.get("taskId") or "")
                )["items"]
            )
        )
        return HarnessResult(
            status="APPLIED",
            native_ref=f"audit-turn-{len(self.calls)}",
            observed_at="2026-12-22T09:00:00Z",
        )


class AuditOverrideCoordinator:
    """Delegate to an inner coordinator and override only E3 publication."""

    def __init__(
        self,
        inner,
        *,
        error: Exception | None = None,
        mutate=None,
        store_client=None,
    ):
        self.inner = inner
        self.error = error
        self.mutate = mutate
        self.store_client = store_client

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def store_context_manifest(
        self,
        run_id,
        *,
        manifest,
        command_id=None,
        idempotency_key,
    ):
        if self.error is not None:
            raise self.error
        if self.mutate is not None:
            manifest = self.mutate(manifest)
        target = self.store_client or self.inner
        return target.store_context_manifest(
            run_id,
            manifest=manifest,
            command_id=command_id,
            idempotency_key=idempotency_key,
        )


class StubStoreClient:
    def __init__(self, response):
        self.response = response
        self.calls: list[dict] = []

    def store_context_manifest(
        self,
        run_id,
        *,
        manifest,
        command_id=None,
        idempotency_key,
    ):
        self.calls.append(
            {
                "runId": run_id,
                "manifest": manifest,
                "commandId": command_id,
                "idempotencyKey": idempotency_key,
            }
        )
        return self.response


class ContextManifestAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        for relative, content in {
            "web/index.html": "baseline page",
            "platform_app.py": "app baseline",
            "ac/timeline_query.py": "query baseline",
            "ac/store.py": "store baseline",
            "ac/engine.py": "engine baseline",
            "notes.txt": "notes baseline",
        }.items():
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self.store, self.service, self.clock = make_service()
        self.addCleanup(self.store.close)
        self.coordinator_app = RecordingCoordinatorApp(
            CoordinatorApp(self.service, node_token=NODE_TOKEN)
        )
        self.base_url = self._start_server(self.coordinator_app)
        self.user = CoordinatorHttpClient(self.base_url)
        self.node = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
            node_token=NODE_TOKEN,
        )
        self.local = LocalNodeStore(":memory:")
        self.addCleanup(self.local.close)
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.specs = [
            AssertionSpec("AC01", "file_exists", path="web/index.html"),
        ]

    def _start_server(self, app) -> str:
        server = create_server(app, host="127.0.0.1", port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05),
            daemon=True,
        ).start()
        host, port = server.server_address[:2]
        return f"http://{host}:{port}"

    @contextlib.contextmanager
    def clean_token_env(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AC_NODE_TOKEN", None)
            yield

    def _create_task(self):
        return create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )

    def _runtime(
        self,
        *,
        coordinator=None,
        harness=None,
        context_policy=None,
    ):
        return NodeRuntime(
            node_id="N3",
            capability_ref="K1",
            coordinator=coordinator or self.node,
            store=self.local,
            workspace_manager=self.manager,
            workspace_source=str(self.repo),
            harness=harness or AuditFakeHarness(self.service),
            clock=self.clock.now,
            project_id="P9",
            harness_name="codex",
            plan_ref="S1",
            assertion_specs=list(self.specs),
            context_policy=context_policy,
        )

    def _events(self, event_type: str) -> list[dict]:
        return [
            event
            for event in self.local.events()
            if event["eventType"] == event_type
        ]

    def _manifests(self, task_id: str = "task-1") -> list[dict]:
        return self.service.list_context_manifests(task_id)["items"]

    def _prepare_correct(self, runtime: NodeRuntime) -> dict:
        self.service.hold_task("task-1", expected_rev=3)
        approval = runtime.request_approval(
            expected_task_rev=4,
            goal_version="1",
            plan_ref="S1",
            decision_ref="D1",
            original_action_digest="sha256:call-X1",
            replacement_plan_digest="sha256:kfix",
            expires_at="2026-12-22T09:15:00Z",
            idempotency_key="audit-approval-open",
        )
        self.service.decide_approval(
            approval_id=approval["approvalId"],
            choice="CORRECT",
            expected_task_rev=5,
            expected_approval_rev=1,
            bound_digest=approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="audit-decision-correct",
        )
        return approval

    # ------------------------------------------------------------------
    # success / replay / Q6
    # ------------------------------------------------------------------
    def test_managed_turn_publishes_manifest_before_harness_and_q6_lists_it(
        self,
    ) -> None:
        created = self._create_task()
        harness = AuditFakeHarness(self.service)
        runtime = self._runtime(harness=harness)
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], ["cmd-1"])
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(harness.audit_rows_at_execution, [1])
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "RUNNING")

        recorded = self._events("ContextManifestRecorded")
        published_events = self._events("ContextManifestPublished")
        self.assertEqual(len(recorded), 1)
        self.assertEqual(len(published_events), 1)
        manifest = recorded[0]["payload"]["manifest"]
        local_digest = recorded[0]["payload"]["manifestDigest"]
        self.assertEqual(local_digest, manifest_digest(manifest))
        event_payload = published_events[0]["payload"]
        self.assertEqual(event_payload["runId"], "run-1")
        self.assertEqual(event_payload["commandId"], "cmd-1")
        self.assertEqual(event_payload["manifestDigest"], local_digest)
        self.assertEqual(event_payload["p0Digest"], manifest["p0Digest"])
        expected_key = context_manifest_idempotency_key(
            "run-1",
            "cmd-1",
            local_digest,
        )
        self.assertEqual(event_payload["idempotencyKey"], expected_key)
        self.assertEqual(
            event_payload["coordinatorManifestDigest"],
            local_digest,
        )
        event_types = [
            event["eventType"] for event in self.local.events()
        ]
        self.assertLess(
            event_types.index("ContextManifestPublished"),
            event_types.index("ExecutionGuardPassed"),
        )
        self.assertLess(
            event_types.index("ContextManifestPublished"),
            event_types.index("CommandExecuted"),
        )

        items = self._manifests()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["runId"], "run-1")
        self.assertEqual(item["taskId"], "task-1")
        self.assertEqual(item["commandId"], "cmd-1")
        self.assertEqual(item["goalVersion"], "1")
        self.assertEqual(item["p0Digest"], manifest["p0Digest"])
        self.assertEqual(item["manifestDigest"], local_digest)
        self.assertEqual(item["manifest"], manifest)
        self.assertEqual(
            item["manifestDigest"],
            manifest_digest(item["manifest"]),
        )
        self.assertEqual(item["createdAt"], "2026-12-22T09:00:00Z")
        self.assertEqual(item["manifest"]["createdAt"], "2026-12-22T09:00:00Z")
        self.assertEqual(event_payload["manifestId"], item["manifestId"])
        self.assertEqual(event_payload["createdAt"], item["createdAt"])

        # Q6 works for both the user-style client and the node client.
        self.assertEqual(
            [
                entry["manifestId"]
                for entry in self.user.list_context_manifests("task-1")[
                    "items"
                ]
            ],
            [item["manifestId"]],
        )
        self.assertEqual(
            [
                entry["manifestId"]
                for entry in self.node.list_context_manifests("task-1")[
                    "items"
                ]
            ],
            [item["manifestId"]],
        )
        self.assertEqual(
            self.node.list_context_manifests(
                "task-1",
                run_id="run-1",
            )["items"][0]["manifestId"],
            item["manifestId"],
        )
        self.assertEqual(
            self.node.list_context_manifests(
                "task-1",
                run_id="run-other",
            )["items"],
            [],
        )

        posts = [
            request
            for request in self.coordinator_app.requests
            if request["method"] == "POST"
            and request["path"] == "/v1/runs/run-1/context-manifests"
        ]
        self.assertEqual(len(posts), 1)
        self.assertEqual(
            posts[0]["headers"].get("x-node-token"),
            NODE_TOKEN,
        )
        self.assertEqual(
            posts[0]["headers"].get("idempotency-key"),
            expected_key,
        )
        q6_node = [
            request
            for request in self.coordinator_app.requests
            if request["method"] == "GET"
            and request["path"] == "/v1/tasks/task-1/context-manifests"
            and request["headers"].get("x-node-id") == "N3"
        ]
        q6_user = [
            request
            for request in self.coordinator_app.requests
            if request["method"] == "GET"
            and request["path"] == "/v1/tasks/task-1/context-manifests"
            and "x-node-id" not in request["headers"]
        ]
        self.assertTrue(q6_node)
        self.assertTrue(q6_user)
        for request in q6_node:
            self.assertEqual(
                request["headers"].get("x-node-token"),
                NODE_TOKEN,
            )
        for request in q6_user:
            self.assertNotIn("x-node-token", request["headers"])

    def test_service_coordinator_adapter_publishes_manifest_locally(self) -> None:
        created = self._create_task()
        harness = AuditFakeHarness(self.service)
        runtime = self._runtime(
            coordinator=ServiceCoordinator(self.service),
            harness=harness,
        )
        summary = runtime.tick()
        self.assertEqual(summary["executed"], ["cmd-1"])
        self.assertEqual(harness.calls, ["START_RUN"])
        self.assertEqual(self.service.get_task(created.task_id)["phase"], "RUNNING")
        items = self._manifests()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["commandId"], "cmd-1")
        self.assertEqual(len(self._events("ContextManifestPublished")), 1)
        self.assertEqual(self._events("ContextManifestPublishFailed"), [])

    def test_publish_replay_is_idempotent_and_digest_ignores_created_at(
        self,
    ) -> None:
        self._create_task()
        runtime = self._runtime()
        runtime.tick()
        published = self._events("ContextManifestPublished")[0]["payload"]
        item = self._manifests()[0]
        key = published["idempotencyKey"]
        manifest = item["manifest"]

        rebuilt = dict(manifest)
        rebuilt["createdAt"] = "2026-12-22T09:05:00Z"
        self.assertEqual(manifest_digest(rebuilt), manifest_digest(manifest))
        self.assertEqual(
            context_manifest_idempotency_key(
                "run-1",
                "cmd-1",
                manifest_digest(rebuilt),
            ),
            key,
        )
        replay = self.node.store_context_manifest(
            "run-1",
            manifest=rebuilt,
            command_id="cmd-1",
            idempotency_key=key,
        )
        self.assertEqual(replay["manifestId"], item["manifestId"])
        self.assertEqual(replay["createdAt"], item["createdAt"])
        self.assertEqual(replay["manifestDigest"], item["manifestDigest"])
        self.assertEqual(len(self._manifests()), 1)
        self.assertEqual(
            self._manifests()[0]["manifest"]["createdAt"],
            "2026-12-22T09:00:00Z",
        )

        # Same semantic manifest under a new key creates a separate audit row.
        second = self.node.store_context_manifest(
            "run-1",
            manifest=rebuilt,
            command_id="cmd-1",
            idempotency_key=key + ":second",
        )
        self.assertNotEqual(second["manifestId"], item["manifestId"])
        self.assertEqual(second["manifestDigest"], item["manifestDigest"])
        items = self._manifests()
        self.assertEqual(len(items), 2)
        self.assertEqual(
            [entry["manifestId"] for entry in items],
            [item["manifestId"], second["manifestId"]],
        )
        page = self.node.list_context_manifests("task-1", limit=1)
        self.assertEqual(len(page["items"]), 1)
        self.assertTrue(page["hasMore"])
        self.assertEqual(page["items"][0]["manifestId"], item["manifestId"])
        page2 = self.node.list_context_manifests(
            "task-1",
            after_cursor=page["nextCursor"],
            limit=1,
        )
        self.assertEqual(
            [entry["manifestId"] for entry in page2["items"]],
            [second["manifestId"]],
        )
        self.assertFalse(page2["hasMore"])

        # Same key + different semantic payload -> KEY_REUSED, no new row.
        conflicting = dict(rebuilt)
        conflicting["p0Digest"] = "sha256:" + "0" * 64
        with self.assertRaises(CoordinatorHttpError) as caught:
            self.node.store_context_manifest(
                "run-1",
                manifest=conflicting,
                command_id="cmd-1",
                idempotency_key=key,
            )
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "KEY_REUSED")
        self.assertEqual(len(self._manifests()), 2)

    # ------------------------------------------------------------------
    # coordinator validation / token protection
    # ------------------------------------------------------------------
    def test_store_context_manifest_validates_p0_goal_and_run(self) -> None:
        self._create_task()
        runtime = self._runtime()
        runtime.tick()
        item = self._manifests()[0]
        manifest = item["manifest"]
        self.assertEqual(len(self._manifests()), 1)

        def invalid(manifest_copy, expected_status, expected_code):
            with self.assertRaises(CoordinatorHttpError) as caught:
                self.node.store_context_manifest(
                    "run-1",
                    manifest=manifest_copy,
                    command_id="cmd-1",
                    idempotency_key=f"invalid-{expected_status}-{expected_code}",
                )
            self.assertEqual(caught.exception.status, expected_status)
            self.assertEqual(caught.exception.code, expected_code)

        empty_p0 = dict(manifest)
        empty_p0["p0Digest"] = ""
        invalid(empty_p0, 400, "INVALID_REQUEST")

        missing_p0 = dict(manifest)
        missing_p0.pop("p0Digest")
        invalid(missing_p0, 400, "INVALID_REQUEST")

        empty_included = dict(manifest)
        empty_included["includedEvidence"] = []
        invalid(empty_included, 400, "INVALID_REQUEST")

        bad_renderer = dict(manifest)
        bad_renderer.pop("renderer")
        invalid(bad_renderer, 400, "INVALID_REQUEST")

        unknown_prop = dict(manifest)
        unknown_prop["extra"] = True
        invalid(unknown_prop, 400, "INVALID_REQUEST")

        mismatched_goal = dict(manifest)
        mismatched_goal["goalVersion"] = "999"
        invalid(mismatched_goal, 409, "GOAL_VERSION_CONFLICT")

        with self.assertRaises(CoordinatorHttpError) as caught:
            self.node.store_context_manifest(
                "run-404",
                manifest=manifest,
                command_id="cmd-1",
                idempotency_key="invalid-unknown-run",
            )
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, "NOT_FOUND")
        self.assertEqual(len(self._manifests()), 1)

    def test_store_context_manifest_requires_valid_node_token(self) -> None:
        self._create_task()
        runtime = self._runtime()
        runtime.tick()
        manifest = self._manifests()[0]["manifest"]
        self.assertEqual(len(self._manifests()), 1)

        with self.clean_token_env():
            missing = CoordinatorHttpClient(
                self.base_url,
                node_id="N3",
            )
            with self.assertRaises(CoordinatorHttpError) as caught:
                missing.store_context_manifest(
                    "run-1",
                    manifest=manifest,
                    command_id="cmd-1",
                    idempotency_key="missing-token-audit",
                )
            self.assertEqual(caught.exception.status, 401)
            self.assertEqual(caught.exception.code, "NODE_UNAUTHENTICATED")
            wrong = CoordinatorHttpClient(
                self.base_url,
                node_id="N3",
                node_token="wrong-token",
            )
            with self.assertRaises(CoordinatorHttpError) as caught:
                wrong.store_context_manifest(
                    "run-1",
                    manifest=manifest,
                    command_id="cmd-1",
                    idempotency_key="wrong-token-audit",
                )
            self.assertEqual(caught.exception.status, 403)
            self.assertEqual(caught.exception.code, "NODE_FORBIDDEN")
        self.assertEqual(len(self._manifests()), 1)

    # ------------------------------------------------------------------
    # fail-closed behavior
    # ------------------------------------------------------------------
    def _assert_failed_turn(self, *, harness, summary):
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], [])
        self.assertEqual(harness.calls, [])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-1")
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertEqual(self._manifests(), [])
        self.assertEqual(self._events("ContextManifestPublished"), [])
        failed = self._events("ContextManifestPublishFailed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(self._events("ExecutionGuardPassed"), [])
        return failed[0]["payload"], _receipt_reason(command)

    def test_audit_unavailable_fails_closed_without_harness_invocation(self) -> None:
        created = self._create_task()
        harness = AuditFakeHarness(self.service)
        coordinator = AuditOverrideCoordinator(
            self.node,
            error=CoordinatorHttpError(
                503,
                code="UNAVAILABLE",
                message="audit registry unavailable",
            ),
        )
        runtime = self._runtime(coordinator=coordinator, harness=harness)
        summary = runtime.tick()
        payload, reason = self._assert_failed_turn(
            harness=harness,
            summary=summary,
        )
        self.assertIn("context manifest audit publish failed", reason)
        self.assertIn("audit registry unavailable", reason)
        self.assertEqual(payload["status"], 503)
        self.assertEqual(payload["code"], "UNAVAILABLE")
        self.assertEqual(payload["manifestDigest"], manifest_digest(
            self._events("ContextManifestRecorded")[0]["payload"]["manifest"]
        ))
        self.assertEqual(len(self._events("ContextManifestRecorded")), 1)
        self.assertEqual(self._events("ExecutionGuardRejected"), [])
        self.assertTrue(Path(payload["manifestEvidencePath"]).is_file())
        self.assertTrue(Path(payload["evidencePath"]).is_file())
        audit_evidence = json.loads(
            Path(payload["evidencePath"]).read_text(encoding="utf-8")
        )
        self.assertEqual(audit_evidence["error"], payload["error"])
        self.assertEqual(audit_evidence["idempotencyKey"], payload["idempotencyKey"])
        self.assertEqual(self.service.get_task(created.task_id)["phase"], "BLOCKED")

    def test_coordinator_invalid_p0_rejection_fails_closed(self) -> None:
        self._create_task()
        harness = AuditFakeHarness(self.service)
        coordinator = AuditOverrideCoordinator(
            self.node,
            mutate=lambda manifest: {**manifest, "p0Digest": ""},
        )
        runtime = self._runtime(coordinator=coordinator, harness=harness)
        summary = runtime.tick()
        payload, reason = self._assert_failed_turn(
            harness=harness,
            summary=summary,
        )
        self.assertIn("context manifest audit publish failed", reason)
        self.assertEqual(payload["status"], 400)
        self.assertEqual(payload["code"], "INVALID_REQUEST")
        self.assertEqual(self._events("ExecutionGuardRejected"), [])

    def test_token_protected_audit_failure_fails_closed(self) -> None:
        self._create_task()
        harness = AuditFakeHarness(self.service)
        wrong_store = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
            node_token="wrong-token",
        )
        coordinator = AuditOverrideCoordinator(
            self.node,
            store_client=wrong_store,
        )
        runtime = self._runtime(coordinator=coordinator, harness=harness)
        summary = runtime.tick()
        payload, reason = self._assert_failed_turn(
            harness=harness,
            summary=summary,
        )
        self.assertIn("context manifest audit publish failed", reason)
        self.assertEqual(payload["status"], 403)
        self.assertEqual(payload["code"], "NODE_FORBIDDEN")

    def test_malformed_audit_response_fails_closed(self) -> None:
        self._create_task()
        harness = AuditFakeHarness(self.service)
        stub = StubStoreClient({"ok": True})
        coordinator = AuditOverrideCoordinator(
            self.node,
            store_client=stub,
        )
        runtime = self._runtime(coordinator=coordinator, harness=harness)
        summary = runtime.tick()
        payload, reason = self._assert_failed_turn(
            harness=harness,
            summary=summary,
        )
        self.assertEqual(len(stub.calls), 1)
        self.assertIn("missing manifestId", payload["error"])
        self.assertIn("context manifest audit publish failed", reason)

    def test_audit_response_validation_rejects_mismatches(self) -> None:
        digest = "sha256:" + "a" * 64
        valid = {
            "manifestId": "manifest-1",
            "runId": "run-1",
            "commandId": "cmd-1",
            "manifestDigest": digest,
        }
        self.assertEqual(
            _validate_context_manifest_audit_response(
                valid,
                run_id="run-1",
                command_id="cmd-1",
                digest=digest,
            ),
            valid,
        )
        for bad, expected_message in (
            (None, "must be an object"),
            ({}, "missing manifestId"),
            ({"manifestId": ""}, "missing manifestId"),
            (
                {"manifestId": "m1", "manifestDigest": "sha256:other"},
                "manifestDigest does not match",
            ),
            (
                {"manifestId": "m1", "runId": "run-other"},
                "runId does not match",
            ),
            (
                {"manifestId": "m1", "commandId": "cmd-other"},
                "commandId does not match",
            ),
            (
                {"manifestId": "m1", "taskId": "task-other"},
                "taskId does not match",
            ),
            (
                {"manifestId": "m1", "p0Digest": "sha256:other"},
                "p0Digest does not match",
            ),
            (
                {"manifestId": "m1", "goalVersion": "999"},
                "goalVersion does not match",
            ),
        ):
            with self.subTest(response=bad):
                with self.assertRaises(ValueError) as caught:
                    _validate_context_manifest_audit_response(
                        bad,
                        run_id="run-1",
                        command_id="cmd-1",
                        digest=digest,
                        task_id="task-1",
                        p0_digest="sha256:" + "b" * 64,
                        goal_version="1",
                    )
                self.assertIn(expected_message, str(caught.exception))

    def test_p0_budget_block_does_not_publish_or_invoke_harness(self) -> None:
        self._create_task()
        harness = AuditFakeHarness(self.service)
        runtime = self._runtime(
            harness=harness,
            context_policy=ContextPolicy(budget_tokens=30),
        )
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], [])
        self.assertEqual(harness.calls, [])
        self.assertEqual(self.service.get_task("task-1")["phase"], "BLOCKED")
        self.assertEqual(self.service.get_command("cmd-1")["status"], "REJECTED")
        self.assertEqual(len(self._events("ContextManifestBlocked")), 1)
        self.assertEqual(self._events("ContextManifestRecorded"), [])
        self.assertEqual(self._events("ContextManifestPublished"), [])
        self.assertEqual(self._events("ContextManifestPublishFailed"), [])
        self.assertEqual(self._manifests(), [])

    def test_guard_rejection_after_publish_never_reports_applied(self) -> None:
        class NoProfileHarness(AuditFakeHarness):
            def guard_profile(self):
                return HarnessGuardProfile(
                    harness="codex",
                    write_mode="workspace-write",
                    write_capable=True,
                    supported=False,
                    reason="test harness cannot prove write enforcement",
                )

        self._create_task()
        harness = NoProfileHarness(self.service)
        runtime = self._runtime(harness=harness)
        summary = runtime.tick()
        self.assertEqual(summary["claimed"], ["cmd-1"])
        self.assertEqual(summary["executed"], [])
        self.assertEqual(harness.calls, [])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "BLOCKED")
        self.assertEqual(self.service.get_command("cmd-1")["status"], "REJECTED")
        self.assertEqual(len(self._events("ContextManifestPublished")), 1)
        self.assertEqual(len(self._events("ExecutionGuardRejected")), 1)
        self.assertEqual(len(self._manifests()), 1)

    # ------------------------------------------------------------------
    # multiple managed turns and approval-bound failure
    # ------------------------------------------------------------------
    def test_each_managed_turn_publishes_a_manifest(self) -> None:
        created = self._create_task()
        harness = AuditFakeHarness(self.service)
        runtime = self._runtime(harness=harness)
        runtime.tick()
        self._prepare_correct(runtime)
        second = runtime.tick()
        self.assertEqual(second["claimed"], ["cmd-2"])
        self.assertEqual(second["executed"], ["cmd-2"])
        self.assertEqual(harness.calls, ["START_RUN", "CORRECT"])
        self.assertEqual(harness.audit_rows_at_execution, [1, 2])
        self.assertEqual(self.service.get_task(created.task_id)["phase"], "RUNNING")
        items = self._manifests()
        self.assertEqual(
            [item["commandId"] for item in items],
            ["cmd-1", "cmd-2"],
        )
        self.assertEqual(len({item["manifestId"] for item in items}), 2)
        self.assertEqual(len({item["manifestDigest"] for item in items}), 2)
        published = self._events("ContextManifestPublished")
        self.assertEqual(
            [event["payload"]["commandId"] for event in published],
            ["cmd-1", "cmd-2"],
        )
        self.assertEqual(
            [event["payload"]["manifestId"] for event in published],
            [item["manifestId"] for item in items],
        )
        for event in published:
            self.assertEqual(
                event["payload"]["idempotencyKey"],
                context_manifest_idempotency_key(
                    "run-1",
                    event["payload"]["commandId"],
                    event["payload"]["manifestDigest"],
                ),
            )

    def test_correct_turn_audit_failure_blocks_after_approval_consumption(
        self,
    ) -> None:
        created = self._create_task()
        harness = AuditFakeHarness(self.service)
        runtime = self._runtime(harness=harness)
        runtime.tick()
        approval = self._prepare_correct(runtime)
        runtime.coordinator = AuditOverrideCoordinator(
            self.node,
            error=CoordinatorHttpError(
                503,
                code="UNAVAILABLE",
                message="audit registry unavailable",
            ),
        )
        second = runtime.tick()
        self.assertEqual(second["claimed"], ["cmd-2"])
        self.assertEqual(second["executed"], [])
        self.assertEqual(harness.calls, ["START_RUN"])
        task = self.service.get_task(created.task_id)
        self.assertEqual(task["phase"], "BLOCKED")
        command = self.service.get_command("cmd-2")
        self.assertEqual(command["status"], "REJECTED")
        self.assertNotEqual(command["status"], "APPLIED")
        self.assertIn(
            "context manifest audit publish failed",
            command["nativeReceipt"]["reason"],
        )
        row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = 'cmd-2'"
        )
        self.assertEqual(row["approval_id"], approval["approvalId"])
        self.assertIsNotNone(row["consumption_id"])
        self.assertEqual(len(self._events("ContextManifestRecorded")), 2)
        self.assertEqual(len(self._events("ContextManifestPublishFailed")), 1)
        self.assertEqual(len(self._manifests()), 1)
        self.assertFalse(
            self.manager.snapshot(self._workspace())["quarantined"]
        )

    def _workspace(self):
        lease = self.local.get_current_lease()
        workspace = self.local.get_workspace(lease["runId"])
        self.assertIsNotNone(workspace)
        return workspace

    # ------------------------------------------------------------------
    # token-less dev path
    # ------------------------------------------------------------------
    def test_tokenless_dev_coordinator_publishes_without_token(self) -> None:
        dev_store, dev_service, dev_clock = make_service()
        self.addCleanup(dev_store.close)
        dev_app = RecordingCoordinatorApp(
            CoordinatorApp(dev_service, node_token="")
        )
        dev_url = self._start_server(dev_app)
        with self.clean_token_env():
            dev_user = CoordinatorHttpClient(dev_url)
            dev_node = CoordinatorHttpClient(dev_url, node_id="N3")
            created = create_task(
                dev_service,
                goal=goal_with_acceptance_refs("AC01"),
            )
            harness = AuditFakeHarness(dev_service)
            runtime = NodeRuntime(
                node_id="N3",
                capability_ref="K1",
                coordinator=dev_node,
                store=self.local,
                workspace_manager=self.manager,
                workspace_source=str(self.repo),
                harness=harness,
                clock=dev_clock.now,
                project_id="P9",
                harness_name="codex",
                plan_ref="S1",
                assertion_specs=list(self.specs),
            )
            summary = runtime.tick()
            self.assertEqual(summary["executed"], ["cmd-1"])
            self.assertEqual(harness.calls, ["START_RUN"])
            self.assertEqual(
                dev_service.get_task(created.task_id)["phase"],
                "RUNNING",
            )
            items = dev_service.list_context_manifests("task-1")["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(
                [
                    entry["manifestId"]
                    for entry in dev_user.list_context_manifests("task-1")[
                        "items"
                    ]
                ],
                [items[0]["manifestId"]],
            )
        for request in dev_app.requests:
            self.assertNotIn("x-node-token", request["headers"])


def _receipt_reason(command: dict) -> str:
    receipt = command.get("nativeReceipt") or {}
    return str(receipt.get("reason") or "")


if __name__ == "__main__":
    unittest.main()
