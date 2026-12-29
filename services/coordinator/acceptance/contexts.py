"""Short-lived preview contexts. Access is serialized by the store transaction."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from ..service.types import Conflict, Forbidden, ServiceError, ValidationError
from ..service.values import _iso, _node_is_online, _parse_time
from ..sops import canonical_json, sha256_digest
from .boundary import loads
from .schema import validate_document

TTL = timedelta(minutes=5)
LIMIT = 128


def stale():
    return Conflict("PREVIEW_STALE", "需求、策略、节点或项目事实已变更，请重新预览")


def node_profile(conn, project_id, project, node_id, now, window):
    registration = project.get("nodes", {}).get(node_id)
    if not registration:
        return None
    row = conn.execute(
        "SELECT * FROM nodes WHERE node_id=? AND project_id=?", (node_id, project_id)
    ).fetchone()
    if not row or any(row[key] != registration[field] for key, field in (
        ("harness", "harness"), ("capability_ref", "capabilityRef")
    )):
        return None
    advertised = [c for c in loads(row["capabilities_json"])
                  if isinstance(c, dict) and c.get("type") == "acceptanceV1"]
    if len(advertised) != 1 or not _node_is_online(row, now=now, window_seconds=window):
        return None
    summary = advertised[0]
    actions = summary.get("capabilities", [])
    if not isinstance(actions, list) or not all(isinstance(item, str) for item in actions):
        return None
    available = sorted(set(actions).intersection(
        registration["availableActions"], project["effectivePolicy"]["allowedActions"],
        project["catalog"]["actions"],
    ))
    version = registration.get("explorationVersion")
    can_explore = bool(
        version and summary.get("available") is True and summary.get("projectId") == project_id
        and summary.get("version") == version and summary.get("digest")
    )
    capability = {
        "mode": project["mode"], "availableActions": available,
        "catalogVersion": project["catalog"]["version"],
        "catalogDigest": sha256_digest(project["catalog"]),
        "canExplore": can_explore, "canDraft": True,
        "testEntries": registration.get("testEntries", []),
        "browsers": registration.get("browsers", []),
        "templates": registration.get("templates", []),
        "expiresAt": _iso(_parse_time(row["last_seen"]) + timedelta(seconds=window)),
    }
    return capability, sha256_digest({
        "project": project, "nodeId": node_id, "summary": summary, "device": row["device_version"],
    })


@dataclass
class Context:
    ref: str
    expires: datetime
    actor: str
    project: str
    node: str
    version: str | None
    fingerprint: str
    request: dict
    dispatched: bool = False
    result: dict | None = None
    preview: dict | None = None

    @property
    def pending(self):
        return self.version and self.result is None


class Contexts:
    def __init__(self):
        self.items: dict[str, Context] = {}

    def purge(self, now):
        for key, item in list(self.items.items()):
            if item.expires <= now:
                del self.items[key]

    def acquire(self, now, actor, request, fingerprint, version, ref):
        self.purge(now)
        if ref is not None:
            item = self.items.get(ref)
            if not item:
                raise ServiceError("CONTEXT_EXPIRED", "探索上下文已过期，请重新预览", status=410)
            if (item.actor, item.project) != (actor, request["projectId"]):
                raise Forbidden("上下文不属于当前用户或项目")
            if item.fingerprint != fingerprint or canonical_json(item.request) != canonical_json(request):
                raise stale()
            return item
        if len(self.items) >= LIMIT:
            raise ServiceError("PREVIEW_BUSY", "预览队列已满，请稍后重试", status=503)
        key = "ctx:" + uuid4().hex
        self.items[key] = Context(key, now + TTL, actor, request["projectId"],
                                  request["nodeId"], version, fingerprint, request)
        return self.items[key]

    def confirmed(self, now, actor, project, digest):
        self.purge(now)
        for item in self.items.values():
            if (item.actor == actor and item.project == project and item.preview
                    and item.preview["previewDigest"] == digest):
                return item
        raise stale()

    def exchange(self, now, project_id, node_id, fingerprint, facts, reply):
        self.purge(now)
        if facts is not None:
            if not isinstance(facts, dict) or len(canonical_json(facts).encode()) > 65536:
                raise ValidationError("acceptanceFacts must be an object within 64 KiB")
            ref = facts.get("contextRef")
            item = self.items.get(ref) if isinstance(ref, str) else None
            # Late replies after expiry, restart or a version change have no effect.
            if item and item.fingerprint == fingerprint:
                if (not item.dispatched or item.project != project_id or item.node != node_id
                        or facts.get("projectId") != project_id or facts.get("version") != item.version):
                    raise Forbidden("探索结果与节点授权不匹配")
                if item.result is None:
                    item.result = _validated_result(facts, item)
                elif canonical_json(item.result) != canonical_json(facts):
                    raise Conflict("FACTS_CHANGED", "已确认的探索结果不能被覆盖")
        for item in self.items.values():
            if (item.pending and not item.dispatched and item.node == node_id
                    and item.project == project_id and item.fingerprint == fingerprint):
                item.dispatched = True
                reply["explorationRequest"] = {
                    "projectId": project_id, "contextRef": item.ref,
                    "version": item.version, "requirement": item.request["requirement"],
                }
                break
        return reply


def _validated_result(facts, item):
    fields = {"projectFacts", "sources", "conflicts", "gaps", "capabilities"}
    if set(facts) != fields | {"contextRef", "projectId", "version"} or any(
        not isinstance(facts.get(key), list) for key in fields
    ):
        raise ValidationError("invalid acceptanceFacts fields")
    if facts["projectFacts"]:
        validate_document({
            "nodeId": item.node, "projectId": item.project, "goalVersion": "G1",
            "harness": item.request["harness"], "contextRef": item.ref,
            "projectFacts": facts["projectFacts"],
        }, "context")
    refs = {fact["ref"] for fact in facts["projectFacts"]}
    sources = facts["sources"]
    if (len(refs) != len(facts["projectFacts"]) or len(refs) != len(sources)
            or any(not isinstance(s, dict) or s.get("version") != item.version
                   or not isinstance(s.get("ref"), str) or not s.get("path")
                   or not s.get("kind") for s in sources)
            or {s["ref"] for s in sources} != refs):
        raise ValidationError("acceptanceFacts require distinct versioned sources")
    return facts
