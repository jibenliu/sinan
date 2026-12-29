"""The generated general workspace can complete a code task without project tests."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from node.adapters.sync import CoordinatorHttpClient
from node.core.application.verifier import AssertionSpec
from node.core.application.verifier import load_assertion_pack
from node.host.discovery import inspect_source
from node.host.profile_draft import build_workspace_draft
from node.runner import NodeRunner
from node.storage.sqlite.store import LocalNodeStore
from node.tests.test_runner import FakeHarness
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.tests.helpers import (
    create_task,
    goal_with_acceptance_refs,
    make_service,
)


class GeneralWorkspaceFlowTests(unittest.TestCase):
    def test_generated_workspace_accepts_a_change_and_applies_it(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        repo = root / "repo"
        (repo / "web").mkdir(parents=True)
        (repo / "web" / "index.html").write_text("baseline", encoding="utf-8")
        draft = build_workspace_draft(inspect_source(str(repo)))
        profile_dir = root / "profile"
        profile_dir.mkdir()
        draft.write(profile_dir)
        specs = [
            *load_assertion_pack(profile_dir / "checks.json"),
            AssertionSpec(
                "CODEUNIT", "path_scope", expected=["src/"],
                parameters={"requireChange": True},
            ),
            AssertionSpec(
                "CODEUNIT-TESTS", "tests_preserve", expected=["case"],
                parameters={"suite": "unit", "scopePaths": ["src/"]},
            ),
            AssertionSpec(
                "CODEUNIT-PROTECTED", "no_path_changes", expected=["tests/"],
            ),
        ]
        store, service, clock = make_service()
        self.addCleanup(store.close)
        local = LocalNodeStore(":memory:")
        self.addCleanup(local.close)
        server = create_server(CoordinatorApp(service), host="127.0.0.1", port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address[:2]
        harness = FakeHarness()
        runner = NodeRunner(
            coordinator=CoordinatorHttpClient(f"http://{host}:{port}", node_id="N3"),
            node_id="N3",
            capability_ref="K1",
            workspace_source=str(repo),
            workspace_root=str(root / "workspaces"),
            store=local,
            harness=harness,
            assertion_specs=specs,
            output_dir=str(root / "out"),
            apply_to_source=True,
            clock=clock.now,
            poll_seconds=0,
        )
        self.addCleanup(runner.close)
        task = create_task(service, goal=goal_with_acceptance_refs("AGENTWORK"))
        task_id = task.task_id
        harness.edit_index = True
        runner.step()
        task = service.get_task(task_id)
        self.assertEqual(task["phase"], "WAITING_DECISION")
        correction = task["approvals"][0]
        service.decide_approval(
            approval_id=correction["approvalId"],
            choice="CORRECT",
            expected_task_rev=int(correction["taskRev"]),
            expected_approval_rev=int(correction["approvalRev"]),
            bound_digest=correction["boundDigest"],
            actor="actor:U7",
            idempotency_key="generic-correction",
        )
        runner.step()
        task = service.get_task(task_id)
        final = next(item for item in task["approvals"] if item["kind"] == "FINAL")
        service.decide_approval(
            approval_id=final["approvalId"],
            choice="ACCEPT",
            expected_task_rev=int(final["taskRev"]),
            expected_approval_rev=int(final["approvalRev"]),
            bound_digest=final["boundDigest"],
            actor="actor:U7",
            idempotency_key="generic-final",
        )
        self.assertEqual(service.get_task(task_id)["phase"], "DONE")
        self.assertEqual((repo / "web" / "index.html").read_text(), "baseline")
        runner.step()
        receipt = service.get_task(task_id)["outputReceipt"]
        self.assertEqual(receipt["status"], "EXPORTED")
        self.assertIs(receipt["appliedToSource"], True)
        self.assertEqual((repo / "web" / "index.html").read_text(), "updated")


if __name__ == "__main__":
    unittest.main()
