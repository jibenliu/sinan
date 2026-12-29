"""Construct a preview from an immutable user request and server-owned policy."""
from __future__ import annotations

from copy import deepcopy

from ..acceptance_planning import PlanningError
from .depth import plan_with_experience, review_questions
from ..service.types import Forbidden, ServiceError, ValidationError
from ..sops import canonical_json, sha256_digest
from .boundary import BoundaryError, freeze, instances
from .contexts import stale
from .planning import compile_method
from .schema import validate_document

PREVIEW_FIELDS = {
    "projectId", "nodeId", "harness", "requirement", "requirementRef",
    "criteria", "goal", "methodProposal", "requestedPolicy", "contextRef",
}


def normalize(body, project):
    if set(body) - PREVIEW_FIELDS:
        raise ValidationError("unknown preview fields")
    request = deepcopy(body)
    ref = request.pop("contextRef", None)
    if ref is not None and not isinstance(ref, str):
        raise ValidationError("invalid contextRef")
    node = request.setdefault("nodeId", next(iter(project["nodes"])))
    validate_document(node, "id")
    registration = project["nodes"].get(node)
    if not registration:
        raise Forbidden("节点不在项目登记范围内")
    if request.setdefault("harness", registration["harness"]) != registration["harness"]:
        raise Forbidden("执行器不在已授权范围内")

    source = request.get("requirementRef")
    sources = project.get("requirements", {})
    if source is not None and (not isinstance(source, str) or not source.strip()):
        raise ValidationError("invalid requirementRef")
    requirement = request.setdefault("requirement", sources.get(source))
    validate_document(requirement, "requirement")
    generated = "req:" + sha256_digest(requirement)
    if source is not None and source != generated and sources.get(source) != requirement:
        raise stale()
    request["requirementRef"] = source or generated
    policy = request.setdefault("requestedPolicy", {})
    if not isinstance(policy, dict):
        raise ValidationError("invalid requestedPolicy")
    effective = project["effectivePolicy"]
    for key, value in policy.items():
        if key == "budget":
            if not isinstance(value, dict):
                raise ValidationError("invalid budget")
            requested = {**effective["budget"], **value}
            validate_document(requested, "cost")
            if any(requested[k] > limit for k, limit in effective["budget"].items()):
                raise Forbidden("申请的预算超过项目上限")
            continue
        if key not in {"allowAutoFinal", "allowAutoRework", "maxReworks", "maxReverifies"}:
            raise ValidationError(f"unsupported requestedPolicy.{key}")
        if (type(value) is not type(effective[key]) or value < 0 or value > effective[key]):
            raise Forbidden("申请的自动操作超出当前项目授权")
    for field in ("goal", "methodProposal"):
        if field in request:
            validate_document(request[field], field)
    if request.get("methodProposal", {}).get("origin") == "EXPERIENCE":
        raise Forbidden("经验来源只由服务端核对")
    if "criteria" in request:
        items = request["criteria"]
        if not isinstance(items, list) or not 1 <= len(items) <= 32:
            raise ValidationError("criteria must contain 1 to 32 entries")
        for item in items:
            validate_document(item, "criterion")
            if item["source"] not in {"USER_REQUIREMENT", "AGENT_SUGGESTION"}:
                raise Forbidden("用户输入不能声明为项目策略或系统标准")
        instances({"criteria": items}, project["catalog"])
    return request, ref


def _goal(request, project, contract):
    source = request["requirementRef"]
    scope = project["scope"]
    result = {
        "instructionRef": source, "sourceRefs": [{"ref": source, "locator": "p1"}],
        "acceptanceRefs": [criterion["id"] for criterion in contract["criteria"]],
    }
    for polarity in ("allow", "deny"):
        result[polarity] = [
            {"clauseId": f"C-{polarity.upper()}-{i}", "sourceRef": source + "#p1",
             "subject": "DEVELOPMENT", "polarity": polarity.upper(), "objectRef": "path:" + path,
             "action": "write", "phase": "IMPLEMENT", "conditions": ["isolated workspace only"]}
            for i, path in enumerate(scope[polarity], 1)
        ]
    if "goal" in request and canonical_json(result) != canonical_json(request["goal"]):
        raise Forbidden("手工目标必须与确认的原文、项目授权和验收范围一致")
    return result


