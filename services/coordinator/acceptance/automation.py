"""Internal, opt-in policy handler. No browser or node endpoint can assert recovery."""
from __future__ import annotations

from datetime import timedelta

from node.core.domain.model import TaskPhase, TaskStateMachine
from ..operations.outbox import _insert_outbox
from ..service.types import Conflict, Forbidden
from ..service.values import _iso, _parse_time, _task_from_row
from ..sops import sha256_digest
from .actions import dispatch
from .boundary import loads
from .budget import accounting
from .ledger import (
    Intent, checked_profile, effect_digest, event_barriers, match, require_active, run_context,
)

POLICY_ACTOR = "policy:isolated-acceptance"


def advance(acceptance, run_id, *, attempt_id, expected_rev, key, proposal=None, recovered=False, metered=False):
    """Consume a settled event in a separate transaction, using trusted local signals."""
    from .diagnosis import decide

    service = acceptance.service
    now = service.clock.now()
    with service.store.transaction() as conn:
        run, task, contract = run_context(conn, run_id)
        intent = Intent.make(POLICY_ACTOR, task["project_id"], "advance", run_id, key, {
            "attemptId": attempt_id, "taskRev": expected_rev, "proposal": proposal,
            "recovered": recovered, "metered": metered,
        })
        if reply := intent.replay(conn):
            return reply
        project, _ = checked_profile(acceptance, conn, run, task, contract, now)
        rows = conn.execute(
            "SELECT * FROM verification_attempts WHERE contract_id=? ORDER BY rowid",
            (contract["contract_id"],),
        ).fetchall()
        row = rows[-1] if rows else None
        if (not row or row["attempt_id"] != attempt_id or row["state"] != "CLOSED"
                or row["run_id"] != run_id or task["current_run_id"] != run_id
                or task["phase"] != "VERIFYING" or task["rev"] != expected_rev):
            raise Conflict("STALE_ATTEMPT", "task or verification has changed")
        report = loads(row["report_json"])
        if (event_barriers(conn, run_id) or report["effectsDigest"] != effect_digest(conn, run_id)
                or conn.execute("""SELECT 1 FROM verification_actions WHERE attempt_id=?
                                   AND state NOT IN ('DONE','VOID')""", (attempt_id,)).fetchone()):
            raise Conflict("UNCERTAIN", "resolve effects before advancing")
        balance = accounting(conn, contract)
        method = loads(row["verification_plan_json"])["methodProposal"]
        sample = {**loads(contract["confirmed_json"]), "methodProposal": method}
        advice = decide(
            sample=sample, report=report, policy=project["effectivePolicy"],
            history=[loads(r["report_json"]) for r in rows[:-1] if r["state"] == "CLOSED"],
            authorized=(project["mode"] != "OFF" and project.get("isolatedAutomation") is True
                        and contract["confirmed_by"] == task["creator"]),
            recovered=recovered, proposal=proposal, metered=metered,
            **{k: balance[k] for k in ("spent", "reworks", "reverifies", "previous")},
        )
        if advice["action"] == "PAUSE":
            _insert_outbox(conn, "task", task["task_id"], "VerificationPaused",
                           {"attemptId": attempt_id, "reasonCode": advice["reasonCode"]}, now)
            return intent.remember(conn, attempt_id, advice, now)
        grant = {**advice, "authorizedBy": contract["confirmed_by"], "effectsDigest": report["effectsDigest"],
                 "policyVersion": sample["effectivePolicy"]["policyVersion"], "reportDigest": row["report_digest"],
                 "deadline": _iso(now + timedelta(milliseconds=balance["remaining"]["durationMs"]))}
        return dispatch(conn, service, run, task, contract, row, now, intent, POLICY_ACTOR, "POLICY", grant)


def check_policy_action(acceptance, conn, command, now):
    action = conn.execute("SELECT * FROM verification_actions WHERE command_id=?", (command["command_id"],)).fetchone()
    if not action:
        raise Conflict("ACTION_STALE", "unknown authorization")
    grant = loads(action["grant_json"])
    run, task, contract = run_context(conn, command["run_id"])
    project, _ = checked_profile(acceptance, conn, run, task, contract, now)
    if action["origin"] == "POLICY":
        if project["mode"] == "OFF" or project.get("isolatedAutomation") is not True:
            raise Forbidden("automation disabled")
        if (now >= _parse_time(grant["deadline"]) or grant["effectsDigest"] != effect_digest(conn, run["run_id"])
                or set(event_barriers(conn, run["run_id"])) - {"ACTIVE_COMMAND"}):
            raise Conflict("ACTION_STALE", "authorization expired or run effects changed")
        if conn.execute(
            """SELECT 1 FROM commands WHERE run_id=? AND command_id<>?
               AND status IN ('PENDING','ACCEPTED','DELIVERED','UNKNOWN')""",
            (run["run_id"], command["command_id"]),
        ).fetchone():
            raise Conflict("UNCERTAIN", "another command is unresolved")
    return action, grant, run, task, contract


def consume(acceptance, conn, command, op, now):
    action, grant, run, task, contract = check_policy_action(acceptance, conn, command, now)
    if (action["state"] != "CLAIMED" or action["origin"] != "POLICY" or action["kind"] != "REWORK"
            or task["phase"] != "VERIFYING" or command["claimed_by"] != run["node_id"]
            or op.bound_digest != sha256_digest(grant) or action["grant_digest"] != op.bound_digest
            or op.bound_digest != command["payload_digest"]):
        raise Conflict("GRANT_MISMATCH", "invalid write authorization")
    require_active(conn, now, run, task, {**grant, "activationRef": command["command_id"]})
    match(grant, {"taskRev": task["rev"], "contractDigest": contract["contract_digest"],
                  "workspaceRev": op.observed_workspace_rev})
    TaskStateMachine.transition(_task_from_row(task), TaskPhase.RUNNING)
    conn.execute("UPDATE verification_actions SET state='CONSUMED',updated_at=? WHERE action_id=?",
                 (_iso(now), action["action_id"]))
    conn.execute("UPDATE tasks SET phase='RUNNING', rev=rev+1, updated_at=? WHERE task_id=? AND rev=?",
                 (_iso(now), task["task_id"], task["rev"]))
    _insert_outbox(conn, "task", task["task_id"], "SameScopeRework",
                   {"actionId": action["action_id"], "rev": task["rev"]+1}, now)
    return grant


def complete_write(conn, last, body, now):
    if body.get("actionId") is None:
        if not conn.execute(
            """SELECT 1 FROM commands WHERE run_id=? AND kind='RETURN_FOR_REVISION'
               AND status='APPLIED' AND consumed_at IS NOT NULL AND approval_id IN
               (SELECT approval_id FROM approvals WHERE decision_ref=? AND choice='RETURN')""",
            (last["run_id"], last["bundle_id"]),
        ).fetchone():
            raise Conflict("ACTION_REQUIRED", "new candidate requires a return or rework receipt")
        return
    action = conn.execute(
        """SELECT a.action_id FROM verification_actions a JOIN commands c ON a.command_id=c.command_id
           WHERE a.action_id=? AND a.attempt_id=? AND a.command_id=? AND a.kind='REWORK'
           AND a.state='CONSUMED' AND c.status='APPLIED' AND c.consumed_at IS NOT NULL""",
        (body["actionId"], last["attempt_id"], body["activationRef"]),
    ).fetchone()
    if not action:
        raise Conflict("ACTION_REQUIRED", "missing confirmed rework receipt")
    conn.execute("UPDATE verification_actions SET state='DONE',updated_at=? WHERE action_id=?",
                 (_iso(now), action["action_id"]))
