import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

from node.adapters.sync import CoordinatorHttpClient
from node.adapters.sync.http import CoordinatorHttpError
from node.core.application.context import ContextPolicy
from node.core.application.verifier import AssertionSpec
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.output_export import verify_output_directory
from node.runner.acceptance import acceptance_catalog_for_specs
from node.runner.outputs import flush_one, flush_source_apply
from node.runner import (
    NodeRunner,
    _build_harness,
    _resolve_runner_options,
    build_instruction_provider,
    build_parser,
    main as runner_main,
)
from node.storage.sqlite.store import LocalNodeStore
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)


class FakeHarness:
    def __init__(self, *, write_capable=True):
        self.kinds = []
        self.prompts = []
        self.write_capable = write_capable

    def guard_profile(self):
        return HarnessGuardProfile(
            harness="codex",
            write_mode="workspace-write",
            write_capable=self.write_capable,
            supported=True,
            native_policy="test fake",
        )

    def execute(self, *, command, claim, workspace, prompt=None):
        kind = command.get("kind")
        self.kinds.append(kind)
        self.prompts.append(prompt)
        if kind == "START_RUN" and getattr(self, "edit_index", False):
            (Path(workspace.working_copy) / "web/index.html").write_text("updated", encoding="utf-8")
        if kind == "CANCEL_RUN":
            return HarnessResult(
                status="UNKNOWN",
                reason="cancel requires a concurrent turn controller",
                observed_at="2026-12-22T09:00:00Z",
            )
        return HarnessResult(
            status="APPLIED",
            native_ref=f"turn-{len(self.kinds)}",
            observed_at="2026-12-22T09:00:00Z",
        )


class InstructionProviderTests(unittest.TestCase):
    def test_prompt_includes_instruction_and_goal_scope(self):
        class Coordinator:
            def get_task(self, task_id):
                return {
                    "taskId": task_id,
                    "goal": {
                        "instructionRef": "Create web/index.html",
                        "allow": [{"objectRef": "path:web/index.html"}],
                        "deny": [{"objectRef": "path:ac/store.py"}],
                        "acceptanceRefs": ["AC01"],
                    },
                }

        provider = build_instruction_provider(Coordinator())
        prompt = provider(
            {"kind": "START_RUN"},
            {"taskId": "task-1"},
            None,
        )
        self.assertIn("Create web/index.html", prompt)
        self.assertIn("path:web/index.html", prompt)
        self.assertIn("path:ac/store.py", prompt)
        self.assertIn("AC01", prompt)


class HeartbeatCoordinator:
    def __init__(self):
        self.calls = 0

    def heartbeat(self, *args, **kwargs):
        self.calls += 1
        return {"leaseRenewal": {"renewed": False}}


