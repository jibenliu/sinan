"""Stage 10 opt-in P4 real-model cancel end-to-end probe.

NOT discovered by ``unittest`` (filename is not ``test_*``). It makes REAL
model calls and therefore requires explicit ``AC_RUN_REAL_MODEL=1``.

Flow per harness (host-local, real coordinator HTTP server + real NodeRunner +
real Codex/Claude adapter, temp repo/state):
  create task via POST /v1/tasks
  -> NodeRunner.step() claims START_RUN and starts a real long (no-tools) turn
  -> wait for the real adapter's active turn
  -> POST /v1/tasks/{id}/commands with P4 CANCEL_RUN
  -> runner's cancel watcher interrupts the active turn (Codex turn/interrupt /
     Claude SIGINT); START_RUN finishes REJECTED, never APPLIED
  -> verify task STOPPING, command PENDING, lease still present, run still ACTIVE
  -> runner.step() claims/executes the CANCEL_RUN control
  -> verify command APPLIED + D4 native receipt, task CANCELLED, run CLOSED,
     lease released, ControlCommandApplied/ControlLeaseReleased events.

No production semantics are changed. No credentials are printed; the auth
state is the host CLI login (summary only). Temporary state is deleted.

Usage:
  AC_RUN_REAL_MODEL=1 uv run python -m node.tests.p4_real_cancel_e2e \
      --harness codex [--out evidence/control-plane/p4-real-cancel-codex.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from node.adapters.claude import ClaudeCliHarnessAdapter
from node.adapters.codex import CodexAppServerClient, CodexHarnessAdapter
from node.adapters.sync import CoordinatorHttpClient
from node.core.application.verifier import AssertionSpec
from node.runner import NodeRunner, build_instruction_provider
from node.storage.sqlite.store import LocalNodeStore
from services.coordinator.api import CoordinatorApp, create_server
from services.coordinator.service import SequenceIdGenerator, TaskService
from services.coordinator.store import SqliteStore
from services.coordinator.tests.helpers import (
    goal_with_acceptance_refs,
    p2_request,
)

P4_CANCEL_KIND = "CANCEL_RUN"
NODE_ID = "N3"
PROJECT_ID = "P9"
TASK_ID = "task-1"


class _WallClock:
    """Real UTC wall clock for the coordinator service (no fake timestamps)."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _prompt(words: int) -> str:
    return (
        "Do not use any tools. Do not create or modify any files. This is a "
        "timeliness experiment for cancellation; the allowed-objects note is "
        "for a later step only. Start writing immediately. Write a detailed "
        f"essay of about {words} words explaining how ocean tides work, their "
        "astronomical causes and their daily patterns. Include the full essay "
        "in one response."
    )


