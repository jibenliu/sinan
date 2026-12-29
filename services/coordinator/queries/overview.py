"""Project metrics and actionable queue over an authorized snapshot."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from ..approval_policy import _approval_required_approvals, _task_maker_checker
from ..service.rules import (
    EXPORT_WORKSPACE_KIND,
    OVERVIEW_APPROVAL_CHOICES,
    OVERVIEW_APPROVAL_KINDS,
    OVERVIEW_APPROVAL_STATES,
    OVERVIEW_COMMAND_KINDS,
    OVERVIEW_COMMAND_STATUSES,
    OVERVIEW_NODE_LIMIT,
    OVERVIEW_NOTIFICATION_STATUSES,
    OVERVIEW_QUEUE_LIMIT,
    OVERVIEW_STEER_STATUSES,
    OVERVIEW_TAKEOVER_STATES,
    OVERVIEW_TASK_PHASES,
    OVERVIEW_WAIT_KINDS,
    STEER_RUN_KIND,
)
from ..service.types import Connection
from ..service.values import _iso, _node_is_online, _parse_time
from .issues import _load_issue_origins
from .lookups import TransactionReader


def _overview_row_value(row: Any, column: str, default: Any = None) -> Any:
    try:
        keys = row.keys()
    except AttributeError:
        keys = row
    if column not in keys:
        return default
    try:
        return row[column]
    except (KeyError, IndexError, TypeError):
        return default


def _overview_table_columns(conn: Connection, table: str) -> set[str]:
    try:
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    except Exception:
        return set()


def _overview_table_exists(conn: Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def _overview_wait_stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"avg": None, "median": None, "sampleCount": 0}
    ordered = sorted(values)
    count = len(ordered)
    average = sum(ordered) / count
    if count % 2:
        median = ordered[count // 2]
    else:
        median = (ordered[count // 2 - 1] + ordered[count // 2]) / 2
    return {
        "avg": round(average, 2),
        "median": round(median, 2),
        "sampleCount": count,
    }


def build_project_overview(
    conn: Connection,
    project_id: str,
    *,
    node_online_window_seconds: int,
    actor: str,
    can_approve_maker_checker: bool,
    project_scoped_role: str | None,
    now: datetime,
) -> dict[str, Any]:
    tables = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }

    def has_table(name: str) -> bool:
        return name in tables

    # --- Tasks -------------------------------------------------------
    task_rows = (
        conn.execute(
            "SELECT * FROM tasks WHERE project_id = ? ORDER BY task_id",
            (project_id,),
        ).fetchall()
        if has_table("tasks")
        else []
    )
    task_map = {row["task_id"]: row for row in task_rows}
    task_ids = set(task_map)
    task_columns = (
        _overview_table_columns(conn, "tasks")
        if has_table("tasks")
        else set()
    )
    task_by_phase: dict[str, int] = {
        phase: 0 for phase in OVERVIEW_TASK_PHASES
    }
    maker_checker_tasks = 0
    last_24h = 0
    last_7d = 0
    scenario_counts: dict[tuple[str | None, str | None], int] = {}
    since_24h = now - timedelta(hours=24)
    since_7d = now - timedelta(days=7)
    for row in task_rows:
        phase = str(row["phase"])
        task_by_phase[phase] = task_by_phase.get(phase, 0) + 1
        if _task_maker_checker(row):
            maker_checker_tasks += 1
        try:
            created = _parse_time(row["created_at"])
        except (TypeError, ValueError):
            created = None
        if created is not None:
            if created >= since_24h:
                last_24h += 1
            if created >= since_7d:
                last_7d += 1
        scenario_id = (
            _overview_row_value(row, "scenario_pack_id")
            if "scenario_pack_id" in task_columns
            else None
        )
        scenario_version = (
            _overview_row_value(row, "scenario_pack_version")
            if "scenario_pack_version" in task_columns
            else None
        )
        if not isinstance(scenario_id, str) or not scenario_id:
            scenario_id = None
        if not isinstance(scenario_version, str) or not scenario_version:
            scenario_version = None
        key = (scenario_id, scenario_version)
        scenario_counts[key] = scenario_counts.get(key, 0) + 1
    scenario_usage = [
        {
            "scenarioPackId": scenario_id,
            "scenarioPackVersion": scenario_version,
            "count": count,
        }
        for (scenario_id, scenario_version), count in sorted(
            scenario_counts.items(),
            key=lambda item: (
                item[0][0] is None,
                item[0][0] or "",
                item[0][1] is None,
                item[0][1] or "",
            ),
        )
    ]
    issue_linked = 0
    if has_table("issue_tasks"):
        issue_linked = int(
            conn.execute(
                """
                SELECT COUNT(DISTINCT i.task_id) AS count
                FROM issue_tasks i
                JOIN tasks t ON t.task_id = i.task_id
                WHERE t.project_id = ?
                """,
                (project_id,),
            ).fetchone()["count"]
        )
    tasks_section = {
        "total": len(task_rows),
        "byPhase": task_by_phase,
        "makerCheckerRequired": maker_checker_tasks,
        "issueLinked": issue_linked,
        "last24h": last_24h,
        "last7d": last_7d,
        "scenarioUsage": scenario_usage,
    }

    # --- Approvals ---------------------------------------------------
    approval_columns = (
        _overview_table_columns(conn, "approvals")
        if has_table("approvals")
        else set()
    )
    required_approvals_select = (
        "a.required_approvals"
        if "required_approvals" in approval_columns
        else "1 AS required_approvals"
    )
    approval_rows = (
        conn.execute(
            f"""
            SELECT a.approval_id, a.task_id, a.kind, a.state,
                   a.task_rev, a.approval_rev, a.choice,
                   a.expires_at, a.created_at, a.updated_at,
                   {required_approvals_select}
            FROM approvals a
            JOIN tasks t ON t.task_id = a.task_id
            WHERE t.project_id = ?
            ORDER BY a.created_at ASC, a.approval_id ASC
            """,
            (project_id,),
        ).fetchall()
        if has_table("approvals")
        else []
    )
    approval_ids = {row["approval_id"] for row in approval_rows}
    decision_counts: dict[str, int] = {}
    decision_actors: dict[str, set[str]] = {}
    recorded_decision_total = 0
    if has_table("approval_decisions"):
        for decision_row in conn.execute(
            "SELECT approval_id, actor FROM approval_decisions"
        ).fetchall():
            decision_approval = decision_row["approval_id"]
            if decision_approval not in approval_ids:
                continue
            decision_counts[decision_approval] = (
                decision_counts.get(decision_approval, 0) + 1
            )
            decision_actors.setdefault(decision_approval, set()).add(
                decision_row["actor"]
            )
            recorded_decision_total += 1
    approval_by_state: dict[str, int] = {
        state: 0 for state in OVERVIEW_APPROVAL_STATES
    }
    approval_by_kind: dict[str, int] = {
        kind: 0 for kind in OVERVIEW_APPROVAL_KINDS
    }
    decision_by_choice: dict[str, int] = {
        key: 0 for key in OVERVIEW_APPROVAL_CHOICES
    }
    pending_info: list[tuple[Any, Any, bool]] = []
    pending_maker_checker = 0
    partially_approved = 0
    pending_ages: list[float] = []
    decided_total = 0
    maker_checker_decided = 0
    wait_values: list[float] = []
    wait_by_kind: dict[str, list[float]] = {
        kind: [] for kind in OVERVIEW_WAIT_KINDS
    }
    for row in approval_rows:
        state = str(row["state"])
        kind = str(row["kind"])
        approval_by_state[state] = approval_by_state.get(state, 0) + 1
        approval_by_kind[kind] = approval_by_kind.get(kind, 0) + 1
        task = task_map.get(row["task_id"])
        maker_checker = _task_maker_checker(task) if task is not None else False
        if state == "PENDING":
            pending_info.append((row, task, maker_checker))
            if maker_checker:
                pending_maker_checker += 1
            if decision_counts.get(row["approval_id"], 0) > 0:
                partially_approved += 1
            try:
                created = _parse_time(row["created_at"])
            except (TypeError, ValueError):
                created = None
            if created is not None:
                pending_ages.append(
                    max(0.0, (now - created).total_seconds())
                )
        elif state == "DECIDED":
            decided_total += 1
            if maker_checker:
                maker_checker_decided += 1
            choice = row["choice"]
            if isinstance(choice, str) and choice:
                choice_key = f"{kind}:{choice}"
                decision_by_choice[choice_key] = (
                    decision_by_choice.get(choice_key, 0) + 1
                )
            try:
                created = _parse_time(row["created_at"])
                updated = _parse_time(row["updated_at"])
            except (TypeError, ValueError):
                continue
            wait = max(0.0, (updated - created).total_seconds())
            wait_values.append(wait)
            wait_by_kind.setdefault(kind, []).append(wait)
    wait_by_kind_stats = {
        kind: _overview_wait_stats(values)
        for kind, values in sorted(wait_by_kind.items())
    }
    wait_stats = _overview_wait_stats(wait_values)
    oldest_pending_age = (
        round(max(pending_ages), 2) if pending_ages else None
    )
    avg_pending_age = (
        round(sum(pending_ages) / len(pending_ages), 2)
        if pending_ages
        else None
    )
    approvals_section = {
        "total": len(approval_rows),
        "byState": approval_by_state,
        "byKind": approval_by_kind,
        "pending": len(pending_info),
        "pendingMakerChecker": pending_maker_checker,
        "partiallyApproved": partially_approved,
        "oldestPendingAgeSeconds": oldest_pending_age,
        "avgPendingAgeSeconds": avg_pending_age,
        "decisions": {
            "total": decided_total,
            "recorded": recorded_decision_total,
            "byKindChoice": decision_by_choice,
            "makerCheckerDecided": maker_checker_decided,
        },
        "waitSeconds": {
            "avg": wait_stats["avg"],
            "median": wait_stats["median"],
            "sampleCount": wait_stats["sampleCount"],
            "byKind": wait_by_kind_stats,
        },
    }

    # --- Actionable pending queue (oldest first, limit 20) ------------
    expected_phase_by_kind = {
        "CORRECTION": "WAITING_DECISION",
        "FINAL": "AWAITING_ACCEPTANCE",
    }
    actionable: list[tuple[datetime, str, dict[str, Any]]] = []
    issue_origins_by_task = _load_issue_origins(
        TransactionReader(conn),
        [
            task["task_id"]
            for _, task, _ in pending_info
            if task is not None
        ],
    )
    for row, task, maker_checker in pending_info:
        if task is None:
            continue
        expected_phase = expected_phase_by_kind.get(str(row["kind"]))
        if expected_phase is None or task["phase"] != expected_phase:
            continue
        if row["task_rev"] != task["rev"]:
            continue
        try:
            expires = _parse_time(row["expires_at"])
        except (TypeError, ValueError):
            continue
        if expires <= now:
            continue
        decision_count = decision_counts.get(row["approval_id"], 0)
        required_approvals = _approval_required_approvals(row)
        if decision_count >= required_approvals:
            continue
        if actor in decision_actors.get(row["approval_id"], set()):
            continue
        if maker_checker:
            if actor == task["creator"]:
                continue
            if not can_approve_maker_checker:
                continue
        elif actor != task["creator"]:
            continue
        try:
            created = _parse_time(row["created_at"])
        except (TypeError, ValueError):
            created = now
        scenario_id = (
            _overview_row_value(task, "scenario_pack_id")
            if "scenario_pack_id" in task_columns
            else None
        )
        scenario_version = (
            _overview_row_value(task, "scenario_pack_version")
            if "scenario_pack_version" in task_columns
            else None
        )
        item = {
            "approvalId": row["approval_id"],
            "taskId": row["task_id"],
            "kind": str(row["kind"]),
            "state": "PENDING",
            "taskRev": str(task["rev"]),
            "approvalRev": str(row["approval_rev"]),
            "creator": task["creator"],
            "phase": str(task["phase"]),
            "goalVersion": str(task["goal_version"]),
            "scenarioPackId": (
                scenario_id
                if isinstance(scenario_id, str) and scenario_id
                else None
            ),
            "scenarioPackVersion": (
                scenario_version
                if isinstance(scenario_version, str) and scenario_version
                else None
            ),
            "makerCheckerRequired": bool(maker_checker),
            "requiredApprovals": required_approvals,
            "decisionCount": decision_count,
            "approvalsRemaining": max(
                0, required_approvals - decision_count
            ),
            "issueOrigin": issue_origins_by_task.get(task["task_id"]),
            "expiresAt": row["expires_at"],
            "remainingSeconds": max(
                0, int((expires - now).total_seconds())
            ),
            "ageSeconds": max(
                0, int((now - created).total_seconds())
            ),
            "createdAt": row["created_at"],
        }
        actionable.append((created, str(row["approval_id"]), item))
    actionable.sort(key=lambda entry: (entry[0], entry[1]))
    queue = [entry[2] for entry in actionable[:OVERVIEW_QUEUE_LIMIT]]
    queue_truncated = len(actionable) > OVERVIEW_QUEUE_LIMIT

    # --- Nodes -------------------------------------------------------
    node_items: list[dict[str, Any]] = []
    nodes_online = 0
    nodes_total = 0
    if has_table("nodes"):
        node_rows = conn.execute(
            """
            SELECT node_id, harness, last_seen
            FROM nodes WHERE project_id = ?
            ORDER BY node_id
            """,
            (project_id,),
        ).fetchall()
        nodes_total = len(node_rows)
        for row in node_rows:
            online = _node_is_online(
                row,
                now=now,
                window_seconds=node_online_window_seconds,
            )
            if online:
                nodes_online += 1
            if len(node_items) < OVERVIEW_NODE_LIMIT:
                node_items.append(
                    {
                        "nodeId": row["node_id"],
                        "online": online,
                        "lastSeen": row["last_seen"] or None,
                        "harness": row["harness"],
                    }
                )
    nodes_section = {
        "total": nodes_total,
        "online": nodes_online,
        "offline": nodes_total - nodes_online,
        "items": node_items,
        "truncated": nodes_total > OVERVIEW_NODE_LIMIT,
    }

    # --- Controls ----------------------------------------------------
    command_by_kind: dict[str, int] = {
        kind: 0 for kind in OVERVIEW_COMMAND_KINDS
    }
    command_by_status: dict[str, int] = {
        status: 0 for status in OVERVIEW_COMMAND_STATUSES
    }
    steer = {
        "total": 0,
        "APPLIED": 0,
        "REJECTED": 0,
        "UNSUPPORTED": 0,
        "UNKNOWN": 0,
    }
    exports_count = 0
    if has_table("commands"):
        command_rows = conn.execute(
            """
            SELECT c.kind, c.status FROM commands c
            JOIN tasks t ON t.task_id = c.task_id
            WHERE t.project_id = ?
            """,
            (project_id,),
        ).fetchall()
        for row in command_rows:
            kind = str(row["kind"])
            status = str(row["status"])
            command_by_kind[kind] = command_by_kind.get(kind, 0) + 1
            command_by_status[status] = (
                command_by_status.get(status, 0) + 1
            )
            if kind == STEER_RUN_KIND:
                steer["total"] += 1
                if status in OVERVIEW_STEER_STATUSES:
                    steer[status] += 1
            if kind == EXPORT_WORKSPACE_KIND:
                exports_count += 1
    takeover_total = 0
    takeover_by_state: dict[str, int] = {
        state: 0 for state in OVERVIEW_TAKEOVER_STATES
    }
    if has_table("takeover_requests"):
        takeover_rows = conn.execute(
            """
            SELECT r.state FROM takeover_requests r
            JOIN tasks t ON t.task_id = r.task_id
            WHERE t.project_id = ?
            """,
            (project_id,),
        ).fetchall()
        for row in takeover_rows:
            state = str(row["state"])
            takeover_by_state[state] = (
                takeover_by_state.get(state, 0) + 1
            )
            takeover_total += 1
    handoff_total = 0
    if has_table("run_handoffs"):
        handoff_total = int(
            conn.execute(
                """
                SELECT COUNT(*) AS count FROM run_handoffs h
                JOIN tasks t ON t.task_id = h.task_id
                WHERE t.project_id = ?
                """,
                (project_id,),
            ).fetchone()["count"]
        )
    controls_section = {
        "commands": {
            "byKind": command_by_kind,
            "byStatus": command_by_status,
        },
        "steer": steer,
        "takeovers": {
            "total": takeover_total,
            "byState": takeover_by_state,
            "failed": takeover_by_state.get("FAILED", 0),
            "claimed": takeover_by_state.get("CLAIMED", 0),
        },
        "exports": exports_count,
        "handoffs": handoff_total,
    }

    # --- Notifications (migration 016; old-DB safe) -------------------
    notification_by_status: dict[str, int] = {
        status: 0 for status in OVERVIEW_NOTIFICATION_STATUSES
    }
    notification_total = 0
    if has_table("notification_deliveries"):
        for row in conn.execute(
            "SELECT task_id, approval_id, status FROM notification_deliveries"
        ).fetchall():
            task_id = row["task_id"]
            approval_id = row["approval_id"]
            if (
                task_id not in task_ids
                and approval_id not in approval_ids
            ):
                continue
            status = str(row["status"])
            notification_by_status[status] = (
                notification_by_status.get(status, 0) + 1
            )
            notification_total += 1
    notifications_section = {
        "total": notification_total,
        "deliveriesByStatus": notification_by_status,
    }

    # --- Evidence / audit --------------------------------------------
    context_manifests = 0
    if has_table("context_manifests"):
        context_manifests = int(
            conn.execute(
                """
                SELECT COUNT(*) AS count FROM context_manifests c
                JOIN tasks t ON t.task_id = c.task_id
                WHERE t.project_id = ?
                """,
                (project_id,),
            ).fetchone()["count"]
        )
    evidence_bundles = 0
    if has_table("evidence_bundles"):
        evidence_bundles = int(
            conn.execute(
                """
                SELECT COUNT(*) AS count FROM evidence_bundles e
                JOIN tasks t ON t.task_id = e.task_id
                WHERE t.project_id = ?
                """,
                (project_id,),
            ).fetchone()["count"]
        )
    outbox_events = 0
    if has_table("outbox"):
        outbox_columns = _overview_table_columns(conn, "outbox")
        if "task_id" in outbox_columns:
            outbox_events = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS count FROM outbox o
                    JOIN tasks t ON t.task_id = o.task_id
                    WHERE t.project_id = ?
                    """,
                    (project_id,),
                ).fetchone()["count"]
            )
        else:
            outbox_events = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS count FROM outbox o
                    JOIN tasks t
                      ON o.aggregate_type = 'task'
                     AND t.task_id = o.aggregate_id
                    WHERE t.project_id = ?
                    """,
                    (project_id,),
                ).fetchone()["count"]
            )
    evidence_section = {
        "contextManifests": context_manifests,
        "evidenceBundles": evidence_bundles,
        "handoffs": handoff_total,
    }
    audit_section = {"outboxEvents": outbox_events}

    return {
        "schemaVersion": "1",
        "projectId": project_id,
        "generatedAt": _iso(now),
        "access": {
            "canApproveMakerChecker": bool(can_approve_maker_checker),
            "projectScopedRole": project_scoped_role,
        },
        "tasks": tasks_section,
        "approvals": approvals_section,
        "queue": queue,
        "queueLimit": OVERVIEW_QUEUE_LIMIT,
        "queueTruncated": queue_truncated,
        "projectPendingApprovals": len(pending_info),
        "nodes": nodes_section,
        "controls": controls_section,
        "notifications": notifications_section,
        "evidence": evidence_section,
        "audit": audit_section,
    }