def sample(preview, request):
    context = {key: request[key] for key in ("nodeId", "projectId", "harness")}
    context.update(goalVersion="G1", contextRef=preview["contextRef"], projectFacts=preview["projectFacts"])
    return {
        "requirement": request["requirement"], "context": context,
        **{key: preview[key] for key in ("goal", "contract", "methodProposal", "effectivePolicy")},
    }


def build(item, project, available, *, now=None):
    request, facts = item.request, item.result or {}
    registration = project["nodes"][item.node]
    fixed = {
        "requirementRef": request["requirementRef"], "contextRef": item.ref,
        "creationDefaults": {
            "mode": project.get("executionMode", "MANAGED_WRITE"), "sopRef": project["sopRef"],
            "capabilityRef": registration["capabilityRef"],
        },
        "sources": facts.get("sources", []), "conflicts": facts.get("conflicts", []),
        "explorationGaps": facts.get("gaps", []),
    }
    observations = [*project.get("projectFacts", []), *facts.get("projectFacts", [])]
    policy = {**project["effectivePolicy"]}
    # Project limits alone are never consent to act on this task.
    requested = request["requestedPolicy"]
    policy["budget"] = {**policy["budget"], **requested.get("budget", {})}
    policy.update(allowAutoRework=requested.get("allowAutoRework", False),
                  maxReworks=requested.get("maxReworks", 0),
                  maxReverifies=requested.get("maxReverifies", 0))
    if bool(policy["maxReworks"]) != policy["allowAutoRework"]:
        raise ValidationError("explicit rework authorization and limit required together")
    if item.pending:
        return {**fixed, "previewState": "EXPLORING", "canCreate": False, "goal": None,
                "projectFacts": observations, "methodProposal": None, "contract": None,
                "coverage": [], "unresolved": [], "effectivePolicy": policy, "previewDigest": None}

    context = {"nodeId": item.node, "projectId": item.project, "harness": request["harness"],
               "goalVersion": "G1", "contextRef": item.ref, "projectFacts": observations}
    if observations:
        validate_document(context, "context")
    try:
        preview = plan_with_experience(
            project=project, now=now,
            requirement=request["requirement"], requirement_ref=request["requirementRef"],
            context=context, catalog=project["catalog"], effective_policy=policy,
            available_actions=available, controls=project["controls"],
            criteria=request.get("criteria"), method_proposal=request.get("methodProposal"),
            mandatory_criteria=project.get("mandatoryCriteria", []),
        )
    except PlanningError as error:
        raise ServiceError(error.code, str(error), status=400) from error
    preview.update(fixed)
    contract = preview["contract"]
    preview["goal"] = _goal(request, project, contract) if contract else None
    preview["previewDigest"] = sha256_digest({"request": request, "context": context})
    if contract:
        contract["reviewQuestions"] = review_questions(request["requirement"], contract, project)
        if len({question["id"] for question in contract["reviewQuestions"]}) != len(contract["reviewQuestions"]):
            raise ValidationError("duplicate review question id")
        validate_document(contract, "contract")
        instances(contract, project["catalog"])
    if preview["canCreate"]:
        frozen = freeze(sample(preview, request), project["catalog"])
        try:
            compile_method(frozen, preview["methodProposal"])
        except BoundaryError as error:
            preview.update(canCreate=False, previewState="PLAN_ONLY")
            preview["unresolved"].append({"code": error.code, "description": error.location})
        preview["previewDigest"] = frozen.preview_digest
    return preview
