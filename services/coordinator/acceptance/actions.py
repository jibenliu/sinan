"""Manual read-only revalidation of the exact sealed candidate."""
from __future__ import annotations

from datetime import timedelta

from ..operations.outbox import _insert_outbox
from ..service.rules import LEASE_SECONDS
from ..service.types import Conflict, Forbidden, NotFound, ValidationError
from ..service.values import _iso, _parse_time
from ..sops import canonical_json, sha256_digest
from .attempts import binding
from .budget import reserve
from .boundary import loads
from .ledger import Intent, checked_profile, event_barriers, fields, match, run_context


def expire(conn, task_id, now):
    conn.execute(
        """UPDATE verification_attempts SET state='VOID',ended_at=? WHERE state='ACTIVE' AND deadline<=?
           AND contract_id IN (SELECT contract_id FROM acceptance_contracts WHERE task_id=?)""",
        (_iso(now), _iso(now), task_id),
    )


def request(acceptance, principal, task_id, data, key):
    if data.get("action") in {"REVISE_GOAL", "REOPEN_FINAL"}:
        from .revisions import change
        return change(acceptance, principal, task_id, data, key)
    service = acceptance.service
    fields(data, ("action","attemptId","expectedTaskRev","contractDigest","reason"))
    if data["action"] != "REVERIFY" or not isinstance(data["reason"], str) or not data["reason"].strip():
        raise ValidationError("manual re-verification and reason required")
    with service.store.transaction() as conn:
        now = service.clock.now()
        task = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if not task:
            raise NotFound("task not found")
        if principal.subject != task["creator"]:
            raise Forbidden("only the creator may request another attempt")
        service._authorize_task_access(conn, task, principal.subject, None, "request_command", "login required",
                                       project_claims=principal.authorized_projects, principal=principal)
        run, task, contract = run_context(conn, task["current_run_id"])
        checked_profile(acceptance, conn, run, task, contract, now, online=False)
        intent = Intent.make(principal.subject, task["project_id"], "action", task_id, key, data)
        if reply := intent.replay(conn):
            return reply
        match(data, {"expectedTaskRev": task["rev"], "contractDigest": contract["contract_digest"]})
        expire(conn, task_id, now)
        row = conn.execute(
            "SELECT * FROM verification_attempts WHERE run_id=? ORDER BY attempt_no DESC LIMIT 1",
            (run["run_id"],),
        ).fetchone()
        if (not row or task["phase"] != "VERIFYING" or row["state"] == "ACTIVE"
                or row["attempt_id"] != data["attemptId"]):
            raise Conflict("STALE_ATTEMPT", "not the latest settled attempt")
        if conn.execute(
            """SELECT 1 FROM verification_actions WHERE attempt_id=?
               AND state IN ('PENDING','CLAIMED','CONSUMED','UNCERTAIN')""", (row["attempt_id"],),
        ).fetchone():
            raise Conflict("ACTION_ACTIVE", "an action is still awaiting reconciliation")
        cost = loads(row["verification_plan_json"])["worstCase"]
        reserve(conn, contract, cost)
        return dispatch(conn, service, run, task, contract, row, now, intent, principal.subject, "HUMAN",
                        {"action": "REVERIFY", "reason": data["reason"], "expectedCost": cost})


