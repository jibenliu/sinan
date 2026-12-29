"""Acceptance P2 uses the existing creation operation inside one transaction."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from ..approval_policy import parse_task_approval_policy
from ..operations.creation import prepare_create_task
from ..operations.outbox import _insert_outbox
from ..service.types import Conflict, Forbidden, KeyReused, ServiceError, ValidationError
from ..service.values import _iso
from ..sops import canonical_json, sha256_digest
from .boundary import freeze, loads
from .contexts import Contexts, node_profile, stale
from .mode import current
from .preview import build, normalize, sample
from .schema import validate_document


def _approval(policy):
    return {k: policy[k] for k in ("makerChecker", "requiredApprovals")}


def _validate_profiles(projects):
    if not isinstance(projects, dict):
        raise ValueError("acceptance configuration must be a project mapping")
    for key, project in projects.items():
        validate_document(key, "id")
        if project["mode"] == "OFF" and not project.get("nodes"):
            continue
        if project["mode"] not in {"OFF", "OPTIONAL", "REQUIRED"} or not project["nodes"]:
            raise ValueError("invalid project mode or nodes")
        policy = project["effectivePolicy"]
        validate_document(policy, "effectivePolicy")
        parse_task_approval_policy(_approval(policy))
        if not set(policy["allowedActions"]) <= project["catalog"]["actions"].keys():
            raise ValueError("unregistered acceptance action")
        if not project["sopRef"] or not isinstance(project["controls"], dict):
            raise ValueError("missing SOP or control set")
        for item in project.get("mandatoryCriteria", []):
            validate_document(item, "criterion")
            if item["source"] != "PROJECT_POLICY":
                raise ValueError("invalid mandatory criterion")
        for name in ("allow", "deny"):
            paths = project["scope"][name]
            if not isinstance(paths, list) or any(
                not isinstance(path, str) or not path.strip() or path.startswith("/")
                or "\\" in path or ".." in path.split("/") for path in paths
            ):
                raise ValueError("invalid project scope")
        for node, registration in project["nodes"].items():
            validate_document(node, "id")
            if (not registration["capabilityRef"] or registration["harness"] not in {"codex", "claude"}
                    or not isinstance(registration["availableActions"], list)):
                raise ValueError("invalid node registration")


class AcceptanceService:
    def __init__(self, service, projects):
        _validate_profiles(projects)
        self.projects = deepcopy(projects)
        self.service = service
        self.contexts = Contexts()

    def bind_claim(self, conn, result, now):
        if result.lease_less or not current(conn, result.task_id):
            return result
        row = conn.execute(
            "SELECT * FROM acceptance_lease_bindings WHERE task_id=?", (result.task_id,),
        ).fetchone()
        if result.expires_at <= now:
            raise Conflict("LEASE_EXPIRED", "expired acceptance claim cannot run")
        if not row or row["run_id"] != result.run_id:
            conn.execute(
                """INSERT INTO acceptance_lease_bindings(task_id, run_id, activation_ref, updated_at)
                   VALUES(?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET
                   run_id=excluded.run_id, activation_ref=excluded.activation_ref, updated_at=excluded.updated_at""",
                (result.task_id, result.run_id, result.command_id, _iso(now)),
            )
            return replace(result, activation_ref=result.command_id)
        return replace(result, activation_ref=row["activation_ref"])

    def enabled(self, project_id):
        return self.projects.get(project_id, {}).get("mode", "OFF") != "OFF"

    def check_legacy_creation(self, conn, actor, project_id, claims):
        if self.projects.get(project_id, {}).get("mode") == "REQUIRED":
            self.service._assert_project_access(conn, actor, project_id, "create_task", project_claims=claims)
            raise Conflict("ACCEPTANCE_CONTRACT_REQUIRED", "此项目要求先确认验收契约")

    def _access(self, conn, project_id, principal):
        if not principal.subject:
            raise ServiceError("UNAUTHENTICATED", "需要登录", status=401)
        if principal.authorized_projects is not None and project_id not in principal.authorized_projects:
            raise Forbidden("项目不在授权范围内")
        self.service._assert_project_access(
            conn, principal.subject, project_id, "create_task", project_claims=principal.authorized_projects,
        )
        if not self.enabled(project_id):
            raise Forbidden("项目未启用验收契约")
        return self.projects[project_id]

    def authorize_nodes(self, project_id, principal):
        with self.service.store.transaction() as conn:
            self._access(conn, project_id, principal)

    def _node(self, conn, project_id, node_id, now):
        return node_profile(conn, project_id, self.projects[project_id], node_id,
                            now, self.service.node_online_window_seconds)

    def describe_nodes(self, project_id, nodes):
        if not self.enabled(project_id):
            return
        with self.service.store.transaction() as conn:
            for row in nodes:
                info = self._node(conn, project_id, row["nodeId"], self.service.clock.now())
                if info:
                    row["acceptanceCapabilities"] = info[0]
                elif self.projects[project_id]["mode"] == "REQUIRED":
                    row["acceptanceCapabilities"] = {
                        "mode": "REQUIRED", "availableActions": [], "canExplore": False, "canDraft": False,
                    }

    def heartbeat(self, conn, node_id, project_id, facts, reply, now):
        if self.enabled(project_id):
            info = self._node(conn, project_id, node_id, now)
            if info:
                return self.contexts.exchange(now, project_id, node_id, info[1], facts, reply)
        return reply

    def preview(self, principal, body):
        project_id = body.get("projectId")
        validate_document(project_id, "id")
        with self.service.store.transaction() as conn:
            project = self._access(conn, project_id, principal)
            request, ref = normalize(body, project)
            now = self.service.clock.now()
            node_id = request["nodeId"]
            info = self._node(conn, project_id, node_id, now)
            if not info:
                raise Conflict("NODE_UNAVAILABLE", "节点未提供有效的验收能力，请检查节点登记和心跳")
            capability, fingerprint = info
            version = project["nodes"][node_id].get("explorationVersion") if capability["canExplore"] else None
            item = self.contexts.acquire(now, principal.subject, request, fingerprint, version, ref)
            if not item.preview or "experience" in project:
                try:
                    result = build(item, project, capability["availableActions"], now=now)
                except Exception:
                    self.contexts.items.pop(item.ref, None)
                    raise
                if result["canCreate"] and not self.service.sop_registry.has_ref(project["sopRef"]):
                    result.update(canCreate=False, previewState="PLAN_ONLY")
                    result["unresolved"].append({"code": "SOP_UNAVAILABLE", "description": "执行计划未登记"})
                if item.pending:
                    return deepcopy(result)
                item.preview = result
            return deepcopy(item.preview)

    def create(self, principal, body, key):
        project_id = body.get("projectId")
        validate_document(project_id, "id")
        if not isinstance(key, str) or not key.strip():
            raise ValidationError("Idempotency-Key is required")
        actor = principal.subject
        scope = canonical_json(["acceptance/v1", "P2", project_id, actor, "tasks"])
        digest = sha256_digest(body)
        with self.service.store.transaction() as conn:
            project = self._access(conn, project_id, principal)
            previous = conn.execute(
                "SELECT request_digest, response_json FROM idempotency_keys WHERE scope=? AND idempotency_key=?",
                (scope, key),
            ).fetchone()
            if previous:
                if previous["request_digest"] != digest:
                    raise KeyReused()
                return loads(previous["response_json"])
            now = self.service.clock.now()
            item, preview, frozen = self.confirm(conn, actor, project_id, body, project, now)
            operation = prepare_create_task(
                scenario_pack_registry=self.service.scenario_pack_registry,
                project_id=project_id, creator=actor, client_task_id=body.get("clientTaskId"),
                goal=body["goal"], node_id=item.node, harness=body["harness"], mode=body["mode"],
                capability_ref=body["capabilityRef"], sop_ref=body["sopRef"], idempotency_key=key,
                scenario_pack_id=body.get("scenarioPackId"), scenario_pack_version=body.get("scenarioPackVersion"),
                approval_policy=_approval(project["effectivePolicy"]), issue_origin=None,
            )
            created = replace(operation, request_digest=digest, idempotency_scope=scope, uses_contract=True).apply(
                conn, access=self.service, ids=self.service.ids, sop_registry=self.service.sop_registry,
                write_outbox=_insert_outbox, project_claims=principal.authorized_projects,
                now=now, now_text=_iso(now),
            )
            contract_id = self.store_contract(conn, created.task_id, created.goal_version, actor, item,
                                              preview, frozen, now)
            result = {
                "taskId": created.task_id, "rev": int(created.task_rev), "goalVersion": created.goal_version,
                "contractId": contract_id, "contractDigest": frozen.contract_digest, "mode": "ACCEPTANCE_V1",
            }
            conn.execute(
                "UPDATE idempotency_keys SET response_json=? WHERE scope=? AND idempotency_key=?",
                (canonical_json(result), scope, key),
            )
            return result

    def confirm(self, conn, actor, project_id, body, project, now):
        item = self.contexts.confirmed(now, actor, project_id, body.get("previewDigest"))
        info = self._node(conn, project_id, item.node, now)
        if not info or item.fingerprint != info[1]:
            raise stale()
        preview = build(item, project, info[0]["availableActions"], now=now)
        if not preview["canCreate"]:
            raise ServiceError("ACCEPTANCE_GAPS", "必验项缺少可验证方案", status=422)
        request = item.request
        expected = {
            **preview["creationDefaults"],
            **{k: preview[k] for k in ("goal", "contract", "methodProposal", "previewDigest")},
            **{k: request[k] for k in ("projectId", "nodeId", "harness", "requirementRef", "requestedPolicy")},
        }
        if set(body) - (expected.keys() | {"clientTaskId", "scenarioPackId", "scenarioPackVersion"}):
            raise ValidationError("unknown creation fields")
        confirmed = {k: body.get(k) for k in expected}
        if "requestedPolicy" not in body:
            confirmed["requestedPolicy"] = {}
        if canonical_json(confirmed) != canonical_json(expected):
            raise stale()
        frozen = freeze(sample(preview, request), project["catalog"])
        if not self.service.sop_registry.get_by_ref(body["sopRef"]):
            raise ServiceError("SOP_UNAVAILABLE", "执行计划未登记", status=422)
        return item, preview, frozen

    def store_contract(self, conn, task_id, version, actor, item, preview, frozen, now):
        contract_id = self.service.ids.new_id("contract")
        conn.execute(
            """INSERT INTO acceptance_contracts(
               contract_id,task_id,goal_version,schema_version,contract_digest,contract_json,
               policy_json,confirmed_json,method_json,context_digest,confirmed_by,confirmed_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (contract_id, task_id, version, "acceptance/v1", frozen.contract_digest,
             canonical_json(preview["contract"]), canonical_json(preview["effectivePolicy"]),
             frozen.confirmed, canonical_json(preview["methodProposal"]), item.fingerprint, actor, _iso(now)),
        )
        return contract_id
