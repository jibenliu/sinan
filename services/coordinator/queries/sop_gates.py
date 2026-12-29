"""Pure SOP gate evaluation and stage selection."""

from __future__ import annotations

from typing import Any

from ..sops import GATE_KINDS as SOP_GATE_KINDS
from .approvals import _approval_invalid_reason


def _evaluate_sop_gates(
    *,
    definition: Any,
    workflow: Any,
    stages: dict[str, str],
    run: Any | None,
    run_state: str | None,
    latest_a1: Any | None,
    latest_a2: Any | None,
    a1_pending: bool,
    a2_pending: bool,
    a1_partial: bool = False,
    a2_partial: bool = False,
    a1_effective: str | None = None,
    a2_effective: str | None = None,
    latest_bundle: Any | None,
    bundles: list[Any],
    phase: str,
    current_eval: bool,
    task_id: str,
    goal_version: str,
    plan_id: str,
    start_cmds: list[Any],
) -> list[dict[str, Any]]:
    """Deterministic typed gate evaluation over the workflow edges."""
    gates_out: list[dict[str, Any]] = []
    known_when = {
        ("S00", "S10"): "G1-frozen",
        ("S10", "S20"): "W0-and-B0-ready",
        ("S20", "S30"): "analysis-available",
        ("S30", "S40"): "S1-valid",
        ("S40", "S45"): "conflict-detected",
        ("S40", "S60"): "writes-finished",
        ("S45", "S50"): "scene-stable",
        ("S50", "S40"): "CORRECT",
        ("S50", "S00"): "REPLAN",
        ("S60", "S40"): "fixable-failure",
        ("S60", "S45"): "protected-change",
        ("S60", "S70"): "all-required-assertions-pass",
        ("S70", "S40"): "RETURN",
        ("S70", "S80"): "ACCEPT",
    }
    known_edges = set()
    if isinstance(workflow, dict):
        known_edges = {
            (edge.get("from"), edge.get("to"))
            for edge in workflow.get("edges", [])
            if isinstance(edge, dict)
        }
    gate_defs = (
        definition["gates"]
        if isinstance(definition, dict) and "gates" in definition
        else []
    )
    for gate_def in gate_defs:
        source_id = gate_def.get("from")
        target_id = gate_def.get("to")
        kind = gate_def.get("kind", "MANUAL")
        predicate = str(gate_def.get("predicate", ""))
        gate_id = gate_def.get("gateId", f"E-{source_id}-{target_id}")
        src_state = stages.get(source_id, "NOT_STARTED")
        status = "NOT_APPLICABLE"
        reason: str | None = "STAGE_NOT_REACHED"
        refs: list[dict[str, str]] = []
        edge = (source_id, target_id)
        if edge not in known_edges:
            status = "UNKNOWN"
            reason = "UNKNOWN_GATE"
        elif gate_def.get("trigger") not in {
            "EVENT",
            "VERIFIER_RESULT",
            "USER_DECISION",
            "TIMEOUT",
            "MANUAL",
        }:
            status = "UNKNOWN"
            reason = "UNKNOWN_TRIGGER"
        elif edge in known_when and gate_def.get("when") != known_when[edge]:
            status = "UNKNOWN"
            reason = "UNKNOWN_PREDICATE"
        elif edge == ("S20", "S30") and src_state == "NOT_OBSERVABLE":
            status = "UNKNOWN"
            reason = "ANALYSIS_NOT_OBSERVABLE"
            refs = [{"kind": "PLAN", "id": plan_id}]
        elif src_state in {"NOT_STARTED", "NOT_OBSERVABLE"}:
            status = "NOT_APPLICABLE"
            reason = "STAGE_NOT_REACHED"
        elif kind not in SOP_GATE_KINDS or kind == "MANUAL":
            status = "UNKNOWN"
            reason = "UNKNOWN_GATE_KIND"
        elif edge == ("S00", "S10"):
            status = "PASS" if stages.get("S00") == "PASSED" else "WAITING"
            reason = "GOAL_AND_PLAN_FROZEN" if status == "PASS" else "GOAL_NOT_FROZEN"
            refs = [{"kind": "GOAL_VERSION", "id": goal_version}]
        elif edge == ("S10", "S20"):
            if stages.get("S10") == "BLOCKED":
                status = "FAIL"
                reason = "LEASE_NOT_ACTIVE"
            elif stages.get("S10") == "PASSED":
                status = "UNKNOWN"
                reason = "BASELINE_ANALYSIS_NOT_OBSERVABLE"
            refs = [{"kind": "RUN", "id": run["run_id"]}] if run is not None else []
        elif edge == ("S20", "S30"):
            status = "UNKNOWN"
            reason = "ANALYSIS_NOT_OBSERVABLE"
            refs = [{"kind": "PLAN", "id": plan_id}]
        elif edge == ("S30", "S40"):
            if run is None:
                status = "WAITING"
                reason = "RUN_NOT_CLAIMED"
            else:
                status = "PASS"
                reason = "PLAN_PINNED_AND_RUN_CLAIMED"
                refs = [
                    {"kind": "PLAN", "id": plan_id},
                    {"kind": "RUN", "id": run["run_id"]},
                ]
        elif edge == ("S40", "S45"):
            if stages.get("S45") in {"PASSED", "ACTIVE", "BLOCKED"}:
                status = "PASS"
                reason = "CONFLICT_OR_HOLD_OBSERVED"
                if latest_a1 is not None:
                    refs = [{"kind": "APPROVAL", "id": latest_a1["approval_id"]}]
            else:
                status = "NOT_APPLICABLE"
                reason = "NO_CONFLICT_EVENT"
        elif edge == ("S40", "S60"):
            if bundles or latest_a2 is not None:
                status = "PASS"
                reason = "IMPLEMENTATION_WRITES_FINISHED"
            elif stages.get("S40") in {"ACTIVE", "WAITING"}:
                status = "WAITING"
                reason = "WRITES_NOT_FINISHED"
            else:
                status = "NOT_APPLICABLE"
                reason = "STAGE_NOT_REACHED"
        elif edge == ("S45", "S50"):
            if current_eval and phase == "HOLDING" and not a1_pending:
                status = "WAITING"
                reason = "A1_NOT_OPENED"
            elif latest_a1 is not None:
                status = "PASS"
                reason = "A1_CORRECTION_OPENED"
                refs = [{"kind": "APPROVAL", "id": latest_a1["approval_id"]}]
            else:
                status = "NOT_APPLICABLE"
                reason = "SCENE_NOT_HELD"
        elif edge == ("S50", "S40"):
            if latest_a1 is not None and latest_a1["state"] == "DECIDED" and latest_a1["choice"] == "CORRECT":
                status = "PASS"
                reason = "A1_CORRECT"
                refs = [{"kind": "APPROVAL", "id": latest_a1["approval_id"]}]
            elif latest_a1 is not None and latest_a1["state"] == "PENDING" and a1_pending:
                status = "WAITING"
                reason = "APPROVAL_PARTIAL" if a1_partial else "APPROVAL_PENDING"
                refs = [{"kind": "APPROVAL", "id": latest_a1["approval_id"]}]
            elif latest_a1 is not None and _approval_invalid_reason(
                latest_a1,
                a1_effective,
            ):
                status = "FAIL"
                reason = _approval_invalid_reason(latest_a1, a1_effective)
                refs = [{"kind": "APPROVAL", "id": latest_a1["approval_id"]}]
            else:
                status = "NOT_APPLICABLE"
                reason = "A1_NOT_CORRECT"
        elif edge == ("S50", "S00"):
            if latest_a1 is not None and latest_a1["state"] == "DECIDED" and latest_a1["choice"] == "REPLAN":
                status = "PASS"
                reason = "A1_REPLAN"
                refs = [{"kind": "APPROVAL", "id": latest_a1["approval_id"]}]
            elif latest_a1 is not None and latest_a1["state"] == "PENDING" and a1_pending:
                status = "WAITING"
                reason = "APPROVAL_PARTIAL" if a1_partial else "APPROVAL_PENDING"
                refs = [{"kind": "APPROVAL", "id": latest_a1["approval_id"]}]
            elif latest_a1 is not None and _approval_invalid_reason(
                latest_a1,
                a1_effective,
            ):
                status = "FAIL"
                reason = _approval_invalid_reason(latest_a1, a1_effective)
                refs = [{"kind": "APPROVAL", "id": latest_a1["approval_id"]}]
            else:
                status = "NOT_APPLICABLE"
                reason = "A1_NOT_REPLAN"
        elif edge == ("S60", "S40"):
            if bundles or stages.get("S60") in {"ACTIVE", "PASSED", "UNVERIFIED"}:
                status = "UNKNOWN"
                reason = "VERIFICATION_LOOP_NOT_OBSERVABLE"
            else:
                status = "NOT_APPLICABLE"
                reason = "STAGE_NOT_REACHED"
        elif edge == ("S60", "S45"):
            if bundles or stages.get("S60") in {"ACTIVE", "PASSED", "UNVERIFIED"}:
                status = "UNKNOWN"
                reason = "PROTECTED_CHANGE_LOOP_NOT_OBSERVABLE"
            else:
                status = "NOT_APPLICABLE"
                reason = "STAGE_NOT_REACHED"
        elif edge == ("S60", "S70"):
            if latest_bundle is None:
                status = (
                    "WAITING"
                    if stages.get("S60") == "WAITING"
                    else "NOT_APPLICABLE"
                )
                reason = "EVIDENCE_MISSING"
            elif bool(latest_bundle["acceptance_eligible"]):
                status = "PASS"
                reason = "EVIDENCE_ELIGIBLE"
                refs = [
                    {
                        "kind": "EVIDENCE_BUNDLE",
                        "id": latest_bundle["bundle_id"],
                    }
                ]
            else:
                status = "FAIL"
                reason = "EVIDENCE_NOT_ELIGIBLE"
                refs = [
                    {
                        "kind": "EVIDENCE_BUNDLE",
                        "id": latest_bundle["bundle_id"],
                    }
                ]
        elif edge == ("S70", "S40"):
            if latest_a2 is not None and latest_a2["state"] == "DECIDED" and latest_a2["choice"] == "RETURN":
                status = "PASS"
                reason = "A2_RETURN"
                refs = [{"kind": "APPROVAL", "id": latest_a2["approval_id"]}]
            elif latest_a2 is not None and latest_a2["state"] == "PENDING" and a2_pending:
                status = "WAITING"
                reason = "APPROVAL_PARTIAL" if a2_partial else "APPROVAL_PENDING"
                refs = [{"kind": "APPROVAL", "id": latest_a2["approval_id"]}]
            elif latest_a2 is not None and _approval_invalid_reason(
                latest_a2,
                a2_effective,
            ):
                status = "FAIL"
                reason = _approval_invalid_reason(latest_a2, a2_effective)
                refs = [{"kind": "APPROVAL", "id": latest_a2["approval_id"]}]
            else:
                status = "NOT_APPLICABLE"
                reason = "A2_NOT_RETURN"
        elif edge == ("S70", "S80"):
            if latest_a2 is None:
                status = "NOT_APPLICABLE"
                reason = "A2_NOT_OPENED"
            elif latest_a2["state"] == "DECIDED" and latest_a2["choice"] == "ACCEPT":
                status = "PASS"
                reason = "A2_ACCEPT"
                refs = [{"kind": "APPROVAL", "id": latest_a2["approval_id"]}]
            elif a2_pending:
                status = "WAITING"
                reason = "APPROVAL_PARTIAL" if a2_partial else "APPROVAL_PENDING"
                refs = [{"kind": "APPROVAL", "id": latest_a2["approval_id"]}]
            elif _approval_invalid_reason(latest_a2, a2_effective):
                status = "FAIL"
                reason = _approval_invalid_reason(latest_a2, a2_effective)
                refs = [{"kind": "APPROVAL", "id": latest_a2["approval_id"]}]
            else:
                status = "FAIL"
                reason = "A2_NOT_ACCEPTED"
                refs = [{"kind": "APPROVAL", "id": latest_a2["approval_id"]}]
        else:
            status = "UNKNOWN"
            reason = "UNKNOWN_GATE"
        gates_out.append(
            {
                "gateId": gate_id,
                "from": source_id,
                "to": target_id,
                "kind": kind,
                "status": status,
                "refs": refs,
                "reasonCode": reason,
            }
        )
    return gates_out


