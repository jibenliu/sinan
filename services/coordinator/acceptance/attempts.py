"""Bind a verification plan and settle one independent report, atomically."""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta

from node.core.domain.model import TaskPhase, TaskStateMachine
from ..operations.bundles import prepare_submit_bundle
from ..operations.outbox import _insert_outbox
from ..service.types import Conflict, Forbidden, NotFound, ServiceError, ValidationError
from ..service.values import _iso, _parse_time, _task_from_row
from ..sops import canonical_json, sha256_digest
from .budget import reserve
from .depth import review_depth
from .diagnosis import diagnose
from .boundary import BoundaryError, freeze, loads
from .ledger import Intent, checked_profile, effect_digest, event_barriers, fields, match, require_active, run_context
from .materials import check_report_size, protect
from .planning import compile_method

_BINDING = {
    "epoch": "epoch", "activationRef": "activation_ref", "planRef": "plan_ref",
    "baselineDigest": "baseline_digest", "candidateDigest": "candidate_digest",
    "workspaceRev": "workspace_rev", "artifactRef": "artifact_ref",
}
_OBSERVATIONS = {"checks", "evidence", "methodTrace", "controls", "controlDetails", "controlSummary"}


def binding(row, contract):
    return {**{field: row[key] for field, key in _BINDING.items()},
            "contractDigest": contract["contract_digest"], "goalVersion": contract["goal_version"],
            "attemptId": row["attempt_id"], "verificationPlanDigest": row["verification_plan_digest"]}


