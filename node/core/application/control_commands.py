"""Apply control and steer commands without running a new harness turn."""

from __future__ import annotations

import json
from typing import Any, Mapping, TYPE_CHECKING

from node.core.ports.harness import (
    harness_has_active_turn,
    harness_supports_native_cancel,
    harness_supports_native_steer,
    interrupt_harness_turn,
)

from .command_policy import (
    NATIVE_CANCEL_APPLIED_REASON,
    NATIVE_CANCEL_UNSUPPORTED_REASON,
    NATIVE_STEER_UNSUPPORTED_REASON,
    REPLAN_APPLIED_REASON,
    STEER_NOT_DELIVERED_REASON,
    _approval_consumed_key,
    _stale_reason,
    steer_command_payload,
    steer_created_at_from_command,
    steer_state_key,
)

if TYPE_CHECKING:
    from .runtime import NodeRuntime


def cancel_is_approval_bound(
    runtime: NodeRuntime,
    command: dict[str, Any],
    now_text: str,
) -> bool:
    """Return True when a CANCEL_RUN is the A3 approval-bound command.

    A P4 CANCEL_RUN control is never approval-bound. An approval-bound
    CANCEL_RUN exists only after a CORRECTION approval was decided with
    choice CANCEL for this run, and it can be consumed only once. If the
    approval cannot be refreshed we keep the approval path so the command
    is retried instead of being misrouted into a degraded control receipt.
    """

    payload = command.get("payload") or {}
    run_id = payload.get("runId")
    if not isinstance(run_id, str) or not run_id:
        return False
    binding = runtime.store.get_approval_binding(run_id)
    if binding is None:
        return False
    approval_id = binding.get("approvalId")
    if not isinstance(approval_id, str) or not approval_id:
        return False
    if runtime.store.get_meta(_approval_consumed_key(approval_id)) is not None:
        return False
    try:
        approval = runtime.refresh_approval_binding(approval_id)
    except Exception as error:
        runtime._record(
            "ApprovalReadFailed",
            {
                "commandId": command.get("commandId"),
                "approvalId": approval_id,
                "error": str(error),
            },
            now_text,
        )
        return True
    return (
        approval.get("state") == "DECIDED"
        and approval.get("choice") == "CANCEL"
    )


def handle_control_command(
    runtime: NodeRuntime,
    command: dict[str, Any],
    now_text: str,
) -> dict[str, Any] | None:
    """Claim a P4 control command and send its D4 receipt directly.

    Control commands are not approval-bound: they are claimed (D3) and
    answered with a D4 receipt, without A4 consumption or a harness turn.
    The runner executes turns synchronously in this loop; an in-flight turn
    is interrupted by the runner's cancellation watcher before the control
    command is handled here. Native-capable harnesses (Codex/Claude)
    confirm REQUEST_STOP/CANCEL_RUN with an APPLIED receipt and release the
    lease; generic/fake harnesses without native cancellation report an
    explicit UNSUPPORTED receipt and keep their lease (task stays
    STOPPING). Idle cancellation (no active turn) follows the native
    APPLIED path for native-capable harnesses.

    REQUEST_REPLAN is handled as a state handoff: the coordinator has
    already returned the task to WAITING_DECISION and superseded pending
    approvals, and the node releases its old plan lease, reports APPLIED
    and waits for a revised goal (P3) to start a new run.
    """

    kind = command.get("kind")
    claim = runtime._claim(command, now_text, event_type="CommandClaimed")
    if claim is None:
        return None
    native_cancel = harness_supports_native_cancel(runtime.harness)
    if (
        native_cancel
        and kind in {"REQUEST_STOP", "CANCEL_RUN"}
        and harness_has_active_turn(runtime.harness) is True
    ):
        # Usually the runner watcher interrupts the turn first; this also
        # covers a concurrent runtime caller with a known active turn.
        interrupt_harness_turn(runtime.harness)
    if kind == "REQUEST_REPLAN":
        status = "APPLIED"
        reason: str | None = REPLAN_APPLIED_REASON
    elif kind in {"REQUEST_STOP", "CANCEL_RUN"}:
        if native_cancel:
            status = "APPLIED"
            reason = NATIVE_CANCEL_APPLIED_REASON
        else:
            status = "UNSUPPORTED"
            reason = NATIVE_CANCEL_UNSUPPORTED_REASON
    else:
        status = "UNSUPPORTED"
        reason = f"unsupported control command: {kind}"
    submit_control_receipt(
        runtime,
        command,
        claim,
        status=status,
        reason=reason,
        now_text=now_text,
    )
    if kind == "REQUEST_REPLAN" or (
        kind in {"REQUEST_STOP", "CANCEL_RUN"} and native_cancel
    ):
        # Lease-less control claims (a parked/old STOPPING run whose lease
        # expired) must not clear the node's current lease for a different
        # run (e.g. a newer task waiting at an approval). Only clear when
        # the claim carried the lease or the local lease belongs to this run.
        current_lease = runtime.store.get_current_lease()
        claim_lease = claim.get("lease")
        owns_current_lease = isinstance(claim_lease, dict) or (
            isinstance(current_lease, dict)
            and current_lease.get("runId") == claim.get("runId")
        )
        if owns_current_lease:
            runtime.store.set_current_lease({})
            runtime._record(
                "ControlLeaseReleased",
                {
                    "commandId": command["commandId"],
                    "kind": kind,
                    "runId": claim.get("runId"),
                    "status": status,
                    "reason": reason,
                },
                now_text,
            )
    return {"claimed": command["commandId"], "executed": None}


