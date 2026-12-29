"""Project SOP state from a single authorized set of facts, without database access."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..service.values import _parse_time
from ..sops import SOP_STAGE2_PROFILE
from .approvals import _approval_invalid_message, _approval_invalid_reason
from .evidence import _json_projection_list
from .sop_gates import _evaluate_sop_gates, _select_current_sop_stage


def project_task_sop(
    *,
    task_id: str,
    task_rev: str,
    task_row: Any,
    goal_version: str,
    plan_row: Any,
    sop_row: Any | None,
    definition: Any,
    workflow: dict[str, Any] | None,
    run: Any | None,
    run_summary: dict[str, Any] | None,
    lease_row: Any | None,
    approvals: list[Any],
    decision_map: dict[str, list[dict[str, Any]]],
    commands: list[Any],
    bundles: list[Any],
    conflict_reasons: list[str],
    current_eval: bool,
    facts_cursor: str,
    now: datetime,
    now_iso: str,
) -> dict[str, Any]:
    # --- Truth-table facts --------------------------------------
    phase = str(task_row["phase"])
    terminal_block = current_eval and phase in {
        "BLOCKED",
        "STOPPING",
        "CANCELLED",
        "FAILED",
    }
    done = current_eval and phase == "DONE"
    run_state = str(run["state"]) if run is not None else None
    lease_active = False
    lease_released = False
    if run is not None:
        if lease_row is None or lease_row["run_id"] != run["run_id"]:
            lease_released = True
        else:
            try:
                lease_expires = _parse_time(lease_row["expires_at"])
            except (TypeError, ValueError):
                lease_expires = now
            lease_active = lease_expires > now
            lease_released = (
                lease_expires <= now or run_state == "CLOSED"
            )
    a1_rows = [row for row in approvals if row["kind"] == "CORRECTION"]
    a2_rows = [row for row in approvals if row["kind"] == "FINAL"]

    def _approval_effective(row: Any) -> str:
        if row["state"] != "PENDING":
            return str(row["state"])
        try:
            expires = _parse_time(row["expires_at"])
        except (TypeError, ValueError):
            return "PENDING"
        return "PENDING" if expires > now else "EXPIRED"

    def _decision_count(row: Any) -> int:
        return len(decision_map.get(row["approval_id"], []))

    pending_by_kind: dict[str, list[Any]] = {"CORRECTION": [], "FINAL": []}
    for row in approvals:
        if _approval_effective(row) == "PENDING":
            pending_by_kind.setdefault(str(row["kind"]), []).append(row)
    for kind, rows in pending_by_kind.items():
        if len(rows) > 1:
            conflict_reasons.append(
                f"multiple pending {kind} approvals are ambiguous"
            )
    latest_a1 = a1_rows[-1] if a1_rows else None
    latest_a2 = a2_rows[-1] if a2_rows else None
    a1_effective = _approval_effective(latest_a1) if latest_a1 else None
    a2_effective = _approval_effective(latest_a2) if latest_a2 else None
    a1_pending = bool(pending_by_kind.get("CORRECTION"))
    a2_pending = bool(pending_by_kind.get("FINAL"))
    a1_partial = any(
        _decision_count(row) > 0
        for row in pending_by_kind.get("CORRECTION", [])
    )
    a2_partial = any(
        _decision_count(row) > 0
        for row in pending_by_kind.get("FINAL", [])
    )
    latest_bundle = bundles[-1] if bundles else None
    if len(bundles) >= 2 and bundles[-1]["created_at"] == bundles[-2]["created_at"]:
        conflict_reasons.append(
            "latest evidence bundle is ambiguous (same createdAt)"
        )
    start_cmds = [row for row in commands if row["kind"] == "START_RUN"]
    impl_cmds = [
        row
        for row in commands
        if row["kind"] in {"START_RUN", "CORRECT", "RETURN_FOR_REVISION"}
    ]
    applied_impl = [row for row in impl_cmds if row["status"] == "APPLIED"]
    start_applied = any(
        row["kind"] == "START_RUN" and row["status"] == "APPLIED"
        for row in commands
    )
    correct_applied = any(
        row["kind"] == "CORRECT" and row["status"] == "APPLIED"
        for row in commands
    )
    return_applied = any(
        row["kind"] == "RETURN_FOR_REVISION"
        and row["status"] == "APPLIED"
        for row in commands
    )
    impl_receipt_applied = bool(applied_impl)
    impl_receipt_kind = (
        applied_impl[-1]["kind"] if applied_impl else None
    )
    impl_receipt_id = (
        applied_impl[-1]["command_id"] if applied_impl else None
    )
    impl_attempts = 1 + sum(
        1
        for row in commands
        if row["kind"] == "CORRECT" and row["status"] == "APPLIED"
    )
    max_auto_corrections = (
        workflow.get("maxAutoCorrections")
        if isinstance(workflow, dict)
        else None
    )
    if isinstance(max_auto_corrections, int) and max_auto_corrections >= 0:
        correct_decisions = sum(
            1
            for row in a1_rows
            if row["state"] == "DECIDED" and row["choice"] == "CORRECT"
        )
        if correct_decisions > max_auto_corrections:
            conflict_reasons.append(
                "auto-correction limit exceeded"
            )

    # --- Stage states (Profile A) ------------------------------
    stages: list[dict[str, Any]] = []
    stage_state: dict[str, str] = {}
    stage_attempt: dict[str, int] = {}
    stage_titles = {
        step["id"]: step["title"]
        for step in (workflow or {}).get("steps", [])
    }
    stage_order = [
        step["id"] for step in (workflow or {}).get("steps", [])
    ]

    def _ev(
        label: str,
        status: str,
        kind: str | None = None,
        ref_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "label": label,
            "status": status,
            "ref": (
                {"kind": kind, "id": ref_id}
                if kind is not None and ref_id is not None
                else None
            ),
        }

    for stage_id in stage_order:
        state = "NOT_STARTED"
        attempt: int | None = None
        exit_evidence: list[dict[str, Any]] = []
        if stage_id == "S00":
            state = "PASSED"
            exit_evidence = [
                _ev("G1", "PASS", "GOAL_VERSION", goal_version),
                _ev(
                    "K1",
                    "UNVERIFIED",
                    "COMMAND",
                    start_cmds[0]["command_id"] if start_cmds else None,
                ),
            ]
        elif stage_id == "S10":
            if run is None:
                state = "NOT_STARTED"
                exit_evidence = [
                    _ev("W0", "UNVERIFIED"),
                    _ev("B0", "UNVERIFIED"),
                    _ev("write-boundary-proof", "UNVERIFIED"),
                ]
            else:
                lease_ok = lease_active or run_state == "CLOSED" or lease_released
                if run_state in {"STARTING", "ACTIVE"} and not lease_active:
                    state = "BLOCKED"
                    lease_status = "FAIL"
                else:
                    state = "PASSED"
                    lease_status = "PASS"
                exit_evidence = [
                    _ev("W0", "UNVERIFIED"),
                    _ev("B0", "UNVERIFIED"),
                    _ev("write-boundary-proof", "UNVERIFIED"),
                    _ev("RUN_CLAIMED", "PASS", "RUN", run["run_id"]),
                    _ev("LEASE_ACTIVE", lease_status, "LEASE", task_id),
                ]
        elif stage_id == "S20":
            state = "NOT_OBSERVABLE"
            exit_evidence = [_ev("analysis-candidates", "UNVERIFIED")]
        elif stage_id == "S30":
            state = "PASSED"
            exit_evidence = [
                _ev("S1", "PASS", "PLAN", plan_row["plan_id"])
            ]
        elif stage_id == "S40":
            exit_evidence = [
                _ev("diff-manifest", "UNVERIFIED"),
                _ev("call-links", "UNVERIFIED"),
                _ev("no-unresolved-action", "UNVERIFIED"),
            ]
            if run is None:
                exit_evidence.insert(
                    0, _ev("START_RUN", "NOT_STARTED")
                )
            elif not impl_receipt_applied:
                latest_impl = impl_cmds[-1] if impl_cmds else None
                status = (
                    "WAITING"
                    if latest_impl is None
                    or latest_impl["status"]
                    in {"PENDING", "DELIVERED", "ACCEPTED"}
                    else ("FAIL" if latest_impl["status"] == "REJECTED" else "UNVERIFIED")
                )
                state = "WAITING"
                attempt = 1
                exit_evidence.insert(
                    0,
                    _ev(
                        "START_RUN",
                        status,
                        "COMMAND",
                        latest_impl["command_id"]
                        if latest_impl is not None
                        else None,
                    ),
                )
            else:
                attempt = impl_attempts
                if current_eval and phase in {
                    "RUNNING",
                    "CORRECTING",
                    "STOPPING",
                    "BLOCKED",
                    "CANCELLED",
                    "FAILED",
                } and not (
                    a1_pending or a2_pending
                ):
                    state = "ACTIVE"
                else:
                    state = "PASSED"
                exit_evidence.insert(
                    0,
                    _ev(
                        str(impl_receipt_kind),
                        "PASS",
                        "COMMAND",
                        impl_receipt_id,
                    ),
                )
        elif stage_id == "S45":
            triggered = (
                (current_eval and phase == "HOLDING") or bool(a1_rows)
            )
            if not triggered:
                state = "NOT_STARTED"
                exit_evidence = [
                    _ev("X1-denied", "UNVERIFIED"),
                    _ev("workspace-snapshot", "UNVERIFIED"),
                    _ev("D1", "UNVERIFIED"),
                ]
            elif current_eval and phase == "HOLDING" and not a1_pending:
                state = "ACTIVE"
                exit_evidence = [
                    _ev("X1-denied", "UNVERIFIED"),
                    _ev("workspace-snapshot", "UNVERIFIED"),
                    _ev("D1", "UNVERIFIED"),
                ]
            else:
                state = "PASSED"
                exit_evidence = [
                    _ev("X1-denied", "UNVERIFIED"),
                    _ev("workspace-snapshot", "UNVERIFIED"),
                    _ev("D1", "UNVERIFIED"),
                ]
                if latest_a1 is not None:
                    exit_evidence.append(
                        _ev(
                            "A1-CORRECTION",
                            "PASS",
                            "APPROVAL",
                            latest_a1["approval_id"],
                        )
                    )
        elif stage_id == "S50":
            if latest_a1 is None:
                state = "NOT_STARTED"
                exit_evidence = [_ev("A1-decision", "NOT_STARTED")]
            else:
                attempt = len(a1_rows)
                if a1_pending:
                    state = "WAITING"
                    exit_evidence = [
                        _ev(
                            "A1-decision",
                            "WAITING",
                            "APPROVAL",
                            latest_a1["approval_id"],
                        )
                    ]
                elif a1_effective == "DECIDED":
                    state = "PASSED"
                    exit_evidence = [
                        _ev(
                            "A1-decision",
                            "PASS",
                            "APPROVAL",
                            latest_a1["approval_id"],
                        )
                    ]
                else:
                    state = "UNVERIFIED"
                    exit_evidence = [
                        _ev(
                            "A1-decision",
                            "UNVERIFIED",
                            "APPROVAL",
                            latest_a1["approval_id"],
                        )
                    ]
        elif stage_id == "S60":
            loop_ev = _ev("auto-correction-limit", "UNVERIFIED")
            if latest_bundle is None:
                state = "WAITING" if phase == "VERIFYING" else "NOT_STARTED"
                exit_evidence = [
                    _ev("W1", "UNVERIFIED"),
                    _ev("B1", "NOT_STARTED"),
                    loop_ev,
                ]
            else:
                attempt = len(bundles)
                eligible = bool(latest_bundle["acceptance_eligible"])
                if eligible:
                    state = "PASSED"
                    w1_status = "PASS"
                    b1_status = "PASS"
                else:
                    state = (
                        "ACTIVE"
                        if current_eval
                        and phase in {"RUNNING", "CORRECTING", "VERIFYING"}
                        else "UNVERIFIED"
                    )
                    assertions = _json_projection_list(
                        latest_bundle["assertion_results_json"]
                    )
                    has_fail = any(
                        isinstance(item, dict)
                        and item.get("status") == "FAIL"
                        for item in assertions
                    )
                    missing = _json_projection_list(
                        latest_bundle["missing_assertions_json"]
                    )
                    unresolved = _json_projection_list(
                        latest_bundle["unresolved_effects_json"]
                    )
                    w1_status = "PASS" if latest_bundle["workspace_rev"] else "UNVERIFIED"
                    b1_status = (
                        "FAIL"
                        if has_fail or missing or unresolved
                        else "UNVERIFIED"
                    )
                exit_evidence = [
                    _ev("W1", w1_status, "EVIDENCE_BUNDLE", latest_bundle["bundle_id"]),
                    _ev("B1", b1_status, "EVIDENCE_BUNDLE", latest_bundle["bundle_id"]),
                    loop_ev,
                ]
        elif stage_id == "S70":
            if latest_a2 is None:
                state = "NOT_STARTED"
                exit_evidence = [
                    _ev("A2-decision", "NOT_STARTED"),
                    _ev("artifact-ref", "NOT_STARTED"),
                ]
            else:
                attempt = len(a2_rows)
                artifact_status = (
                    "PASS"
                    if latest_a2["bound_facts_json"]
                    else "UNVERIFIED"
                )
                if a2_pending:
                    state = "WAITING"
                    a2_status = "WAITING"
                elif a2_effective == "DECIDED":
                    state = "PASSED"
                    a2_status = "PASS"
                else:
                    state = "UNVERIFIED"
                    a2_status = "UNVERIFIED"
                exit_evidence = [
                    _ev(
                        "A2-decision",
                        a2_status,
                        "APPROVAL",
                        latest_a2["approval_id"],
                    ),
                    _ev("artifact-ref", artifact_status),
                ]
        elif stage_id == "S80":
            if done and run is not None and run_state == "CLOSED" and lease_released:
                state = "PASSED"
                exit_evidence = [
                    _ev("TASK_DONE", "PASS", "RUN", run["run_id"]),
                    _ev("RUN_CLOSED", "PASS", "RUN", run["run_id"]),
                    _ev("LEASE_RELEASED", "PASS", "LEASE", task_id),
                    _ev("audit-record", "UNVERIFIED"),
                ]
            elif done:
                state = "UNVERIFIED"
                exit_evidence = [
                    _ev("TASK_DONE", "PASS", "RUN", run["run_id"])
                    if run is not None
                    else _ev("TASK_DONE", "UNVERIFIED"),
                    _ev("RUN_CLOSED", "UNVERIFIED"),
                    _ev("LEASE_RELEASED", "UNVERIFIED"),
                    _ev("audit-record", "UNVERIFIED"),
                ]
            else:
                state = "NOT_STARTED"
                exit_evidence = [
                    _ev("TASK_DONE", "NOT_STARTED"),
                    _ev("RUN_CLOSED", "NOT_STARTED"),
                    _ev("LEASE_RELEASED", "NOT_STARTED"),
                    _ev("audit-record", "UNVERIFIED"),
                ]
        exit_evidence = exit_evidence[:12]
        stage: dict[str, Any] = {
            "stageId": stage_id,
            "title": stage_titles.get(stage_id, stage_id),
            "state": state,
            "exitEvidence": exit_evidence,
        }
        if stage_id in {"S40", "S50", "S60", "S70"} and attempt is not None:
            stage["attempt"] = attempt
            stage_attempt[stage_id] = attempt
        stage_state[stage_id] = state
        stages.append(stage)

    # Terminal override: BLOCKED/STOPPING/CANCELLED/FAILED never show a
    # stale ACTIVE/WAITING stage.
    if terminal_block:
        for stage in stages:
            if stage["state"] in {"ACTIVE", "WAITING"}:
                stage["state"] = "BLOCKED"
                stage_state[stage["stageId"]] = "BLOCKED"

    # --- Gates (typed; fail-closed) ----------------------------
    gates = _evaluate_sop_gates(
        definition=definition,
        workflow=workflow,
        stages=stage_state,
        run=run,
        run_state=run_state,
        latest_a1=latest_a1,
        latest_a2=latest_a2,
        a1_pending=a1_pending,
        a2_pending=a2_pending,
        a1_partial=a1_partial,
        a2_partial=a2_partial,
        a1_effective=a1_effective,
        a2_effective=a2_effective,
        latest_bundle=latest_bundle,
        bundles=bundles,
        phase=phase,
        current_eval=current_eval,
        task_id=task_id,
        goal_version=goal_version,
        plan_id=plan_row["plan_id"],
        start_cmds=start_cmds,
    )
    pass_targets: dict[str, set[str]] = {}
    approval_sources = {
        gate["from"]
        for gate in gates
        if gate["kind"] == "APPROVAL"
    }
    for gate in gates:
        if gate["status"] == "PASS":
            pass_targets.setdefault(gate["from"], set()).add(
                gate["to"]
            )
    if any(
        len(targets) > 1
        for source, targets in pass_targets.items()
        if source in approval_sources
    ):
        conflict_reasons.append(
            "multiple outgoing gates pass to different stages"
        )
    if done and not (
        run is not None
        and run_state == "CLOSED"
        and lease_released
    ):
        conflict_reasons.append(
            "task is DONE but archive facts are incomplete"
        )
    approval_block: dict[str, str] | None = None
    if not conflict_reasons and not terminal_block and not done:
        a1_invalid = _approval_invalid_reason(
            latest_a1,
            a1_effective,
        )
        a2_invalid = _approval_invalid_reason(
            latest_a2,
            a2_effective,
        )
        if a2_invalid and (
            (
                latest_bundle is not None
                and bool(latest_bundle["acceptance_eligible"])
            )
            or (current_eval and phase == "AWAITING_ACCEPTANCE")
        ):
            approval_block = {"stage": "S70", "code": a2_invalid}
        elif a1_invalid and not (
            current_eval and phase == "HOLDING"
        ):
            if (
                (current_eval and phase == "WAITING_DECISION")
                or latest_a2 is None
            ):
                approval_block = {"stage": "S50", "code": a1_invalid}

    # A VERIFYING task whose latest bundle is not acceptance-eligible
    # is parked with no pending approval. Once its node lease has been
    # released (so queued tasks can proceed) the generic lease-coherence
    # projection would say "S10 BLOCKED / lease not active", which
    # hides the real failure. Show the explicit evidence failure instead.
    parked_evidence_failure = (
        phase == "VERIFYING"
        and latest_bundle is not None
        and not bool(latest_bundle["acceptance_eligible"])
        and not lease_active
    )
    conflict_coherence = bool(conflict_reasons)
    lease_coherence = (
        not conflict_coherence
        and not terminal_block
        and approval_block is None
        and not parked_evidence_failure
        and stage_state.get("S10") == "BLOCKED"
    )
    if conflict_coherence:
        for stage in stages:
            if stage["state"] in {"PASSED", "ACTIVE", "WAITING"}:
                stage["state"] = "UNVERIFIED"
                stage_state[stage["stageId"]] = "UNVERIFIED"
                for item in stage["exitEvidence"]:
                    if item["status"] in {"PASS", "WAITING", "FAIL"}:
                        item["status"] = "UNVERIFIED"
        for gate in gates:
            if gate["status"] != "NOT_APPLICABLE":
                gate["status"] = "CONFLICT"
                gate["reasonCode"] = "SOP_CONFLICT"
    elif lease_coherence:
        for stage in stages:
            stage_index = (
                stage_order.index(stage["stageId"])
                if stage["stageId"] in stage_order
                else 0
            )
            if stage_index > 1 and stage["state"] in {
                "PASSED",
                "ACTIVE",
                "WAITING",
            }:
                stage["state"] = "UNVERIFIED"
                stage_state[stage["stageId"]] = "UNVERIFIED"
                for item in stage["exitEvidence"]:
                    if item["status"] in {"PASS", "WAITING", "FAIL"}:
                        item["status"] = "UNVERIFIED"
        for gate in gates:
            source_index = (
                stage_order.index(gate["from"])
                if gate["from"] in stage_order
                else 0
            )
            if source_index > 1 and gate["status"] in {
                "PASS",
                "WAITING",
                "FAIL",
            }:
                gate["status"] = "UNKNOWN"
                gate["reasonCode"] = "LEASE_NOT_ACTIVE"

    # --- Current stage selection -------------------------------
    current_stage_obj: dict[str, Any] | None = None
    blocked_reason: dict[str, Any] | None = None
    sop_state: str
    if conflict_reasons:
        sop_state = "CONFLICT"
        blocked_reason = {
            "code": "SOP_CONFLICT",
            "message": "; ".join(dict.fromkeys(conflict_reasons))[:500],
        }
        current_stage_obj = None
    elif terminal_block:
        sop_state = "BLOCKED"
        if stage_state.get("S10") == "BLOCKED":
            blocked_reason = {
                "code": "LEASE_EXPIRED",
                "message": "the current run lease is not active",
            }
        else:
            blocked_reason = {
                "code": f"TASK_{phase}",
                "message": f"task is {phase}",
            }
        selected_id = next(
            (
                sid
                for sid in reversed(stage_order)
                if stage_state.get(sid) == "BLOCKED"
            ),
            None,
        )
        if selected_id is None:
            selected_id = next(
                (
                    sid
                    for sid in reversed(stage_order)
                    if stage_state.get(sid) == "UNVERIFIED"
                ),
                None,
            )
        if selected_id is None:
            selected_id = next(
                (
                    sid
                    for sid in reversed(stage_order)
                    if stage_state.get(sid) == "PASSED"
                ),
                None,
            )
        if selected_id is not None:
            current_stage_obj = {
                "stageId": selected_id,
                "title": stage_titles.get(selected_id, selected_id),
                "state": stage_state[selected_id],
            }
            if selected_id in stage_attempt:
                current_stage_obj["attempt"] = stage_attempt[selected_id]
    elif approval_block is not None:
        sop_state = "ACTIVE"
        code = approval_block["code"]
        blocked_reason = {
            "code": code,
            "message": _approval_invalid_message(code),
        }
        selected_id = approval_block["stage"]
        current_stage_obj = {
            "stageId": selected_id,
            "title": stage_titles.get(selected_id, selected_id),
            "state": stage_state.get(selected_id, "UNVERIFIED"),
        }
        if selected_id in stage_attempt:
            current_stage_obj["attempt"] = stage_attempt[selected_id]
    elif parked_evidence_failure:
        sop_state = "BLOCKED"
        blocked_reason = {
            "code": "EVIDENCE_NOT_ELIGIBLE",
            "message": "verification failed: the evidence bundle is not acceptance-eligible; cancel or recreate the task",
        }
        current_stage_obj = {
            "stageId": "S60",
            "title": stage_titles.get("S60", "S60"),
            "state": "BLOCKED",
            "attempt": stage_attempt.get("S60", 1),
        }
    elif stage_state.get("S10") == "BLOCKED":
        sop_state = "BLOCKED"
        blocked_reason = {
            "code": "LEASE_EXPIRED",
            "message": "the current run lease is not active",
        }
        current_stage_obj = {
            "stageId": "S10",
            "title": stage_titles.get("S10", "S10"),
            "state": "BLOCKED",
        }
    elif done and stage_state.get("S80") == "PASSED":
        sop_state = "DONE"
        current_stage_obj = {
            "stageId": "S80",
            "title": stage_titles.get("S80", "S80"),
            "state": "PASSED",
        }
    elif done:
        sop_state = "CONFLICT"
        blocked_reason = {
            "code": "SOP_CONFLICT",
            "message": "task is DONE but archive facts are incomplete",
        }
        current_stage_obj = None
    else:
        sop_state = "ACTIVE"
        selected_id = _select_current_sop_stage(
            stage_order=stage_order,
            stage_state=stage_state,
            phase=phase,
            current_eval=current_eval,
            a1_pending=a1_pending,
            a2_pending=a2_pending,
            latest_a1=latest_a1,
            latest_a2=latest_a2,
            latest_bundle=latest_bundle,
            return_applied=return_applied,
            impl_receipt_applied=impl_receipt_applied,
            run=run,
            run_state=run_state,
        )
        if selected_id is not None:
            current_stage_obj = {
                "stageId": selected_id,
                "title": stage_titles.get(selected_id, selected_id),
                "state": stage_state.get(selected_id, "NOT_STARTED"),
            }
            if selected_id in stage_attempt:
                current_stage_obj["attempt"] = stage_attempt[selected_id]

    # --- allowedActions (advisory only) ------------------------
    allowed_actions: list[dict[str, Any]] = []
    if (
        definition is not None
        and current_stage_obj is not None
        and current_stage_obj["state"] in {"ACTIVE", "WAITING", "UNVERIFIED"}
        and blocked_reason is None
    ):
        stage_id = current_stage_obj["stageId"]
        allowed_actions = [
            {"id": action["id"], "actor": action["actor"], "available": True}
            for action in definition["allowedActions"]
            if action["stageId"] == stage_id
        ]

    # --- evidenceRefs (typed facts; bounded) -------------------
    evidence_refs: list[dict[str, Any]] = [
        {"kind": "GOAL_VERSION", "id": goal_version, "status": "PASS"},
        {"kind": "PLAN", "id": plan_row["plan_id"], "status": "PASS"},
    ]
    if run is not None:
        evidence_refs.append(
            {
                "kind": "RUN",
                "id": run["run_id"],
                "status": (
                    "PASS"
                    if run_state in {"ACTIVE", "CLOSED"}
                    else "WAITING"
                ),
            }
        )
        evidence_refs.append(
            {
                "kind": "LEASE",
                "id": task_id,
                "status": (
                    "PASS"
                    if lease_active or run_state == "CLOSED"
                    else ("FAIL" if run_state in {"STARTING", "ACTIVE"} else "UNVERIFIED")
                ),
            }
        )
    for command in commands[:20]:
        status = command["status"]
        mapped = {
            "APPLIED": "PASS",
            "REJECTED": "FAIL",
            "UNSUPPORTED": "UNKNOWN",
            "UNKNOWN": "UNKNOWN",
            "EXPIRED": "UNVERIFIED",
        }.get(status, "WAITING")
        evidence_refs.append(
            {"kind": "COMMAND", "id": command["command_id"], "status": mapped}
        )
    for approval in approvals:
        effective = _approval_effective(approval)
        mapped = {
            "DECIDED": "PASS",
            "PENDING": "WAITING",
            "EXPIRED": "UNVERIFIED",
            "SUPERSEDED": "UNVERIFIED",
            "REVOKED": "UNVERIFIED",
        }.get(effective, "UNKNOWN")
        evidence_refs.append(
            {
                "kind": "APPROVAL",
                "id": approval["approval_id"],
                "status": mapped,
            }
        )
    for bundle in bundles[-10:]:
        evidence_refs.append(
            {
                "kind": "EVIDENCE_BUNDLE",
                "id": bundle["bundle_id"],
                "status": (
                    "PASS"
                    if bool(bundle["acceptance_eligible"])
                    else "FAIL"
                ),
            }
        )
    if conflict_coherence:
        for ref in evidence_refs:
            if ref["status"] == "PASS":
                ref["status"] = "UNKNOWN"
    elif lease_coherence:
        for ref in evidence_refs:
            if (
                ref["kind"]
                in {
                    "RUN",
                    "COMMAND",
                    "APPROVAL",
                    "EVIDENCE_BUNDLE",
                }
                and ref["status"] == "PASS"
            ):
                ref["status"] = "UNKNOWN"
    evidence_refs = evidence_refs[:64]

    sop_summary = (
        {
            "sopId": sop_row["sop_id"],
            "version": sop_row["version"],
            "sopRef": sop_row["sop_ref"],
            "name": sop_row["name"],
            "workflowDigest": sop_row["workflow_digest"],
        }
        if sop_row is not None
        else None
    )
    plan_summary = {
        "planId": plan_row["plan_id"],
        "planRef": plan_row["plan_ref"],
        "planVersion": int(plan_row["plan_version"]),
        "goalVersion": str(plan_row["goal_version"]),
        "sopRef": plan_row["sop_ref"],
        "planDigest": plan_row["plan_digest"],
        "pinnedAt": plan_row["created_at"],
    }
    return {
        "schemaVersion": "1",
        "taskId": task_id,
        "taskRev": task_rev,
        "evaluatedAt": now_iso,
        "factsCursor": facts_cursor,
        "profile": SOP_STAGE2_PROFILE,
        "sopState": sop_state,
        "degraded": None,
        "sop": sop_summary,
        "plan": plan_summary,
        "run": run_summary,
        "currentStage": current_stage_obj,
        "stages": stages,
        "gates": gates,
        "allowedActions": allowed_actions,
        "evidenceRefs": evidence_refs,
        "blockedReason": blocked_reason,
    }