def register(acceptance, node, run_id, body, key):
    service = acceptance.service
    with service.store.transaction() as conn:
        now = service.clock.now()
        run, task, contract = run_context(conn, run_id)
        if run["node_id"] != node:
            raise Forbidden("wrong execution node")
        project, verifier = checked_profile(acceptance, conn, run, task, contract, now)
        intent = Intent.make(node, task["project_id"], "attempt", run_id, key, body)
        if reply := intent.replay(conn):
            return reply
        fields(body, {*_BINDING, "expectedTaskRev", "goalVersion", "contractDigest", "methodProposal"}, {"actionId"})
        require_active(conn, now, run, task, body)
        match(body, {"expectedTaskRev": task["rev"], "contractDigest": contract["contract_digest"]})
        for field in ("candidateDigest", "baselineDigest"):
            if not isinstance(body[field], str) or not re.fullmatch("sha256:[a-f0-9]{64}", body[field]):
                raise ValidationError("invalid " + field)
        for field in ("workspaceRev", "artifactRef"):
            if not isinstance(body[field], str) or not re.fullmatch("[A-Za-z0-9._:-]{1,160}", body[field]):
                raise ValidationError("invalid " + field)
        if "ACTIVE_COMMAND" in event_barriers(conn, run_id):
            raise Conflict("ACTIVE_COMMAND", "writing command has no receipt")
        last = conn.execute(
            "SELECT * FROM verification_attempts WHERE run_id=? ORDER BY attempt_no DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        if last:
            if last["state"] == "ACTIVE":
                raise Conflict("ATTEMPT_ACTIVE", "attempt already active")
            if task["phase"] == "VERIFYING":
                from .actions import require_reverification
                require_reverification(conn, last, body, now)
            else:
                from .automation import complete_write
                complete_write(conn, last, body, now)
                if body["artifactRef"] == last["artifact_ref"] or body["baselineDigest"] != last["baseline_digest"]:
                    raise Conflict("CANDIDATE_STALE", "new candidate must retain original baseline")
        elif body.get("actionId") is not None or task["phase"] != "RUNNING":
            raise Conflict("INVALID_ACTION", "first attempt must follow execution")

        sample = {**loads(contract["confirmed_json"]), "methodProposal": body["methodProposal"]}
        if (isinstance(body["methodProposal"], dict) and body["methodProposal"].get("origin") == "EXPERIENCE"
                and canonical_json(body["methodProposal"]) != contract["method_json"]):
            raise Forbidden("unconfirmed experience reference")
        try:
            frozen = freeze(sample, project["catalog"])
            if frozen.contract_digest != contract["contract_digest"]:
                raise Conflict("CONTRACT_MISMATCH", "definitions changed")
            compiled = compile_method(frozen, body["methodProposal"])
        except BoundaryError as exc:
            raise ServiceError(exc.code, exc.location, status=422) from exc
        available = acceptance._node(conn, task["project_id"], node, now)[0]["availableActions"]
        if any(step["actionRef"] not in available for step in compiled["steps"]):
            raise Forbidden("action unavailable")
        plan = {
            **compiled, "baselineDigest": body["baselineDigest"], "candidateDigest": body["candidateDigest"],
            "methodProposal": body["methodProposal"], "catalogDigest": sha256_digest(project["catalog"]),
            "effectsDigest": effect_digest(conn, run_id),
            "requiredControls": sorted({i["selfCheckRef"] for i in compiled["instances"]}),
            "taskRev": task["rev"] + 1, "actionId": body.get("actionId"),
        }
        remaining = reserve(conn, contract, compiled["worstCase"])
        plan_digest = sha256_digest(plan)
        deadline = _iso(now + timedelta(milliseconds=remaining["durationMs"]))
        number = last["attempt_no"] + 1 if last else 1
        attempt_id = service.ids.new_id("va")
        conn.execute(
            """INSERT INTO verification_attempts(
               attempt_id,contract_id,run_id,epoch,attempt_no,plan_ref,verification_plan_digest,
               verification_plan_json,activation_ref,baseline_digest,candidate_digest,artifact_ref,
               workspace_rev,verifier_id,state,started_at,deadline)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'ACTIVE',?,?)""",
            (attempt_id, contract["contract_id"], run_id, run["epoch"], number, body["planRef"], plan_digest,
             canonical_json(plan), body["activationRef"], body["baselineDigest"], body["candidateDigest"],
             body["artifactRef"], body["workspaceRev"], verifier, _iso(now), deadline),
        )
        if task["phase"] == "RUNNING":
            TaskStateMachine.transition(_task_from_row(task), TaskPhase.VERIFYING)
        if conn.execute(
            """UPDATE tasks SET phase='VERIFYING', rev=rev+1, updated_at=?
               WHERE task_id=? AND rev=? AND current_run_id=?""",
            (_iso(now), task["task_id"], task["rev"], run_id),
        ).rowcount != 1:
            raise Conflict("REV_CONFLICT", "task changed")
        reply = {"attemptId": attempt_id, "attemptNo": number, "deadline": deadline, "rev": plan["taskRev"],
                 "verificationPlanDigest": plan_digest, "verificationPlan": plan}
        _insert_outbox(conn, "task", task["task_id"], "VerificationStarted",
                       {"runId": run_id, "attemptId": attempt_id, "rev": reply["rev"]}, now)
        return intent.remember(conn, attempt_id, reply, now)


def _attempt(conn, run_id, attempt_id):
    row = conn.execute(
        "SELECT * FROM verification_attempts WHERE run_id=? AND attempt_id=?", (run_id, attempt_id)
    ).fetchone()
    if not row:
        raise NotFound("attempt not found")
    return row


def _check_active(conn, now, row, run, task, bound):
    if row["state"] != "ACTIVE" or task["phase"] != "VERIFYING":
        raise Conflict("STALE_ATTEMPT", "verification is no longer active")
    if now >= _parse_time(row["deadline"]):
        raise ServiceError("ATTEMPT_EXPIRED", "attempt deadline elapsed", status=410)
    require_active(conn, now, run, task, bound)
    plan = loads(row["verification_plan_json"])
    if plan["taskRev"] != task["rev"] or sha256_digest(plan) != row["verification_plan_digest"]:
        raise Conflict("PLAN_CHANGED", "attempt or task revision changed")
    return plan


def read_attempt(acceptance, run_id, attempt_id, *, node=None, verifier=None):
    service = acceptance.service
    with service.store.transaction() as conn:
        run, task, contract = run_context(conn, run_id)
        row = _attempt(conn, run_id, attempt_id)
        if verifier != row["verifier_id"] and node != run["node_id"]:
            raise Forbidden("wrong worker")
        now = service.clock.now()
        project, registered = checked_profile(acceptance, conn, run, task, contract, now)
        if registered != row["verifier_id"]:
            raise Forbidden("verifier changed")
        result = {**binding(row, contract), "state": row["state"], "runId": run_id,
                  "deadline": row["deadline"], "attemptNo": row["attempt_no"]}
        if row["state"] == "ACTIVE":
            plan = _check_active(conn, now, row, run, task, result)
            result["verificationPlan"] = plan
            if verifier:
                result["sample"] = {**loads(contract["confirmed_json"]), "methodProposal": plan["methodProposal"]}
                result["catalog"] = project["catalog"]
        return result


def settle(acceptance, verifier, run_id, body, key):
    from .evaluation import EvaluationError, evaluate

    service = acceptance.service
    with service.store.transaction() as conn:
        now = service.clock.now()
        run, task, contract = run_context(conn, run_id)
        if not isinstance(body.get("attemptId"), str):
            raise ValidationError("attemptId is required")
        row = _attempt(conn, run_id, body["attemptId"])
        project, registered = checked_profile(acceptance, conn, run, task, contract, now, online=False)
        if verifier != row["verifier_id"] or verifier != registered:
            raise Forbidden("report requires the bound verifier")
        intent = Intent.make(verifier, task["project_id"], "E2", run_id, key, body)
        if reply := intent.replay(conn):
            return reply
        bound = binding(row, contract)
        fields(body, bound, _OBSERVATIONS)
        match(body, bound)
        checked_profile(acceptance, conn, run, task, contract, now)
        plan = _check_active(conn, now, row, run, task, bound)
        blockers = event_barriers(conn, run_id)
        if plan["effectsDigest"] != effect_digest(conn, run_id):
            blockers.append("WRITE_AFTER_FREEZE")
        previous = conn.execute(
            """SELECT report_json FROM verification_attempts
               WHERE contract_id=? AND candidate_digest=? AND state='CLOSED' AND outcome='FAIL'""",
            (contract["contract_id"], row["candidate_digest"]),
        ).fetchone()
        if previous:
            blockers.append("UNRESOLVED_CANDIDATE_FAILURE")
        sample = {**loads(contract["confirmed_json"]), "methodProposal": plan["methodProposal"]}
        try:
            report = evaluate(sample=sample, catalog=project["catalog"], attempt_id=row["attempt_id"],
                              bundle={k: body[k] for k in _OBSERVATIONS if k in body}, blockers=blockers)
        except EvaluationError as error:
            raise ServiceError(error.code, str(error), status=422) from error
        report.update(bound, runId=run_id, verifierId=verifier, attemptNo=row["attempt_no"],
                      effectsDigest=plan["effectsDigest"])
        report["depthReview"] = review_depth(sample=sample, catalog=project["catalog"], report=report)
        protect(conn, task["task_id"], report)
        report["diagnosis"] = diagnose(report)
        check_report_size(report)
        report_digest = sha256_digest(report)
        final = {**{k: bound[k] for k in ("attemptId", "epoch", "planRef", "contractDigest",
                                          "candidateDigest", "verificationPlanDigest")},
                 "reportDigest": report_digest, "policyVersion": sample["effectivePolicy"]["policyVersion"]}
        parents = [{
            "assertionId": item["criterionId"], "status": item["status"], "source": "INDEPENDENT_VERIFIER",
            "evidenceRef": row["attempt_id"], "inputsDigest": row["verification_plan_digest"],
            "verifierVersion": row["verification_plan_digest"], "expected": "PASS", "actual": item["status"],
        } for item in report["criteria"] if item["required"]]
        op = prepare_submit_bundle(
            run_id=run_id, goal_version=bound["goalVersion"], plan_ref=row["plan_ref"],
            workspace_rev=row["workspace_rev"], artifact_ref=row["artifact_ref"],
            assertion_results=parents, bundle_ref=row["attempt_id"], idempotency_key=key, workspace_preview=None,
        )
        result = replace(op, idempotency_scope=intent.scope, request_digest=intent.digest,
                         final_binding=final, acceptance_eligible=report["eligible"]).apply(
            conn, ids=service.ids, write_outbox=_insert_outbox, now=now, now_text=_iso(now),
        )
        if result["acceptanceEligible"] != report["eligible"]:
            raise Conflict("PROJECTION_CONFLICT", "report and legacy evidence gates disagree")
        if conn.execute(
            """UPDATE verification_attempts SET state='CLOSED', outcome=?, bundle_id=?,
               report_digest=?, report_json=?, ended_at=? WHERE attempt_id=? AND state='ACTIVE'""",
            (report["outcome"], result["bundleId"], report_digest, canonical_json(report), _iso(now), row["attempt_id"]),
        ).rowcount != 1:
            raise Conflict("ATTEMPT_CLOSED", "attempt already settled")
        reply = {"bundleId": result["bundleId"], "attemptId": row["attempt_id"],
                 "outcome": report["outcome"], "eligible": report["eligible"], "reportDigest": report_digest,
                 "blockingReasons": report["blockers"], "approvalId": result.get("approvalId"), "nextAction": None}
        _insert_outbox(conn, "task", task["task_id"], "VerificationSettled", reply, now)
        return intent.remember(conn, result["bundleId"], reply, now)