def dispatch(conn, service, run, task, contract, row, now, intent, actor, origin, details):
    task_id = task["task_id"]
    command_id, action_id = service.ids.new_id("cmd"), service.ids.new_id("action")
    registration = service.acceptance.projects[task["project_id"]]["nodes"][run["node_id"]]
    grant = {**binding(row, contract), "actionId": action_id, "taskId": task_id, "taskRev": task["rev"]+1,
             **details}
    conn.execute(
        """INSERT INTO commands(command_id,task_id,run_id,epoch,kind,expected_phase,target_node_id,
           capability_ref,payload_digest,status,created_at,updated_at)
           VALUES(?,?,?,?,?,'VERIFYING',?,?,?,'PENDING',?,?)""",
        (command_id, task_id, run["run_id"], run["epoch"], details["action"] + "_CANDIDATE", run["node_id"], registration["capabilityRef"],
         sha256_digest(grant), _iso(now), _iso(now)),
    )
    conn.execute(
        """INSERT INTO verification_actions(action_id,attempt_id,kind,actor,origin,grant_digest,
           grant_json,command_id,state,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,'PENDING',?,?)""",
        (action_id, row["attempt_id"], details["action"], actor, origin, sha256_digest(grant), canonical_json(grant),
         command_id, _iso(now), _iso(now)),
    )
    conn.execute("UPDATE tasks SET rev=rev+1, updated_at=? WHERE task_id=? AND rev=?",
                 (_iso(now), task_id, task["rev"]))
    result = {"actionId": action_id, "commandId": command_id, "rev": task["rev"]+1}
    _insert_outbox(conn, "task", task_id, "ReworkRequested" if details["action"] == "REWORK" else "ReverificationRequested", result, now)
    return intent.remember(conn, action_id, result, now)


def prepare_claim(conn, command, node_id, expected_epoch, now):
    row = conn.execute("SELECT * FROM verification_actions WHERE command_id=?", (command["command_id"],)).fetchone()
    grant = loads(row["grant_json"]) if row else {}
    run, task, contract = run_context(conn, command["run_id"])
    lease = conn.execute("SELECT * FROM leases WHERE task_id=?", (task["task_id"],)).fetchone()
    if (not row or row["state"] != "PENDING" or command["status"] != "PENDING"
            or task["phase"] != "VERIFYING" or task["rev"] != grant["taskRev"]
            or task["current_run_id"] != run["run_id"] or contract["contract_digest"] != grant["contractDigest"]
            or not lease or lease["run_id"] != run["run_id"] or node_id != lease["holder"]
            or lease["epoch"] != run["epoch"] or expected_epoch not in (None, run["epoch"])
            or sha256_digest(grant) != command["payload_digest"]):
        raise Conflict("ACTION_STALE", "action no longer claimable")
    if _parse_time(lease["expires_at"]) <= now:
        other = conn.execute(
            """SELECT 1 FROM commands WHERE run_id=? AND command_id<>?
               AND status IN ('UNKNOWN','ACCEPTED','DELIVERED','PENDING')""",
            (run["run_id"], command["command_id"]),
        ).fetchone()
        if other or set(event_barriers(conn, run["run_id"])) - {"ACTIVE_COMMAND"}:
            raise Conflict("UNCERTAIN", "pending effects must be reconciled")
        conn.execute("UPDATE leases SET expires_at=?,updated_at=? WHERE run_id=?",
                     (_iso(now + timedelta(seconds=LEASE_SECONDS)), _iso(now), run["run_id"]))
    conn.execute("UPDATE acceptance_lease_bindings SET activation_ref=?,updated_at=? WHERE run_id=?",
                 (command["command_id"], _iso(now), run["run_id"]))
    conn.execute("UPDATE verification_actions SET state='CLAIMED', updated_at=? WHERE action_id=?",
                 (_iso(now), row["action_id"]))


def require_reverification(conn, last, body, now):
    row = conn.execute(
        """SELECT * FROM verification_actions WHERE attempt_id=? AND action_id=? AND command_id=?
           AND kind='REVERIFY' AND state='CLAIMED'""",
        (last["attempt_id"], body.get("actionId"), body["activationRef"]),
    ).fetchone()
    if not row:
        raise Conflict("ACTION_REQUIRED", "a claimed verification command is required")
    grant = loads(row["grant_json"])
    match(body, {k: grant[k] for k in ("contractDigest","baselineDigest","candidateDigest","artifactRef","workspaceRev")})
    match(body, {"expectedTaskRev": grant["taskRev"]})
    conn.execute("UPDATE verification_actions SET state='DONE',updated_at=? WHERE action_id=?",
                 (_iso(now), row["action_id"]))
