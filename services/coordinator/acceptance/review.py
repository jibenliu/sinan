"""Human-only signatures and per-attempt projections."""
from __future__ import annotations

from dataclasses import replace

from ..operations.decisions import prepare_decide_approval
from ..operations.outbox import _insert_outbox
from ..service.types import Conflict, Forbidden, NotFound, ServiceError, ValidationError
from ..service.values import _iso, _parse_time
from ..sops import canonical_json, sha256_digest
from .actions import expire
from .budget import accounting, fits
from .boundary import loads
from .ledger import Intent, checked_profile, effect_digest, event_barriers, fields, match, run_context
from .mode import current


def _read(service, conn, task_id, principal):
    task = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    if not task:
        raise NotFound("task not found")
    service._authorize_task_read(
        conn, task, principal.subject, None, project_claims=principal.authorized_projects,
        principal=principal, allow_approver=True,
    )
    if not current(conn, task_id):
        raise NotFound("acceptance contract not found")
    return task


def _may_decide(service, conn, task, principal):
    if principal.authorized_projects is not None and task["project_id"] not in principal.authorized_projects:
        return False
    if not task["maker_checker_required"]:
        return not service.enforce_device_scope or principal.subject == task["creator"]
    return principal.subject != task["creator"] and (
        not service.enforce_device_scope or service._is_authorized_approver(
            conn, principal.subject, task["project_id"], principal, principal.authorized_projects,
        )
    )


def _check_final(conn, run, contract, approval, data, project):
    row = conn.execute(
        "SELECT * FROM verification_attempts WHERE run_id=? ORDER BY attempt_no DESC LIMIT 1", (run["run_id"],),
    ).fetchone()
    if not row or row["state"] != "CLOSED" or row["outcome"] != "PASS":
        raise Conflict("NO_ELIGIBLE_REPORT", "latest verification is not eligible")
    report = loads(row["report_json"])
    if not report["eligible"] or sha256_digest(report) != row["report_digest"] or event_barriers(conn, run["run_id"]):
        raise Conflict("REPORT_CHANGED", "verification is no longer eligible")
    if report.get("effectsDigest") != effect_digest(conn, run["run_id"]):
        raise Conflict("REPORT_CHANGED", "new workspace changes require verification")
    expected = {"attemptId": row["attempt_id"], "contractDigest": contract["contract_digest"],
                "reportDigest": row["report_digest"]}
    match(data, expected)
    match(loads(approval["bound_facts_json"]), {
        **expected, "candidateDigest": row["candidate_digest"], "bundleId": row["bundle_id"],
        "artifactRef": row["artifact_ref"], "verificationPlanDigest": row["verification_plan_digest"],
        "epoch": run["epoch"], "planRef": run["plan_ref"], "policyVersion": project["effectivePolicy"]["policyVersion"],
    })
    questions = loads(contract["contract_json"])["reviewQuestions"]
    answers = data.get("reviewAnswers", [])
    known = {q["id"] for q in questions}
    answered = {}
    if not isinstance(answers, list):
        raise ValidationError("invalid review answers")
    for entry in answers:
        fields(entry, ("id", "answer"))
        name = entry["id"]
        if (not isinstance(name, str) or name not in known or name in answered
                or not isinstance(entry["answer"], bool)):
            raise ValidationError("invalid or duplicate review answer")
        answered[name] = entry["answer"]
    if data["choice"] == "ACCEPT" and any(
        q["requiresHuman"] and not answered.get(q["id"]) for q in questions
    ):
        raise ServiceError("REVIEW_REQUIRED", "必须逐项确认人工问题", status=422)
    return row


