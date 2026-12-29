import json
import tempfile
import unittest
from pathlib import Path

from node.core.application.context import (
    ContextBudget,
    ContextInputs,
    ContextItem,
    ContextPolicy,
    estimate_tokens,
    manifest_digest,
    validate_context_manifest,
)
from node.core.application.context_builder import (
    build_managed_turn_context,
    select_assertion_baseline,
)
from node.core.application.guard import derive_write_policy
from node.core.application.verifier import AssertionSpec, load_assertion_pack
from node.workspace import LocalWorkspaceManager

try:
    import jsonschema
except ImportError:  # pragma: no cover - dev dependency is normally present
    jsonschema = None

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST_SCHEMA = json.loads(
    (REPO_ROOT / "contracts/context/v1/manifest.schema.json").read_text(
        encoding="utf-8"
    )
)
T42_GOAL = json.loads(
    (
        REPO_ROOT / "quality/fixtures/t42/goldens/messages/p2-task-create.request.json"
    ).read_text(encoding="utf-8")
)["goal"]


def _p0_items():
    return [
        ContextItem(
            0,
            "GOAL",
            "goal:1",
            "Instruction: add the read-only timeline.\nGoal version: 1",
        ),
        ContextItem(
            0,
            "CONSTRAINT",
            "clause:C-ALLOW-1",
            "ALLOW write path:web/index.html; only inside the workspace.",
        ),
        ContextItem(
            0,
            "CONSTRAINT",
            "clause:C-DENY-1",
            "DENY write path:ac/store.py; protected module.",
        ),
        ContextItem(
            0,
            "POLICY",
            "policy:phase:cmd-1",
            "Command: START_RUN; task phase: PREPARING.",
        ),
        ContextItem(
            0,
            "EVIDENCE",
            "acceptance:refs",
            "Acceptance refs: AC01, AC08.",
        ),
        ContextItem(
            0,
            "EVIDENCE",
            "workspace:baseline:ws-1",
            "Workspace baseline: baselineDigest sha256:base.",
        ),
    ]


def _inputs():
    p1 = [
        ContextItem(1, "EVIDENCE", f"p1:{index}", f"P1 mapping item {index} " + "x" * 70)
        for index in range(1, 6)
    ]
    p2 = [
        ContextItem(
            2,
            "HISTORY",
            f"p2:{index}",
            f"P2 prior call/result {index} " + "y" * 70,
        )
        for index in range(1, 6)
    ]
    p3 = [
        ContextItem(
            3,
            "HISTORY",
            f"p3:{index}",
            f"P3 early discussion {index} " + "z" * 70,
        )
        for index in range(1, 6)
    ]
    return ContextInputs(
        goal_version="1",
        plan_ref="S1",
        p0_items=_p0_items(),
        p1_items=p1,
        p2_items=p2,
        p3_items=p3,
    )


