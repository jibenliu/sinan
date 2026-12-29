"""Synthetic contracts and registrations for local acceptance workflows."""
from __future__ import annotations

from ..acceptance.boundary import SPEC, read


def example(name="paid-export"):
    return read(SPEC / "samples" / (name + ".json"))


def project(name="paid-export", *, explore=False):
    sample = example(name)
    policy = sample["effectivePolicy"]
    return {
        "mode": "OPTIONAL", "sopRef": "timeline-change@1",
        "scope": {"allow": ["web/"], "deny": ["tests/"]},
        "nodes": {"N3": {
            "capabilityRef": "K1", "harness": "codex", "verifierId": "verify-local", "availableActions": policy["allowedActions"],
            "explorationVersion": "docs@1" if explore else None,
        }},
        "projectFacts": [] if explore else sample["context"]["projectFacts"],
        "requirements": {sample["contract"]["requirementRef"]: sample["requirement"]},
        "catalog": read(SPEC / "catalog.json"), "controls": read(SPEC / "controls.json"),
        "effectivePolicy": policy,
    }


def heartbeat(config):
    return {
        "deviceVersion": "demo@1", "capabilities": [
            {"type": "acceptanceV1", "capabilities": config["nodes"]["N3"]["availableActions"]},
            {"mode": "MANAGED_WRITE"},
        ],
        "currentLease": {}, "lastCursor": "0", "projectId": "P9",
        "harness": "codex", "capabilityRef": "K1",
    }


def request(name="paid-export"):
    return {"projectId": "P9", "nodeId": "N3", "harness": "codex", "requirement": example(name)["requirement"]}


def creation(preview, client_id="acceptance-demo"):
    return {
        "projectId": "P9", "nodeId": "N3", "harness": "codex", "clientTaskId": client_id,
        **preview["creationDefaults"],
        **{k: preview[k] for k in ("goal", "contract", "methodProposal", "previewDigest", "requirementRef")},
    }
