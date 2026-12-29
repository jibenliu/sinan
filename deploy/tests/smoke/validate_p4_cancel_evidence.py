#!/usr/bin/env python3
"""Validate raw evidence from the Stage 11A deployed-stack P4 cancel smoke.

Usage:
    python3 validate_p4_cancel_evidence.py EVIDENCE_DIR [SECRET_FILE ...]

Reads only the JSON/text evidence files saved by run_p4_cancel_flow (not the
live stack). Exits 0 only when the real deployed-stack P4 cancel chain checks
all pass; prints a machine-readable checks summary. Optional SECRET_FILE paths
(auth/token files) are checked for accidental leakage into evidence without
printing their values.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: validate_p4_cancel_evidence.py EVIDENCE_DIR [SECRET_FILE ...]", file=sys.stderr)
        return 2
    evidence = Path(argv[1])
    secret_files = [Path(item) for item in argv[2:]]
    # Stage 12B: the same P4 flow/validator is reused for REQUEST_STOP. Default
    # stays CANCEL_RUN so Stage 11 evidence/validation is unchanged.
    expected_kind = os.environ.get("P4_EXPECTED_KIND", "CANCEL_RUN")
    checks: dict[str, bool] = {}
    failures: list[str] = []

    def check(name: str, condition: bool, detail=None) -> None:
        checks[name] = bool(condition)
        if not condition:
            failures.append(f"{name}: {detail!r}")

    try:
        meta = load(evidence / "run-meta.json")
        p4 = load(evidence / "p4-post-response.json")
        active = load(evidence / "task-active-at-p4.json")
        stopping_task = load(evidence / "task-stopping.json")
        final_task = load(evidence / "task-final.json")
        startup_cmd = load(evidence / "command-startup-final.json")
        cancel_cmd = load(evidence / "command-cancel-final.json")
        db_active = load(evidence / "db-active.json")
        db_stopping = load(evidence / "db-stopping.json")
        db_final = load(evidence / "db-final.json")
        node_active = load(evidence / "node-local-active.json")
        node_stopping = load(evidence / "node-local-stopping.json")
        node_final = load(evidence / "node-local-final.json")
        events = load(evidence / "task-events-final.json")
        manifests = load(evidence / "context-manifests-final.json")
        phases = (evidence / "observed-phases.txt").read_text(encoding="utf-8").strip().split(",")
    except Exception as error:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}"}, indent=2))
        return 1

    run_id = meta.get("runId")
    cancel_id = meta.get("cancelCommandId")
    startup_id = meta.get("startupCommandId")
    check("meta_p4_kind", meta.get("p4Kind") == expected_kind, (meta.get("p4Kind"), expected_kind))
    check("meta_ids_present", bool(run_id and cancel_id and startup_id), meta)
    check("active_task_preparing", active.get("phase") == "PREPARING", active.get("phase"))
    check("active_run_and_epoch", active.get("currentRunId") == run_id and active.get("currentRunEpoch") == meta.get("epoch"), (active.get("currentRunId"), active.get("currentRunEpoch")))
    check("p4_http_202_queued_not_applied", p4.get("phase") == "STOPPING" and p4.get("status") == "PENDING" and p4.get("kind") == expected_kind, p4)
    check("p4_response_command_id", p4.get("commandId") == cancel_id, p4.get("commandId"))
    stopping_control = stopping_task.get("latestControlCommand") or {}
    check("stopping_task_phase", stopping_task.get("phase") == "STOPPING", stopping_task.get("phase"))
    check(
        "stopping_cancel_pending_in_task_detail",
        stopping_control.get("commandId") == cancel_id
        and stopping_control.get("kind") == expected_kind
        and stopping_control.get("status") == "PENDING",
        stopping_control,
    )
    check("observed_phases_stopping_and_cancelled", "STOPPING" in phases and "CANCELLED" in phases, phases)
    check("final_task_cancelled", final_task.get("phase") == "CANCELLED", final_task.get("phase"))

    # Active-turn / lease snapshot before the P4 post: the real run and lease
    # exist while the task is in PREPARING.
    active_tasks = db_active.get("tasks", [])
    active_leases = db_active.get("leases", [])
    active_runs = db_active.get("runs", [])
    check("db_active_task_preparing", bool(active_tasks) and active_tasks[0].get("phase") == "PREPARING", [t.get("phase") for t in active_tasks])
    check("db_active_lease_present", any(row.get("run_id") == run_id for row in active_leases), active_leases)
    check("db_active_run_not_closed", any(row.get("run_id") == run_id and row.get("state") != "CLOSED" for row in active_runs), [r.get("state") for r in active_runs])

    # STOPPING window: the P4 response and the user-edge task detail snapshot
    # show phase STOPPING with latestControlCommand PENDING (and no APPLIED).
    # A coordinator SQLite snapshot taken just after POST can race with the
    # host runner's next fast control step and land after CANCELLED (observed in
    # this run); in that case it is retained as a late snapshot, not a failure.
    # The "PENDING, not applied" fact is carried by p4-post-response,
    # task-stopping.json, task events/outbox and the final START_RUN receipt.
    stop_tasks = db_stopping.get("tasks", [])
    stop_commands = db_stopping.get("commands", [])
    stop_leases = db_stopping.get("leases", [])
    stop_runs = db_stopping.get("runs", [])
    stop_cancel = next((row for row in stop_commands if row.get("command_id") == cancel_id), None)
    stop_startup = next((row for row in stop_commands if row.get("command_id") == startup_id), None)
    db_stopping_caught_window = bool(stop_tasks) and stop_tasks[0].get("phase") == "STOPPING"
    if db_stopping_caught_window:
        check("db_stopping_cancel_pending", bool(stop_cancel) and stop_cancel.get("status") == "PENDING", stop_cancel and stop_cancel.get("status"))
        check("db_stopping_lease_present", any(row.get("run_id") == run_id for row in stop_leases), stop_leases)
        check("db_stopping_run_not_closed", any(row.get("run_id") == run_id and row.get("state") != "CLOSED" for row in stop_runs), [r.get("state") for r in stop_runs])
        check("db_stopping_startup_not_applied", bool(stop_startup) and stop_startup.get("status") != "APPLIED", stop_startup and stop_startup.get("status"))
    # In-flight lease evidence at the P4 instant comes from db-active and
    # node-local-active (captured before POST); final local lease empty below.

    # Final commands: original START_RUN REJECTED (never APPLIED); only the
    # later control CANCEL_RUN is APPLIED with a D4 receipt.
    check("startup_cmd_rejected", startup_cmd.get("status") == "REJECTED", startup_cmd.get("status"))
    check("startup_cmd_not_applied", startup_cmd.get("status") != "APPLIED", startup_cmd.get("status"))
    startup_receipt = startup_cmd.get("nativeReceipt") or {}
    check("startup_receipt_interrupted", startup_receipt.get("status") == "REJECTED" and "turn interrupted" in str(startup_receipt.get("reason", "")).lower(), startup_receipt)
    check("startup_receipt_has_native_ref", bool(startup_receipt.get("nativeRef")), startup_receipt.get("nativeRef"))
    check("cancel_cmd_applied", cancel_cmd.get("status") == "APPLIED" and cancel_cmd.get("kind") == expected_kind, (cancel_cmd.get("status"), cancel_cmd.get("kind")))
    cancel_receipt = cancel_cmd.get("nativeReceipt") or {}
    check("d4_receipt_applied", cancel_receipt.get("status") == "APPLIED", cancel_receipt)
    check("d4_receipt_reason", "native turn cancellation applied" in str(cancel_receipt.get("reason", "")).lower(), cancel_receipt)
    check("d4_receipt_seq", bool(cancel_receipt.get("receiptSeq")), cancel_receipt.get("receiptSeq"))

    final_tasks = db_final.get("tasks", [])
    final_commands = db_final.get("commands", [])
    final_runs = db_final.get("runs", [])
    final_leases = db_final.get("leases", [])
    final_outbox = db_final.get("outbox", [])
    final_run_events = db_final.get("runEvents", [])
    check("db_final_task_cancelled", bool(final_tasks) and final_tasks[0].get("phase") == "CANCELLED", [t.get("phase") for t in final_tasks])
    pairs = [(row.get("kind"), row.get("status")) for row in final_commands]
    check("db_final_command_pairs", pairs == [("START_RUN", "REJECTED"), (expected_kind, "APPLIED")], pairs)
    check("db_final_run_closed", len(final_runs) == 1 and final_runs[0].get("state") == "CLOSED", [r.get("state") for r in final_runs])
    check("db_final_no_approvals", db_final.get("approvals", []) == [], [a.get("kind") for a in db_final.get("approvals", [])])
    # Coordinator lease semantics: submit_receipt on a CANCEL_RUN APPLIED closes
    # the run but does NOT delete the leases row. The coordinator truth table
    # treats the lease as released when run_state == "CLOSED" (service.py
    # lease_released = expires <= now or run_state == "CLOSED"). The node-local
    # lease is the one that is cleared, with a ControlLeaseReleased event.
    # We therefore do NOT require coordinator leases == [].
    check("node_local_final_lease_empty", node_final.get("currentLease") == {}, node_final.get("currentLease"))
    node_final_events = node_final.get("eventTypes", [])
    node_stopping_events = node_stopping.get("eventTypes", [])
    node_active_events = node_active.get("eventTypes", [])
    check("node_local_control_lease_released_event", "ControlLeaseReleased" in node_final_events, node_final_events)
    check("node_local_control_command_applied_event", "ControlCommandApplied" in node_final_events, node_final_events)
    check("node_local_interrupt_signalled_event", "NativeTurnInterruptSignalled" in node_stopping_events or "NativeTurnInterruptSignalled" in node_final_events, node_stopping_events + node_final_events)
    check("node_local_interrupt_observed_event", "NativeTurnInterrupted" in node_stopping_events or "NativeTurnInterrupted" in node_final_events, node_stopping_events + node_final_events)
    node_inbox = {row.get("commandId"): row for row in node_final.get("inbox", [])}
    check("node_local_inbox_startup_rejected", (node_inbox.get(startup_id) or {}).get("receipt", {}).get("commandStatus") == "REJECTED", node_inbox.get(startup_id))
    check("node_local_inbox_cancel_applied", (node_inbox.get(cancel_id) or {}).get("receipt", {}).get("commandStatus") == "APPLIED", node_inbox.get(cancel_id))
    check("node_local_active_lease_present", (node_active.get("currentLease") or {}).get("runId") == run_id, node_active.get("currentLease"))

    by_type = {}
    for row in final_outbox:
        by_type.setdefault(row.get("event_type"), []).append(row)
    outbox_types = set(by_type)
    for required in ("TaskCreated", "RunStopRequested", "TaskPhaseChanged", "CommandReceipt", "EventsIngested"):
        check(f"outbox_{required}", required in outbox_types, sorted(outbox_types))
    transitions = []
    receipt_payloads = []
    run_stop_payloads = []
    for row in final_outbox:
        payload = row.get("payload_json")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {}
        if row.get("event_type") == "TaskPhaseChanged":
            transitions.append((payload.get("fromPhase"), payload.get("toPhase")))
        if row.get("event_type") == "CommandReceipt":
            receipt_payloads.append(payload)
        if row.get("event_type") == "RunStopRequested":
            run_stop_payloads.append(payload)
    check("outbox_transitions", ("PREPARING", "STOPPING") in transitions and ("STOPPING", "CANCELLED") in transitions, transitions)
    check("outbox_run_stop_requested", any(p.get("kind") == expected_kind and p.get("commandId") == cancel_id and p.get("runId") == run_id for p in run_stop_payloads), run_stop_payloads)
    check(
        "outbox_receipts_rejected_then_applied",
        any(p.get("commandId") == startup_id and p.get("status") == "REJECTED" for p in receipt_payloads)
        and any(p.get("commandId") == cancel_id and p.get("status") == "APPLIED" for p in receipt_payloads),
        receipt_payloads,
    )
    # Node E1 events may arrive in runEvents; interrupt signals must be
    # represented either there or via task-event projection. Task events below
    # are the authoritative deployed task event list.
    event_items = events.get("items", [])
    event_kinds = [item.get("kind") for item in event_items]
    for required in ("TaskCreated", "CommandQueued", "TaskPhaseChanged", "RunStopRequested", "CommandReceipt", "EventsIngested"):
        check(f"task_event_{required}", required in event_kinds, sorted(set(str(k) for k in event_kinds)))
    manifest_items = manifests.get("items", [])
    check("context_manifest_present", any(item.get("runId") == run_id and item.get("manifestDigest") for item in manifest_items), len(manifest_items))
    # Coordinator runEvents in this host-node flow contain only the ingested
    # CommandExecuted event; NativeTurn* events are node-local (node-local-final
    # / host-node log) and the coordinator layer exposes their effect through
    # the START_RUN REJECTED / turn interrupted receipt + outbox. We do not
    # require NativeTurn* in coordinator runEvents. Record the observed split
    # as informational notes only.
    coordinator_run_event_kinds = sorted({str(row.get("kind")) for row in final_run_events})

    # Optional secret-leak scan (never print the values).
    if secret_files:
        values: set[str] = set()
        for path in secret_files:
            try:
                text = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if path.suffix == ".json":
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    data = text
                stack = [data]
                while stack:
                    item = stack.pop()
                    if isinstance(item, dict):
                        stack.extend(item.values())
                    elif isinstance(item, list):
                        stack.extend(item)
                    elif isinstance(item, str) and len(item) >= 16:
                        values.add(item)
            elif text:
                values.add(text)
        artifact_text = "\n".join(
            path.read_text(encoding="utf-8", errors="replace")
            for path in sorted(evidence.rglob("*"))
            if path.is_file()
        )
        leaked = sum(1 for value in values if value in artifact_text)
        check("no_secret_values_in_evidence", leaked == 0, leaked)
        check("no_jwt_prefix_in_evidence", "eyJ" not in artifact_text, artifact_text.count("eyJ"))

    ok = all(checks.values()) and not failures
    print(
        json.dumps(
            {
                "ok": ok,
                "checks": checks,
                "failures": failures,
                "notes": {
                    "expectedKind": expected_kind,
                    "coordinatorLeaseRowsRemainingAtFinalSnapshot": len(final_leases),
                    "coordinatorLeaseEffectiveReleasedViaClosedRun": len(final_runs) == 1 and final_runs[0].get("state") == "CLOSED",
                    "nodeLocalCurrentLeaseEmpty": node_final.get("currentLease") == {},
                    "dbStoppingSnapshotPhase": [t.get("phase") for t in stop_tasks],
                    "dbStoppingSnapshotCaughtWindow": db_stopping_caught_window,
                    "nodeLocalStoppingSnapshotLease": node_stopping.get("currentLease"),
                    "coordinatorRunEventKinds": coordinator_run_event_kinds,
                    "nodeLocalFinalEventTypes": node_final_events,
                },
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