def _json_safe(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return json.loads(json.dumps(value, default=str))


def _version(command: list[str]) -> dict[str, Any]:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        text = (result.stdout or result.stderr or "").strip().splitlines()
        return {"returncode": result.returncode, "version": text[0][:120] if text else ""}
    except Exception as error:  # pragma: no cover - environment detail
        return {"error": f"{type(error).__name__}: {error}"[:200]}


def _rows(store: Any, table: str, task_id: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in store.query_all(
            f"SELECT * FROM {table} WHERE task_id = ? ORDER BY rowid ASC",
            (task_id,),
        )
    ]


def _task_snapshot(
    service: Any,
    local_store: Any,
    task_id: str,
    *,
    startup_command_id: str,
    cancel_command_id: str | None = None,
) -> dict[str, Any]:
    task = service.get_task(task_id)
    commands = _rows(service.store, "commands", task_id)
    summary_commands = [
        {
            "commandId": row["command_id"],
            "kind": row["kind"],
            "status": row["status"],
            "runId": row["run_id"],
            "nativeReceipt": (
                json.loads(row["native_receipt_json"])
                if row.get("native_receipt_json")
                else None
            ),
        }
        for row in commands
    ]
    out: dict[str, Any] = {
        "phase": task.get("phase"),
        "rev": task.get("rev"),
        "approvals": [
            {
                "approvalId": item.get("approvalId"),
                "kind": item.get("kind"),
                "state": item.get("state"),
            }
            for item in task.get("approvals", [])
        ],
        "commands": summary_commands,
        "run": [
            {
                "runId": row.get("run_id"),
                "state": row.get("state"),
                "epoch": row.get("epoch"),
            }
            for row in _rows(service.store, "runs", task_id)
        ],
        "lease": local_store.get_current_lease(),
        "startupCommand": (
            service.get_command(startup_command_id)
            if startup_command_id
            else None
        ),
    }
    if cancel_command_id:
        out["cancelCommand"] = service.get_command(cancel_command_id)
    return _json_safe(out)


def _get_events(service: Any, local_store: Any, task_id: str) -> dict[str, Any]:
    node_events = _json_safe(local_store.events())
    coord_items: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(20):
        page = service.get_task_events(
            task_id,
            after_cursor=cursor,
            limit=100,
        )
        coord_items.extend(page.get("items", []))
        if not page.get("hasMore"):
            break
        cursor = page.get("nextCursor")
    outbox: list[dict[str, Any]] = []
    for raw_row in service.store.query_all(
        "SELECT * FROM outbox ORDER BY outbox_id ASC"
    ):
        row = dict(raw_row)
        payload: Any = row.get("payload_json")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = payload
        outbox.append(
            {
                "outboxId": row.get("outbox_id"),
                "aggregateType": row.get("aggregate_type"),
                "aggregateId": row.get("aggregate_id"),
                "eventType": row.get("event_type"),
                "createdAt": row.get("created_at"),
                "payload": payload,
            }
        )
    return {
        "nodeEvents": node_events,
        "nodeEventTypes": [event.get("eventType") for event in node_events],
        "coordinatorEvents": _json_safe(coord_items),
        "coordinatorEventTypes": [
            event.get("kind") or event.get("eventType") or event.get("type")
            for event in coord_items
        ],
        "coordinatorOutbox": _json_safe(outbox),
        "coordinatorOutboxTypes": [row.get("eventType") for row in outbox],
    }


def _wait_for(
    predicate: Any,
    timeout: float,
    *,
    thread: threading.Thread | None = None,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        if thread is not None and not thread.is_alive():
            return bool(predicate())
        time.sleep(0.02)
    return bool(predicate())


def run_harness(
    harness: str,
    *,
    words: int,
    wait_seconds: float,
    timeout: float,
) -> dict[str, Any]:
    prompt = _prompt(words)
    started_wall = _now()
    started = time.monotonic()
    report: dict[str, Any] = {
        "kind": "sinan-p4-real-cancel-e2e/v1",
        "harness": harness,
        "success": False,
        "startedAt": started_wall,
        "environment": {
            "host": "host-local (macOS), temp repo/state, no containers",
            "optIn": "AC_RUN_REAL_MODEL=1",
            "node": "real NodeRunner + real LocalNodeStore + real HTTP CoordinatorApp",
            "promptWords": words,
            "promptSha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "permissionMode": (
                "workspace-write + approvalPolicy=never"
                if harness == "codex"
                else "acceptEdits + --no-session-persistence"
            ),
            "versions": {
                "codex": _version(["codex", "--version"]),
                "claude": _version(["claude", "--version"]),
            },
        },
        "ids": {"nodeId": NODE_ID, "projectId": PROJECT_ID},
        "checks": {},
        "failures": [],
        "stages": {},
    }

    def check(name: str, condition: bool, detail: Any = "") -> None:
        report["checks"][name] = bool(condition)
        if not condition:
            report["failures"].append(f"{name}: {detail}")

    temporary = tempfile.TemporaryDirectory(prefix=f"sinan-p4-e2e-{harness}-")
    store = service = clock = None
    local_store = None
    server = None
    server_thread = None
    runner = None
    step_thread = None
    step_outcome: dict[str, Any] = {}
    adapter = None
    try:
        root = Path(temporary.name)
        repo = root / "repo"
        (repo / "web").mkdir(parents=True)
        (repo / "web" / "index.html").write_text(
            "baseline page for P4 cancel E2E\n", encoding="utf-8"
        )
        store = SqliteStore(":memory:")
        clock = _WallClock()
        service = TaskService(
            store,
            clock=clock,
            ids=SequenceIdGenerator(),
        )
        local_store = LocalNodeStore(":memory:")
        server = create_server(CoordinatorApp(service), host="127.0.0.1", port=0)
        server_thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05),
            daemon=True,
        )
        server_thread.start()
        host, port = server.server_address[:2]
        base_url = f"http://{host}:{port}"
        user = CoordinatorHttpClient(base_url)
        node_http = CoordinatorHttpClient(base_url, node_id=NODE_ID)

        request = p2_request()
        request["clientTaskId"] = f"stage10-p4-cancel-{harness}"
        request["harness"] = harness
        goal = goal_with_acceptance_refs("AC01")
        goal["instructionRef"] = prompt
        goal["allow"] = [goal["allow"][0]]
        goal["deny"] = []
        request["goal"] = goal
        created = user.create_task(
            request,
            actor="actor:U7",
            idempotency_key=f"stage10-p4-create-{harness}",
        )
        task_id = created.get("taskId", TASK_ID)
        report["ids"]["taskId"] = task_id
        report["ids"]["startupCommandId"] = created.get("commandId")
        report["stages"]["created"] = {
            "provider": "POST /v1/tasks",
            "taskId": task_id,
            "startupCommandId": created.get("commandId"),
            "response": _json_safe(created),
        }

        if harness == "codex":
            adapter = CodexHarnessAdapter(
                CodexAppServerClient(cwd=str(root)),
                instruction_provider=build_instruction_provider(node_http),
                approval_policy="never",
                sandbox="workspace-write",
                turn_timeout=timeout,
            )
        else:
            adapter = ClaudeCliHarnessAdapter(
                instruction_provider=build_instruction_provider(node_http),
                permission_mode="acceptEdits",
                turn_timeout=timeout,
                extra_args=["--no-session-persistence"],
            )
        runner = NodeRunner(
            coordinator=node_http,
            node_id=NODE_ID,
            capability_ref="K1",
            workspace_source=str(repo),
            workspace_root=str(root / "workspaces"),
            store=local_store,
            harness=adapter,
            assertion_specs=[
                AssertionSpec("AC01", "file_exists", path="web/index.html")
            ],
            clock=clock.now,
            poll_seconds=0,
            project_id=PROJECT_ID,
            harness_name=harness,
            cancel_poll_seconds=0.01,
        )

        def run_step() -> None:
            try:
                step_outcome["result"] = runner.step()
            except Exception as error:  # pragma: no cover - recorded below
                step_outcome["error"] = error

        step_thread = threading.Thread(target=run_step, daemon=True)
        step_thread.start()
        active_seen = _wait_for(
            lambda: bool(adapter.has_active_turn()),
            timeout=25.0,
            thread=step_thread,
        )
        active_at = time.monotonic()
        report["timings"] = {
            "activeSeenMs": int(round((active_at - started) * 1000)),
        }
        # Give the real model a moment to be genuinely generating before we
        # post the cancel; the prompt is deliberately long (no-tools essay).
        if active_seen:
            time.sleep(max(0.0, wait_seconds))
            report["timings"]["p4PostDelayMs"] = int(
                round((time.monotonic() - active_at) * 1000)
            )
        active_still = bool(adapter.has_active_turn()) if active_seen else False
        report["stages"]["active"] = {
            "activeSeen": active_seen,
            "activeAtP4Time": active_still,
            "stepThreadAliveAtP4Time": bool(step_thread.is_alive()),
            "taskPhase": service.get_task(task_id).get("phase"),
            "lease": local_store.get_current_lease(),
            "activeTurnInfo": (
                getattr(adapter, "active_turn_info", lambda: None)()
                if active_seen
                else None
            ),
        }
        check(
            "active_turn_started",
            active_seen and active_still and step_thread.is_alive(),
            "real turn was not active when the P4 request was to be posted",
        )
        if not active_seen or not active_still or not step_thread.is_alive():
            step_thread.join(timeout=10.0)
            report["stages"]["earlyTurnEnd"] = _json_safe(step_outcome)
            return report

        task_before = service.get_task(task_id)
        lease_before = local_store.get_current_lease()
        report["ids"]["runId"] = str(lease_before.get("runId") or "")
        report["ids"]["epoch"] = lease_before.get("epoch")
        run_id = str(lease_before.get("runId") or "")
        epoch = int(lease_before.get("epoch") or 0)
        cancel_key = f"stage10-p4-cancel-{harness}-{uuid.uuid4().hex[:8]}"
        p4_started = time.monotonic()
        try:
            p4 = user.request_command(
                task_id,
                expected_task_rev=int(task_before["rev"]),
                run_id=run_id,
                epoch=epoch,
                kind=P4_CANCEL_KIND,
                reason="Stage 10 real-model P4 cancel E2E",
                actor="actor:U7",
                idempotency_key=cancel_key,
            )
            report["ids"]["cancelCommandId"] = p4.get("commandId")
            report["stages"]["p4Posted"] = {
                "request": {
                    "method": "POST",
                    "path": f"/v1/tasks/{task_id}/commands",
                    "kind": P4_CANCEL_KIND,
                    "runId": run_id,
                    "epoch": epoch,
                    "expectedTaskRev": task_before["rev"],
                },
                "response": _json_safe(p4),
                "taskAfterPost": _task_snapshot(
                    service,
                    local_store,
                    task_id,
                    startup_command_id=created.get("commandId", ""),
                    cancel_command_id=p4.get("commandId"),
                ),
            }
            check("p4_posted", bool(p4.get("commandId")), p4)
            check(
                "p4_response_phase_stopping",
                p4.get("phase") == "STOPPING",
                p4.get("phase"),
            )
        except Exception as error:
            report["failures"].append(
                f"p4_request_error: {type(error).__name__}: {error}"
            )
            report["stages"]["p4Posted"] = {
                "error": f"{type(error).__name__}: {error}"
            }
            check("p4_posted", False, str(error))
            p4 = {}
        report["timings"]["p4RequestMs"] = int(
            round((time.monotonic() - p4_started) * 1000)
        )

        # The real adapter's interrupt should end START_RUN; the runner step
        # returns with START_RUN REJECTED and the control command still PENDING.
        step_thread.join(timeout=max(20.0, timeout))
        step_finished = time.monotonic()
        report["timings"]["turnStepFinishedMs"] = int(
            round((step_finished - started) * 1000)
        )
        report["timings"]["turnStepAfterP4Ms"] = int(
            round((step_finished - p4_started) * 1000)
        )
        step_alive = step_thread.is_alive()
        report["stages"]["afterTurnStep"] = {
            "threadAlive": step_alive,
            "stepOutcome": _json_safe(
                step_outcome.get("result")
                if "result" in step_outcome
                else {"error": str(step_outcome.get("error"))}
            ),
            "task": _task_snapshot(
                service,
                local_store,
                task_id,
                startup_command_id=created.get("commandId", ""),
                cancel_command_id=p4.get("commandId"),
            ),
            "events": _get_events(service, local_store, task_id),
        }
        if step_alive:
            report["failures"].append(
                "runner step did not finish after real interrupt"
            )
        startup_cmd = service.get_command(created["commandId"])
        report["commands"] = {
            "startup": startup_cmd,
            "cancel": (
                service.get_command(p4["commandId"])
                if p4.get("commandId")
                else None
            ),
        }
        task_after_turn = service.get_task(task_id)
        cancel_after_turn = report["commands"]["cancel"]
        check(
            "start_run_rejected_not_applied",
            startup_cmd.get("status") == "REJECTED",
            startup_cmd.get("status"),
        )
        check(
            "start_run_receipt_interrupted",
            "interrupt" in str(
                (startup_cmd.get("nativeReceipt") or {}).get("reason", "")
            ).lower(),
            startup_cmd.get("nativeReceipt"),
        )
        check(
            "task_stopping_after_turn",
            task_after_turn.get("phase") == "STOPPING",
            task_after_turn.get("phase"),
        )
        check(
            "cancel_pending_after_turn",
            bool(cancel_after_turn)
            and cancel_after_turn.get("status") == "PENDING",
            cancel_after_turn.get("status") if cancel_after_turn else None,
        )
        check(
            "lease_present_while_stopping",
            bool(local_store.get_current_lease()),
            local_store.get_current_lease(),
        )
        node_event_types = report["stages"]["afterTurnStep"]["events"][
            "nodeEventTypes"
        ]
        for event_type in (
            "NativeTurnInterruptSignalled",
            "NativeTurnInterrupted",
            "ContextManifestPublished",
            "ExecutionGuardPassed",
        ):
            check(
                f"event_after_turn_{event_type}",
                event_type in node_event_types,
                node_event_types,
            )

        # Second runner step: claim/execute the P4 control; D4 receipt;
        # STOPPING -> CANCELLED; run closed; lease released.
        control_started = time.monotonic()
        control = runner.step()
        report["timings"]["controlStepMs"] = int(
            round((time.monotonic() - control_started) * 1000)
        )
        report["stages"]["afterControlStep"] = {
            "tick": _json_safe(control.get("tick")),
            "actions": _json_safe(control.get("actions")),
            "task": _task_snapshot(
                service,
                local_store,
                task_id,
                startup_command_id=created.get("commandId", ""),
                cancel_command_id=p4.get("commandId"),
            ),
            "events": _get_events(service, local_store, task_id),
            "contextManifests": _json_safe(
                service.list_context_manifests(task_id)
            ),
        }
        final_commands = {
            "startup": service.get_command(created["commandId"]),
            "cancel": (
                service.get_command(p4["commandId"])
                if p4.get("commandId")
                else None
            ),
        }
        report["commands"] = _json_safe(final_commands)
        task_final = service.get_task(task_id)
        cancel_final = final_commands["cancel"]
        report["final"] = {
            "taskPhase": task_final.get("phase"),
            "lease": local_store.get_current_lease(),
            "runs": _rows(service.store, "runs", task_id),
            "commandStatuses": {
                key: value.get("status") if value else None
                for key, value in final_commands.items()
            },
            "nativeReceipt": (
                cancel_final.get("nativeReceipt") if cancel_final else None
            ),
        }
        report["ids"]["cancelReceipt"] = _json_safe(
            cancel_final.get("nativeReceipt") if cancel_final else None
        )
        check(
            "control_claimed_and_executed",
            p4.get("commandId")
            in (control.get("tick") or {}).get("claimed", []),
            (control.get("tick") or {}).get("claimed"),
        )
        check(
            "task_cancelled",
            task_final.get("phase") == "CANCELLED",
            task_final.get("phase"),
        )
        check(
            "cancel_command_applied",
            bool(cancel_final) and cancel_final.get("status") == "APPLIED",
            cancel_final.get("status") if cancel_final else None,
        )
        check(
            "d4_receipt_applied_reason",
            "native turn cancellation applied"
            in str(
                (cancel_final.get("nativeReceipt") or {}).get("reason", "")
            ).lower(),
            cancel_final.get("nativeReceipt") if cancel_final else None,
        )
        runs_final = _rows(service.store, "runs", task_id)
        check(
            "run_closed",
            bool(runs_final) and all(row.get("state") == "CLOSED" for row in runs_final),
            [row.get("state") for row in runs_final],
        )
        check(
            "lease_released",
            not local_store.get_current_lease(),
            local_store.get_current_lease(),
        )
        after_control_events = report["stages"]["afterControlStep"]["events"]
        for event_type in (
            "ControlCommandApplied",
            "ControlLeaseReleased",
        ):
            check(
                f"event_after_control_{event_type}",
                event_type in after_control_events["nodeEventTypes"],
                after_control_events["nodeEventTypes"],
            )
        # Commands ordered in the coordinator store: START_RUN REJECTED,
        # CANCEL_RUN APPLIED. No APPLIED for the interrupted original turn.
        command_pairs = [
            (row["kind"], row["status"])
            for row in _rows(service.store, "commands", task_id)
        ]
        report["final"]["commandPairs"] = command_pairs
        check(
            "commands_startup_rejected_cancel_applied",
            command_pairs
            == [("START_RUN", "REJECTED"), (P4_CANCEL_KIND, "APPLIED")],
            command_pairs,
        )
        report["success"] = all(report["checks"].values()) and not report[
            "failures"
        ]
        return report
    except Exception as error:
        report["failures"].append(
            f"scenario_error: {type(error).__name__}: {error}"
        )
        report["success"] = False
        return report
    finally:
        try:
            if runner is not None:
                runner.close()
        except Exception:
            pass
        if step_thread is not None:
            step_thread.join(timeout=10.0)
        try:
            if adapter is not None and step_thread is not None and step_thread.is_alive():
                close = getattr(adapter, "close", None)
                if callable(close):
                    close()
        except Exception:
            pass
        try:
            if server is not None:
                server.shutdown()
        except Exception:
            pass
        try:
            if server_thread is not None:
                server_thread.join(timeout=5.0)
        except Exception:
            pass
        try:
            if server is not None:
                server.server_close()
        except Exception:
            pass
        try:
            if local_store is not None:
                local_store.close()
        except Exception:
            pass
        try:
            if store is not None:
                store.close()
        except Exception:
            pass
        try:
            temporary.cleanup()
        except Exception:
            pass
        report["finishedAt"] = _now()
        report["elapsedMs"] = int(round((time.monotonic() - started) * 1000))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Stage 10 opt-in real-model P4 cancel E2E (requires "
            "AC_RUN_REAL_MODEL=1; makes real model calls; not unittest-discovered)."
        )
    )
    parser.add_argument("--harness", choices=["codex", "claude", "both"], default="codex")
    parser.add_argument("--words", type=int, default=2500)
    parser.add_argument("--wait-seconds", type=float, default=1.2)
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    if os.environ.get("AC_RUN_REAL_MODEL") != "1":
        print(
            "refusing to make real model calls: set AC_RUN_REAL_MODEL=1 to opt in",
            file=sys.stderr,
        )
        return 2
    names = ["codex", "claude"] if args.harness == "both" else [args.harness]
    report: dict[str, Any] = {
        "kind": "sinan-p4-real-cancel-e2e-set/v1",
        "generatedAt": _now(),
        "optIn": "AC_RUN_REAL_MODEL=1",
        "harnesses": {},
    }
    for name in names:
        print(f"running Stage 10 real P4 cancel E2E: {name}", flush=True)
        result = run_harness(
            name,
            words=args.words,
            wait_seconds=args.wait_seconds,
            timeout=args.timeout,
        )
        report["harnesses"][name] = result
        print(
            f"{name}: success={result.get('success')} checks="
            f"{sum(1 for value in result.get('checks', {}).values() if value)}/"
            f"{len(result.get('checks', {}))} failures={result.get('failures')}",
            flush=True,
        )
    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out_path}", flush=True)
    print(text, flush=True)
    return 0 if all(
        item.get("success") for item in report["harnesses"].values()
    ) else 1


if __name__ == "__main__":
    sys.exit(main())