class ContextPolicyTests(unittest.TestCase):
    def test_estimator_is_deterministic_and_conservative(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abc"), 1)
        self.assertEqual(estimate_tokens("中文"), 2)
        self.assertEqual(estimate_tokens("aaaaaa"), 2)
        self.assertEqual(estimate_tokens("abcdef"), estimate_tokens("abcdef"))

    def test_budget_is_window_minus_overhead_and_reserve(self):
        budget = ContextBudget(
            window_tokens=1000,
            system_overhead_tokens=100,
            response_reserve_tokens=150,
        )
        self.assertEqual(budget.effective_tokens, 750)
        policy = ContextPolicy(budget=budget)
        self.assertEqual(policy.budget_tokens, 750)
        self.assertEqual(ContextPolicy(budget_tokens=321).budget_tokens, 321)
        with self.assertRaises(ValueError):
            ContextBudget(
                window_tokens=100,
                system_overhead_tokens=100,
                response_reserve_tokens=1,
            )
        with self.assertRaises(ValueError):
            ContextPolicy(budget=budget, budget_tokens=10)
        with self.assertRaises(ValueError):
            ContextPolicy(budget_tokens=0)

    def test_manifest_matches_schema_and_contract_shape(self):
        policy = ContextPolicy()
        assembly = policy.build(
            _inputs(),
            created_at="2026-12-23T00:00:00Z",
        )
        self.assertFalse(assembly.blocked)
        self.assertIsNotNone(assembly.manifest)
        self.assertIsNotNone(assembly.prompt)
        validate_context_manifest(assembly.manifest)
        if jsonschema is not None:
            jsonschema.Draft202012Validator(MANIFEST_SCHEMA).validate(
                assembly.manifest
            )
        manifest = assembly.manifest
        self.assertEqual(manifest["goalVersion"], "1")
        self.assertEqual(manifest["planRef"], "S1")
        self.assertTrue(manifest["p0Digest"].startswith("sha256:"))
        self.assertEqual(
            manifest["renderer"],
            {
                "name": "agentconsistency-context-policy",
                "version": "1.0.0",
            },
        )
        self.assertEqual(
            manifest["tokenEstimate"],
            {
                "method": "conservative-char-estimate",
                "value": assembly.token_estimate,
            },
        )
        self.assertEqual(
            assembly.token_estimate,
            estimate_tokens(assembly.prompt),
        )
        self.assertLessEqual(assembly.token_estimate, assembly.budget_tokens)
        kinds = {entry["kind"] for entry in manifest["includedEvidence"]}
        self.assertTrue({"GOAL", "CONSTRAINT", "POLICY", "EVIDENCE"} <= kinds)
        self.assertEqual(manifest["omittedEntries"], [])
        self.assertEqual(manifest["summarySources"], [])
        self.assertEqual(manifest["createdAt"], "2026-12-23T00:00:00Z")
        self.assertEqual(
            [entry["ref"] for entry in manifest["includedEvidence"]],
            [item.ref for item in _inputs().p0_items]
            + [item.ref for item in _inputs().p1_items]
            + [item.ref for item in _inputs().p2_items]
            + [item.ref for item in _inputs().p3_items],
        )

    def test_p0_is_never_dropped_under_budget_pressure(self):
        probe = ContextPolicy(budget_tokens=10_000_000).build(_inputs())
        p0_refs = {item.ref for item in _inputs().p0_items}
        for spare in (0, 5, 40, 200):
            budget = probe.p0_tokens + spare
            with self.subTest(spare=spare, budget=budget):
                assembly = ContextPolicy(budget_tokens=budget).build(_inputs())
                self.assertFalse(assembly.blocked)
                self.assertLessEqual(assembly.token_estimate, budget)
                manifest = assembly.manifest
                self.assertIsNotNone(manifest)
                validate_context_manifest(manifest)
                if jsonschema is not None:
                    jsonschema.Draft202012Validator(MANIFEST_SCHEMA).validate(
                        manifest
                    )
                included_refs = {
                    entry["ref"] for entry in manifest["includedEvidence"]
                }
                self.assertTrue(p0_refs <= included_refs)
                omitted_refs = {
                    entry["ref"] for entry in manifest["omittedEntries"]
                }
                self.assertFalse(p0_refs & omitted_refs)
                for item in _inputs().p0_items:
                    self.assertIn(item.content, assembly.prompt)
                for entry in manifest["omittedEntries"]:
                    self.assertIn(
                        entry["reason"],
                        {"BUDGET", "PRIORITY", "DEDUPLICATION", "EXPIRED", "UNSAFE"},
                    )
                lower_refs = {
                    item.ref
                    for item in (
                        list(_inputs().p1_items)
                        + list(_inputs().p2_items)
                        + list(_inputs().p3_items)
                    )
                }
                self.assertTrue(
                    lower_refs <= included_refs | omitted_refs
                )
                if spare == 0:
                    self.assertFalse(lower_refs & included_refs)

    def test_insufficient_p0_budget_blocks_instead_of_dropping_p0(self):
        probe = ContextPolicy(budget_tokens=10_000_000).build(_inputs())
        budget = probe.p0_tokens - 1
        assembly = ContextPolicy(budget_tokens=budget).build(_inputs())
        self.assertTrue(assembly.blocked)
        self.assertIsNone(assembly.manifest)
        self.assertIsNone(assembly.prompt)
        self.assertEqual(assembly.required_tokens, probe.p0_tokens)
        self.assertGreater(assembly.required_tokens, budget)
        self.assertEqual(assembly.p0_tokens, probe.p0_tokens)
        self.assertEqual(assembly.p0_digest, probe.p0_digest)
        self.assertIn("P0 context requires", assembly.block_reason)
        self.assertIn("budget", assembly.block_reason)
        self.assertEqual(
            [item.ref for item in assembly.included],
            [item.ref for item in _inputs().p0_items],
        )
        self.assertEqual(assembly.omitted, ())

    def test_p0_digest_and_manifest_digest_are_stable_and_sensitive(self):
        policy = ContextPolicy()
        first = policy.build(_inputs(), created_at="2026-12-23T00:00:00Z")
        second = policy.build(_inputs(), created_at="2026-12-23T05:00:00Z")
        self.assertEqual(first.p0_digest, second.p0_digest)
        self.assertEqual(first.prompt, second.prompt)
        self.assertEqual(first.prompt_digest, second.prompt_digest)
        self.assertEqual(first.manifest_digest, second.manifest_digest)
        self.assertEqual(
            manifest_digest(first.manifest),
            manifest_digest(second.manifest),
        )
        self.assertEqual(first.token_estimate, second.token_estimate)
        self.assertNotEqual(
            first.manifest["createdAt"],
            second.manifest["createdAt"],
        )

        changed_p0 = list(_inputs().p0_items)
        changed_p0[1] = ContextItem(
            0,
            "CONSTRAINT",
            "clause:C-ALLOW-1",
            "ALLOW write path:web/other.html; only inside the workspace.",
        )
        third = policy.build(
            ContextInputs(
                goal_version="1",
                plan_ref="S1",
                p0_items=changed_p0,
                p1_items=_inputs().p1_items,
                p2_items=_inputs().p2_items,
                p3_items=_inputs().p3_items,
            ),
            created_at="2026-12-23T00:00:00Z",
        )
        self.assertNotEqual(first.p0_digest, third.p0_digest)
        self.assertNotEqual(first.manifest_digest, third.manifest_digest)

        changed_p1 = list(_inputs().p1_items)
        changed_p1[0] = ContextItem(
            1, "EVIDENCE", "p1:1", "Different P1 supporting evidence"
        )
        fourth = policy.build(
            ContextInputs(
                goal_version="1",
                plan_ref="S1",
                p0_items=_inputs().p0_items,
                p1_items=changed_p1,
                p2_items=_inputs().p2_items,
                p3_items=_inputs().p3_items,
            ),
            created_at="2026-12-23T00:00:00Z",
        )
        self.assertEqual(first.p0_digest, fourth.p0_digest)
        self.assertNotEqual(first.manifest_digest, fourth.manifest_digest)

    def test_deduplication_prefers_higher_priority(self):
        duplicate = ContextItem(
            2,
            "HISTORY",
            "history:same",
            "Same prior call/result evidence",
        )
        duplicate_lower = ContextItem(
            3,
            "HISTORY",
            "history:same",
            "Same prior call/result evidence",
        )
        duplicate_content = ContextItem(
            3,
            "HISTORY",
            "history:other-ref",
            "Same prior call/result evidence",
        )
        inputs = ContextInputs(
            goal_version="1",
            plan_ref="S1",
            p0_items=_p0_items(),
            p2_items=[duplicate],
            p3_items=[duplicate_lower, duplicate_content],
        )
        assembly = ContextPolicy().build(inputs)
        included_refs = [
            entry["ref"] for entry in assembly.manifest["includedEvidence"]
        ]
        self.assertIn("history:same", included_refs)
        self.assertNotIn("history:other-ref", included_refs)
        omitted = {
            entry["ref"]: entry["reason"]
            for entry in assembly.manifest["omittedEntries"]
        }
        self.assertEqual(omitted["history:same"], "DEDUPLICATION")
        self.assertEqual(omitted["history:other-ref"], "DEDUPLICATION")

    def test_long_lower_priority_content_is_summarized_and_p0_is_not(self):
        long_p3 = "Early discussion detail. " * 120
        long_p0 = "Irreplaceable P0 instruction. " * 120
        inputs = ContextInputs(
            goal_version="1",
            plan_ref="S1",
            p0_items=[
                ContextItem(0, "GOAL", "goal:1", long_p0),
                *_p0_items()[1:],
            ],
            p3_items=[
                ContextItem(3, "HISTORY", "history:long", long_p3),
            ],
        )
        assembly = ContextPolicy(budget_tokens=10_000_000).build(inputs)
        manifest = assembly.manifest
        self.assertIn(long_p0, assembly.prompt)
        self.assertNotIn(long_p3, assembly.prompt)
        self.assertIn("[summarized]", assembly.prompt)
        self.assertEqual(
            [entry["ref"] for entry in manifest["summarySources"]],
            ["history:long"],
        )
        digest = manifest["summarySources"][0]["digest"]
        self.assertTrue(digest.startswith("sha256:"))
        self.assertNotIn("goal:1", [e["ref"] for e in manifest["summarySources"]])
        included = {
            entry["ref"]: entry["digest"]
            for entry in manifest["includedEvidence"]
        }
        self.assertEqual(included["history:long"], digest)

    def test_priority_allocation_is_deterministic(self):
        inputs = ContextInputs(
            goal_version="1",
            plan_ref="S1",
            p0_items=_p0_items()[:2],
            p1_items=[
                ContextItem(1, "EVIDENCE", "p1:big", "P" * 1200),
            ],
            p2_items=[
                ContextItem(2, "HISTORY", "p2:small", "small prior result"),
            ],
            p3_items=[
                ContextItem(3, "HISTORY", "p3:small", "small early note"),
            ],
        )
        probe = ContextPolicy(budget_tokens=10_000_000).build(inputs)
        budget = probe.p0_tokens + 300
        policy = ContextPolicy(budget_tokens=budget)
        first = policy.build(inputs, created_at="2026-12-23T00:00:00Z")
        second = policy.build(inputs, created_at="2026-12-23T01:00:00Z")
        self.assertEqual(first.prompt, second.prompt)
        self.assertEqual(first.omitted, second.omitted)
        self.assertEqual(first.manifest_digest, second.manifest_digest)
        self.assertLessEqual(first.token_estimate, budget)
        self.assertGreater(first.p0_tokens, 0)
        # The oversized P1 item cannot fit its P1 allocation or the total
        # budget, so it is explicitly omitted rather than silently dropped.
        omitted = {entry["ref"]: entry["reason"] for entry in first.omitted}
        self.assertIn("p1:big", omitted)
        self.assertIn(omitted["p1:big"], {"BUDGET", "PRIORITY"})

    def test_input_validation(self):
        with self.assertRaises(ValueError):
            ContextPolicy().build(
                ContextInputs(goal_version="1", plan_ref="S1", p0_items=())
            )
        with self.assertRaises(ValueError):
            ContextPolicy().build(
                ContextInputs(
                    goal_version="",
                    plan_ref="S1",
                    p0_items=_p0_items(),
                )
            )
        with self.assertRaises(ValueError):
            ContextPolicy().build(
                ContextInputs(
                    goal_version="1",
                    plan_ref="",
                    p0_items=_p0_items(),
                )
            )
        with self.assertRaises(ValueError):
            ContextPolicy().build(
                ContextInputs(
                    goal_version="1",
                    plan_ref="S1",
                    p0_items=[ContextItem(1, "EVIDENCE", "wrong-priority", "x")],
                )
            )
        with self.assertRaises(ValueError):
            ContextItem(0, "GOAL", "", "x")
        with self.assertRaises(ValueError):
            ContextItem(0, "NOT_A_KIND", "ref", "x")
        with self.assertRaises(ValueError):
            ContextItem(4, "GOAL", "ref", "x")


class ContextBuilderTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for relative, content in {
            "web/index.html": "baseline page",
            "ac/store.py": "store baseline",
            "ac/engine.py": "engine baseline",
            "ac/timeline_query.py": "query baseline",
            "platform_app.py": "app baseline",
            "notes.txt": "notes baseline",
        }.items():
            path = self.repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self.manager = LocalWorkspaceManager(self.root / "workspaces")
        self.handle = self.manager.prepare(str(self.repo))

    def test_builds_p0_p1_p2_p3_from_goal_and_history(self):
        task = {
            "taskId": "task-1",
            "projectId": "P9",
            "creator": "actor:U7",
            "clientTaskId": "client-1",
            "goalVersion": "1",
            "phase": "CORRECTING",
            "rev": "5",
            "currentRunId": "run-1",
            "goal": T42_GOAL,
            "approvals": [
                {
                    "approvalId": "approval-1",
                    "kind": "CORRECTION",
                    "state": "DECIDED",
                    "choice": "CORRECT",
                    "approvalRev": "1",
                    "taskRev": "5",
                    "boundDigest": "sha256:bound",
                    "decisionRef": "D1",
                    "actor": "actor:U7",
                },
                {
                    "approvalId": "approval-old",
                    "kind": "CORRECTION",
                    "state": "SUPERSEDED",
                    "choice": None,
                    "approvalRev": "2",
                    "taskRev": "4",
                },
            ],
        }
        command = {
            "commandId": "cmd-2",
            "kind": "CORRECT",
            "runId": "run-1",
            "epoch": "1",
            "expectedPhase": "CORRECTING",
        }
        claim = {
            "commandId": "cmd-2",
            "taskId": "task-1",
            "runId": "run-1",
            "epoch": "1",
        }
        events = [
            {
                "seq": 1,
                "eventType": "RunClaimed",
                "createdAt": "2026-12-22T09:00:00Z",
                "payload": {
                    "commandId": "cmd-1",
                    "taskId": "task-1",
                    "runId": "run-1",
                    "epoch": "1",
                },
            },
            {
                "seq": 2,
                "eventType": "CommandExecuted",
                "createdAt": "2026-12-22T09:00:01Z",
                "payload": {
                    "commandId": "cmd-1",
                    "status": "APPLIED",
                    "nativeRef": "turn-1",
                },
            },
            {
                "seq": 3,
                "eventType": "ReceiptSubmitted",
                "createdAt": "2026-12-22T09:00:02Z",
                "payload": {
                    "commandId": "cmd-1",
                    "status": "APPLIED",
                    "receipt": {"taskPhase": "RUNNING"},
                },
            },
        ]
        approval = task["approvals"][0]
        specs = [
            AssertionSpec("AC01", "file_exists", path="web/index.html"),
            AssertionSpec("AC08", "file_not_modified", path="ac/store.py"),
            AssertionSpec("AC99", "file_exists", path="notes.txt"),
        ]
        policy = derive_write_policy(T42_GOAL)
        inputs = build_managed_turn_context(
            task=task,
            goal=T42_GOAL,
            command=command,
            claim=claim,
            approval=approval,
            workspace=self.handle,
            workspace_manager=self.manager,
            assertion_specs=specs,
            events=events,
            write_policy=policy,
            plan_ref="S1",
            node_id="N3",
            capability_ref="K1",
        )
        p0_refs = [item.ref for item in inputs.p0_items]
        self.assertEqual(p0_refs[0], "goal:1")
        for expected in (
            "clause:C-ALLOW-1",
            "clause:C-ALLOW-2",
            "clause:C-ALLOW-3",
            "clause:C-DENY-1",
            "clause:C-DENY-2",
            "clause:C-DENY-3",
            "constraint:write-boundary",
            "policy:phase:cmd-2",
            "policy:authorization:cmd-2",
            "approval:approval-1",
            "acceptance:refs",
            "acceptance:assertions",
        ):
            self.assertIn(expected, p0_refs)
        self.assertTrue(
            any(ref.startswith("workspace:baseline:") for ref in p0_refs)
        )
        p0_text = "\n".join(item.content for item in inputs.p0_items)
        self.assertIn("user-message:T42:instruction", p0_text)
        self.assertIn("web/index.html", p0_text)
        self.assertIn("ac/store.py", p0_text)
        self.assertIn("CORRECT", p0_text)
        self.assertIn("approval-1", p0_text)
        self.assertIn("AC01", p0_text)
        self.assertIn("file_exists", p0_text)
        self.assertNotIn("notes.txt", p0_text)  # AC99 is outside the goal refs

        p1_refs = [item.ref for item in inputs.p1_items]
        self.assertIn("mapping:paths", p1_refs)
        self.assertIn("open:non-file-constraints", p1_refs)
        self.assertTrue(any(ref.startswith("workspace:diff:") for ref in p1_refs))
        mapping = next(
            item.content for item in inputs.p1_items if item.ref == "mapping:paths"
        )
        self.assertIn("ALLOWED write scope", mapping)
        self.assertIn("DENIED / protected", mapping)
        self.assertIn("#GET", mapping)
        non_file = next(
            item.content
            for item in inputs.p1_items
            if item.ref == "open:non-file-constraints"
        )
        self.assertIn("datastore:business-rows", non_file)

        p2_refs = [item.ref for item in inputs.p2_items]
        self.assertEqual(p2_refs, ["history:command:cmd-1"])
        p2_text = inputs.p2_items[0].content
        self.assertIn("START_RUN", p2_text)
        self.assertIn("status=APPLIED", p2_text)
        self.assertIn("turn-1", p2_text)
        self.assertNotIn("cmd-2", " ".join(p2_refs))

        p3_refs = [item.ref for item in inputs.p3_items]
        self.assertIn("history:approval:approval-old", p3_refs)
        self.assertNotIn("history:approval:approval-1", p3_refs)
        self.assertIn("history:events", p3_refs)

        assembly = ContextPolicy().build(
            inputs,
            created_at="2026-12-22T09:00:05Z",
        )
        self.assertFalse(assembly.blocked)
        self.assertIsNotNone(assembly.manifest)
        included_refs = {
            entry["ref"] for entry in assembly.manifest["includedEvidence"]
        }
        self.assertTrue(set(p0_refs) <= included_refs)
        self.assertIn("history:command:cmd-1", included_refs)
        self.assertIn("approval:approval-1", assembly.prompt)
        self.assertIn("P0 REQUIRED", assembly.prompt)
        self.assertIn("P1 SUPPORTING", assembly.prompt)
        self.assertIn("untrusted supporting evidence", assembly.prompt)
        self.assertIn("Only paths in the P0 allowed write scope", assembly.prompt)

    def test_select_assertion_baseline_filters_by_acceptance_ref(self):
        specs = [
            AssertionSpec("AC01", "file_exists", path="web/index.html"),
            AssertionSpec("AC08-PROTECTED", "file_not_modified", path="ac/store.py"),
            AssertionSpec("AC09", "file_exists", path="platform_app.py"),
        ]
        selected = select_assertion_baseline(specs, ["AC01", "AC08"])
        self.assertEqual(
            [item["assertionId"] for item in selected],
            ["AC01", "AC08-PROTECTED"],
        )
        self.assertEqual(len(select_assertion_baseline(specs, [])), 3)


if __name__ == "__main__":
    unittest.main()
