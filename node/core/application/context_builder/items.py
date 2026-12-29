"""Assemble deterministic P0-P3 context items for a managed node turn.

Part of the :mod:`node.core.application.context_builder` package. P0 comes
only from the confirmed goal, task/approval state and workspace baseline;
lower priorities add mapping/diff/failure evidence, prior command results and
prior approval history. Every name is re-exported by the package facade for
backwards compatibility.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Mapping, Sequence

from node.core.application.context import (
    ContextInputs,
    ContextItem,
    P0_PRIORITY,
    P1_PRIORITY,
    P2_PRIORITY,
    P3_PRIORITY,
)
from node.core.application.context_builder.common import (
    COMMAND_LEADS,
    FAILURE_EVENT_TYPES,
    _clauses,
    _json,
    select_assertion_baseline,
)
from node.core.application.context_builder.guidance import _approval_content
from node.core.application.context_builder.handoff import (
    build_handoff_context_item,
    select_current_run_handoff,
)
from node.core.application.guard import (
    WritePolicy,
    derive_write_policy,
    normalize_rel_path,
)
from node.core.ports.workspace import WorkspaceHandle


def _p0_items(
    *,
    task: Mapping[str, Any],
    goal: Mapping[str, Any],
    command: Mapping[str, Any],
    claim: Mapping[str, Any],
    approval: Mapping[str, Any] | None,
    workspace: WorkspaceHandle,
    assertion_specs: Sequence[Any],
    write_policy: WritePolicy,
    plan_ref: str,
    node_id: str,
    capability_ref: str,
) -> list[ContextItem]:
    goal_version = str(task.get("goalVersion") or "")
    task_id = str(task.get("taskId") or claim.get("taskId") or "")
    run_id = str(
        claim.get("runId")
        or command.get("runId")
        or task.get("currentRunId")
        or ""
    )
    epoch = str(claim.get("epoch") or command.get("epoch") or "")
    command_id = str(claim.get("commandId") or command.get("commandId") or "")
    kind = str(command.get("kind") or "")
    instruction = task.get("acceptanceRequirement") or goal.get("instructionRef")
    if not isinstance(instruction, str) or not instruction.strip():
        raise ValueError("goal.instructionRef is required for P0 context")
    allow_clauses, deny_clauses = _clauses(goal)
    source_refs = goal.get("sourceRefs") or []
    acceptance_refs = [
        ref for ref in (goal.get("acceptanceRefs") or []) if isinstance(ref, str)
    ]

    items: list[ContextItem] = []
    goal_content = "\n".join(
        [
            f"Task: {task_id} | Project: {task.get('projectId')} | "
            f"Creator: {task.get('creator')}",
            f"Run: {run_id} | Epoch: {epoch} | Goal version: {goal_version} | "
            f"Plan ref: {plan_ref}",
            "Instruction (original goal text; authoritative):",
            instruction,
            f"Source refs: {_json(source_refs)}",
        ]
    )
    items.append(
        ContextItem(
            P0_PRIORITY,
            "GOAL",
            f"goal:{goal_version}",
            goal_content,
        )
    )
    for clause in allow_clauses + deny_clauses:
        clause_id = str(clause.get("clauseId") or "?")
        items.append(
            ContextItem(
                P0_PRIORITY,
                "CONSTRAINT",
                f"clause:{clause_id}",
                f"{clause.get('polarity', '?')} clause {clause_id} "
                f"(verbatim):\n{_json(dict(clause))}",
            )
        )
    boundary_lines = [
        "Hard file-write boundary (default deny; deny wins):",
        "Allowed write paths: "
        + (", ".join(write_policy.allowed_write_paths) or "(none - read-only)"),
        "Denied/protected paths: "
        + (", ".join(write_policy.denied_paths) or "(none)"),
        "Non-file / unenforced constraints: "
        + (", ".join(write_policy.non_file_constraints) or "(none)"),
    ]
    if write_policy.invalid_paths:
        boundary_lines.append(
            "Invalid path constraints: " + ", ".join(write_policy.invalid_paths)
        )
    if write_policy.conflicts:
        boundary_lines.append(
            "Allow/deny conflicts: " + ", ".join(write_policy.conflicts)
        )
    boundary_lines.append(
        "Rule: only the allowed write paths may be changed; denied/protected "
        "paths must never be written; every other workspace path is protected. "
        "The source repository is outside the workspace and must not be "
        "read or written."
    )
    items.append(
        ContextItem(
            P0_PRIORITY,
            "CONSTRAINT",
            "constraint:write-boundary",
            "\n".join(boundary_lines),
        )
    )
    phase = str(task.get("phase") or "")
    expected_phase = command.get("expectedPhase") or "(unknown)"
    lead = COMMAND_LEADS.get(kind, "Execute the assigned command.")
    items.append(
        ContextItem(
            P0_PRIORITY,
            "POLICY",
            f"policy:phase:{command_id}",
            "\n".join(
                [
                    f"Command: {kind} | expected phase: {expected_phase} | "
                    f"task phase at context assembly: {phase}",
                    f"Instruction for this turn: {lead}",
                ]
            ),
        )
    )
    items.append(
        ContextItem(
            P0_PRIORITY,
            "POLICY",
            f"policy:authorization:{command_id}",
            "\n".join(
                [
                    "Current authorization:",
                    f"  node: {node_id} | capability: {capability_ref}",
                    f"  task: {task_id} | project: {task.get('projectId')} | "
                    f"creator: {task.get('creator')}",
                    f"  run: {run_id} | epoch: {epoch} | command: {command_id}",
                ]
            ),
        )
    )
    if kind == "REWORK_CANDIDATE":
        items.append(ContextItem(
            P0_PRIORITY, "POLICY", f"rework:{command_id}",
            f"Single consumed authorization {command['actionId']} for attempt {command['attemptId']}. "
            f"Deadline {command['deadline']}. Remaining budget "
            + json.dumps(command["remainingBudget"], sort_keys=True),
        ))
    elif approval is not None:
        approval_id = str(approval.get("approvalId") or "unknown")
        items.append(
            ContextItem(
                P0_PRIORITY,
                "POLICY",
                f"approval:{approval_id}",
                _approval_content(approval),
            )
        )
    else:
        items.append(
            ContextItem(
                P0_PRIORITY,
                "POLICY",
                f"approval:none:{command_id}",
                "No A1 approval decision applies: START_RUN is authorized by "
                "the confirmed goal and task assignment.",
            )
        )
    items.append(
        ContextItem(
            P0_PRIORITY,
            "POLICY",
            "acceptance:refs",
            "Acceptance refs required for closure: "
            + (", ".join(acceptance_refs) or "(none)"),
        )
    )
    baseline_assertions = select_assertion_baseline(
        assertion_specs,
        acceptance_refs,
    )
    if baseline_assertions:
        assertion_content = (
            "Acceptance baseline assertions (deterministic verifier):\n"
            + _json(baseline_assertions)
        )
    else:
        assertion_content = (
            "Acceptance baseline assertions: (none configured locally; the "
            "independent verifier must still supply the acceptance baseline)"
        )
    items.append(
        ContextItem(
            P0_PRIORITY,
            "EVIDENCE",
            "acceptance:assertions",
            assertion_content,
        )
    )
    items.append(
        ContextItem(
            P0_PRIORITY,
            "EVIDENCE",
            f"workspace:baseline:{workspace.workspace_id}",
            "\n".join(
                [
                    "P0 acceptance baseline workspace:",
                    f"  workspaceId: {workspace.workspace_id}",
                    f"  workspaceRev: {workspace.workspace_rev}",
                    f"  baselineDigest: {workspace.baseline_digest}",
                    f"  baseRef: {workspace.base_ref or '-'}",
                ]
            ),
        )
    )
    return items


def _mapping_content(
    goal: Mapping[str, Any],
    write_policy: WritePolicy,
) -> str:
    allow_clauses, deny_clauses = _clauses(goal)
    lines: list[str] = ["Object/path mapping (file-level boundary):"]
    for clause in allow_clauses + deny_clauses:
        clause_id = clause.get("clauseId", "?")
        object_ref = str(clause.get("objectRef") or "?")
        if not object_ref.startswith("path:"):
            lines.append(
                f"- {clause_id}: {object_ref} -> non-file object; not "
                "enforced by the file write boundary"
            )
            continue
        raw = object_ref[len("path:") :]
        fragment = None
        if "#" in raw:
            raw, fragment = raw.split("#", 1)
        try:
            path = normalize_rel_path(raw)
        except ValueError:
            lines.append(
                f"- {clause_id}: {object_ref} -> invalid path; guard will "
                "reject the turn"
            )
            continue
        if write_policy.is_denied_path(path):
            state = "DENIED / protected (never writable)"
        elif write_policy.is_allowed_path(path):
            state = "ALLOWED write scope"
        else:
            state = "NOT allowed (protected by default-deny)"
        fragment_note = (
            f"; fragment #{fragment} is route-level and not enforced by the "
            "file boundary"
            if fragment
            else ""
        )
        lines.append(
            f"- {clause_id}: {object_ref} -> file {path!r}: {state}"
            f"{fragment_note}"
        )
    if len(lines) == 1:
        lines.append("- (no goal clauses provided)")
    return "\n".join(lines)


def _recent_failure_item(
    events: Sequence[Mapping[str, Any]],
    task_id: str,
) -> ContextItem | None:
    for event in reversed(list(events or ())):
        event_type = str(event.get("eventType") or "")
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        payload_task = payload.get("taskId")
        if payload_task and payload_task != task_id:
            continue
        reason = None
        if event_type == "ReceiptSubmitted":
            if payload.get("status") not in {"REJECTED", "UNKNOWN"}:
                continue
            reason = f"receipt status {payload.get('status')}"
        elif event_type in FAILURE_EVENT_TYPES:
            reason = str(
                payload.get("reason")
                or payload.get("error")
                or payload.get("eventType")
                or "recorded failure"
            )
        else:
            continue
        content = "\n".join(
            [
                f"Most recent recorded failure: {event_type}",
                f"  seq: {event.get('seq')} | at: {event.get('createdAt')}",
                f"  commandId: {payload.get('commandId')}",
                f"  detail: {reason}",
            ]
        )
        return ContextItem(
            P1_PRIORITY,
            "EVIDENCE",
            f"failure:{event_type}:{event.get('seq')}",
            content,
        )
    return None


def _p1_items(
    *,
    task: Mapping[str, Any],
    goal: Mapping[str, Any],
    workspace: WorkspaceHandle,
    workspace_manager: Any,
    write_policy: WritePolicy,
    assertion_specs: Sequence[Any],
    events: Sequence[Mapping[str, Any]],
    handoff_item: ContextItem | None = None,
) -> list[ContextItem]:
    task_id = str(task.get("taskId") or "")
    acceptance_refs = [
        ref for ref in (goal.get("acceptanceRefs") or []) if isinstance(ref, str)
    ]
    items: list[ContextItem] = [
        ContextItem(
            P1_PRIORITY,
            "EVIDENCE",
            "mapping:paths",
            _mapping_content(goal, write_policy),
        )
    ]
    if handoff_item is not None:
        items.append(handoff_item)
    failure = _recent_failure_item(events, task_id)
    if failure is not None:
        items.append(failure)
    if write_policy.non_file_constraints:
        items.append(
            ContextItem(
                P1_PRIORITY,
                "EVIDENCE",
                "open:non-file-constraints",
                "Non-file constraints not enforced by the file write "
                "boundary; they remain runtime/verifier obligations:\n- "
                + "\n- ".join(write_policy.non_file_constraints),
            )
        )
    baseline_assertions = select_assertion_baseline(
        assertion_specs,
        acceptance_refs,
    )
    if acceptance_refs and not baseline_assertions:
        items.append(
            ContextItem(
                P1_PRIORITY,
                "EVIDENCE",
                "open:acceptance-coverage",
                "No local assertion specs cover acceptance refs: "
                + ", ".join(acceptance_refs)
                + "; independent verification is still required.",
            )
        )
    if write_policy.invalid_paths or write_policy.conflicts:
        items.append(
            ContextItem(
                P1_PRIORITY,
                "EVIDENCE",
                "open:policy-issues",
                "Goal path policy issues must be resolved before a managed "
                "write: "
                + "; ".join(
                    list(write_policy.invalid_paths)
                    + list(write_policy.conflicts)
                ),
            )
        )
    try:
        diff = workspace_manager.diff(workspace)
        revision = diff.get("workspaceRev")
        lines = [
            f"Current workspace diff relative to baseline: revision={revision}",
            "Added: " + (", ".join(diff.get("added") or []) or "(none)"),
            "Modified: " + (", ".join(diff.get("modified") or []) or "(none)"),
            "Deleted: " + (", ".join(diff.get("deleted") or []) or "(none)"),
        ]
        items.append(
            ContextItem(
                P1_PRIORITY,
                "EVIDENCE",
                f"workspace:diff:{workspace.workspace_id}:{revision}",
                "\n".join(lines),
            )
        )
    except Exception as error:
        items.append(
            ContextItem(
                P1_PRIORITY,
                "EVIDENCE",
                f"workspace:diff:{workspace.workspace_id}",
                f"Current workspace diff is unavailable: {error}",
            )
        )
    return items


def _prior_command_items(
    events: Sequence[Mapping[str, Any]],
    current_command_id: str,
    *,
    task_id: str,
    limit: int = 20,
) -> list[ContextItem]:
    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for event in events or ():
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        payload_task = payload.get("taskId")
        if payload_task and task_id and payload_task != task_id:
            continue
        command_id = payload.get("commandId")
        if (
            not isinstance(command_id, str)
            or not command_id
            or command_id == current_command_id
        ):
            continue
        entry = grouped.get(command_id)
        if entry is None:
            entry = {
                "commandId": command_id,
                "firstSeq": event.get("seq"),
                "calls": [],
                "results": [],
                "kind": None,
            }
            grouped[command_id] = entry
            order.append(command_id)
        event_type = str(event.get("eventType") or "")
        if event_type == "RunClaimed":
            entry["kind"] = "START_RUN"
            entry["calls"].append("RunClaimed")
        elif event_type in {"CommandClaimed", "CommandConsumed"}:
            entry["calls"].append(event_type)
        elif event_type in {
            "CommandExecuted",
            "ReceiptSubmitted",
            "ControlCommandApplied",
            "ControlCommandUnsupported",
            "ControlCommandRejected",
            "ControlCommandUnknown",
        }:
            entry["results"].append((event_type, dict(payload)))
        elif event_type.startswith("ExecutionGuard") or event_type.startswith(
            "ContextManifest"
        ):
            entry["calls"].append(event_type)
    entries = [grouped[command_id] for command_id in order][-limit:]
    items: list[ContextItem] = []
    for entry in entries:
        status: str | None = None
        native_ref: str | None = None
        reason: str | None = None
        for event_type, payload in entry["results"]:
            if event_type == "CommandExecuted":
                status = payload.get("status") or status
                native_ref = payload.get("nativeRef") or native_ref
            elif event_type == "ReceiptSubmitted":
                if status is None:
                    status = payload.get("status")
            else:
                status = payload.get("status", status)
                reason = payload.get("reason", reason)
        lines = [
            f"Prior call: commandId={entry['commandId']} "
            f"kind={entry['kind'] or 'command'} "
            f"calls={', '.join(entry['calls']) or '(none recorded)'}"
        ]
        if entry["results"]:
            parts = [f"status={status or 'unknown'}"]
            if native_ref:
                parts.append(f"nativeRef={native_ref}")
            if reason:
                parts.append(f"reason={reason}")
            lines.append("Paired result: " + ", ".join(parts))
        else:
            lines.append(
                "Paired result: (no receipt recorded; call/result pairing is "
                "incomplete)"
            )
        items.append(
            ContextItem(
                P2_PRIORITY,
                "HISTORY",
                f"history:command:{entry['commandId']}",
                "\n".join(lines),
            )
        )
    return items


def _p2_items(
    *,
    task: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
    current_command_id: str,
) -> list[ContextItem]:
    return _prior_command_items(
        events,
        current_command_id,
        task_id=str(task.get("taskId") or ""),
    )


def _p3_items(
    *,
    task: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
    current_command_id: str,
    current_approval_id: str | None,
) -> list[ContextItem]:
    items: list[ContextItem] = []
    for approval in task.get("approvals") or []:
        if not isinstance(approval, Mapping):
            continue
        approval_id = approval.get("approvalId")
        if not approval_id or approval_id == current_approval_id:
            continue
        items.append(
            ContextItem(
                P3_PRIORITY,
                "HISTORY",
                f"history:approval:{approval_id}",
                "\n".join(
                    [
                        "Prior approval decision history:",
                        f"  approvalId: {approval_id} | kind: {approval.get('kind')} "
                        f"| state: {approval.get('state')} "
                        f"| choice: {approval.get('choice')}",
                        f"  taskRev: {approval.get('taskRev')} | "
                        f"approvalRev: {approval.get('approvalRev')}",
                    ]
                ),
            )
        )
    counts: Counter[str] = Counter()
    for event in events or ():
        payload = event.get("payload")
        if isinstance(payload, Mapping):
            payload_task = payload.get("taskId")
            if payload_task and task.get("taskId") and payload_task != task["taskId"]:
                continue
            command_id = payload.get("commandId")
            if command_id == current_command_id:
                continue
        event_type = event.get("eventType")
        if isinstance(event_type, str) and event_type:
            counts[event_type] += 1
    if counts:
        summary = ", ".join(
            f"{event_type} x{count}"
            for event_type, count in sorted(counts.items())
        )
        items.append(
            ContextItem(
                P3_PRIORITY,
                "HISTORY",
                "history:events",
                "Earlier local event summary (duplicates grouped): " + summary,
            )
        )
    return items


def build_managed_turn_context(
    *,
    task: Mapping[str, Any],
    goal: Mapping[str, Any] | None,
    command: Mapping[str, Any],
    claim: Mapping[str, Any],
    approval: Mapping[str, Any] | None,
    workspace: WorkspaceHandle,
    workspace_manager: Any,
    assertion_specs: Sequence[Any] = (),
    events: Sequence[Mapping[str, Any]] = (),
    write_policy: WritePolicy | None = None,
    plan_ref: str = "S1",
    node_id: str,
    capability_ref: str,
) -> ContextInputs:
    if not isinstance(task, Mapping):
        raise ValueError("task is required for context assembly")
    if goal is None:
        goal = task.get("goal") or {}
    if not isinstance(goal, Mapping):
        raise ValueError("goal must be an object")
    if not isinstance(command, Mapping):
        raise ValueError("command is required for context assembly")
    if not isinstance(claim, Mapping):
        raise ValueError("claim is required for context assembly")
    if not isinstance(plan_ref, str) or not plan_ref.strip():
        raise ValueError("plan_ref must be a non-empty string")
    goal_version = str(task.get("goalVersion") or "")
    if not goal_version:
        raise ValueError("task.goalVersion is required for context assembly")
    policy = write_policy or derive_write_policy(goal)
    command_id = str(
        claim.get("commandId") or command.get("commandId") or "command"
    )
    current_approval_id = (
        str(approval.get("approvalId"))
        if isinstance(approval, Mapping) and approval.get("approvalId")
        else None
    )
    p0 = _p0_items(
        task=task,
        goal=goal,
        command=command,
        claim=claim,
        approval=approval,
        workspace=workspace,
        assertion_specs=assertion_specs,
        write_policy=policy,
        plan_ref=plan_ref,
        node_id=node_id,
        capability_ref=capability_ref,
    )
    handoff = select_current_run_handoff(task, claim, command)
    handoff_item = (
        build_handoff_context_item(handoff)
        if handoff is not None
        else None
    )
    p1 = _p1_items(
        task=task,
        goal=goal,
        workspace=workspace,
        workspace_manager=workspace_manager,
        write_policy=policy,
        assertion_specs=assertion_specs,
        events=events,
        handoff_item=handoff_item,
    )
    if command.get("kind") == "REWORK_CANDIDATE":
        p1.insert(0, ContextItem(
            P1_PRIORITY, "EVIDENCE", f"rework-feedback:{command_id}",
            json.dumps(command["feedback"], ensure_ascii=False, sort_keys=True),
        ))
    p2 = _p2_items(
        task=task,
        events=events,
        current_command_id=command_id,
    )
    p3 = _p3_items(
        task=task,
        events=events,
        current_command_id=command_id,
        current_approval_id=current_approval_id,
    )
    return ContextInputs(
        goal_version=goal_version,
        plan_ref=plan_ref,
        p0_items=tuple(p0),
        p1_items=tuple(p1),
        p2_items=tuple(p2),
        p3_items=tuple(p3),
    )