class RunnerArgTests(unittest.TestCase):
    def test_project_id_and_explicit_harness_arguments(self):
        args = build_parser().parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--harness",
                "codex",
            ]
        )
        self.assertIsNone(args.project_id)
        self.assertEqual(_resolve_runner_options(args, None)["project_id"], "P9")
        self.assertEqual(args.harness, "codex")
        custom = build_parser().parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--project-id",
                "P7",
                "--harness",
                "claude",
            ]
        )
        self.assertEqual(custom.project_id, "P7")
        self.assertEqual(custom.harness, "claude")

    def test_harness_is_required_and_has_no_default(self):
        parser = build_parser()
        help_text = parser.format_help()
        self.assertIn("--harness", help_text)
        self.assertIn("codex", help_text)
        self.assertIn("claude", help_text)
        self.assertNotIn("default: codex", help_text.lower())
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as caught:
                parser.parse_args(
                    ["--source", "repo", "--assertion-pack", "pack.json"]
                )
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--harness", stderr.getvalue())
        for harness in ("codex", "claude"):
            with self.subTest(harness=harness):
                parsed = parser.parse_args(
                    [
                        "--source",
                        "repo",
                        "--assertion-pack",
                        "pack.json",
                        "--harness",
                        harness,
                    ]
                )
                self.assertEqual(parsed.harness, harness)

    def test_build_harness_has_no_fallback(self):
        for harness in (None, "", "other"):
            with self.subTest(harness=harness):
                with self.assertRaises(ValueError) as caught:
                    _build_harness(
                        SimpleNamespace(harness=harness),
                        None,
                        None,
                    )
                message = str(caught.exception)
                self.assertIn("--harness codex", message)
                self.assertIn("--harness claude", message)

    def test_empty_project_id_is_rejected(self):
        with self.assertRaises(SystemExit) as caught:
            runner_main(
                [
                    "--source",
                    "repo",
                    "--assertion-pack",
                    "pack.json",
                    "--project-id",
                    "  ",
                    "--harness",
                    "codex",
                ]
            )
        self.assertIn("--project-id", str(caught.exception))

    def test_context_budget_flags_defaults_and_validation(self):
        args = build_parser().parse_args(
            [
                "--source",
                "repo",
                "--assertion-pack",
                "pack.json",
                "--harness",
                "codex",
            ]
        )
        self.assertEqual(args.context_window_tokens, 128000)
        self.assertEqual(args.context_system_overhead_tokens, 8000)
        self.assertEqual(args.context_response_reserve_tokens, 8000)
        self.assertIsNone(args.context_budget_tokens)
        with self.assertRaises(SystemExit) as caught:
            runner_main(
                [
                    "--source",
                    "repo",
                    "--assertion-pack",
                    "pack.json",
                    "--context-window-tokens",
                    "1000",
                    "--context-system-overhead-tokens",
                    "800",
                    "--context-response-reserve-tokens",
                    "800",
                    "--harness",
                    "codex",
                ]
            )
        self.assertIn("invalid context budget", str(caught.exception))
        with self.assertRaises(SystemExit) as caught:
            runner_main(
                [
                    "--source",
                    "repo",
                    "--assertion-pack",
                    "pack.json",
                    "--context-budget-tokens",
                    "0",
                    "--harness",
                    "codex",
                ]
            )
        self.assertIn("invalid context budget", str(caught.exception))


class NodeRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        (self.repo / "web").mkdir(parents=True)
        (self.repo / "web" / "index.html").write_text(
            "baseline",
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
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
        )
        thread.start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.node_http = CoordinatorHttpClient(
            self.base_url,
            node_id="N3",
        )
        self.harness = FakeHarness()
        self.runner = NodeRunner(
            coordinator=self.node_http,
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "workspaces"),
            store=self.local_store,
            harness=self.harness,
            assertion_specs=[
                AssertionSpec(
                    "AC01",
                    "file_exists",
                    path="web/index.html",
                )
            ],
            clock=self.clock.now,
            poll_seconds=0,
        )
        self.addCleanup(self.runner.close)
        self.created = create_task(
            self.service,
            goal=goal_with_acceptance_refs("AC01"),
        )

    def test_code_starter_blocks_incompatible_claim_before_launch(self):
        # The original task targets web/, with checks from another project.
        runtime = self.runner.runtime
        runtime.assertion_specs = [
            AssertionSpec("CODEUNIT", "path_scope", expected=["src/"]),
            AssertionSpec("CODEUNIT-TESTS", "tests_preserve", expected=["case"],
                          parameters={"suite": "unittest", "scopePaths": ["src/"]}),
            AssertionSpec("CODEUNIT-PROTECTED", "no_path_changes", expected=["tests/"]),
        ]
        runtime.capabilities = [
            {"type": "acceptanceCatalog", "checks": acceptance_catalog_for_specs(runtime.assertion_specs)}
        ]
        self.runner.step()
        self.assertFalse(self.harness.kinds)
        self.assertIn("the code starter requires", str(self.runner.store.events()))

    def _p4_request(
        self,
        task_id,
        *,
        kind,
        task_rev,
        run_id,
        epoch,
        key,
    ):
        return self.node_http.request_command(
            task_id,
            expected_task_rev=task_rev,
            run_id=run_id,
            epoch=epoch,
            kind=kind,
            reason=f"test {kind.lower()}",
            actor="actor:U7",
            idempotency_key=key,
        )

    def _accept(self, *, change=False):
        self.harness.edit_index = change
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(self.harness.kinds, ["START_RUN"])
        self.assertEqual(task["phase"], "WAITING_DECISION")
        correction = task["approvals"][0]
        self.assertEqual(correction["kind"], "CORRECTION")
        self.assertEqual(correction["state"], "PENDING")

        self.service.decide_approval(
            approval_id=correction["approvalId"],
            choice="CORRECT",
            expected_task_rev=int(correction["taskRev"]),
            expected_approval_rev=int(correction["approvalRev"]),
            bound_digest=correction["boundDigest"],
            actor="actor:U7",
            idempotency_key="runner-decision-1",
        )
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(self.harness.kinds, ["START_RUN", "CORRECT"])
        self.assertEqual(task["phase"], "AWAITING_ACCEPTANCE")
        final_approval = next(
            approval
            for approval in task["approvals"]
            if approval["kind"] == "FINAL"
        )
        self.assertEqual(final_approval["state"], "PENDING")

        self.service.decide_approval(
            approval_id=final_approval["approvalId"],
            choice="ACCEPT",
            expected_task_rev=int(final_approval["taskRev"]),
            expected_approval_rev=int(final_approval["approvalRev"]),
            bound_digest=final_approval["boundDigest"],
            actor="actor:U7",
            idempotency_key="runner-final-1",
        )
        accepted = self.service.get_task("task-1")
        self.assertEqual(accepted["phase"], "DONE")
        self.assertNotIn("outputReceipt", accepted)
        return accepted

    def test_runner_drives_start_correction_final_to_done(self):
        self._accept()
        self.runner.step()
        self.assertEqual(self.local_store.get_current_lease(), {})
        self.assertEqual(self.node_http.get_task("task-1")["outputReceipt"]["reasonCode"], "NOT_CONFIGURED")

    def test_output_receipt_matches_files_and_keeps_original_decision(self):
        self.runner.output_dir = self.root / "out"
        task = self._accept(change=True)
        self.runner.step()
        result = self.node_http.get_task("task-1")
        receipt = result.pop("outputReceipt")
        self.assertEqual(task, result)
        self.assertEqual(receipt["status"], "EXPORTED")
        self.assertEqual(receipt["directoryName"], task["taskId"])
        self.assertEqual(receipt["fileCount"], 1)
        self.assertNotIn(str(self.root), json.dumps(receipt))
        self.assertNotIn("index.html", json.dumps(receipt))
        path = self.root / "out" / receipt["directoryName"]
        self.assertEqual(verify_output_directory(path, receipt["markerDigest"]),
                         {"fileCount": 1, "deletedCount": 0})
        self.assertEqual((path / "web/index.html").read_text(), "updated")
        self.assertEqual((self.repo / "web/index.html").read_text(), "baseline")

    def test_opt_in_source_apply_updates_project_and_reports_it(self):
        self.runner.output_dir = self.root / "out"
        self.runner.apply_to_source = True
        self._accept(change=True)
        self.runner.step()
        receipt = self.node_http.get_task("task-1")["outputReceipt"]
        self.assertEqual(receipt["status"], "EXPORTED")
        self.assertIs(receipt["appliedToSource"], True)
        applied = self.node_http.get_task("task-1")["outputApply"]
        self.assertEqual(applied["status"], "APPLIED")
        self.assertEqual(applied["reasonCode"], "APPLIED")
        self.assertEqual(applied["attempt"], 0)
        self.assertEqual(applied["conflictPaths"], [])
        self.assertEqual((self.repo / "web/index.html").read_text(), "updated")
        self.assertEqual(
            (self.runner.output_dir / "task-1" / "web/index.html").read_text(),
            "updated",
        )

    def test_output_apply_conflict_can_be_retried_after_the_mirror_is_safe(self):
        self.runner.output_dir = self.root / "out"
        self.runner.apply_to_source = True
        self._accept(change=True)
        (self.repo / "web/index.html").write_text("local edit", encoding="utf-8")
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(task["outputReceipt"]["status"], "EXPORTED")
        self.assertEqual(task["outputApply"]["status"], "FAILED")
        self.assertEqual(task["outputApply"]["conflictPaths"], ["web/index.html"])
        self.assertEqual(
            (self.runner.output_dir / "task-1" / "web/index.html").read_text(),
            "updated",
        )
        # The operator resolves the local change and explicitly retries.
        (self.repo / "web/index.html").write_text("baseline", encoding="utf-8")
        command = self.service.request_command(
            "task-1",
            expected_task_rev=int(task["rev"]),
            run_id=task["currentRunId"],
            epoch=int(task["currentRunEpoch"]),
            kind="RETRY_OUTPUT_APPLY",
            reason="retry the accepted result",
            actor="actor:U7",
            idempotency_key="retry-apply-1",
        )
        self.assertEqual(command["kind"], "RETRY_OUTPUT_APPLY")
        self.assertEqual(command["status"], "PENDING")
        self.assertEqual(self.service.get_task("task-1")["rev"], task["rev"])
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "DONE")
        self.assertEqual(task["outputReceipt"]["status"], "EXPORTED")
        self.assertEqual(task["outputApply"]["status"], "APPLIED")
        self.assertEqual(task["outputApply"]["attempt"], 1)
        self.assertEqual(task["outputApply"]["conflictPaths"], [])
        self.assertEqual(task["latestOutputApplyRetry"]["status"], "APPLIED")
        self.assertEqual((self.repo / "web/index.html").read_text(), "updated")
        self.assertEqual(
            (self.runner.output_dir / "task-1" / "web/index.html").read_text(),
            "updated",
        )

    def test_failed_output_apply_retry_keeps_the_mirror_and_can_retry_again(self):
        self.runner.output_dir = self.root / "out"
        self.runner.apply_to_source = True
        self._accept(change=True)
        (self.repo / "web/index.html").write_text("local edit", encoding="utf-8")
        self.runner.step()
        task = self.service.get_task("task-1")
        self.service.request_command(
            "task-1",
            expected_task_rev=int(task["rev"]),
            run_id=task["currentRunId"],
            epoch=int(task["currentRunEpoch"]),
            kind="RETRY_OUTPUT_APPLY",
            reason="retry without resolving the conflict",
            actor="actor:U7",
            idempotency_key="retry-apply-failed",
        )
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(task["outputApply"]["status"], "FAILED")
        self.assertEqual(task["outputApply"]["attempt"], 1)
        self.assertEqual(task["outputApply"]["conflictPaths"], ["web/index.html"])
        self.assertEqual(task["outputReceipt"]["status"], "EXPORTED")
        self.assertEqual(task["latestOutputApplyRetry"]["status"], "REJECTED")
        self.assertEqual((self.repo / "web/index.html").read_text(), "local edit")
        self.assertEqual(
            (self.runner.output_dir / "task-1" / "web/index.html").read_text(),
            "updated",
        )

    def test_offline_output_apply_report_recovers_without_reapplying(self):
        self.runner.output_dir = self.root / "out"
        self.runner.apply_to_source = True
        self._accept(change=True)
        with mock.patch.object(
            self.node_http, "report_output_apply", side_effect=CoordinatorHttpError(0)
        ):
            self.runner.step()
        task = self.node_http.get_task("task-1")
        self.assertEqual(task["outputReceipt"]["status"], "EXPORTED")
        self.assertNotIn("outputApply", task)
        self.assertEqual((self.repo / "web/index.html").read_text(), "updated")
        self.assertEqual(self.local_store.get_current_lease(), {})
        self.clock.advance(11)
        worker = SimpleNamespace(
            store=self.local_store,
            clock=self.clock.now,
            coordinator=self.node_http,
            node_id="N3",
        )
        flush_source_apply(worker)
        self.assertEqual(
            self.node_http.get_task("task-1")["outputApply"]["status"], "APPLIED"
        )
        self.assertEqual((self.repo / "web/index.html").read_text(), "updated")

    def test_source_apply_refuses_to_overwrite_a_later_local_change(self):
        self.runner.output_dir = self.root / "out"
        self.runner.apply_to_source = True
        self._accept(change=True)
        (self.repo / "web/index.html").write_text("local edit", encoding="utf-8")
        self.runner.step()
        task = self.node_http.get_task("task-1")
        receipt = task["outputReceipt"]
        self.assertEqual(receipt["status"], "EXPORTED")
        self.assertNotIn("appliedToSource", receipt)
        applied = task["outputApply"]
        self.assertEqual(applied["status"], "FAILED")
        self.assertEqual(applied["reasonCode"], "APPLY_CONFLICT")
        self.assertEqual(applied["attempt"], 0)
        self.assertEqual(applied["conflictCount"], 1)
        self.assertEqual(applied["conflictPaths"], ["web/index.html"])
        self.assertEqual((self.repo / "web/index.html").read_text(), "local edit")
        self.assertEqual(
            (self.runner.output_dir / "task-1" / "web/index.html").read_text(),
            "updated",
        )

    def test_node_receipt_authorization_validation_and_immutable_replay(self):
        task = self._accept()
        run = task["currentRunId"]
        app = CoordinatorApp(self.service, node_token_map={"N3": ["fixture-3"], "N4": ["fixture-4"]})
        route = f"/v1/nodes/N3/output-receipts/{run}"
        body = {"taskId": task["taskId"], "projectId": task["projectId"],
                "status": "FAILED", "reasonCode": "PERMISSION_DENIED"}
        headers = {"Idempotency-Key": f"output:{run}", "X-Node-Token": "fixture-3", "X-Node-Id": "N3"}

        def put(data, url=route, auth=headers):
            return app.handle("PUT", url, auth, json.dumps(data).encode())

        self.assertEqual(put(body, auth={})[0], 401)
        other = dict(headers, **{"X-Node-Token": "fixture-4", "X-Node-Id": "N4"})
        self.assertEqual(put(body, auth=other)[0], 403)
        self.assertEqual(put(body, route.replace("/N3/", "/N4/"), other)[0], 403)
        self.assertEqual(put(body, auth=dict(headers, **{"Idempotency-Key": "old"}))[0], 400)
        self.assertEqual(put(dict(body, projectId="wrong"))[0], 404)
        self.assertEqual(put(dict(body, taskId="wrong"))[0], 404)
        for extra in ({"directoryName": "../bad"}, {"message": "private"}, {"reasonCode": []},
                      {"fileCount": 1}, {"reasonCode": "NO_CHANGES"}, {"status": "EXPORTED"}):
            self.assertEqual(put({**body, **extra})[0], 400)
        self.assertEqual(task, self.service.get_task(task["taskId"]))
        status, saved = put(body)
        self.assertEqual(status, 200)
        self.clock.advance(10)
        self.assertEqual(put(body), (200, saved))
        self.assertEqual(put(dict(body, reasonCode="OUTPUT_INVALID"))[0], 409)
        self.assertEqual(self.node_http.get_task("task-1")["outputReceipt"], saved)

    def test_receipt_before_acceptance_is_rejected(self):
        self.runner.step()
        task = self.node_http.get_task("task-1")
        with self.assertRaises(CoordinatorHttpError) as error:
            self.node_http.report_output_receipt("N3", task["currentRunId"], {
                "taskId": task["taskId"], "projectId": task["projectId"],
                "status": "SKIPPED", "reasonCode": "NOT_CONFIGURED",
            })
        self.assertEqual(error.exception.status, 409)
        self.assertNotIn("outputReceipt", self.node_http.get_task("task-1"))

    def test_output_no_changes(self):
        self.runner.output_dir = self.root / "out"
        self._accept()
        self.runner.step()
        receipt = self.node_http.get_task("task-1")["outputReceipt"]
        self.assertEqual(receipt["reasonCode"], "NO_CHANGES")
        self.assertEqual(receipt["fileCount"], 0)
        self.assertNotIn("directoryName", receipt)
        self.assertFalse(self.runner.output_dir.exists())

    def test_permission_error_does_not_reopen_or_leak_output(self):
        self.runner.output_dir = self.root / "out"
        self._accept(change=True)
        with mock.patch("node.output_export._copy_file", side_effect=PermissionError("private directory")):
            self.assertIn("output-export-failed", self.runner.step()["actions"])
        task = self.node_http.get_task("task-1")
        self.assertEqual(task["phase"], "DONE")
        receipt = task["outputReceipt"]
        self.assertEqual(receipt["reasonCode"], "PERMISSION_DENIED")
        self.assertNotIn("private", str(receipt))
        self.assertEqual(self.local_store.get_current_lease(), {})

    def test_edit_after_final_acceptance_is_not_exported(self):
        self.runner.output_dir = self.root / "out"
        task = self._accept(change=True)
        handle = self.local_store.get_workspace(task["currentRunId"])
        (Path(handle.working_copy) / "web/index.html").write_text("newer")
        self.runner.step()
        receipt = self.node_http.get_task("task-1")["outputReceipt"]
        self.assertEqual(receipt["reasonCode"], "SNAPSHOT_MISMATCH")
        self.assertFalse(self.runner.output_dir.exists())

    def test_ambiguous_response_is_read_back_without_second_write(self):
        self.runner.output_dir = self.root / "out"
        self._accept(change=True)
        report = self.node_http.report_output_receipt

        def lose_response(*args):
            report(*args)
            raise TimeoutError()

        with mock.patch.object(self.node_http, "report_output_receipt", side_effect=lose_response) as send:
            self.runner.step()
            self.assertEqual(self.local_store.get_current_lease(), {})
            receipt = self.node_http.get_task("task-1")["outputReceipt"]
            self.clock.advance(11)
            flush_one(self.runner)
            self.assertEqual(send.call_count, 1)
            self.clock.advance(300)
            self.assertIsNone(self.local_store.claim_output_receipt("N3", self.clock.now().timestamp()))
            self.assertEqual(self.node_http.get_task("task-1")["outputReceipt"], receipt)

    def test_exhausted_receipt_is_parked_without_repeating_export(self):
        self.runner.output_dir = self.root / "out"
        self._accept(change=True)
        with mock.patch.object(self.node_http, "report_output_receipt", side_effect=CoordinatorHttpError(0)) as send:
            self.runner.step()
            with mock.patch("node.runner.outputs.export_accepted_outputs") as export:
                self.clock.advance(9)
                flush_one(self.runner)
                self.assertEqual(send.call_count, 1)
                for _ in range(13):
                    self.clock.advance(300)
                    flush_one(self.runner)
                self.assertEqual(send.call_count, 12)
                export.assert_not_called()
        with self.local_store.transaction() as conn:
            row = conn.execute("SELECT attempts, next_attempt FROM node_output_receipts").fetchone()
            self.assertEqual(tuple(row), (12, None))
        self.assertEqual(self.local_store.get_current_lease(), {})
        self.assertNotIn("outputReceipt", self.node_http.get_task("task-1"))

    def test_offline_receipt_recovers_after_worker_restart(self):
        self.runner.output_dir = self.root / "out"
        path = self.root / "local.db"
        self.local_store = self.runner.store = self.runner.runtime.store = LocalNodeStore(path)
        self.addCleanup(self.local_store.close)
        self._accept(change=True)
        with mock.patch.object(self.node_http, "report_output_receipt", side_effect=CoordinatorHttpError(0)):
            self.runner.step()
        self.assertNotIn("outputReceipt", self.node_http.get_task("task-1"))
        self.assertEqual(self.local_store.get_current_lease(), {})
        restarted = LocalNodeStore(path)
        self.addCleanup(restarted.close)
        self.clock.advance(11)
        worker = SimpleNamespace(store=restarted, clock=self.clock.now, coordinator=self.node_http, node_id="N3")
        with mock.patch("node.runner.outputs.export_accepted_outputs") as export:
            flush_one(worker)
            export.assert_not_called()
        self.assertEqual(self.node_http.get_task("task-1")["outputReceipt"]["status"], "EXPORTED")

    def test_background_heartbeat_runs_and_stops(self):
        coordinator = HeartbeatCoordinator()
        store = LocalNodeStore(":memory:")
        self.addCleanup(store.close)
        runner = NodeRunner(
            coordinator=coordinator,
            node_id="N9",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "heartbeat-workspaces"),
            store=store,
            harness=FakeHarness(),
            assertion_specs=[],
            clock=self.clock.now,
            poll_seconds=0,
            heartbeat_interval=0.01,
        )
        self.addCleanup(runner.close)
        runner._start_heartbeat()
        time.sleep(0.05)
        runner.close()
        calls = coordinator.calls
        self.assertGreaterEqual(calls, 1)
        time.sleep(0.03)
        self.assertEqual(coordinator.calls, calls)

    def test_runner_wires_context_policy_and_assertion_baseline(self):
        policy = ContextPolicy(budget_tokens=12345)
        local = LocalNodeStore(":memory:")
        self.addCleanup(local.close)
        runner = NodeRunner(
            coordinator=CoordinatorHttpClient(self.base_url, node_id="N3"),
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "wired-workspaces"),
            store=local,
            harness=FakeHarness(),
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            context_policy=policy,
            clock=self.clock.now,
            poll_seconds=0,
        )
        self.addCleanup(runner.close)
        self.assertIs(runner.runtime.context_policy, policy)
        self.assertEqual(runner.runtime.plan_ref, "S1")
        self.assertEqual(len(runner.runtime.assertion_specs), 1)
        self.assertEqual(
            runner.runtime.assertion_specs[0].assertion_id,
            "AC01",
        )
        self.assertIsNotNone(runner.runtime.execution_guard)

    def test_runner_applies_workspace_copy_policy(self):
        local = LocalNodeStore(":memory:")
        self.addCleanup(local.close)
        runner = NodeRunner(
            coordinator=CoordinatorHttpClient(self.base_url, node_id="N3"),
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "policy-workspaces"),
            store=local,
            harness=FakeHarness(),
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            workspace_exclude=("node_modules", "target"),
            workspace_symlink_policy="skip",
            apply_to_source=True,
            clock=self.clock.now,
            poll_seconds=0,
        )
        self.addCleanup(runner.close)
        self.assertEqual(runner.workspace_manager.symlink_policy, "skip")
        self.assertTrue(runner.apply_to_source)
        self.assertTrue(
            {"node_modules", "target", ".git"}.issubset(
                runner.workspace_manager.default_exclude
            )
        )

    def test_runner_self_registers_node_before_task_creation(self):
        local = LocalNodeStore(":memory:")
        self.addCleanup(local.close)
        node_http = CoordinatorHttpClient(self.base_url, node_id="N9")
        runner = NodeRunner(
            coordinator=node_http,
            node_id="N9",
            capability_ref="K1",
            project_id="P8",
            harness_name="claude",
            workspace_source=str(self.repo),
            workspace_root=str(self.root / "n9-workspaces"),
            store=local,
            harness=FakeHarness(),
            assertion_specs=[],
            clock=self.clock.now,
            poll_seconds=0,
        )
        self.addCleanup(runner.close)
        self.assertEqual(
            self.service.list_tasks(project_id="P8")["items"],
            [],
        )
        runner.runtime.heartbeat()
        directory = CoordinatorHttpClient(self.base_url).list_nodes(
            "P8",
            harness="claude",
            required_mode="MANAGED_WRITE",
        )
        self.assertEqual(
            [node["nodeId"] for node in directory["nodes"]],
            ["N9"],
        )
        self.assertEqual(directory["nodes"][0]["capabilityRef"], "K1")
        self.assertEqual(
            directory["nodes"][0]["environment"]["harness"],
            "claude",
        )

    def test_p4_stop_control_leaves_stopping_without_new_approval(self):
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        lease = self.local_store.get_current_lease()
        stop = self._p4_request(
            "task-1",
            kind="REQUEST_STOP",
            task_rev=int(task["rev"]),
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            key="p4-runner-stop",
        )
        self.assertEqual(stop["phase"], "STOPPING")
        result = self.runner.step()
        self.assertEqual(result["tick"]["claimed"], [stop["commandId"]])
        self.assertEqual(result["tick"]["executed"], [])
        self.assertEqual(result["actions"], [])
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "STOPPING")
        self.assertEqual(
            [approval["state"] for approval in task_after["approvals"]],
            ["SUPERSEDED"],
        )
        command = self.service.get_command(stop["commandId"])
        self.assertEqual(command["status"], "UNSUPPORTED")
        self.assertEqual(self.harness.kinds, ["START_RUN"])
        self.assertEqual(
            self.local_store.get_current_lease()["runId"],
            lease["runId"],
        )

    def test_p4_cancel_run_before_reconcile_does_not_open_approval(self):
        first = self.runner.runtime.tick()
        self.assertEqual(first["executed"], ["cmd-1"])
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "RUNNING")
        self.assertEqual(task["approvals"], [])
        lease = self.local_store.get_current_lease()
        cancel = self._p4_request(
            "task-1",
            kind="CANCEL_RUN",
            task_rev=int(task["rev"]),
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            key="p4-runner-cancel",
        )
        self.assertEqual(cancel["phase"], "STOPPING")
        result = self.runner.step()
        self.assertEqual(result["tick"]["claimed"], [cancel["commandId"]])
        self.assertEqual(result["actions"], [])
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "STOPPING")
        self.assertEqual(task_after["approvals"], [])
        command = self.service.get_command(cancel["commandId"])
        self.assertEqual(command["status"], "UNSUPPORTED")
        self.assertEqual(self.harness.kinds, ["START_RUN"])

    def test_p4_request_replan_then_goal_revision_starts_new_run(self):
        self.runner.step()
        task = self.service.get_task("task-1")
        self.assertEqual(task["phase"], "WAITING_DECISION")
        self.assertEqual(len(task["approvals"]), 1)
        lease = self.local_store.get_current_lease()
        replan = self._p4_request(
            "task-1",
            kind="REQUEST_REPLAN",
            task_rev=int(task["rev"]),
            run_id=lease["runId"],
            epoch=int(lease["epoch"]),
            key="p4-runner-replan",
        )
        self.assertEqual(replan["phase"], "WAITING_DECISION")
        result = self.runner.step()
        self.assertEqual(result["tick"]["claimed"], [replan["commandId"]])
        self.assertEqual(result["tick"]["executed"], [])
        self.assertEqual(result["actions"], [])
        self.assertEqual(self.local_store.get_current_lease(), {})
        task_after = self.service.get_task("task-1")
        self.assertEqual(task_after["phase"], "WAITING_DECISION")
        self.assertEqual(task_after["approvals"][0]["state"], "SUPERSEDED")
        self.assertEqual(
            self.service.get_command(replan["commandId"])["status"],
            "APPLIED",
        )
        self.assertEqual(self.harness.kinds, ["START_RUN"])

        revision = self.node_http.revise_goal(
            "task-1",
            payload={
                "expectedTaskRev": task_after["rev"],
                "parentGoalVersion": "1",
                "goal": goal_with_acceptance_refs("AC01"),
                "reason": "replan with revised goal",
            },
            actor="actor:U7",
            idempotency_key="p3-runner-replan",
        )
        self.assertEqual(revision["phase"], "QUEUED")
        final = self.runner.step()
        self.assertEqual(final["tick"]["claimed"], [revision["commandId"]])
        self.assertEqual(final["tick"]["executed"], [revision["commandId"]])
        self.assertEqual(final["actions"], ["approval-opened"])
        task_final = self.service.get_task("task-1")
        self.assertEqual(task_final["goalVersion"], "2")
        self.assertEqual(task_final["phase"], "WAITING_DECISION")
        self.assertEqual(self.harness.kinds, ["START_RUN", "START_RUN"])
        run_approvals = [
            approval
            for approval in task_final["approvals"]
            if approval["runId"] != "run-1"
        ]
        self.assertEqual(len(run_approvals), 1)
        self.assertEqual(run_approvals[0]["kind"], "CORRECTION")
        self.assertEqual(run_approvals[0]["state"], "PENDING")
        self.assertEqual(
            self.local_store.get_current_lease()["runId"],
            "run-2",
        )

    def test_approval_bound_cancel_confirms_idle_stop(self):
        self.runner.step()
        task = self.service.get_task("task-1")
        correction = task["approvals"][0]
        decision = self.service.decide_approval(
            approval_id=correction["approvalId"],
            choice="CANCEL",
            expected_task_rev=int(correction["taskRev"]),
            expected_approval_rev=int(correction["approvalRev"]),
            bound_digest=correction["boundDigest"],
            actor="actor:U7",
            idempotency_key="runner-cancel-decision",
        )
        self.assertEqual(decision["taskPhase"], "STOPPING")
        result = self.runner.step()
        self.assertEqual(result["tick"]["claimed"], [decision["commandId"]])
        self.assertEqual(result["tick"]["executed"], [])
        self.assertEqual(result["actions"], [])
        self.assertEqual(self.harness.kinds, ["START_RUN"])
        self.assertEqual(
            self.service.get_task("task-1")["phase"],
            "CANCELLED",
        )
        command = self.service.get_command(decision["commandId"])
        self.assertEqual(command["status"], "APPLIED")
        self.assertIn(
            "native idle stop confirmed",
            command["nativeReceipt"]["reason"],
        )
        row = self.store.query_one(
            "SELECT * FROM commands WHERE command_id = ?",
            (decision["commandId"],),
        )
        self.assertIsNotNone(row["approval_id"])
        self.assertIsNotNone(row["consumption_id"])
        run = self.store.query_one(
            "SELECT * FROM runs WHERE run_id = 'run-1'"
        )
        self.assertEqual(run["state"], "CLOSED")
        self.assertEqual(self.local_store.get_current_lease(), {})


if __name__ == "__main__":
    unittest.main()
