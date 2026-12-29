"""New goal revisions and expiring FINAL approvals never replace old evidence."""
from __future__ import annotations

from datetime import timedelta

from ..operations.goals import prepare_revise_goal
from ..operations.outbox import _insert_outbox
from ..service.types import Conflict, Forbidden, ValidationError
from ..service.values import _digest, _iso, _parse_time
from ..sops import canonical_json, sha256_digest
from .boundary import freeze, loads
from .ledger import Intent, checked_profile, event_barriers, fields, match, run_context
from .review import _check_final, _may_decide, _read


def invalidate(conn, run_id, stamp, *, stopping=False):
    if stopping:
        conn.execute("""UPDATE verification_attempts SET state='VOID',ended_at=?
                        WHERE run_id=? AND state='ACTIVE'""", (stamp, run_id))
    conn.execute(
        """UPDATE commands SET status='EXPIRED',updated_at=? WHERE run_id=?
           AND kind IN ('REVERIFY_CANDIDATE','REWORK_CANDIDATE') AND consumed_at IS NULL
           AND status IN ('PENDING','DELIVERED','ACCEPTED')""", (stamp, run_id),
    )
    conn.execute(
        """UPDATE verification_actions SET state='VOID',updated_at=?
           WHERE state IN ('PENDING','CLAIMED') AND attempt_id IN
           (SELECT attempt_id FROM verification_attempts WHERE run_id=?)""", (stamp, run_id),
    )


def change(acceptance, principal, task_id, data, key):
    service, actor = acceptance.service, principal.subject
    revise = data["action"] == "REVISE_GOAL"
    fields(data, {"action", "expectedTaskRev", "contractDigest", "reason"} |
           ({"parentGoalVersion", "preview"} if revise else {"approvalId", "expectedApprovalRev", "boundDigest"}))
    if not isinstance(data["reason"], str) or not data["reason"].strip():
        raise ValidationError("reason required")
    with service.store.transaction() as conn:
        now = service.clock.now()
        task = _read(service, conn, task_id, principal)
        intent = Intent.make(actor, task["project_id"], "action", task_id, key, data)
        if reply := intent.replay(conn):
            return reply
        if not task["current_run_id"] or task["phase"] not in {"VERIFYING", "AWAITING_ACCEPTANCE"}:
            raise Conflict("INVALID_TASK_STATE", "expected a settled verification")
        run, _, contract = run_context(conn, task["current_run_id"])
        match(data, {"expectedTaskRev": task["rev"], "contractDigest": contract["contract_digest"]})
        if not revise:
            if not _may_decide(service, conn, task, principal):
                raise Forbidden("only an authorized reviewer may reopen")
            project, _ = checked_profile(acceptance, conn, run, task, contract, now)
            reply = reopen(conn, service, run, task, contract, project, principal, data, now)
            return intent.remember(conn, reply["approvalId"], reply, now)

        project = acceptance._access(conn, task["project_id"], principal)
        if task["creator"] != actor:
            raise Forbidden("only the creator may confirm a revised goal")
        match(data, {"parentGoalVersion": task["goal_version"]})
        if not isinstance(data["preview"], dict):
            raise ValidationError("confirmation required")
        item, preview, frozen = acceptance.confirm(conn, actor, task["project_id"], data["preview"], project, now)
        policy = loads(contract["policy_json"])
        if item.node != run["node_id"] or any(
            policy[k] != preview["effectivePolicy"][k] for k in ("makerChecker", "requiredApprovals")
        ):
            raise Conflict("POLICY_CHANGED", "revision must retain the execution node and approval rules")
        invalidate(conn, run["run_id"], _iso(now))
        if event_barriers(conn, run["run_id"]) or conn.execute(
            """SELECT 1 FROM verification_attempts v LEFT JOIN verification_actions a
               ON a.attempt_id=v.attempt_id WHERE v.run_id=? AND
               (v.state='ACTIVE' OR a.state IN ('CONSUMED','UNCERTAIN'))""", (run["run_id"],),
        ).fetchone():
            raise Conflict("UNCERTAIN", "verification or effects still outstanding")
        op = prepare_revise_goal(
            task_id=task_id, expected_task_rev=task["rev"], parent_goal_version=task["goal_version"],
            goal=preview["goal"], reason=data["reason"], actor=actor,
            idempotency_key=sha256_digest([intent.scope, key, intent.digest]),
        )
        result = op.apply(conn, access=service, ids=service.ids, sop_registry=service.sop_registry,
                          write_outbox=_insert_outbox, project_claims=principal.authorized_projects,
                          now=now, now_text=_iso(now), contract_revision=True)
        sample = {**loads(frozen.confirmed), "methodProposal": preview["methodProposal"]}
        sample["context"]["goalVersion"] = "G" + result["goalVersion"]
        updated = freeze(sample, project["catalog"])
        cid = acceptance.store_contract(conn, task_id, result["goalVersion"], actor, item, preview, updated, now)
        result.update(contractId=cid, contractDigest=updated.contract_digest)
        return intent.remember(conn, cid, result, now)


def reopen(conn, service, run, task, contract, project, principal, data, now):
    old = conn.execute(
        """SELECT * FROM approvals WHERE run_id=? AND approval_id=? AND state='PENDING' AND kind='FINAL'""",
        (run["run_id"], data["approvalId"]),
    ).fetchone()
    if not old or task["phase"] != "AWAITING_ACCEPTANCE" or now < _parse_time(old["expires_at"]):
        raise Conflict("NOT_EXPIRED", "only the current expired FINAL can be reopened")
    match(data, {"expectedApprovalRev": old["approval_rev"], "boundDigest": old["bound_digest"]})
    facts = loads(old["bound_facts_json"])
    attempt = _check_final(conn, run, contract, old, {**facts, "choice": "REOPEN"}, project)
    stamp = _iso(now)
    facts["expiresAt"] = _iso(now + timedelta(minutes=15))
    rev = task["rev"] + 1
    aid = service.ids.new_id("approval")
    conn.execute("UPDATE approvals SET state='SUPERSEDED',approval_rev=approval_rev+1,updated_at=? WHERE approval_id=?",
                 (stamp, old["approval_id"]))
    conn.execute(
        """INSERT INTO approvals(approval_id,task_id,run_id,kind,decision_ref,task_rev,approval_rev,state,
           bound_digest,bound_facts_json,choices_json,expires_at,required_approvals,created_at,updated_at)
           VALUES(?,?,?,'FINAL',?,?,1,'PENDING',?,?,?,?,?,?,?)""",
        (aid, task["task_id"], run["run_id"], old["decision_ref"], rev, _digest(facts), canonical_json(facts),
         old["choices_json"], facts["expiresAt"], old["required_approvals"], stamp, stamp),
    )
    conn.execute("UPDATE tasks SET rev=?,updated_at=? WHERE task_id=?", (rev, stamp, task["task_id"]))
    conn.execute(
        """INSERT INTO verification_actions(action_id,attempt_id,kind,actor,origin,grant_digest,
           grant_json,approval_id,state,created_at,updated_at) VALUES(?,?,'REOPEN_FINAL',?,'HUMAN',?,?,?,'DONE',?,?)""",
        (service.ids.new_id("action"), attempt["attempt_id"], principal.subject, sha256_digest(data),
         canonical_json(data), aid, stamp, stamp),
    )
    result = {"approvalId": aid, "taskRev": rev, "expiresAt": facts["expiresAt"]}
    _insert_outbox(conn, "approval", aid, "ApprovalReopened", result, now)
    return result