def decide(acceptance, principal, approval_id, data, key):
    service = acceptance.service
    with service.store.transaction() as conn:
        now = service.clock.now()
        approval = conn.execute("SELECT * FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
        if not approval:
            raise NotFound("approval not found")
        task = _read(service, conn, approval["task_id"], principal)
        if not _may_decide(service, conn, task, principal):
            raise Forbidden("not authorized to decide")
        run, _, contract = run_context(conn, approval["run_id"])
        intent = Intent.make(principal.subject, task["project_id"], "A3", approval_id, key, data)
        if reply := intent.replay(conn):
            return reply
        if task["current_run_id"] != run["run_id"] or task["goal_version"] != run["goal_version"]:
            raise Conflict("STALE_APPROVAL", "approval is not current")
        required = {"choice", "expectedTaskRev", "expectedApprovalRev", "boundDigest"}
        optional = {"reason", "annotations"}
        final = approval["kind"] == "FINAL"
        if final:
            required.update(("attemptId", "contractDigest", "reportDigest"))
            optional.add("reviewAnswers")
        fields(data, required, optional)
        if not all(type(data[k]) is int for k in ("expectedTaskRev", "expectedApprovalRev")):
            raise ValidationError("approval revisions must be integers")
        if final:
            project, _ = checked_profile(acceptance, conn, run, task, contract, now)
            row = _check_final(conn, run, contract, approval, data, project)
        op = prepare_decide_approval(
            approval_id=approval_id, choice=data["choice"], actor=principal.subject,
            expected_task_rev=data["expectedTaskRev"], expected_approval_rev=data["expectedApprovalRev"],
            bound_digest=data["boundDigest"], reason=data.get("reason"), annotations=data.get("annotations"),
            idempotency_key=key,
        )
        result = replace(op, idempotency_scope=intent.scope, confirmed_digest=intent.digest).apply(
            conn, access=service, ids=service.ids, write_outbox=_insert_outbox, now=now, now_text=_iso(now),
            principal=principal, project_claims=principal.authorized_projects,
        )
        if final:
            authority = {"policyVersion": project["effectivePolicy"]["policyVersion"],
                         "actor": principal.subject, "boundDigest": data["boundDigest"]}
            conn.execute(
                """INSERT INTO acceptance_decision_details(decision_id,attempt_id,origin,authority_json,answers_json)
                   VALUES(?,?,'HUMAN',?,?)""",
                (result["decisionId"], row["attempt_id"], canonical_json(authority),
                 canonical_json(data.get("reviewAnswers", []))),
            )
        return result


def _attempt_view(row):
    view = loads(row["report_json"]) if row["report_json"] else {}
    return {**view, "attemptId": row["attempt_id"], "attemptNo": row["attempt_no"], "runId": row["run_id"],
            "reportDigest": row["report_digest"], "state": row["state"], "outcome": row["outcome"],
            "candidateDigest": row["candidate_digest"], "artifactRef": row["artifact_ref"],
            "verificationPlanDigest": row["verification_plan_digest"], "deadline": row["deadline"]}


def read(acceptance, principal, task_id, *, version=None, attempt_id=None, cursor=None, limit=20):
    service = acceptance.service
    try:
        before, size = int(cursor or 0), int(limit or 20)
        if before < 0 or not 1 <= size <= 50:
            raise ValueError
    except ValueError as exc:
        raise ValidationError("invalid acceptance history pagination") from exc
    with service.store.transaction() as conn:
        task = _read(service, conn, task_id, principal)
        expire(conn, task_id, service.clock.now())
        version = version or task["goal_version"]
        record = conn.execute(
            "SELECT * FROM acceptance_contracts WHERE task_id=? AND goal_version=?", (task_id, version)
        ).fetchone()
        if not record:
            raise NotFound("goal version not found")
        cid = record["contract_id"]
        contract = loads(record["contract_json"])
        history = conn.execute(
            """SELECT rowid,* FROM verification_attempts WHERE contract_id=? AND (?=0 OR rowid<?)
               ORDER BY rowid DESC LIMIT ?""", (cid, before, before, size+1),
        ).fetchall()
        latest = conn.execute(
            "SELECT * FROM verification_attempts WHERE contract_id=? ORDER BY rowid DESC LIMIT 1", (cid,),
        ).fetchone()
        row = latest
        if attempt_id:
            row = conn.execute(
                "SELECT * FROM verification_attempts WHERE contract_id=? AND attempt_id=?", (cid, attempt_id),
            ).fetchone()
            if not row:
                raise NotFound("attempt not found")
        historical = version != task["goal_version"] or bool(row and (
            row["attempt_id"] != latest["attempt_id"] or row["run_id"] != task["current_run_id"]
        ))
        attempt = _attempt_view(row) if row else {}
        allowed = []
        balance = accounting(conn, record)
        blocked = None
        if (not historical and row and task["phase"] == "VERIFYING" and row["state"] != "ACTIVE"
                and principal.subject == task["creator"] and not conn.execute(
                    """SELECT 1 FROM verification_actions WHERE attempt_id=?
                       AND state IN ('PENDING','CLAIMED','CONSUMED','UNCERTAIN')""", (row["attempt_id"],),
                ).fetchone()):
            needed = loads(row["verification_plan_json"])["worstCase"]
            if fits(balance["remaining"], needed):
                allowed.append("REVERIFY")
            else:
                blocked = "BUDGET_EXHAUSTED"
        reopen = None
        if not historical and task["phase"] == "AWAITING_ACCEPTANCE" and _may_decide(service, conn, task, principal):
            old = conn.execute(
                """SELECT * FROM approvals WHERE run_id=? AND kind='FINAL' AND state='PENDING'""",
                (task["current_run_id"],),
            ).fetchone()
            if old and service.clock.now() >= _parse_time(old["expires_at"]):
                allowed.append("REOPEN_FINAL")
                reopen = {"approvalId": old["approval_id"], "boundDigest": old["bound_digest"],
                          "expectedApprovalRev": old["approval_rev"]}
        policy = loads(record["policy_json"])
        return {
            "reverificationBlocked": blocked,
            "reopen": reopen, "mode": "ACCEPTANCE_V1", "taskRev": task["rev"], "goalVersion": version,
            "contract": contract, "contractDigest": record["contract_digest"],
            "attempt": attempt or None, "criteria": attempt.get("criteria", []),
            "summary": attempt.get("summary", {}), "allowedActions": allowed, "historical": historical,
            "canDecide": not historical and _may_decide(service, conn, task, principal),
            "methodHistory": [loads(r["verification_plan_json"])["methodProposal"] for r in history[:size]],
            "remainingBudget": {**balance["remaining"],
                                "reworks": max(0, policy["maxReworks"] - balance["reworks"]),
                                "reverifies": max(0, policy["maxReverifies"] - balance["reverifies"])},
            "history": [{"attemptId": r["attempt_id"], "attemptNo": r["attempt_no"],
                         "outcome": r["outcome"], "state": r["state"]} for r in history[:size]],
            "nextCursor": str(history[size-1]["rowid"]) if len(history) > size else None,
        }


def evidence(acceptance, principal, task_id, evidence_id):
    service = acceptance.service
    with service.store.transaction() as conn:
        _read(service, conn, task_id, principal)
        row = conn.execute(
            """SELECT report_json FROM verification_attempts v JOIN acceptance_contracts c
               ON c.contract_id=v.contract_id WHERE c.task_id=? AND v.attempt_id=? AND v.state='CLOSED'""",
            (task_id, evidence_id.partition(":")[0]),
        ).fetchone()
        if row:
            for item in loads(row["report_json"])["evidence"]:
                if item["evidenceId"] == evidence_id:
                    if item["availability"] == "EXPIRED":
                        raise ServiceError("EVIDENCE_EXPIRED", "evidence expired", status=410)
                    return {k: item.get(k) for k in ("kind", "digest", "availability", "redaction", "preview")}
        raise NotFound("evidence not found")
