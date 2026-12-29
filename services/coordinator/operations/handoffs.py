"""Build and persist bounded handoff summaries during run claim."""

from __future__ import annotations

import json
from typing import Any

from ..service.rules import (
    MAX_HANDOFF_APPROVALS,
    MAX_HANDOFF_INSTRUCTION_REF_CHARS,
    MAX_HANDOFF_MANIFEST_DIGESTS,
    MAX_HANDOFF_MISSING_ASSERTIONS,
    MAX_HANDOFF_REF_CHARS,
    MAX_HANDOFF_UNRESOLVED_EFFECTS,
    MAX_RUN_HANDOFF_SUMMARY_BYTES,
)
from ..service.types import Connection, IdGenerator
from ..service.values import _canonical_json, _digest


def _bounded_handoff_text(
    value: Any,
    *,
    max_chars: int = MAX_HANDOFF_REF_CHARS,
) -> tuple[str | None, bool]:
    """Return a bounded optional text reference and whether it was cut."""
    if not isinstance(value, str) or not value:
        return None, False
    if len(value) <= max_chars:
        return value, False
    return value[:max_chars], True


def _handoff_json_list(raw: Any) -> list[Any]:
    if not isinstance(raw, str) or not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def _handoff_json_dict(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _fit_run_handoff_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """Deterministically bound a handoff summary to the 32KB cap."""
    limit = MAX_RUN_HANDOFF_SUMMARY_BYTES - 256

    def size() -> int:
        return len(_canonical_json(summary).encode("utf-8"))

    if size() <= limit:
        return summary
    summary["truncated"] = True
    if summary["priorApprovals"]:
        summary["priorApprovals"] = []
        if size() <= limit:
            return summary
    if summary["priorManifests"]["digests"]:
        summary["priorManifests"] = {
            "count": summary["priorManifests"]["count"],
            "digests": [],
            "truncated": True,
        }
        summary["priorManifestDigests"] = []
        if size() <= limit:
            return summary
    if summary["unresolvedEffects"]:
        summary["unresolvedEffects"] = []
        if size() <= limit:
            return summary
    if summary["assertions"]["missingAssertionIds"]:
        summary["assertions"]["missingAssertionIds"] = []
        summary["assertionSummary"]["missingAssertionIds"] = []
        if size() <= limit:
            return summary
    for key in ("priorBundleRef", "priorArtifactRef", "priorBundleDigest"):
        summary[key] = None
    summary["instructionRefs"] = {"prior": None, "new": None}
    if size() <= limit:
        return summary
    summary["priorBundleId"] = None
    summary["priorWorkspaceRev"] = None
    return summary


def _create_run_handoff(
    conn: Connection,
    *,
    ids: IdGenerator,
    task_id: str,
    prior_run: Any,
    to_run_id: str,
    to_epoch: int,
    to_goal_version: str,
    now_text: str,
) -> dict[str, Any]:
    """Build/store the bounded deterministic handoff from the prior run."""
    from_run_id = prior_run["run_id"]
    from_epoch = int(prior_run["epoch"])
    from_goal_version = str(prior_run["goal_version"])
    truncated = False

    def ref(
        value: Any,
        *,
        max_chars: int = MAX_HANDOFF_REF_CHARS,
    ) -> str | None:
        nonlocal truncated
        text, cut = _bounded_handoff_text(value, max_chars=max_chars)
        if cut:
            truncated = True
        return text

    bundle = conn.execute(
        """
        SELECT * FROM evidence_bundles
        WHERE run_id = ?
        ORDER BY created_at DESC, rowid DESC
        LIMIT 1
        """,
        (from_run_id,),
    ).fetchone()
    bundle_id: str | None = None
    bundle_ref: str | None = None
    artifact_ref: str | None = None
    bundle_eligible: bool | None = None
    bundle_digest: str | None = None
    prior_workspace_rev: str | None = None
    assertion_summary = {
        "total": 0,
        "PASS": 0,
        "FAIL": 0,
        "UNKNOWN": 0,
        "pass": 0,
        "fail": 0,
        "unknown": 0,
        "byStatus": {"PASS": 0, "FAIL": 0, "UNKNOWN": 0},
        "missing": 0,
        "missingAssertionIds": [],
    }
    bundle_unresolved: list[Any] = []
    if bundle is not None:
        bundle_id = ref(bundle["bundle_id"])
        bundle_ref = ref(bundle["bundle_ref"])
        artifact_ref = ref(bundle["artifact_ref"])
        bundle_eligible = bool(bundle["acceptance_eligible"])
        bundle_digest = ref(bundle["digest"], max_chars=128)
        prior_workspace_rev = ref(bundle["workspace_rev"])
        results = _handoff_json_list(bundle["assertion_results_json"])
        counts = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
        for result in results:
            if (
                isinstance(result, dict)
                and result.get("status") in counts
            ):
                counts[result["status"]] += 1
        missing_all = [
            item
            for item in _handoff_json_list(
                bundle["missing_assertions_json"]
            )
            if isinstance(item, str)
        ]
        if len(missing_all) > MAX_HANDOFF_MISSING_ASSERTIONS:
            truncated = True
        missing_ids = []
        for item in missing_all[:MAX_HANDOFF_MISSING_ASSERTIONS]:
            text = ref(item)
            if text is not None:
                missing_ids.append(text)
        assertion_summary = {
            "total": len(results),
            "PASS": counts["PASS"],
            "FAIL": counts["FAIL"],
            "UNKNOWN": counts["UNKNOWN"],
            "pass": counts["PASS"],
            "fail": counts["FAIL"],
            "unknown": counts["UNKNOWN"],
            "byStatus": {
                "PASS": counts["PASS"],
                "FAIL": counts["FAIL"],
                "UNKNOWN": counts["UNKNOWN"],
            },
            "missing": len(missing_all),
            "missingAssertionIds": missing_ids,
        }
        bundle_unresolved = _handoff_json_list(
            bundle["unresolved_effects_json"]
        )

    # Current unresolved effects from the prior run (same derivation as
    # E2) plus anything the prior bundle recorded, capped/deduplicated.
    event_rows = conn.execute(
        """
        SELECT event_id, call_id, effect FROM run_events
        WHERE run_id = ?
        ORDER BY received_at ASC, seq ASC
        """,
        (from_run_id,),
    ).fetchall()
    resolved_calls = {
        row["call_id"]
        for row in event_rows
        if row["call_id"]
        and row["effect"] in {"NONE_CONFIRMED", "CHANGED"}
    }
    unresolved_all: list[str] = []
    seen_calls: set[str] = set()
    for row in event_rows:
        if row["effect"] != "UNKNOWN":
            continue
        call_id = row["call_id"]
        if call_id:
            if call_id in resolved_calls or call_id in seen_calls:
                continue
            unresolved_all.append(f"call:{call_id}")
            seen_calls.add(call_id)
        else:
            unresolved_all.append(f"event:{row['event_id']}")
    command_rows = conn.execute(
        """
        SELECT command_id FROM commands
        WHERE run_id = ? AND status = 'UNKNOWN'
        ORDER BY command_id ASC
        """,
        (from_run_id,),
    ).fetchall()
    unresolved_all.extend(
        f"command:{row['command_id']}" for row in command_rows
    )
    for item in bundle_unresolved:
        if isinstance(item, str) and item not in unresolved_all:
            unresolved_all.append(item)
    if len(unresolved_all) > MAX_HANDOFF_UNRESOLVED_EFFECTS:
        truncated = True
    unresolved_effects = []
    for item in unresolved_all[:MAX_HANDOFF_UNRESOLVED_EFFECTS]:
        text = ref(item)
        if text is not None:
            unresolved_effects.append(text)

    approval_rows = conn.execute(
        """
        SELECT * FROM approvals
        WHERE run_id = ?
        ORDER BY created_at ASC, rowid ASC
        """,
        (from_run_id,),
    ).fetchall()
    approval_total = len(approval_rows)
    if approval_total > MAX_HANDOFF_APPROVALS:
        truncated = True
        selected_approvals = approval_rows[-MAX_HANDOFF_APPROVALS:]
    else:
        selected_approvals = approval_rows
    prior_approvals = [
        {
            "approvalId": ref(row["approval_id"]),
            "kind": ref(row["kind"], max_chars=32),
            "state": ref(row["state"], max_chars=32),
            "choice": ref(row["choice"], max_chars=64),
            "decisionRef": ref(row["decision_ref"]),
            "approvalRev": str(row["approval_rev"]),
            "createdAt": ref(row["created_at"], max_chars=40),
            "updatedAt": ref(row["updated_at"], max_chars=40),
        }
        for row in selected_approvals
    ]

    if prior_workspace_rev is None:
        for row in reversed(approval_rows):
            workspace = _handoff_json_dict(
                row["bound_facts_json"]
            ).get("workspaceRev")
            if isinstance(workspace, str) and workspace:
                prior_workspace_rev = ref(workspace)
                break

    manifest_total = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM context_manifests WHERE run_id = ?",
            (from_run_id,),
        ).fetchone()["n"]
    )
    manifest_rows = conn.execute(
        """
        SELECT manifest_digest FROM context_manifests
        WHERE run_id = ?
        ORDER BY rowid DESC
        LIMIT ?
        """,
        (from_run_id, MAX_HANDOFF_MANIFEST_DIGESTS + 1),
    ).fetchall()
    manifest_truncated = manifest_total > MAX_HANDOFF_MANIFEST_DIGESTS
    if manifest_truncated:
        truncated = True
    manifest_digests: list[str] = []
    for row in reversed(manifest_rows[:MAX_HANDOFF_MANIFEST_DIGESTS]):
        digest, cut = _bounded_handoff_text(
            row["manifest_digest"],
            max_chars=128,
        )
        if cut:
            truncated = True
            manifest_truncated = True
        if digest is not None:
            manifest_digests.append(digest)

    prior_goal = conn.execute(
        """
        SELECT instruction_ref FROM goal_versions
        WHERE task_id = ? AND version = ?
        """,
        (task_id, from_goal_version),
    ).fetchone()
    new_goal = conn.execute(
        """
        SELECT instruction_ref FROM goal_versions
        WHERE task_id = ? AND version = ?
        """,
        (task_id, to_goal_version),
    ).fetchone()
    prior_instruction_ref = (
        ref(
            prior_goal["instruction_ref"],
            max_chars=MAX_HANDOFF_INSTRUCTION_REF_CHARS,
        )
        if prior_goal is not None
        else None
    )
    new_instruction_ref = (
        ref(
            new_goal["instruction_ref"],
            max_chars=MAX_HANDOFF_INSTRUCTION_REF_CHARS,
        )
        if new_goal is not None
        else None
    )

    handoff_id = ids.new_id("handoff")
    assertion_summary_mirror = dict(assertion_summary)
    assertion_summary_mirror["missingAssertionIds"] = list(
        assertion_summary["missingAssertionIds"]
    )
    manifest_summary = {
        "count": manifest_total,
        "digests": list(manifest_digests),
        "truncated": manifest_truncated,
    }
    summary: dict[str, Any] = {
        "handoffId": handoff_id,
        "taskId": task_id,
        "fromRunId": from_run_id,
        "fromEpoch": str(from_epoch),
        "fromGoalVersion": from_goal_version,
        "toRunId": to_run_id,
        "toEpoch": str(to_epoch),
        "toGoalVersion": to_goal_version,
        "priorWorkspaceRev": prior_workspace_rev,
        "priorBundleId": bundle_id,
        "priorBundleRef": bundle_ref,
        "priorArtifactRef": artifact_ref,
        "priorBundleEligible": bundle_eligible,
        "priorBundleDigest": bundle_digest,
        "assertions": assertion_summary,
        "assertionSummary": assertion_summary_mirror,
        "priorApprovals": prior_approvals,
        "priorApprovalCount": approval_total,
        "priorManifests": manifest_summary,
        "priorManifestCount": manifest_total,
        "priorManifestDigests": list(manifest_digests),
        "instructionRefs": {
            "prior": prior_instruction_ref,
            "new": new_instruction_ref,
        },
        "unresolvedEffects": unresolved_effects,
        "truncated": truncated,
    }
    summary = _fit_run_handoff_summary(summary)
    summary["handoffDigest"] = _digest(summary)
    summary["createdAt"] = now_text
    conn.execute(
        """
        INSERT INTO run_handoffs(
            handoff_id, task_id, from_run_id, from_epoch,
            from_goal_version, to_run_id, to_epoch, to_goal_version,
            prior_workspace_rev, prior_bundle_id,
            assertion_summary_json, prior_approvals_json,
            prior_manifest_count, prior_manifest_digests_json,
            from_instruction_ref, to_instruction_ref,
            unresolved_effects_json, handoff_digest, summary_json,
            created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            summary["handoffId"],
            summary["taskId"],
            summary["fromRunId"],
            from_epoch,
            summary["fromGoalVersion"],
            summary["toRunId"],
            to_epoch,
            summary["toGoalVersion"],
            summary["priorWorkspaceRev"],
            summary["priorBundleId"],
            _canonical_json(summary["assertions"]),
            _canonical_json(summary["priorApprovals"]),
            int(summary["priorManifests"]["count"]),
            _canonical_json(summary["priorManifests"]["digests"]),
            summary["instructionRefs"]["prior"],
            summary["instructionRefs"]["new"],
            _canonical_json(summary["unresolvedEffects"]),
            summary["handoffDigest"],
            _canonical_json(summary),
            summary["createdAt"],
        ),
    )
    return summary
