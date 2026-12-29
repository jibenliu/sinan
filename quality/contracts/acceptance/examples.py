"""Construct proposed wire examples from the same frozen boundary as the tests."""

from copy import deepcopy

from services.coordinator.sops import sha256_digest

from .boundary import SPEC, check_revision, freeze, loads, read
from .controls import control_report
from .planning import compile_method, verification_plan


def load_example(name):
    return read(SPEC / "samples" / (name + ".json")), read(SPEC / "catalog.json")


def register_example(frozen, method_proposal, *, candidate="W1", vectors=None):
    method = compile_method(frozen, method_proposal)
    if vectors is None:
        vectors = read(SPEC / "controls.json")
    controls = control_report(frozen, method, vectors)
    return verification_plan(
        frozen, method_proposal, baseline_digest=sha256_digest({"fixture": "W0"}),
        candidate_digest=sha256_digest({"fixture": candidate}), self_checks=controls,
    )


def menu_variant(sample):
    variant = deepcopy(sample)
    proposal = variant["methodProposal"]
    proposal["steps"][0]["actionRef"] = "browser.menu@1"
    proposal["reason"] = "从菜单进入同一页面，保留所有输入与证据。"
    return variant


def replay(sample, catalog):
    frozen = freeze(sample, catalog)
    initial = register_example(frozen, sample["methodProposal"])
    variant = menu_variant(sample)
    check_revision(frozen, variant, catalog)
    revised = register_example(frozen, variant["methodProposal"])
    return {
        "contractDigest": frozen.contract_digest,
        "previewDigest": frozen.preview_digest,
        "verificationPlanDigest": initial["verificationPlanDigest"],
        "menuPlanDigest": revised["verificationPlanDigest"],
        "instances": len(initial["verificationPlan"]["instances"]),
        "worstCase": initial["verificationPlan"]["worstCase"],
    }


def preview_example(frozen, proposal, available):
    """Apply a synthetic capability snapshot without granting new actions."""
    sample = loads(frozen.confirmed)
    ctx = sample["context"]
    compile_method(frozen, proposal)
    missing = [
        {"stepId": s["id"], "actionRef": s["actionRef"], "code": "CAPABILITY_UNAVAILABLE"}
        for s in proposal["steps"] if s["actionRef"] not in available
    ]
    return {
        "previewState": "PLAN_ONLY" if missing else "READY",
        "contextRef": ctx["contextRef"], "projectFacts": ctx["projectFacts"],
        "methodProposal": proposal, "contract": sample["contract"],
        "coverage": [] if missing else proposal["bindings"], "unresolved": missing,
        "effectivePolicy": sample["effectivePolicy"], "previewDigest": frozen.preview_digest,
        "canCreate": not missing,
    }


def messages():
    """Example requests/responses only. No HTTP calls or writes."""
    sample, catalog = load_example("paid-export")
    frozen = freeze(sample, catalog)
    proposal = sample["methodProposal"]
    result = register_example(frozen, proposal)
    plan = result["verificationPlan"]
    ctx = sample["context"]
    contract = sample["contract"]
    common = {k: ctx[k] for k in ("projectId", "nodeId", "harness")}
    common["requirementRef"] = contract["requirementRef"]
    requested = {k: sample["effectivePolicy"][k] for k in (
        "allowAutoFinal", "allowAutoRework", "maxReworks",
    )}
    preview = {
        "operation": "POST /v1/acceptance/preview",
        "request": {**common, "contextRef": ctx["contextRef"], "requestedPolicy": requested},
        "status": 200,
        "response": preview_example(frozen, proposal, catalog["actions"]),
    }
    # A different version of the project facts must invalidate the old preview.
    limited = deepcopy(sample)
    limited["context"].update({
        "contextRef": "ctx:paid-export:2",
        "projectFacts": [{"ref": "paid-export.facts@2", "fact": "可以下载 CSV，节点暂时无法解析文件。"}],
    })
    unavailable = {
        "operation": preview["operation"],
        "request": {**preview["request"], "contextRef": limited["context"]["contextRef"]},
        "status": 200,
        "response": preview_example(
            freeze(limited, catalog), proposal, set(catalog["actions"]) - {"file.parseCsv@1"}
        ),
    }
    create = {
        "operation": "POST /v1/acceptance/tasks",
        "headers": {"Idempotency-Key": "demo-orders-create-1"},
        "request": {
            **common, "clientTaskId": "demo-orders-1", "mode": "MANAGED_WRITE",
            "capabilityRef": "K1", "sopRef": "S1", "goal": sample["goal"],
            "requestedPolicy": requested, "contract": contract,
            "previewDigest": frozen.preview_digest, "methodProposal": proposal,
        },
        "status": 201,
        "response": {
            "taskId": "task-1", "rev": 1, "goalVersion": ctx["goalVersion"],
            "contractId": "contract-1", "contractDigest": frozen.contract_digest,
            "mode": "ACCEPTANCE_V1",
        },
    }
    attempt = {
        "operation": "POST /v1/acceptance/runs/run-1/attempts",
        "headers": {"Idempotency-Key": "demo-orders-attempt-1"},
        "request": {
            "expectedTaskRev": 7, "epoch": 1, "activationRef": "cmd-1",
            "goalVersion": ctx["goalVersion"], "planRef": "S1",
            "contractDigest": frozen.contract_digest, "baselineDigest": plan["baselineDigest"],
            "candidateDigest": plan["candidateDigest"], "workspaceRev": "W1",
            "artifactRef": "candidate-1", "actionId": None, "methodProposal": proposal,
        },
        "status": 201,
        "response": {
            "attemptId": "attempt-1", "attemptNo": 1, "rev": 8,
            "deadline": "2026-12-29T08:05:00Z", **result,
        },
    }
    return {
        "preview": preview, "plan-only": unavailable,
        "create": create, "attempt": attempt,
    }
