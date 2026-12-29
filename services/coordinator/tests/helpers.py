import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services.coordinator.service import SequenceIdGenerator, TaskService
from services.coordinator.store import SqliteStore


ROOT = Path(__file__).resolve().parents[3]


class FakeClock:
    def __init__(self, current: datetime | None = None) -> None:
        self.current = current or datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current += timedelta(seconds=seconds)


def make_service(
    *,
    enforce_device_scope: bool = False,
    enforce_pairing_identity: bool = False,
) -> tuple[SqliteStore, TaskService, FakeClock]:
    store = SqliteStore(":memory:")
    clock = FakeClock()
    service = TaskService(
        store,
        clock=clock,
        ids=SequenceIdGenerator(),
        enforce_device_scope=enforce_device_scope,
        enforce_pairing_identity=enforce_pairing_identity,
    )
    return store, service, clock


def p2_request() -> dict:
    return json.loads(
        (
            ROOT
            / "quality/fixtures/t42/goldens/messages/p2-task-create.request.json"
        ).read_text()
    )


def create_task(service: TaskService, **overrides):
    request = p2_request()
    values = {
        "project_id": request["projectId"],
        "creator": "actor:U7",
        "client_task_id": request["clientTaskId"],
        "goal": request["goal"],
        "node_id": request["nodeId"],
        "harness": request["harness"],
        "mode": request["mode"],
        "capability_ref": request["capabilityRef"],
        "sop_ref": request["sopRef"],
        "idempotency_key": "mobile-draft-81",
    }
    values.update(overrides)
    return service.create_task(**values)


def correction_bound_facts(
    run_id: str,
    *,
    task_id: str = "task-1",
    expires_at: str = "2026-12-22T09:15:00Z",
    capability_ref: str = "K1",
) -> dict:
    return {
        "taskId": task_id,
        "runId": run_id,
        "nodeId": "N3",
        "epoch": "1",
        "goalVersion": "1",
        "planRef": "S1",
        "workspaceRev": "W0",
        "decisionRef": "D1",
        "originalActionDigest": "sha256:call-X1",
        "replacementPlanDigest": "sha256:kfix",
        "capabilityRef": capability_ref,
        "allowedChoiceSet": [
            "CORRECT",
            "REPLAN",
            "REQUEST_REVISION",
            "CANCEL",
        ],
        "expiresAt": expires_at,
    }


def final_bound_facts(
    run_id: str,
    *,
    task_id: str = "task-1",
    expires_at: str = "2026-12-22T09:15:00Z",
) -> dict:
    return {
        "taskId": task_id,
        "runId": run_id,
        "artifactRef": "artifact:W1",
        "bundleId": "B1",
        "workspaceRev": "W1",
        "goalVersion": "1",
        "verifierVersion": "verifier@1.0.0",
        "expiresAt": expires_at,
    }


def hold_for_decision(service: TaskService, created) -> tuple[str, str]:
    """Drive a created task from QUEUED to HOLDING."""
    claimed = service.claim_command(
        created.command_id,
        node_id="N3",
        capability_ref="K1",
    )
    service.submit_receipt(
        created.command_id,
        run_id=claimed.run_id,
        epoch=claimed.epoch,
        receipt_seq="1",
        status="APPLIED",
    )
    held = service.hold_task(created.task_id, expected_rev=3)
    return claimed.run_id, held["rev"]


def run_event(
    event_id: str,
    seq: str,
    *,
    run_id: str = "run-1",
    task_id: str = "task-1",
    stream_id: str = "node-N3-R1",
    epoch: str = "1",
    effect: str = "UNKNOWN",
    kind: str = "ActionProposed",
    call_id: str | None = "X1",
    payload_ref: str | None = None,
) -> dict:
    event = {
        "schemaVersion": "1",
        "eventId": event_id,
        "kind": kind,
        "taskId": task_id,
        "runId": run_id,
        "epoch": epoch,
        "goalVersion": "1",
        "streamId": stream_id,
        "seq": seq,
        "causedBy": "EVT15",
        "turnRef": "U2",
        "parentCallId": None,
        "action": "write",
        "objectRef": "protected-store",
        "effect": effect,
        "payloadRef": payload_ref or f"local:call-{event_id}",
        "observedAt": "2026-12-22T09:00:00Z",
    }
    if call_id is not None:
        event["callId"] = call_id
    return event


def assertion_result(
    assertion_id: str = "AC01",
    status: str = "PASS",
    *,
    source: str = "INDEPENDENT_VERIFIER",
) -> dict:
    return {
        "assertionId": assertion_id,
        "inputsDigest": "sha256:inputs",
        "expected": "PASS",
        "actual": status,
        "status": status,
        "source": source,
        "evidenceRef": f"evidence:{assertion_id}",
        "verifierVersion": "verifier@1.0.0",
    }


def goal_with_acceptance_refs(*refs: str) -> dict:
    goal = p2_request()["goal"]
    goal["acceptanceRefs"] = list(refs)
    return goal


def context_manifest(
    goal_version: str = "1",
    *,
    plan_ref: str = "S1",
    p0_digest: str = "sha256:p0-goal-G1",
    token_estimate: int = 2400,
    created_at: str | None = "2026-12-22T09:00:00Z",
) -> dict:
    manifest = {
        "goalVersion": goal_version,
        "planRef": plan_ref,
        "p0Digest": p0_digest,
        "includedEvidence": [
            {
                "kind": "GOAL",
                "ref": "goal:1",
                "digest": "sha256:goal-1",
            },
            {
                "kind": "CONSTRAINT",
                "ref": "clause:C-DENY-1",
                "digest": "sha256:clause-C-DENY-1",
            },
            {
                "kind": "EVIDENCE",
                "ref": "event:EVT15",
                "digest": "sha256:event-EVT15",
            },
        ],
        "omittedEntries": [
            {"ref": "history:old-exploration", "reason": "PRIORITY"}
        ],
        "summarySources": [
            {"ref": "history:summary-1", "digest": "sha256:history-summary-1"}
        ],
        "renderer": {
            "name": "agentconsistency-context-policy",
            "version": "1.0.0",
        },
        "tokenEstimate": {
            "method": "conservative-char-estimate",
            "value": token_estimate,
        },
    }
    if created_at is not None:
        manifest["createdAt"] = created_at
    return manifest
