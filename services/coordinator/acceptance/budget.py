"""Contract-wide reservations, including work reserved but not yet registered."""
from __future__ import annotations

from ..service.types import Conflict
from ..service.values import _parse_time
from .boundary import loads


def accounting(conn, contract):
    cid = contract["contract_id"]
    limits = loads(contract["policy_json"])["budget"]
    used = dict.fromkeys(limits, 0)

    def charge(cost):
        for field in used:
            used[field] += cost[field]

    rows = conn.execute(
        """SELECT verification_plan_json, started_at, ended_at FROM verification_attempts
           WHERE contract_id=?""", (cid,),
    )
    for row in rows:
        plan = loads(row["verification_plan_json"])
        # Count the validated upper bound when step counters are not independently metered.
        cost = dict(plan["worstCase"])
        if row["ended_at"]:
            elapsed = _parse_time(row["ended_at"]) - _parse_time(row["started_at"])
            cost["durationMs"] = max(0, int(elapsed.total_seconds() * 1000))
        charge(cost)

    history = []
    totals = {"REWORK": 0, "REVERIFY": 0}
    rows = conn.execute(
        """SELECT a.*, c.consumed_at FROM verification_actions a
           JOIN verification_attempts v ON v.attempt_id=a.attempt_id
           LEFT JOIN commands c ON c.command_id=a.command_id
           WHERE v.contract_id=? AND a.kind<>'REOPEN_FINAL' ORDER BY a.rowid""", (cid,),
    )
    for row in rows:
        grant = loads(row["grant_json"])
        started = bool(row["consumed_at"])
        active = row["state"] in {"PENDING", "CLAIMED", "CONSUMED", "UNCERTAIN"}
        if active and "expectedCost" in grant:
            charge(grant["expectedCost"])
        elif started and grant.get("proposal"):
            charge(grant["proposal"]["expectedCost"])
        if row["origin"] == "POLICY" and (active or started or row["state"] == "DONE"):
            totals[row["kind"]] += 1
            if grant.get("proposal"):
                history.append(grant["proposal"])
    return {
        "spent": used, "remaining": {k: max(0, v - used[k]) for k, v in limits.items()},
        "reworks": totals["REWORK"], "reverifies": totals["REVERIFY"], "previous": history,
    }


def fits(remaining, cost):
    return all(cost[field] <= limit for field, limit in remaining.items())


def reserve(conn, contract, cost):
    remaining = accounting(conn, contract)["remaining"]
    if not fits(remaining, cost):
        raise Conflict("BUDGET_EXHAUSTED", "insufficient budget for the full verification")
    return remaining
