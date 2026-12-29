"""Mode checks shared by legacy readers and writers, independent of rollout flags."""
from __future__ import annotations

import logging

from ..service.types import Conflict
from .boundary import loads


def current(conn, task_id):
    # A legacy database may be opened before migrations run. A missing table
    # after 021 is corruption and must never re-enable the legacy path.
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='acceptance_contracts'"
    ).fetchone() and not conn.execute("SELECT 1 FROM schema_migrations WHERE version>=21").fetchone():
        return None
    row = conn.execute(
        """SELECT t.goal_version, c.contract_id, c.contract_digest
           FROM tasks t LEFT JOIN acceptance_contracts c
             ON t.task_id=c.task_id AND t.goal_version=c.goal_version
           WHERE t.task_id=? AND EXISTS (
             SELECT 1 FROM acceptance_contracts WHERE task_id=t.task_id)""",
        (task_id,),
    ).fetchone()
    if row and not row["contract_id"]:
        logging.error("missing acceptance contract for task %s", task_id)
        raise Conflict("CONTRACT_MISSING", "验收契约缺失，任务已阻断")
    return row


def require_legacy(conn, *, task_id=None, approval_id=None, run_id=None, target=None):
    if approval_id is not None:
        row = conn.execute("SELECT task_id FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
        task_id = row["task_id"] if row else None
    if run_id is not None:
        row = conn.execute("SELECT task_id, node_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row and target is not None and target == row["node_id"]:
            return
        task_id = row["task_id"] if row else None
    if task_id and current(conn, task_id):
        raise Conflict("ACCEPTANCE_CONTRACT_REQUIRED", "该任务须使用验收契约对应的操作")


def projection(reader, task):
    if not reader.query_one(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='acceptance_contracts'", ()
    ):
        return {}
    rows = reader.query_all(
        "SELECT contract_id, goal_version, contract_digest FROM acceptance_contracts WHERE task_id=?",
        (task["task_id"],),
    )
    if not rows:
        return {}
    contract = next((r for r in rows if r["goal_version"] == task["goal_version"]), None)
    if not contract:
        logging.error("missing acceptance contract for task %s", task["task_id"])
        raise Conflict("CONTRACT_MISSING", "验收契约缺失，任务已阻断")
    confirmed = reader.query_one(
        "SELECT confirmed_json, method_json FROM acceptance_contracts WHERE contract_id=?",
        (contract["contract_id"],),
    )
    latest = reader.query_one(
        """SELECT * FROM verification_attempts
           WHERE contract_id=? AND run_id=? ORDER BY attempt_no DESC LIMIT 1""",
        (contract["contract_id"], task["current_run_id"]),
    )
    extra = {}
    if latest:
        extra["activeAttempt"] = {
            "attemptId": latest["attempt_id"], "state": latest["state"],
            "artifactRef": latest["artifact_ref"], "activationRef": latest["activation_ref"],
            "actionId": loads(latest["verification_plan_json"]).get("actionId"),
        }
        if task["phase"] == "DONE" and latest["state"] == "CLOSED" and latest["outcome"] == "PASS":
            accepted = reader.query_one(
                """SELECT bound_facts_json FROM approvals WHERE task_id=? AND run_id=?
                   AND kind='FINAL' AND state='DECIDED' AND choice='ACCEPT' ORDER BY rowid DESC LIMIT 1""",
                (task["task_id"], task["current_run_id"]),
            )
            facts = loads(accepted["bound_facts_json"]) if accepted else {}
            if (facts.get("attemptId") != latest["attempt_id"]
                    or facts.get("reportDigest") != latest["report_digest"]
                    or facts.get("candidateDigest") != latest["candidate_digest"]):
                raise Conflict("ACCEPTANCE_BINDING_CHANGED", "accepted candidate no longer matches")
            extra["acceptedCandidate"] = {
                "runId": latest["run_id"], "contractDigest": contract["contract_digest"],
                "candidateDigest": latest["candidate_digest"], "baselineDigest": latest["baseline_digest"],
                "workspaceRev": latest["workspace_rev"], "artifactRef": latest["artifact_ref"],
                "attemptId": latest["attempt_id"], "reportDigest": latest["report_digest"],
            }
    return {
        **extra,
        "acceptanceMethod": loads(confirmed["method_json"]),
        "acceptanceMode": "ACCEPTANCE_V1",
        "acceptanceRequirement": loads(confirmed["confirmed_json"])["requirement"],
        "contractId": contract["contract_id"],
        "contractDigest": contract["contract_digest"],
        "reportRef": latest["attempt_id"] if latest and latest["report_digest"] else None,
    }