def _select_current_sop_stage(
    *,
    stage_order: list[str],
    stage_state: dict[str, str],
    phase: str,
    current_eval: bool,
    a1_pending: bool,
    a2_pending: bool,
    latest_a1: Any | None,
    latest_a2: Any | None,
    latest_bundle: Any | None,
    return_applied: bool,
    impl_receipt_applied: bool,
    run: Any | None,
    run_state: str | None,
) -> str | None:
    def first_non_complete() -> str | None:
        for stage_id in stage_order:
            state = stage_state.get(stage_id, "NOT_STARTED")
            if state in {"PASSED", "NOT_OBSERVABLE"}:
                continue
            return stage_id
        return None

    if a2_pending:
        return "S70"
    if a1_pending:
        return "S50"
    if current_eval and phase == "HOLDING" and not a1_pending:
        return "S45"
    if (
        current_eval
        and phase == "WAITING_DECISION"
        and latest_a1 is not None
    ):
        # Decided or invalidated (expired/revoked/superseded) A1: the
        # decision gate is current, never the completed S40. Effective
        # pending A1 was already handled by a1_pending above.
        return "S50"
    if current_eval and phase in {"RUNNING", "CORRECTING"} and impl_receipt_applied:
        return "S40"
    if latest_bundle is not None and not bool(latest_bundle["acceptance_eligible"]):
        return "S60"
    if latest_bundle is not None:
        if current_eval and phase == "RUNNING" and return_applied:
            return "S40"
        if latest_a2 is not None:
            return "S70"
        return "S60"
    if current_eval and phase == "VERIFYING":
        return "S60"
    if run is not None and (run_state in {"STARTING", "ACTIVE"} or not impl_receipt_applied):
        return "S40"
    if current_eval and phase == "PREPARING":
        return "S40"
    if current_eval and phase == "QUEUED":
        return "S10"
    return first_non_complete()
