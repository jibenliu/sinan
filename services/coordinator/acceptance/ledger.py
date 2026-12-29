"""Transaction-local identities, versions, evidence barriers and replay keys."""
from __future__ import annotations

from dataclasses import dataclass

from ..service.types import Conflict, Forbidden, KeyReused, NotFound, ValidationError
from ..service.values import _iso, _parse_time
from ..sops import canonical_json, sha256_digest
from .boundary import loads
from .mode import current


def fields(data, required, optional=()):
    if not isinstance(data, dict) or set(data) - set(required) - set(optional):
        raise ValidationError("unexpected fields")
    for key in required:
        if key not in data:
            raise ValidationError(f"{key} is required")


def match(body, expected):
    for key, value in expected.items():
        if key not in body or canonical_json(body[key]) != canonical_json(value):
            raise Conflict("ACCEPTANCE_BINDING_CHANGED", f"{key} does not match", status=412 if key == "epoch" else 409)


@dataclass(frozen=True)
class Intent:
    scope: str
    key: str
    digest: str

    @classmethod
    def make(cls, identity, project, operation, target, key, data):
        if not isinstance(key, str) or not key.strip():
            raise ValidationError("Idempotency-Key is required")
        return cls(canonical_json(["acceptance/v1", identity, project, operation, target]), key, sha256_digest(data))

    def replay(self, conn):
        row = conn.execute(
            "SELECT request_digest,response_json FROM idempotency_keys WHERE scope=? AND idempotency_key=?",
            (self.scope, self.key),
        ).fetchone()
        if row:
            if row["request_digest"] != self.digest:
                raise KeyReused()
            return loads(row["response_json"])

    def remember(self, conn, resource_id, reply, now):
        conn.execute(
            """INSERT INTO idempotency_keys(scope,idempotency_key,request_digest,response_json,
               resource_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(scope,idempotency_key) DO UPDATE SET response_json=excluded.response_json
               WHERE request_digest=excluded.request_digest""",
            (self.scope, self.key, self.digest, canonical_json(reply), resource_id, _iso(now), _iso(now)),
        )
        return reply


def run_context(conn, run_id):
    run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if not run or not current(conn, run["task_id"]):
        raise NotFound("acceptance run not found")
    task = conn.execute("SELECT * FROM tasks WHERE task_id=?", (run["task_id"],)).fetchone()
    contract = conn.execute(
        "SELECT * FROM acceptance_contracts WHERE task_id=? AND goal_version=?",
        (run["task_id"], run["goal_version"]),
    ).fetchone()
    if not contract:
        raise Conflict("CONTRACT_MISSING", "missing contract")
    return run, task, contract


def require_active(conn, now, run, task, data):
    if (run["run_id"] != task["current_run_id"] or run["goal_version"] != task["goal_version"]
            or task["phase"] not in {"RUNNING", "VERIFYING"} or run["state"] != "ACTIVE"):
        raise Conflict("STALE_ATTEMPT", "run is not active")
    lease = conn.execute(
        """SELECT l.*,b.activation_ref FROM leases l
           JOIN acceptance_lease_bindings b ON l.run_id=b.run_id AND l.task_id=b.task_id
           WHERE l.run_id=?""", (run["run_id"],),
    ).fetchone()
    if (not lease or now >= _parse_time(lease["expires_at"]) or lease["holder"] != run["node_id"]
            or lease["epoch"] != run["epoch"]):
        raise Conflict("LEASE_INVALID", "lease expired or superseded", status=412)
    match(data, {"activationRef": lease["activation_ref"], "epoch": run["epoch"],
                 "goalVersion": task["goal_version"], "planRef": run["plan_ref"]})


def event_barriers(conn, run_id):
    events = conn.execute(
        """SELECT stream_id,epoch,seq,call_id,effect,event_id FROM run_events WHERE run_id=?
           ORDER BY epoch,stream_id,seq""", (run_id,),
    ).fetchall()
    barriers = set()
    next_seq, calls = {}, set()
    for event in events:
        stream = (event["epoch"], event["stream_id"])
        if event["seq"] != next_seq.get(stream, 0):
            barriers.add("EVENT_GAP")
        next_seq[stream] = event["seq"] + 1
        call = (event["epoch"], event["call_id"])
        if event["effect"] == "UNKNOWN":
            if event["call_id"]:
                calls.add(call)
            else:
                barriers.add("UNKNOWN_EFFECT")
        elif event["effect"] in {"CHANGED", "NONE_CONFIRMED"}:
            calls.discard(call)
    if calls:
        barriers.add("UNKNOWN_EFFECT")
    for row in conn.execute(
        """SELECT status FROM commands WHERE run_id=? AND kind<>'REVERIFY_CANDIDATE' AND status IN
           ('UNKNOWN','PENDING','DELIVERED','ACCEPTED')""", (run_id,),
    ):
        barriers.add("UNKNOWN_COMMAND" if row["status"] == "UNKNOWN" else "ACTIVE_COMMAND")
    return sorted(barriers)


def checked_profile(acceptance, conn, run, task, contract, now, *, online=True):
    project_id = task["project_id"]
    project = acceptance.projects.get(project_id, {})
    registration = project.get("nodes", {}).get(run["node_id"])
    if not registration or not registration.get("verifierId"):
        raise Forbidden("independent verification not registered")
    frozen = loads(contract["policy_json"])
    limits = project["effectivePolicy"]
    from .diagnosis import policy_allows
    if not policy_allows(limits, frozen):
        raise Conflict("POLICY_CHANGED", "policy changed since confirmation")
    if online:
        info = acceptance._node(conn, project_id, run["node_id"], now)
        if info and project["mode"] == "OFF":
            # Stop opt-in and policy actions. Existing human workflows still
            # require an exact match on every other registration attribute.
            from .contexts import node_profile
            for old in ("OPTIONAL", "REQUIRED"):
                info = node_profile(conn, project_id, {**project, "mode": old}, run["node_id"],
                                    now, acceptance.service.node_online_window_seconds)
                if info and info[1] == contract["context_digest"]:
                    break
        if not info or info[1] != contract["context_digest"]:
            raise Conflict("CONTEXT_CHANGED", "node, project or capability changed")
    return project, registration["verifierId"]


def effect_digest(conn, run_id):
    """Freeze the set of acknowledged writes, independent of observation times."""
    return sha256_digest([list(row) for row in conn.execute(
        """SELECT epoch,stream_id,seq,event_id,content_digest FROM run_events
           WHERE run_id=? AND effect='CHANGED' ORDER BY epoch,stream_id,seq""", (run_id,),
    )])