def handle_steer_run(
    runtime: NodeRuntime,
    command: dict[str, Any],
    now_text: str,
) -> dict[str, Any] | None:
    """Record a STEER_RUN receipt from watcher delivery state.

    STEER_RUN is a soft control: it never changes task/run/lease/approval
    state and never invokes a harness turn from the runtime. The runner's
    watcher (or its pre-turn stale sweep) records per-command state; this
    handler turns that state into D4 APPLIED/REJECTED/UNSUPPORTED/UNKNOWN.
    A record-only receipt is still submitted when D3 claim is impossible
    (for example after CANCELLED cleared the lease), but APPLIED is only
    emitted for a genuinely delivered turn id.
    """

    command_id = str(command.get("commandId") or "")
    payload = steer_command_payload(command)
    run_id = payload.get("runId")
    if not isinstance(run_id, str) or not run_id:
        run_id = command.get("runId")
    if not isinstance(run_id, str) or not run_id:
        run_id = None
    state = read_steer_state(runtime, command_id)
    if state is None:
        if harness_supports_native_steer(runtime.harness):
            status = "REJECTED"
            reason = STEER_NOT_DELIVERED_REASON
            event_type = "SteerStale"
        else:
            status = "UNSUPPORTED"
            reason = NATIVE_STEER_UNSUPPORTED_REASON
            event_type = "SteerUnsupported"
        runtime._record(
            event_type,
            {
                "commandId": command_id,
                "runId": run_id,
                "status": status,
                "reason": reason,
                "createdAt": steer_created_at_from_command(command),
                "turnId": None,
                "turnStartedAt": None,
            },
            now_text,
        )
        native_ref = None
    else:
        status, native_ref, reason = steer_outcome_from_state(
            runtime,
            state
        )

    claim = runtime._claim(
        command,
        now_text,
        event_type="CommandClaimed",
        update_lease=False,
    )
    if claim is not None:
        receipt_run_id = claim.get("runId")
        receipt_epoch = claim.get("epoch")
    else:
        receipt_run_id = run_id
        receipt_epoch = payload.get("epoch", command.get("epoch"))
    try:
        epoch = int(receipt_epoch)
    except (TypeError, ValueError):
        epoch = None
    if (
        not isinstance(receipt_run_id, str)
        or not receipt_run_id
        or epoch is None
    ):
        runtime._record(
            "SteerReceiptSkipped",
            {
                "commandId": command_id,
                "status": status,
                "reason": "command runId/epoch is unavailable for receipt",
            },
            now_text,
        )
        return {
            "claimed": command_id if claim is not None else None,
            "executed": None,
        }
    submit_control_receipt(
        runtime,
        command,
        {"runId": receipt_run_id, "epoch": epoch},
        status=status,
        reason=reason,
        native_ref=native_ref,
        now_text=now_text,
    )
    return {
        "claimed": command_id if claim is not None else None,
        "executed": None,
    }


def read_steer_state(runtime: NodeRuntime, command_id: str) -> dict[str, Any] | None:
    raw = runtime.store.get_meta(steer_state_key(command_id), "")
    if not raw:
        return None
    try:
        state = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def steer_outcome_from_state(
    runtime: NodeRuntime,
    state: Mapping[str, Any],
) -> tuple[str, str | None, str | None]:
    local_status = str(state.get("status") or "").strip().upper()
    turn_id = state.get("turnId")
    turn_id = turn_id if isinstance(turn_id, str) and turn_id else None
    reason = state.get("reason")
    reason = reason if isinstance(reason, str) and reason else None
    if local_status == "DELIVERED":
        if turn_id:
            return (
                "APPLIED",
                turn_id,
                reason or "steer delivered to active turn",
            )
        return (
            "UNKNOWN",
            None,
            "steer was reported delivered without a turnId",
        )
    if local_status == "STALE":
        return "REJECTED", None, _stale_reason(reason)
    if local_status == "UNSUPPORTED":
        return (
            "UNSUPPORTED",
            None,
            reason or NATIVE_STEER_UNSUPPORTED_REASON,
        )
    if local_status in {"ERROR", "UNKNOWN"}:
        return (
            "UNKNOWN",
            None,
            reason or "steer delivery outcome is uncertain",
        )
    return (
        "UNKNOWN",
        None,
        f"unrecognized steer delivery state: {local_status or 'missing'}",
    )


def submit_control_receipt(
    runtime: NodeRuntime,
    command: dict[str, Any],
    claim: dict[str, Any],
    *,
    status: str,
    reason: str | None,
    native_ref: str | None = None,
    now_text: str,
) -> dict[str, Any]:
    if status not in {"APPLIED", "REJECTED", "UNKNOWN", "UNSUPPORTED"}:
        raise ValueError(
            "control receipt status must be APPLIED, REJECTED, UNKNOWN "
            "or UNSUPPORTED"
        )
    receipt = runtime.coordinator.submit_receipt(
        command["commandId"],
        run_id=claim["runId"],
        epoch=int(claim["epoch"]),
        receipt_seq=f"{command['commandId']}:1",
        status=status,
        native_ref=native_ref,
        observed_at=now_text,
        reason=reason,
    )
    runtime.store.mark_receipt(
        command["commandId"],
        receipt,
        now=now_text,
    )
    outcome_event = {
        "APPLIED": "ControlCommandApplied",
        "REJECTED": "ControlCommandRejected",
        "UNKNOWN": "ControlCommandUnknown",
        "UNSUPPORTED": "ControlCommandUnsupported",
    }[status]
    runtime._record(
        outcome_event,
        {
            "commandId": command["commandId"],
            "kind": command.get("kind"),
            "status": status,
            "reason": reason,
            "receipt": receipt,
        },
        now_text,
    )
    runtime._record(
        "ReceiptSubmitted",
        {
            "commandId": command["commandId"],
            "status": status,
            "receipt": receipt,
        },
        now_text,
    )
    return receipt
