"""Campaign lifecycle: new, draft, approve-plan, handoff, status and memory review.

This layer never talks to Sinan.  It only manages local planning artifacts and
the single human approval gate.  Execution and acceptance evidence stay in
Sinan; see :mod:`sinan_delivery.sinan` for the read-only integration.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any

from . import memory, validation
from .agent import parse_agent_command, run_agent_command
from .errors import DeliveryError
from .prompting import artifact_path, build_prompt, prompt_path, read_artifact, read_brief
from .store import (
    AGENT_DEFAULT_MAX_OUTPUT_BYTES,
    AGENT_DEFAULT_TIMEOUT,
    AGENT_MAX_OUTPUT_BYTES,
    AGENT_MAX_TIMEOUT,
    MAX_ARTIFACT_BYTES,
    MAX_BODY_BYTES,
    MAX_INPUT_BYTES,
    MAX_RESPONSE_BYTES,
    ROLES,
    REQUIRED_PLAN_ROLES,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    campaign_dir,
    campaigns_dir,
    data_dir,
    decode_utf8,
    ensure_within,
    existing_campaign_dir,
    iter_campaign_states,
    load_campaign_state,
    load_config,
    json_bytes,
    now_iso,
    read_limited_bytes,
    save_campaign_state,
    sha256_bytes,
    sha256_file,
    slugify,
    utc_now,
    validate_campaign_id,
    validate_description,
    validate_human_name,
    validate_output_limit,
    validate_positive_timeout,
    validate_role,
    validate_tags,
    validate_title,
)

MAX_PACKET_BYTES = 8_000_000
MAX_NOTE_CHARS = 2000
MAX_FEEDBACK_TEXT_CHARS = 20_000
MAX_FEEDBACK_QUESTION_CHARS = 2_000
MAX_FEEDBACK_ENTRIES = 200

FEEDBACK_KINDS = (
    "guidance",
    "clarification",
    "acceptance",
    "scope",
    "authority",
)
FEEDBACK_REQUIRES_REAPPROVAL = frozenset({"acceptance", "scope", "authority"})


# ---------------------------------------------------------------------------
# Small helpers


def _add_unique(items: list[str], message: str) -> None:
    if message and message not in items:
        items.append(message)


def _campaign_path(
    root: str | os.PathLike[str],
    campaign_id: str,
    relative: str,
    *,
    resolve: bool = False,
) -> Path:
    base = existing_campaign_dir(root, campaign_id)
    target = base / relative
    checked = ensure_within(base, target, what="活动文件路径")
    return checked if resolve else target


def _write_campaign_bytes(
    root: str | os.PathLike[str],
    campaign_id: str,
    relative: str,
    payload: bytes,
) -> None:
    target = _campaign_path(root, campaign_id, relative)
    atomic_write_bytes(target, payload)


def _write_campaign_json(
    root: str | os.PathLike[str],
    campaign_id: str,
    relative: str,
    value: Any,
) -> None:
    _write_campaign_bytes(root, campaign_id, relative, json_bytes(value))


def _clean_note(note: Any) -> str | None:
    if note is None:
        return None
    text = str(note).strip()
    if not text:
        return None
    if len(text) > MAX_NOTE_CHARS:
        raise DeliveryError(f"备注过长（最多 {MAX_NOTE_CHARS} 字符）")
    if "\x00" in text:
        raise DeliveryError("备注不能包含 NUL")
    return text


def _clean_feedback_text(
    value: Any,
    field: str,
    *,
    max_len: int,
    required: bool,
) -> str | None:
    if value is None:
        if required:
            raise DeliveryError(f"{field} 不能为空")
        return None
    if not isinstance(value, str):
        raise DeliveryError(f"{field} 必须是文本")
    text = value.strip()
    if not text:
        if required:
            raise DeliveryError(f"{field} 不能为空")
        return None
    if len(text) > max_len:
        raise DeliveryError(f"{field} 过长（最多 {max_len} 字符）")
    if "\x00" in text:
        raise DeliveryError(f"{field} 不能包含 NUL")
    return text


def _feedback_entries(state: dict[str, Any]) -> list[dict[str, Any]]:
    raw = state.get("feedback")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise DeliveryError("活动状态中的 feedback 必须是数组")
    return [item for item in raw if isinstance(item, dict)]


def _open_reapproval_feedback(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for item in _feedback_entries(state)
        if item.get("requiresReapproval") is True and item.get("status") == "open"
    ]


def _feedback_id(
    existing: list[dict[str, Any]],
    *,
    kind: str,
    text: str,
    by: str,
    question: str | None,
    now: str | None,
) -> str:
    stamp = utc_now(now).strftime("%Y%m%dT%H%M%SZ")
    seed = "\0".join([kind, text, by, question or ""])
    base = f"fb-{stamp}-{sha256_bytes(seed.encode('utf-8'))[:8]}"
    used = {item.get("id") for item in existing}
    candidate = base
    suffix = 1
    while candidate in used:
        suffix += 1
        candidate = f"{base}-{suffix}"
    return candidate


def _preflight_file_target(path: Path, what: str) -> None:
    if path.exists() and not path.is_file():
        raise DeliveryError(f"{what}路径已存在但不是普通文件")
    parent = path.parent
    if parent.exists() and not parent.is_dir():
        raise DeliveryError(f"{what}的上级路径不是目录")


# ---------------------------------------------------------------------------
# Artifacts, approval gate and handoff freshness


def describe_artifacts(
    root: str | os.PathLike[str],
    campaign_id: str,
    *,
    strict: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Hash current role artifacts.  Human edits are always read from disk."""

    entries: list[dict[str, Any]] = []
    warnings: list[str] = []
    for role in ROLES:
        rel = f"artifacts/{role}.md"
        path = artifact_path(root, campaign_id, role)
        try:
            if not path.exists():
                continue
            if not path.is_file():
                raise DeliveryError(f"工件路径不是普通文件: {rel}")
            raw = read_limited_bytes(path, MAX_ARTIFACT_BYTES, f"工件 {rel}")
            text = decode_utf8(raw, f"工件 {rel}", strip_bom=True)
            if not text.strip():
                raise DeliveryError(f"工件为空: {rel}")
            entries.append(
                {
                    "role": role,
                    "path": rel,
                    "sha256": sha256_bytes(raw),
                    "bytes": len(raw),
                }
            )
        except DeliveryError as exc:
            if strict:
                raise
            warnings.append(str(exc))
            entries.append(
                {
                    "role": role,
                    "path": rel,
                    "exists": True,
                    "error": str(exc),
                }
            )
    return entries, warnings


def _gate_artifact_list(gate: Any) -> list[dict[str, Any]]:
    if not isinstance(gate, dict):
        return []
    raw = gate.get("artifacts")
    result: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return result
    for item in raw:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        sha = item.get("sha256")
        if not isinstance(role, str) or not isinstance(sha, str):
            continue
        entry: dict[str, Any] = {
            "role": role,
            "path": item.get("path") if isinstance(item.get("path"), str) else f"artifacts/{role}.md",
            "sha256": sha,
        }
        size = item.get("bytes")
        if isinstance(size, int) and not isinstance(size, bool):
            entry["bytes"] = size
        result.append(entry)
    return result


def _gate_analysis(state: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    current: dict[str, str] = {
        entry["role"]: entry["sha256"]
        for entry in entries
        if isinstance(entry.get("sha256"), str)
    }
    gate = state.get("gate")
    result: dict[str, Any] = {
        "status": "not_approved",
        "fresh": False,
        "by": None,
        "approvedAt": None,
        "note": None,
        "reason": None,
        "artifacts": [],
        "current": current,
        "openChangeIds": [],
        "feedbackAtApproval": [],
        "acknowledgedChangeIds": [],
        "intentReview": None,
    }
    if not isinstance(gate, dict):
        result["reason"] = "尚未运行 approve-plan"
        return result
    gate_artifacts = _gate_artifact_list(gate)
    expected = {item["role"]: item["sha256"] for item in gate_artifacts}
    result.update(
        {
            "by": gate.get("by"),
            "approvedAt": gate.get("approvedAt"),
            "note": gate.get("note"),
            "artifacts": gate_artifacts,
            "feedbackAtApproval": [
                item
                for item in gate.get("feedbackAtApproval", [])
                if isinstance(item, str)
            ],
            "acknowledgedChangeIds": [
                item
                for item in gate.get("acknowledgedChangeIds", [])
                if isinstance(item, str)
            ],
            "intentReview": (
                gate.get("intentReview")
                if isinstance(gate.get("intentReview"), dict)
                else None
            ),
        }
    )
    missing_required = [role for role in REQUIRED_PLAN_ROLES if role not in expected]
    missing_current = [role for role in REQUIRED_PLAN_ROLES if role not in current]
    open_changes = _open_reapproval_feedback(state)
    result["openChangeIds"] = [
        str(item.get("id"))
        for item in open_changes
        if isinstance(item.get("id"), str)
    ]
    if open_changes:
        result["status"] = "stale"
        result["reason"] = (
            "存在待人工确认的变更请求（"
            + ", ".join(result["openChangeIds"])
            + "）；请修订 product/architecture 工件后重新 approve-plan"
        )
    elif missing_required:
        result["status"] = "stale"
        result["reason"] = "审批记录缺少必需工件的哈希: " + ", ".join(missing_required)
    elif missing_current:
        result["status"] = "stale"
        result["reason"] = "当前缺少必需工件: " + ", ".join(missing_current)
    elif expected != current:
        parts: list[str] = []
        for role in sorted(set(expected) | set(current)):
            if expected.get(role) == current.get(role):
                continue
            if role not in current:
                parts.append(f"{role} 缺失")
            elif role not in expected:
                parts.append(f"{role} 未纳入审批")
            else:
                parts.append(f"{role} 哈希变化")
        result["status"] = "stale"
        result["reason"] = "；".join(parts) or "工件集合或哈希与审批记录不一致"
    else:
        result["status"] = "approved"
        result["fresh"] = True
    return result


def _require_fresh_gate(
    root: str | os.PathLike[str], state: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    entries, _ = describe_artifacts(root, state["id"], strict=True)
    gate = _gate_analysis(state, entries)
    if not gate["fresh"]:
        campaign_id = state["id"]
        if gate["status"] == "not_approved":
            raise DeliveryError(
                f"P 阶段门禁未通过：请先运行 approve-plan {campaign_id} --by <姓名>"
            )
        raise DeliveryError(
            f"P 阶段门禁已失效：{gate['reason']}；请人工复核当前工件后重新运行 "
            f"approve-plan {campaign_id} --by <姓名>"
        )
    return entries, gate


def _handoff_plan_matches(handoff: Any, gate: dict[str, Any]) -> bool:
    if not isinstance(handoff, dict):
        return False
    plan = handoff.get("planArtifacts")
    if not isinstance(plan, list):
        return False
    planned: dict[str, str] = {}
    for item in plan:
        if (
            isinstance(item, dict)
            and isinstance(item.get("role"), str)
            and isinstance(item.get("sha256"), str)
        ):
            planned[item["role"]] = item["sha256"]
    gate_map = {item["role"]: item["sha256"] for item in gate.get("artifacts", [])}
    return bool(planned) and planned == gate_map


def _handoff_status(
    root: str | os.PathLike[str], state: dict[str, Any], gate: dict[str, Any]
) -> dict[str, Any]:
    campaign_id = state["id"]
    packet = _campaign_path(root, campaign_id, "build-packet.md")
    handoff = state.get("handoff")
    warnings: list[str] = []
    file_present = False
    current_sha: str | None = None
    if packet.exists():
        if not packet.is_file():
            _add_unique(warnings, "build-packet.md 路径存在但不是普通文件")
        else:
            file_present = True
            try:
                current_sha = sha256_file(packet, limit=MAX_PACKET_BYTES)
            except DeliveryError as exc:
                _add_unique(warnings, f"无法读取 build-packet.md: {exc}")
            except OSError as exc:
                _add_unique(warnings, f"无法读取 build-packet.md: {exc}")
    if not isinstance(handoff, dict):
        return {
            "status": "untracked" if file_present else "missing",
            "present": file_present,
            "path": "build-packet.md",
            "generatedAt": None,
            "packetSha256": current_sha,
            "recordedSha256": None,
            "planMatches": False,
            "edited": False,
            "hasRecord": False,
            "checklist": [],
            "warnings": warnings,
        }
    plan_matches = _handoff_plan_matches(handoff, gate)
    recorded_sha = handoff.get("packetSha256") if isinstance(handoff.get("packetSha256"), str) else None
    edited = bool(file_present and current_sha != recorded_sha)
    if not file_present:
        status = "missing"
    elif not plan_matches:
        status = "stale"
    elif edited:
        status = "edited"
    else:
        status = "ready"
    checklist = handoff.get("checklist") if isinstance(handoff.get("checklist"), list) else []
    return {
        "status": status,
        "present": file_present,
        "path": "build-packet.md",
        "generatedAt": handoff.get("generatedAt"),
        "packetSha256": current_sha,
        "recordedSha256": recorded_sha,
        "planMatches": plan_matches,
        "edited": edited,
        "hasRecord": True,
        "checklist": [item for item in checklist if isinstance(item, str)],
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Read-only analysis and stage records


def _plan_sha_map(items: Any) -> dict[str, str]:
    if not isinstance(items, list):
        return {}
    result: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        digest = item.get("sha256")
        if isinstance(role, str) and isinstance(digest, str):
            result[role] = digest
    return result


def _link_plan_matches(link: dict[str, Any], gate: dict[str, Any]) -> bool:
    snapshot = _plan_sha_map(link.get("planArtifacts"))
    current = _plan_sha_map(gate.get("artifacts"))
    return bool(snapshot) and bool(current) and snapshot == current


def _link_view(
    state: dict[str, Any],
    gate: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    link = state.get("link")
    if not isinstance(link, dict):
        return None
    sync = link.get("sync") if isinstance(link.get("sync"), dict) else None
    summary = sync.get("summary") if sync and isinstance(sync.get("summary"), dict) else None
    task: dict[str, Any] | None = None
    if isinstance(summary, dict) and isinstance(summary.get("task"), dict):
        task = summary["task"]
    elif isinstance(link.get("task"), dict):
        task = link["task"]
    evidence = None
    if isinstance(summary, dict) and isinstance(summary.get("evidence"), dict):
        evidence = summary["evidence"]
    synced = bool(sync is not None and summary is not None)
    summary_warnings = (
        [item for item in summary.get("warnings", []) if isinstance(item, str)]
        if isinstance(summary, dict) and isinstance(summary.get("warnings"), list)
        else []
    )
    current_plan = False
    current_plan_reason = ""
    if not isinstance(gate, dict) or not gate.get("fresh"):
        current_plan_reason = (
            "当前计划尚未批准或门禁已失效；旧任务的验收不能作为当前计划证据。"
        )
    elif not link.get("planArtifacts"):
        current_plan_reason = (
            "该链接未记录计划工件哈希快照，无法确认属于当前计划；请重新 link-task。"
        )
    elif not _link_plan_matches(link, gate):
        current_plan_reason = (
            "该任务是在旧版本计划下链接的，与当前已批准计划不一致；"
            "请为修订后的计划创建新任务并重新 link-task。"
        )
    else:
        current_plan = True
    accepted = (
        task.get("accepted")
        if synced and isinstance(task, dict) and isinstance(task.get("accepted"), bool)
        else None
    )
    return {
        "linked": True,
        "taskId": link.get("taskId"),
        "apiUrl": link.get("apiUrl"),
        "projectId": link.get("projectId"),
        "actor": link.get("actor"),
        "linkedAt": link.get("linkedAt"),
        "lastSyncedAt": link.get("lastSyncedAt"),
        "synced": synced,
        "task": task,
        "phase": task.get("phase") if isinstance(task, dict) else None,
        "accepted": accepted,
        "acceptedForCurrentPlan": bool(current_plan and accepted is True),
        "currentPlan": current_plan,
        "currentPlanReason": current_plan_reason,
        "acceptanceReason": task.get("acceptanceReason") if isinstance(task, dict) else None,
        "finalApproval": task.get("finalApproval") if isinstance(task, dict) else None,
        "evidence": evidence,
        "raw": link.get("raw") if isinstance(link.get("raw"), dict) else {},
        "warnings": summary_warnings,
    }


def _verify_evidence_refs(root: str | os.PathLike[str], state: dict[str, Any]) -> list[str]:
    link = state.get("link")
    if not isinstance(link, dict):
        return []
    campaign_id = state["id"]
    base = existing_campaign_dir(root, campaign_id)
    refs: list[tuple[Any, Any, str]] = []
    raw = link.get("raw") if isinstance(link.get("raw"), dict) else {}
    for key, label in (("task", "evidence/task.json"), ("evidenceBundles", "evidence/evidence-bundles.json")):
        ref = raw.get(key)
        if ref is None:
            continue
        if not isinstance(ref, dict):
            refs.append((None, None, label))
            continue
        refs.append((ref.get("path"), ref.get("sha256"), label))
    sync = link.get("sync")
    if isinstance(sync, dict) and sync.get("summaryPath") is not None:
        refs.append((sync.get("summaryPath"), sync.get("summarySha256"), "evidence/summary.json"))
    warnings: list[str] = []
    for path_value, expected, label in refs:
        if path_value != label:
            _add_unique(warnings, f"证据引用路径异常: {path_value!r}（应为 {label}）")
            continue
        target = base / label
        try:
            resolved = ensure_within(base, target, what="证据文件路径")
        except DeliveryError as exc:
            _add_unique(warnings, str(exc))
            continue
        if not resolved.is_file():
            _add_unique(warnings, f"证据文件缺失: {label}；请重新 sync")
            continue
        try:
            actual = sha256_file(resolved, limit=MAX_RESPONSE_BYTES)
        except DeliveryError as exc:
            _add_unique(warnings, f"证据文件无法校验: {label}: {exc}")
            continue
        except OSError as exc:
            _add_unique(warnings, f"证据文件无法读取: {label}: {exc}")
            continue
        if isinstance(expected, str) and expected and actual != expected:
            _add_unique(
                warnings,
                f"证据文件与记录不一致: {label}（可能被手工修改）；请重新 sync 以恢复可信原文",
            )
    return warnings


def _prompt_exists(root: str | os.PathLike[str], campaign_id: str, role: str) -> bool:
    try:
        return prompt_path(root, campaign_id, role).is_file()
    except DeliveryError:
        return False


def _raw_stage_statuses(
    root: str | os.PathLike[str],
    state: dict[str, Any],
    entries: list[dict[str, Any]],
    gate: dict[str, Any],
    handoff: dict[str, Any],
    link: dict[str, Any] | None,
    counts: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    campaign_id = state["id"]
    entry_map = {entry["role"]: entry for entry in entries}
    gate_map = {item["role"]: item["sha256"] for item in gate.get("artifacts", [])}
    stages: dict[str, dict[str, Any]] = {}
    for role in ROLES:
        entry = entry_map.get(role)
        if entry is not None and "error" in entry:
            status = "invalid"
        elif (
            gate["fresh"]
            and role in gate_map
            and entry is not None
            and entry.get("sha256") == gate_map.get(role)
        ):
            status = "approved"
        elif entry is not None:
            status = "drafted"
        elif _prompt_exists(root, campaign_id, role):
            status = "prompted"
        else:
            status = "pending"
        stages[role] = {"status": status, "optional": role == "research"}

    if link is not None:
        if not link.get("currentPlan"):
            build_status = "stale"
            acceptance_status = "stale"
        elif not link["synced"]:
            build_status = "linked"
            acceptance_status = "waiting_for_sync"
        else:
            task = link.get("task") if isinstance(link.get("task"), dict) else {}
            phase = task.get("phase")
            if phase == "DONE":
                build_status = "completed"
            elif phase in ("CANCELLED", "FAILED"):
                build_status = "closed"
            else:
                build_status = "in_progress"
            final = task.get("finalApproval") if isinstance(task.get("finalApproval"), dict) else {}
            if task.get("accepted") is True:
                acceptance_status = "accepted"
            elif phase in ("CANCELLED", "FAILED"):
                acceptance_status = "closed"
            elif phase == "DONE" or final.get("state") == "DECIDED":
                acceptance_status = "not_accepted"
            else:
                acceptance_status = "pending_human"
    else:
        handoff_status = handoff.get("status")
        if handoff_status in ("ready", "edited"):
            build_status = "handoff_ready" if gate["fresh"] else "stale"
        elif handoff_status in ("stale", "untracked") or (
            handoff.get("hasRecord") and handoff_status == "missing"
        ):
            build_status = "stale"
        else:
            build_status = "pending"
        acceptance_status = "pending"

    if counts.get("pending", 0) > 0:
        learn_status = "candidate_pending"
    elif counts.get("promoted", 0) > 0:
        learn_status = "promoted"
    elif counts.get("rejected", 0) > 0:
        learn_status = "rejected"
    else:
        learn_status = "pending"

    stages["build"] = {"status": build_status}
    stages["acceptance"] = {"status": acceptance_status}
    stages["learn"] = {"status": learn_status}
    return stages


def _build_view(root: str | os.PathLike[str], state: dict[str, Any]) -> dict[str, Any]:
    campaign_id = state["id"]
    entries, warnings = describe_artifacts(root, campaign_id)
    gate = _gate_analysis(state, entries)
    if gate["status"] == "stale":
        _add_unique(
            warnings,
            f"P 阶段门禁失效：{gate['reason']}；请人工复核后重新 approve-plan。",
        )
    handoff = _handoff_status(root, state, gate)
    if handoff["status"] == "stale":
        _add_unique(
            warnings,
            "build-packet.md 与当前审批计划不一致（或来源计划已变化）；重新 handoff 前请确认人工编辑。",
        )
    if handoff["status"] == "untracked":
        _add_unique(
            warnings,
            "build-packet.md 已存在但没有 handoff 记录；handoff 需要使用 --force 才能覆盖。",
        )
    if handoff.get("hasRecord") and handoff["status"] == "missing":
        _add_unique(warnings, "handoff 记录存在但 build-packet.md 缺失；请重新 handoff。")
    for item in handoff.get("warnings", []):
        _add_unique(warnings, item)

    feedback = _feedback_entries(state)
    link = _link_view(state, gate)
    if link is not None and not link.get("currentPlan"):
        _add_unique(
            warnings,
            "已链接 Sinan 任务不属于当前计划：" + str(link.get("currentPlanReason") or ""),
        )
    if link is not None and link["synced"]:
        for item in link.get("warnings", []):
            _add_unique(warnings, item)
        task = link.get("task") if isinstance(link.get("task"), dict) else {}
        if (
            link.get("currentPlan")
            and task.get("phase") == "DONE"
            and task.get("accepted") is not True
        ):
            _add_unique(
                warnings,
                "任务 phase=DONE，但未判定为已接受："
                + str(task.get("acceptanceReason") or "缺少 FINAL DECIDED/ACCEPT"),
            )

    for item in _verify_evidence_refs(root, state):
        _add_unique(warnings, item)

    counts = memory.candidate_counts(root, campaign_id=campaign_id)
    for item in counts.get("errors", []):
        _add_unique(warnings, f"候选文件问题: {item}")
    for item in memory.load_approved_memory_blocks(root)[1]:
        _add_unique(warnings, item)

    stages = _raw_stage_statuses(root, state, entries, gate, handoff, link, counts)
    return {
        "entries": entries,
        "warnings": warnings,
        "gate": gate,
        "handoff": handoff,
        "link": link,
        "candidates": counts,
        "feedback": feedback,
        "openChangeIds": gate.get("openChangeIds", []),
        "stages": stages,
    }


def _refresh_stages_in_state(
    root: str | os.PathLike[str], state: dict[str, Any], now: str | None = None
) -> None:
    view = _build_view(root, state)
    timestamp = now_iso(now)
    stages = state.get("stages") if isinstance(state.get("stages"), dict) else {}
    for name in ("research", "product", "architecture", "build", "acceptance", "learn"):
        new_status = view["stages"][name]["status"]
        record = stages.get(name) if isinstance(stages.get(name), dict) else {}
        record = dict(record)
        if record.get("status") != new_status:
            record["status"] = new_status
            record["updatedAt"] = timestamp
        if "updatedAt" not in record:
            record["updatedAt"] = timestamp
        if name == "research":
            record["optional"] = True
        stages[name] = record
    state["stages"] = stages


def _artifact_view(
    entries: list[dict[str, Any]], gate: dict[str, Any], stages: dict[str, Any]
) -> list[dict[str, Any]]:
    entry_map = {entry["role"]: entry for entry in entries}
    gate_map = {item["role"]: item["sha256"] for item in gate.get("artifacts", [])}
    result: list[dict[str, Any]] = []
    for role in ROLES:
        entry = entry_map.get(role)
        view: dict[str, Any] = {
            "role": role,
            "path": f"artifacts/{role}.md",
            "exists": entry is not None,
            "sha256": entry.get("sha256") if isinstance(entry, dict) else None,
            "bytes": entry.get("bytes") if isinstance(entry, dict) else None,
            "approved": False,
            "approvedSha256": gate_map.get(role),
            "status": stages[role]["status"],
        }
        if isinstance(entry, dict) and "error" in entry:
            view["error"] = entry["error"]
        view["approved"] = bool(
            gate["fresh"]
            and isinstance(entry, dict)
            and gate_map.get(role)
            and entry.get("sha256") == gate_map.get(role)
        )
        result.append(view)
    return result


def _next_steps(
    state: dict[str, Any],
    gate: dict[str, Any],
    handoff: dict[str, Any],
    link: dict[str, Any] | None,
    counts: dict[str, Any],
    artifacts: list[dict[str, Any]],
) -> list[str]:
    campaign_id = state["id"]
    steps: list[str] = []
    if gate["status"] == "not_approved":
        missing = [
            item["role"]
            for item in artifacts
            if item["role"] in REQUIRED_PLAN_ROLES and not item.get("exists")
        ]
        for role in missing:
            _add_unique(
                steps,
                f"draft {campaign_id} {role} --input <文件> 或 --agent-cmd '<命令>'（先得到工件）",
            )
        if not missing:
            _add_unique(steps, f"approve-plan {campaign_id} --by <姓名> [--note ...]")
    elif gate["status"] == "stale":
        if gate.get("openChangeIds"):
            _add_unique(
                steps,
                f"先修订 product/architecture 工件以反映变更请求 "
                + ", ".join(gate["openChangeIds"])
                + f"，再由人复核并重新运行 approve-plan {campaign_id} --by <姓名>",
            )
        else:
            _add_unique(
                steps, f"人工复核当前工件后重新运行 approve-plan {campaign_id} --by <姓名>"
            )
    else:
        handoff_status = handoff["status"]
        if handoff_status == "untracked":
            _add_unique(
                steps,
                f"检查现有 build-packet.md 后运行 handoff {campaign_id} --force（覆盖人工内容前请确认）",
            )
        elif handoff_status == "stale":
            _add_unique(
                steps,
                f"检查 build-packet.md 的人工编辑后运行 handoff {campaign_id} --force 重建",
            )
        elif handoff_status == "missing":
            _add_unique(steps, f"handoff {campaign_id}")
        elif link is None and handoff_status in ("ready", "edited"):
            _add_unique(
                steps,
                f"在 Sinan 中由人创建任务，然后 link-task {campaign_id} <taskId> --api-url ... --project ... --actor ...",
            )
    if link is not None:
        if not link.get("currentPlan"):
            _add_unique(
                steps,
                f"旧任务不再适用于当前计划；在 Sinan 中为当前计划创建新任务，然后重新 "
                f"link-task {campaign_id} <taskId> --api-url ... --project ... --actor ...",
            )
        elif not link["synced"]:
            _add_unique(steps, f"sync {campaign_id}")
        else:
            task = link.get("task") if isinstance(link.get("task"), dict) else {}
            if task.get("accepted") is not True:
                _add_unique(
                    steps,
                    "在 Sinan 中由人完成最终审批（FINAL ACCEPT）后重新 sync；或按未接受原因重新走流程",
                )
            pending = counts.get("pending", 0)
            if pending > 0:
                _add_unique(
                    steps,
                    "candidates 查看候选；用 promote <candidate> --by <姓名> 或 "
                    "reject <candidate> --by <姓名> --reason ... 处理",
                )
            elif task.get("accepted") is True:
                _add_unique(
                    steps,
                    f"remember {campaign_id} --kind decision|lesson --title ... --body-file ... --tags ...",
                )
    if not steps:
        steps.append("暂无待执行步骤；可运行 status 查看详情。")
    return steps


def _intent_next_steps(campaign_id: str, intent_view: dict[str, Any]) -> list[str]:
    steps: list[str] = []
    latest = intent_view.get("latest")
    if not isinstance(latest, dict):
        return steps
    record = intent_view.get("record")
    if intent_view.get("current") and isinstance(record, dict):
        effective = record.get("effective") or {}
        if effective.get("decision") in ("clarify", "human_review"):
            unanswered = intent_view.get("unansweredQuestionIds") or []
            if unanswered:
                _add_unique(
                    steps,
                    "查看 AI 需求分诊问题，用 feedback --answer-question <QID> --kind ... --text ... "
                    "记录回答；修订后重新 intent-review 或带 router 参数的 approve-plan 会重新分诊"
                    "（影子模式，不阻断审批）",
                )
            else:
                _add_unique(
                    steps,
                    "查看 AI 需求分诊的复核建议；修订后重新 intent-review 或带 router 参数的 "
                    "approve-plan 会重新分诊（影子模式，不阻断审批）",
                )
    elif isinstance(record, dict):
        _add_unique(
            steps,
            f"AI 需求分诊记录已过期；重新运行 intent-review {campaign_id} "
            "--router-cmd '<命令>' --router-label '<模型标识>'（或带 router 参数的 approve-plan）",
        )
    return steps


def analyze_campaign(root: str | os.PathLike[str], state: dict[str, Any]) -> dict[str, Any]:
    """Read-only, machine-readable status view (also used by link/remember)."""

    campaign_id = state["id"]
    view = _build_view(root, state)
    intent_view = validation.inspect_validation(root, state)
    warnings = list(view["warnings"])
    for item in intent_view.get("warnings", []):
        _add_unique(warnings, item)
    intent_latest = intent_view.get("latest")
    intent_record = intent_view.get("record")
    if isinstance(intent_latest, dict):
        if intent_view.get("current") and isinstance(intent_record, dict):
            effective = intent_record.get("effective") or {}
            decision = effective.get("decision")
            if decision in ("clarify", "human_review"):
                unanswered_total = len(intent_view.get("unansweredQuestionIds") or [])
                blocking = len(intent_view.get("unansweredBlockingQuestionIds") or [])
                _add_unique(
                    warnings,
                    "AI 需求分诊（影子模式）建议"
                    + ("先澄清" if decision == "clarify" else "人工重点复核")
                    + f"：未回答问题 {unanswered_total} 个（影响验收 {blocking} 个）；不阻断 approve-plan。",
                )
        elif isinstance(intent_record, dict):
            reasons = list(intent_view.get("staleReasons") or [])
            if intent_view.get("error"):
                reasons.append(str(intent_view["error"]))
            detail = "；".join(dict.fromkeys(reasons)) or "当前输入与记录不一致"
            _add_unique(
                warnings,
                f"AI 需求分诊记录已过期（影子模式，仅提示）：{detail}；请重新 intent-review。",
            )
    stored_stages = state.get("stages") if isinstance(state.get("stages"), dict) else {}
    stages: dict[str, dict[str, Any]] = {}
    for role in ROLES:
        record = stored_stages.get(role) if isinstance(stored_stages.get(role), dict) else {}
        stages[role] = {
            "status": view["stages"][role]["status"],
            "updatedAt": record.get("updatedAt"),
        }
        if role == "research":
            stages[role]["optional"] = True
    for name in ("build", "acceptance", "learn"):
        record = stored_stages.get(name) if isinstance(stored_stages.get(name), dict) else {}
        stages[name] = {
            "status": view["stages"][name]["status"],
            "updatedAt": record.get("updatedAt"),
        }
    artifacts = _artifact_view(view["entries"], view["gate"], view["stages"])
    return {
        "schemaVersion": 1,
        "root": str(Path(root).resolve()),
        "dataRoot": str(data_dir(root)),
        "campaign": {
            "id": campaign_id,
            "title": state.get("title"),
            "description": state.get("description"),
            "createdAt": state.get("createdAt"),
            "updatedAt": state.get("updatedAt"),
            "path": f".sinan-delivery/campaigns/{campaign_id}",
        },
        "stages": stages,
        "artifacts": artifacts,
        "gate": {
            "status": view["gate"]["status"],
            "fresh": view["gate"]["fresh"],
            "by": view["gate"]["by"],
            "approvedAt": view["gate"]["approvedAt"],
            "note": view["gate"]["note"],
            "reason": view["gate"]["reason"],
            "artifacts": view["gate"]["artifacts"],
            "current": view["gate"]["current"],
            "openChangeIds": view["gate"].get("openChangeIds", []),
            "feedbackAtApproval": view["gate"].get("feedbackAtApproval", []),
            "acknowledgedChangeIds": view["gate"].get("acknowledgedChangeIds", []),
            "intentReview": view["gate"].get("intentReview"),
        },
        "handoff": view["handoff"],
        "link": view["link"],
        "candidates": view["candidates"],
        "feedback": view["feedback"],
        "openChangeIds": view["openChangeIds"],
        "intentReview": intent_view,
        "warnings": warnings,
        "nextSteps": _next_steps(
            state, view["gate"], view["handoff"], view["link"], view["candidates"], artifacts
        )
        + _intent_next_steps(campaign_id, intent_view),
    }


def list_campaign_summaries(root: str | os.PathLike[str]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for state in iter_campaign_states(root):
        view = analyze_campaign(root, state)
        link = view["link"]
        intent = view.get("intentReview") or {}
        intent_latest = intent.get("latest") if isinstance(intent, dict) else None
        summaries.append(
            {
                "id": state["id"],
                "title": state.get("title"),
                "gateStatus": view["gate"]["status"],
                "handoffStatus": view["handoff"]["status"],
                "taskId": link.get("taskId") if link else None,
                "synced": link.get("synced") if link else False,
                "phase": link.get("phase") if link else None,
                "accepted": link.get("accepted") if link else None,
                "acceptedForCurrentPlan": (
                    link.get("acceptedForCurrentPlan") if link else None
                ),
                "linkCurrentPlan": link.get("currentPlan") if link else None,
                "openChanges": len(view.get("openChangeIds", [])),
                "intentDecision": (
                    intent_latest.get("effectiveDecision")
                    if isinstance(intent_latest, dict)
                    else None
                ),
                "intentRisk": (
                    intent_latest.get("riskLevel")
                    if isinstance(intent_latest, dict)
                    else None
                ),
                "intentReviewCurrent": bool(
                    intent.get("current") if isinstance(intent, dict) else False
                ),
                "pendingCandidates": view["candidates"]["pending"],
                "warnings": view["warnings"],
            }
        )
    return summaries


# ---------------------------------------------------------------------------
# New campaign and drafting


def new_campaign(
    root: str | os.PathLike[str] | None,
    title: str,
    description: str | None = "",
    *,
    campaign_id: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    root_path = Path(root).resolve() if root is not None else Path.cwd().resolve()
    clean_title = validate_title(title)
    clean_description = validate_description(description)
    timestamp = now_iso(now)
    if campaign_id is None:
        campaign_id = f"{slugify(clean_title)}-{utc_now(now).strftime('%Y%m%d-%H%M%S')}"
    campaign_id = validate_campaign_id(campaign_id)
    campaigns_dir(root_path)
    target = campaign_dir(root_path, campaign_id)
    if target.exists():
        raise DeliveryError(f"campaign 已存在: {campaign_id}")
    try:
        target.mkdir()
    except FileExistsError as exc:
        raise DeliveryError(f"campaign 已存在: {campaign_id}") from exc
    except OSError as exc:
        raise DeliveryError(f"无法创建活动目录 {campaign_id}: {exc}") from exc
    try:
        for sub in ("artifacts", "prompts", "evidence"):
            (target / sub).mkdir(exist_ok=True)
        description_text = clean_description or (
            "（待补充：目标、用户、使用约束、验收线索等；直接编辑本文件，CLI 不会覆盖。）"
        )
        brief = (
            f"# 活动简报：{clean_title}\n\n"
            f"- Campaign ID: {campaign_id}\n"
            f"- 创建时间: {timestamp}\n"
            "- 流程: research（可选）→ product → architecture → [人工 approve-plan 门禁] → "
            "build → acceptance（Sinan）→ learn（人工晋升）\n\n"
            "## 描述\n\n"
            f"{description_text}\n\n"
            "## 人工补充\n\n"
            "（直接编辑本文件；CLI 不会覆盖它。提示词会读取最新内容。）\n"
        )
        _write_campaign_bytes(root_path, campaign_id, "brief.md", brief.encode("utf-8"))
        state = {
            "schemaVersion": 1,
            "id": campaign_id,
            "title": clean_title,
            "description": clean_description,
            "createdAt": timestamp,
            "updatedAt": timestamp,
            "stages": {
                "research": {"status": "pending", "optional": True, "updatedAt": timestamp},
                "product": {"status": "pending", "updatedAt": timestamp},
                "architecture": {"status": "pending", "updatedAt": timestamp},
                "build": {"status": "pending", "updatedAt": timestamp},
                "acceptance": {"status": "pending", "updatedAt": timestamp},
                "learn": {"status": "pending", "updatedAt": timestamp},
            },
            "artifacts": {},
            "prompts": {},
            "gate": None,
            "handoff": None,
            "link": None,
            "memoryCandidates": [],
            "feedback": [],
            "validation": None,
        }
        save_campaign_state(root_path, state, now=now)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    state = load_campaign_state(root_path, campaign_id)
    return {
        "campaignId": campaign_id,
        "title": clean_title,
        "path": f".sinan-delivery/campaigns/{campaign_id}",
        "briefPath": f".sinan-delivery/campaigns/{campaign_id}/brief.md",
        "statePath": f".sinan-delivery/campaigns/{campaign_id}/campaign.json",
        "createdAt": timestamp,
        "stages": list(state.get("stages", {}).keys()),
        "configHint": "下一步: 编辑 brief.md，然后 draft <campaign> product --input <文件> 或 --agent-cmd '<命令>'",
    }


def draft_artifact(
    root: str | os.PathLike[str],
    campaign_id: str,
    role: str,
    *,
    input_path: str | os.PathLike[str] | None = None,
    agent_cmd: str | None = None,
    timeout: float | None = None,
    max_output_bytes: int | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    validate_role(role)
    if input_path is not None and agent_cmd is not None:
        raise DeliveryError("--input 与 --agent-cmd 只能二选一")
    if agent_cmd is None and (timeout is not None or max_output_bytes is not None):
        raise DeliveryError("--timeout 与 --max-output-bytes 只能和 --agent-cmd 一起使用")
    state = load_campaign_state(root, campaign_id)
    if state.get("gate"):
        raise DeliveryError(
            "该 campaign 已有 P 阶段审批门禁；MVP 不允许再通过 CLI 改写工件（避免覆盖人工内容或绕过门禁）。"
            "如需变更计划，请新建 campaign；手工修改工件会使门禁失效，需要人工复核后重新 approve-plan。"
        )
    timestamp = now_iso(now)

    input_bytes: bytes | None = None
    input_text: str | None = None
    if input_path is not None:
        input_bytes = read_limited_bytes(input_path, MAX_INPUT_BYTES, "--input 文件")
        input_text = decode_utf8(input_bytes, "--input 文件", strip_bom=True)
        if not input_text.strip():
            raise DeliveryError("--input 文件内容为空")

    argv: list[str] | None = None
    validated_timeout: float | None = None
    validated_output: int | None = None
    if agent_cmd is not None:
        argv = parse_agent_command(agent_cmd, root)
        validated_timeout = validate_positive_timeout(
            AGENT_DEFAULT_TIMEOUT if timeout is None else timeout,
            field="--timeout",
            maximum=AGENT_MAX_TIMEOUT,
        )
        validated_output = validate_output_limit(
            AGENT_DEFAULT_MAX_OUTPUT_BYTES if max_output_bytes is None else max_output_bytes
        )

    prompt_result = build_prompt(root, state, role)
    prompt = prompt_result["prompt"]
    prompt_bytes = prompt.encode("utf-8")
    prompt_sha = sha256_bytes(prompt_bytes)
    prompt_file = prompt_path(root, campaign_id, role)
    artifact_file = artifact_path(root, campaign_id, role)
    _preflight_file_target(prompt_file, "提示词")
    _preflight_file_target(artifact_file, "工件")
    if argv is not None:
        _preflight_file_target(
            _campaign_path(root, campaign_id, f"prompts/{role}.stderr.log"), "stderr 日志"
        )
        _preflight_file_target(
            _campaign_path(root, campaign_id, f"prompts/{role}.agent.json"), "agent 运行日志"
        )
    _write_campaign_bytes(root, campaign_id, f"prompts/{role}.md", prompt_bytes)

    prompts = state.get("prompts") if isinstance(state.get("prompts"), dict) else {}
    prompts = dict(prompts)
    prompt_meta: dict[str, Any] = {
        "path": f"prompts/{role}.md",
        "sha256": prompt_sha,
        "bytes": len(prompt_bytes),
        "updatedAt": timestamp,
        "skill": prompt_result["skill"],
        "source": "prompt-only",
        "producedArtifact": False,
    }

    logs: dict[str, str] = {}
    source = "prompt-only"
    artifact_bytes: bytes | None = None

    if argv is not None:
        result = run_agent_command(
            argv,
            prompt=prompt,
            project_root=root,
            timeout=validated_timeout,
            max_output_bytes=validated_output,
        )
        stderr_rel = f"prompts/{role}.stderr.log"
        log_rel = f"prompts/{role}.agent.json"
        _write_campaign_bytes(root, campaign_id, stderr_rel, result.stderr)
        _write_campaign_json(root, campaign_id, log_rel, result.log_record(role=role))
        logs = {"stderrLog": stderr_rel, "agentLog": log_rel}
        if not result.ok:
            raise DeliveryError(
                f"{result.error or 'agent 命令失败'}；未写入工件、未改变阶段状态。"
                f"stderr 日志: .sinan-delivery/campaigns/{campaign_id}/{stderr_rel}"
            )
        try:
            stdout_text = result.stdout.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DeliveryError(
                "agent stdout 不是合法 UTF-8；未写入工件、未改变阶段状态。"
                f"stderr 日志: .sinan-delivery/campaigns/{campaign_id}/{stderr_rel}"
            ) from exc
        if not stdout_text.strip():
            raise DeliveryError(
                "agent stdout 为空；未写入工件、未改变阶段状态。"
                f"stderr 日志: .sinan-delivery/campaigns/{campaign_id}/{stderr_rel}"
            )
        artifact_bytes = result.stdout
        source = "agent"
    elif input_bytes is not None:
        artifact_bytes = input_bytes
        source = "input"

    if artifact_bytes is None:
        prompts[role] = prompt_meta
        state["prompts"] = prompts
        _refresh_stages_in_state(root, state, now)
        save_campaign_state(root, state, now=now)
        return {
            "campaignId": campaign_id,
            "role": role,
            "source": source,
            "promptPath": f"prompts/{role}.md",
            "promptSha256": prompt_sha,
            "artifactWritten": False,
            "artifactPath": None,
            "artifactSha256": None,
            "skill": prompt_result["skill"],
            "memory": prompt_result["memory"],
            "logs": logs,
            "next": "已保存提示词，但未生成工件。可用 --input 导入，或用 --agent-cmd 显式运行本地 agent；本工具默认不调用模型。",
        }

    _write_campaign_bytes(root, campaign_id, f"artifacts/{role}.md", artifact_bytes)
    artifact_sha = sha256_bytes(artifact_bytes)
    prompt_meta["source"] = source
    prompt_meta["producedArtifact"] = True
    if logs:
        prompt_meta["logs"] = dict(logs)
    prompts[role] = prompt_meta
    state["prompts"] = prompts
    artifacts = state.get("artifacts") if isinstance(state.get("artifacts"), dict) else {}
    artifacts = dict(artifacts)
    artifacts[role] = {
        "path": f"artifacts/{role}.md",
        "sha256": artifact_sha,
        "bytes": len(artifact_bytes),
        "source": source,
        "updatedAt": timestamp,
    }
    state["artifacts"] = artifacts
    _refresh_stages_in_state(root, state, now)
    save_campaign_state(root, state, now=now)
    return {
        "campaignId": campaign_id,
        "role": role,
        "source": source,
        "promptPath": f"prompts/{role}.md",
        "promptSha256": prompt_sha,
        "artifactWritten": True,
        "artifactPath": f"artifacts/{role}.md",
        "artifactSha256": artifact_sha,
        "artifactBytes": len(artifact_bytes),
        "skill": prompt_result["skill"],
        "memory": prompt_result["memory"],
        "logs": logs,
        "note": "工件只是草稿，不是已验证事实；请人工审阅后再 approve-plan。",
    }


# ---------------------------------------------------------------------------
# approve-plan


def record_feedback(
    root: str | os.PathLike[str],
    campaign_id: str,
    *,
    kind: str,
    text: str,
    by: str,
    question: str | None = None,
    answer_question: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Record operator feedback and classify whether the plan needs reapproval.

    This does not edit artifacts, acceptance checks, Sinan approvals or task
    state.  A scope/acceptance/authority change opens a change request; while
    it is open the existing plan approval is no longer fresh.  A guidance or
    clarification note is recorded without invalidating the plan.
    """

    if kind not in FEEDBACK_KINDS:
        raise DeliveryError("--kind 必须是 " + "、".join(FEEDBACK_KINDS))
    human = validate_human_name(by, field="--by")
    if answer_question is not None and question is not None:
        raise DeliveryError(
            "--answer-question 与 --question 不能同时使用；回答问题的问题文本会从 AI 分诊记录带入"
        )
    clean_text = _clean_feedback_text(
        text, "--text", max_len=MAX_FEEDBACK_TEXT_CHARS, required=True
    )
    clean_question = _clean_feedback_text(
        question, "--question", max_len=MAX_FEEDBACK_QUESTION_CHARS, required=False
    )
    state = load_campaign_state(root, campaign_id)
    answer_meta: dict[str, Any] | None = None
    if answer_question is not None:
        answer_meta = validation.question_answer_metadata(
            root, state, answer_question
        )
        clean_question = _clean_feedback_text(
            answer_meta.get("question"),
            "--question",
            max_len=MAX_FEEDBACK_QUESTION_CHARS,
            required=True,
        )
    existing = _feedback_entries(state)
    if len(existing) >= MAX_FEEDBACK_ENTRIES:
        raise DeliveryError(f"反馈记录已达上限（最多 {MAX_FEEDBACK_ENTRIES} 条）")
    timestamp = now_iso(now)
    requires = kind in FEEDBACK_REQUIRES_REAPPROVAL
    entry: dict[str, Any] = {
        "id": _feedback_id(
            existing,
            kind=kind,
            text=str(clean_text),
            by=human,
            question=clean_question,
            now=now,
        ),
        "kind": kind,
        "question": clean_question,
        "text": clean_text,
        "by": human,
        "recordedAt": timestamp,
        "requiresReapproval": requires,
        "status": "open" if requires else "recorded",
        "acknowledgedAt": None,
        "acknowledgedBy": None,
        "acknowledgedGateApprovedAt": None,
    }
    if answer_meta is not None:
        entry["answersQuestion"] = {
            "runId": answer_meta.get("runId"),
            "runSha256": answer_meta.get("runSha256"),
            "questionId": answer_meta.get("questionId"),
            "questionSha256": answer_meta.get("questionSha256"),
            "affectsAcceptance": answer_meta.get("affectsAcceptance") is True,
            "validationMode": answer_meta.get("validationMode"),
            "inputDigest": answer_meta.get("inputDigest"),
        }
    raw_feedback = state.get("feedback")
    entries = list(raw_feedback) if isinstance(raw_feedback, list) else []
    entries.append(entry)
    state["feedback"] = entries
    _refresh_stages_in_state(root, state, now)
    save_campaign_state(root, state, now=now)
    view = analyze_campaign(root, state)
    gate = view["gate"]
    warnings: list[str] = []
    if (
        answer_meta is not None
        and answer_meta.get("affectsAcceptance") is True
        and not requires
    ):
        warnings.append(
            "该问题被 AI 标记为影响验收，但这次回答的 kind={} 不会使计划门禁失效；"
            "若回答改变了范围、验收或权限，请改用 acceptance/scope/authority 重新记录并修订工件。".format(
                kind
            )
        )
    if answer_meta is not None:
        message = (
            "已记录对 AI 分诊问题 {} 的回答；".format(answer_meta.get("questionId"))
            + (
                "旧计划门禁在重新批准前不可用；请修订工件后重新 approve-plan。"
                if requires
                else "不改变当前验收门禁。"
            )
            + " 新增回答会使旧分诊记录过期；下一次 intent-review 或带 router 参数的 approve-plan 会重新分诊。"
        )
    else:
        message = (
            "这是范围/验收/权限变更：旧计划门禁在重新批准前不可用；请修订工件后重新 approve-plan。"
            if requires
            else "已记录；不改变当前验收门禁。"
        )
    result: dict[str, Any] = {
        "campaignId": campaign_id,
        "feedback": entry,
        "feedbackId": entry["id"],
        "requiresReapproval": requires,
        "gateStatusAfter": gate["status"],
        "gateFreshAfter": gate["fresh"],
        "openChangeIds": gate.get("openChangeIds", []),
        "message": message,
    }
    if answer_meta is not None:
        result["answersQuestion"] = answer_meta
    if warnings:
        result["warnings"] = warnings
    return result


def approve_plan(
    root: str | os.PathLike[str],
    campaign_id: str,
    *,
    by: str,
    note: str | None = None,
    router_cmd: str | None = None,
    router_label: str | None = None,
    timeout: float | None = None,
    max_output_bytes: int | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    human = validate_human_name(by, field="--by")
    clean_note = _clean_note(note)
    if (router_cmd is None) != (router_label is None):
        raise DeliveryError("--router-cmd 与 --router-label 必须同时提供")
    if router_cmd is None and (timeout is not None or max_output_bytes is not None):
        raise DeliveryError(
            "--timeout 与 --max-output-bytes 只能和 --router-cmd、--router-label 一起使用"
        )
    if router_cmd is not None:
        if not str(router_cmd).strip():
            raise DeliveryError("--router-cmd 不能为空")
        router_label = validate_human_name(router_label, field="--router-label")

    auto_intent: dict[str, Any] | None = None
    auto_warnings: list[str] = []
    if router_cmd is not None:
        try:
            review = validation.intent_review(
                root,
                campaign_id,
                router_cmd=router_cmd,
                router_label=str(router_label),
                timeout=timeout,
                max_output_bytes=max_output_bytes,
                refresh=False,
                now=now,
            )
        except Exception as exc:  # shadow advice must never block the human gate
            auto_intent = {
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "advisoryOnly": True,
                "gateImpact": "none",
            }
            _add_unique(
                auto_warnings,
                "AI 需求分诊自动运行失败（影子模式，不阻断人工审批）：" + str(exc),
            )
        else:
            run = review.get("run") or {}
            effective = run.get("effective") or {}
            auto_intent = {
                "status": "reused" if review.get("reused") else "recorded",
                "reused": bool(review.get("reused")),
                "runId": run.get("runId"),
                "runPath": review.get("runPath"),
                "effectiveDecision": effective.get("decision"),
                "riskLevel": effective.get("riskLevel"),
                "advisoryOnly": True,
                "gateImpact": "none",
            }
            for item in review.get("warnings") or []:
                _add_unique(auto_warnings, "AI 分诊策略调整：" + str(item))

    state = load_campaign_state(root, campaign_id)
    timestamp = now_iso(now)
    feedback_entries = _feedback_entries(state)
    open_changes = _open_reapproval_feedback(state)
    entries: list[dict[str, Any]] = []
    for role in ROLES:
        artifact = read_artifact(
            root, campaign_id, role, required=(role in REQUIRED_PLAN_ROLES)
        )
        if artifact is not None:
            entries.append(
                {
                    "role": artifact["role"],
                    "path": artifact["path"],
                    "sha256": artifact["sha256"],
                    "bytes": artifact["bytes"],
                }
            )
    try:
        intent_snapshot, intent_warnings = validation.approval_snapshot(root, state)
    except Exception as exc:  # shadow advice must never block the human gate
        intent_snapshot = None
        intent_warnings = [
            f"AI 需求分诊记录不可用（影子模式，不阻断人工审批）：{type(exc).__name__}"
        ]
    existing = state.get("gate") if isinstance(state.get("gate"), dict) else None
    if existing is not None:
        old_entries = _gate_artifact_list(existing)
        old_map = {item["role"]: item["sha256"] for item in old_entries}
        new_map = {item["role"]: item["sha256"] for item in entries}
        if old_map == new_map and all(role in new_map for role in REQUIRED_PLAN_ROLES):
            if open_changes:
                ids = ", ".join(
                    str(item.get("id"))
                    for item in open_changes
                    if isinstance(item.get("id"), str)
                )
                raise DeliveryError(
                    "存在待人工确认的变更请求（"
                    + ids
                    + "），但 product/architecture 工件与上一版哈希完全相同；"
                    "请先把范围或验收变更反映到工件，再重新运行 approve-plan。"
                )
            result = {
                "campaignId": campaign_id,
                "alreadyApproved": True,
                "reapproved": False,
                "gateStatus": "approved",
                "gate": {
                    "status": "approved",
                    "by": existing.get("by"),
                    "approvedAt": existing.get("approvedAt"),
                    "note": existing.get("note"),
                    "artifacts": old_entries,
                    "feedbackAtApproval": existing.get("feedbackAtApproval", []),
                    "acknowledgedChangeIds": existing.get("acknowledgedChangeIds", []),
                    "intentReview": (
                        existing.get("intentReview")
                        if isinstance(existing.get("intentReview"), dict)
                        else None
                    ),
                },
                "message": "相同工件哈希已有批准记录；本次未做改动（人工身份与时间保持首次记录）。",
            }
            warnings = list(auto_warnings)
            old_review = existing.get("intentReview")
            old_run_id = (
                old_review.get("runId")
                if isinstance(old_review, dict)
                else None
            )
            new_run_id = (
                auto_intent.get("runId")
                if isinstance(auto_intent, dict)
                else None
            )
            if (
                isinstance(old_run_id, str)
                and isinstance(new_run_id, str)
                and old_run_id != new_run_id
            ):
                _add_unique(
                    warnings,
                    "AI 需求分诊已刷新，但相同哈希的重复审批保留原审批快照，未改写人工审批记录。",
                )
            for item in intent_warnings:
                _add_unique(warnings, item)
            if auto_intent is not None:
                result["autoIntentReview"] = auto_intent
            if warnings:
                result["warnings"] = warnings
            return result
    previous: list[Any] = []
    if existing is not None:
        old_items = existing.get("previous") if isinstance(existing.get("previous"), list) else []
        previous = [item for item in old_items if isinstance(item, dict)][-9:]
        previous.append({key: value for key, value in existing.items() if key != "previous"})
    gate_record: dict[str, Any] = {
        "status": "approved",
        "by": human,
        "note": clean_note,
        "approvedAt": timestamp,
        "artifacts": entries,
        "feedbackAtApproval": [
            item["id"]
            for item in feedback_entries
            if isinstance(item.get("id"), str)
        ],
        "acknowledgedChangeIds": [
            item["id"]
            for item in open_changes
            if isinstance(item.get("id"), str)
        ],
        "intentReview": intent_snapshot,
    }
    if previous:
        gate_record["previous"] = previous
    state["gate"] = gate_record
    if open_changes and isinstance(state.get("feedback"), list):
        acknowledged = {
            item["id"]
            for item in open_changes
            if isinstance(item.get("id"), str)
        }
        for item in state["feedback"]:
            if not isinstance(item, dict) or item.get("id") not in acknowledged:
                continue
            item["status"] = "acknowledged"
            item["acknowledgedAt"] = timestamp
            item["acknowledgedBy"] = human
            item["acknowledgedGateApprovedAt"] = timestamp
    _refresh_stages_in_state(root, state, now)
    save_campaign_state(root, state, now=now)
    result = {
        "campaignId": campaign_id,
        "alreadyApproved": False,
        "reapproved": existing is not None,
        "gateStatus": "approved",
        "gate": {
            "status": "approved",
            "by": human,
            "approvedAt": timestamp,
            "note": clean_note,
            "artifacts": entries,
            "feedbackAtApproval": gate_record["feedbackAtApproval"],
            "acknowledgedChangeIds": gate_record["acknowledgedChangeIds"],
            "intentReview": gate_record["intentReview"],
        },
    }
    if existing is not None:
        result["message"] = "已重新记录审批门禁（旧工件哈希已保留在 previous 中）；旧 build-packet（如有）需要重新 handoff。"
    warnings: list[str] = []
    if open_changes:
        result["message"] = (
            result.get("message", "")
            + " 已确认变更请求: "
            + ", ".join(gate_record["acknowledgedChangeIds"])
        ).strip()
        _add_unique(
            warnings,
            "审批已确认上述变更请求；请确认修订后的 product/architecture 工件已反映这些内容。",
        )
    for item in intent_warnings:
        _add_unique(warnings, item)
    for item in auto_warnings:
        _add_unique(warnings, item)
    if auto_intent is not None:
        result["autoIntentReview"] = auto_intent
    if warnings:
        result["warnings"] = warnings
    return result


# ---------------------------------------------------------------------------
# Build packet / handoff


def _markdown_sections(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    headings: list[tuple[int, int, str]] = []
    for index, line in enumerate(lines):
        match = re.match(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$", line)
        if match:
            headings.append((index, len(match.group(1)), match.group(2).strip()))
    blocks: list[dict[str, Any]] = []
    for position, (index, level, title) in enumerate(headings):
        end = len(lines)
        for later_index, later_level, _ in headings[position + 1 :]:
            if later_level <= level:
                end = later_index
                break
        content = "\n".join(lines[index + 1 : end]).strip()
        if content:
            blocks.append({"title": title, "level": level, "content": content})
    return blocks


def _extract_sections(
    text: str, include: str, exclude: str | None = None
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for block in _markdown_sections(text):
        if not re.search(include, block["title"], re.IGNORECASE):
            continue
        if exclude and re.search(exclude, block["title"], re.IGNORECASE):
            continue
        result.append(block)
    return result


def _first_section_content(
    text: str, include: str, exclude: str | None = None
) -> str | None:
    blocks = _extract_sections(text, include, exclude)
    return blocks[0]["content"].strip() if blocks else None


def _render_packet(
    root: str | os.PathLike[str],
    state: dict[str, Any],
    artifacts: dict[str, dict[str, Any]],
    brief: dict[str, Any],
    gate_artifacts: list[dict[str, Any]],
    config: dict[str, Any] | None,
    now: str | None,
) -> tuple[str, list[str], list[str]]:
    campaign_id = state["id"]
    title = state.get("title") or campaign_id
    timestamp = now_iso(now)
    product = artifacts["product"]
    architecture = artifacts["architecture"]
    research = artifacts.get("research")
    warnings: list[str] = []
    gate = state.get("gate") if isinstance(state.get("gate"), dict) else {}
    approved_feedback_ids = gate.get("feedbackAtApproval", [])
    if not isinstance(approved_feedback_ids, list):
        approved_feedback_ids = []
    feedback_by_id = {
        item.get("id"): item
        for item in _feedback_entries(state)
        if isinstance(item.get("id"), str)
    }
    approved_feedback = [
        feedback_by_id[item_id]
        for item_id in approved_feedback_ids
        if item_id in feedback_by_id
    ]

    scope_exclude = r"非目标|不在范围|out of scope|non-?goal|不做什么"
    scope = _first_section_content(product["text"], r"范围|scope|目标|goal", scope_exclude)
    if scope is None:
        brief_blocks = _extract_sections(
            brief["text"], r"描述|description|目标|范围|scope", scope_exclude
        )
        if brief_blocks:
            scope = (
                "（product 工件未提供具名“范围”章节；以下取自 brief.md）\n\n"
                + "\n\n".join(block["content"].strip() for block in brief_blocks)
            )
        elif state.get("description"):
            scope = (
                "（product 工件未提供具名“范围”章节；以下取自活动描述）\n\n"
                + str(state.get("description"))
            )
        else:
            scope = "（未找到范围；请人工补齐后再创建 Sinan 任务。）"
        warnings.append("product 工件未找到具名“范围”章节；已用 brief/描述或提示补齐。")

    acceptance = _first_section_content(
        product["text"],
        r"验收标准|验收条件|验收要求|acceptance criteria|definition of done|done criteria",
    )
    if acceptance is None:
        acceptance = _first_section_content(product["text"], r"验收")
    if acceptance is None:
        acceptance = (
            "（product 工件未找到具名验收标准章节；创建 Sinan 任务前请人工补齐。请查看附录中的完整 product 工件。）"
        )
        warnings.append("product 工件未找到具名“验收标准”章节；handoff 前请人工确认/补齐。")

    constraints = _first_section_content(
        architecture["text"],
        r"架构约束|约束|constraints?|非功能|non-functional|质量属性|边界条件",
    )
    if constraints is None:
        constraints = (
            "（architecture 工件未找到具名架构约束章节；请查看附录中的完整 architecture 工件并由人确认约束。）"
        )
        warnings.append("architecture 工件未找到具名“架构约束”章节；请人工确认。")

    risk_blocks: list[tuple[str, dict[str, Any]]] = []
    for role in ROLES:
        artifact = artifacts.get(role)
        if artifact is None:
            continue
        for block in _extract_sections(artifact["text"], r"风险|risk"):
            risk_blocks.append((role, block))
    if risk_blocks:
        risks = "\n\n".join(
            f"### {role} — {block['title']}\n\n{block['content'].strip()}"
            for role, block in risk_blocks
        )
    else:
        risks = "（来源工件未发现具名风险章节；请人工确认风险后再创建 Sinan 任务。）"
        warnings.append("来源工件未找到具名“风险”章节；请人工确认。")

    research_summary = "（未起草 research；这是可选阶段。）"
    if research is not None:
        findings = _extract_sections(research["text"], r"发现|findings|调研结论|结论")
        if findings:
            research_summary = "\n\n".join(
                f"### {block['title']}\n\n{block['content'].strip()}" for block in findings
            )
        else:
            research_summary = "（research 已起草并纳入来源与附录；未找到具名“发现”章节。）"

    project_text = (
        config.get("projectId")
        if isinstance(config, dict) and isinstance(config.get("projectId"), str) and config.get("projectId")
        else "待定（由人在 Sinan 中确认，并在 link-task 时提供 --project）"
    )
    api_text = (
        config.get("apiUrl")
        if isinstance(config, dict) and isinstance(config.get("apiUrl"), str) and config.get("apiUrl")
        else "待定（init --api-url 或 link-task --api-url / SINAN_API_URL）"
    )
    checklist = [
        "确认“范围”和“验收标准”就是已批准计划的内容（sha256 见“来源”），没有遗漏或口头追加。",
        "由人本人在 Sinan 中创建任务；本工具不会自动创建任务，也不发送任何 POST。",
        f"项目 projectId 与 API base 正确（project={project_text}；api={api_text}）；任务创建后才有 taskId 交给 link-task。",
        "保持断言包与审批策略不变；不要用本工具开启 maker-checker 或代做 approval。",
        "执行（D）与验证（C）由 Sinan 节点和断言负责；本 MVP 不重做执行或验证。",
        "任务在 Sinan 中由人完成 FINAL 审批（ACCEPT）后，再运行 sync；只有 phase=DONE 且最新 FINAL=DECIDED/ACCEPT 才算已接受。",
    ]

    approver = gate.get("by", "?")
    approved_at = gate.get("approvedAt", "?")
    note = gate.get("note")
    approval_line = f"- P 阶段审批: approve-plan by {approver} at {approved_at}"
    if note:
        approval_line += f"；备注: {note}"
    source_lines = [
        f"- brief.md（不纳入 P 门禁）sha256: {brief['sha256']}",
    ]
    for role in ROLES:
        artifact = artifacts.get(role)
        if artifact is not None:
            source_lines.append(f"- {artifact['path']} sha256: {artifact['sha256']}")
    source_lines.append(approval_line)
    source_lines.append("- 项目事实只来自上述工件与 brief；已批准共享记忆只作为提示词上下文，不是额外需求来源。")
    feedback_section: list[str] = []
    if approved_feedback:
        feedback_section = [
            "## 需求澄清与已确认变更（截至本门禁）",
            "",
            "以下内容经人工记录并包含在本门禁所确认的计划中；不单独替代上方验收标准。",
            "",
        ]
        for item in approved_feedback:
            feedback_section.append(
                "- [{}] {} · by {} · {}".format(
                    item.get("id") or "?",
                    item.get("kind") or "?",
                    item.get("by") or "?",
                    item.get("recordedAt") or "?",
                )
            )
            question = item.get("question")
            if isinstance(question, str) and question.strip():
                feedback_section.append(f"  - 问题: {question.strip()}")
            feedback_section.append(
                f"  - 内容: {str(item.get('text') or '').strip()}"
            )
        feedback_section.append("")

    lines: list[str] = [
        f"# Sinan Build Packet — {title}",
        "",
        f"> 生成时间: {timestamp}。这是给人工在 Sinan 创建任务时使用的构建包，不是已验证事实；"
        "本工具不创建任务、不代替审批、不修改断言包。",
        "",
        f"- 活动: {campaign_id}",
        approval_line,
        "",
        "## 范围",
        "",
        scope.strip(),
        "",
        "## 验收标准",
        "",
        acceptance.strip(),
        "",
        "## 架构约束",
        "",
        constraints.strip(),
        "",
            "## 风险",
            "",
            risks.strip(),
            "",
            *feedback_section,
            "## 调研摘要（可选）",
        "",
        research_summary.strip(),
        "",
        "## 来源",
        "",
        "\n".join(source_lines),
        "",
        "## 人工确认清单（创建 Sinan 任务前）",
        "",
    ]
    lines.extend(f"- [ ] {item}" for item in checklist)
    lines.extend(
        [
            "",
            "## 创建 Sinan 任务时需要人确认的要点（不自动创建）",
            "",
            f"- 建议任务标题: {title}",
            "- 目标与范围: 以上“范围”章节为准；不得口头扩大。",
            "- 验收标准: 以上“验收标准”章节为准；由 Sinan 断言与人工 FINAL 审批验证。",
            f"- 项目 projectId: {project_text}",
            f"- API base: {api_text}",
            "- 验收证据: 任务完成后由 Sinan 保存；本工具只在 sync 时只读拉取 evidence-bundles。",
            "- 重要: 以上仅为人工确认要点，MVP 不会自动创建任务或提交审批。",
            "",
            "## 附录：来源工件全文",
            "",
        ]
    )
    for role in ROLES:
        artifact = artifacts.get(role)
        if artifact is None:
            continue
        lines.extend(
            [
                f"### {role} — {artifact['path']}（sha256: {artifact['sha256']}）",
                "",
                artifact["text"].strip(),
                "",
            ]
        )
    packet = "\n".join(lines) + "\n"
    if len(packet.encode("utf-8")) > MAX_PACKET_BYTES:
        raise DeliveryError("生成的 build-packet.md 过大（超过 8,000,000 字节）；请精简来源工件")
    return packet, checklist, warnings


def handoff(
    root: str | os.PathLike[str],
    campaign_id: str,
    *,
    force: bool = False,
    now: str | None = None,
) -> dict[str, Any]:
    state = load_campaign_state(root, campaign_id)
    entries, gate = _require_fresh_gate(root, state)
    gate_artifacts = _gate_artifact_list(state.get("gate"))
    artifacts: dict[str, dict[str, Any]] = {}
    for role in ROLES:
        artifact = read_artifact(
            root, campaign_id, role, required=(role in REQUIRED_PLAN_ROLES)
        )
        if artifact is not None:
            artifacts[role] = artifact
    brief = read_brief(root, campaign_id)
    packet_file = _campaign_path(root, campaign_id, "build-packet.md")
    existing = state.get("handoff") if isinstance(state.get("handoff"), dict) else None
    if packet_file.exists() and not packet_file.is_file():
        raise DeliveryError("build-packet.md 路径存在但不是普通文件")

    if packet_file.exists() and not force:
        if existing is None:
            raise DeliveryError(
                "build-packet.md 已存在，但没有本工具的 handoff 记录；请人工检查后使用 handoff --force 重建（会覆盖现有内容）"
            )
        if not _handoff_plan_matches(existing, gate):
            raise DeliveryError(
                "现有 build-packet.md 属于旧计划（与当前已批准工件不一致）；请检查人工内容后使用 handoff --force 重建"
            )
        packet_sha = sha256_file(packet_file, limit=MAX_PACKET_BYTES)
        warnings = [
            item for item in existing.get("warnings", []) if isinstance(item, str)
        ] if isinstance(existing.get("warnings"), list) else []
        if existing.get("packetSha256") != packet_sha:
            _add_unique(warnings, "build-packet.md 含人工编辑或与生成时不同；本次保留现有内容。")
        return {
            "campaignId": campaign_id,
            "generated": False,
            "reused": True,
            "packetPath": "build-packet.md",
            "packetSha256": packet_sha,
            "generatedAt": existing.get("generatedAt"),
            "planArtifacts": [
                {"role": item["role"], "path": item["path"], "sha256": item["sha256"]}
                for item in gate_artifacts
            ],
            "checklist": [
                item for item in existing.get("checklist", []) if isinstance(item, str)
            ] if isinstance(existing.get("checklist"), list) else [],
            "warnings": warnings,
            "gate": {
                "status": "approved",
                "by": gate.get("by"),
                "approvedAt": gate.get("approvedAt"),
                "note": gate.get("note"),
                "artifacts": gate_artifacts,
            },
            "message": "build-packet.md 已存在且计划未变化，保留现有内容（可能含人工编辑）；需要重建请加 --force。",
        }

    try:
        config = load_config(root)
    except DeliveryError:
        config = None
    packet, checklist, warnings = _render_packet(
        root, state, artifacts, brief, gate_artifacts, config, now
    )
    timestamp = now_iso(now)
    _write_campaign_bytes(root, campaign_id, "build-packet.md", packet.encode("utf-8"))
    packet_sha = sha256_bytes(packet.encode("utf-8"))
    plan_artifacts = [
        {"role": item["role"], "path": item["path"], "sha256": item["sha256"]}
        for item in gate_artifacts
    ]
    state["handoff"] = {
        "packetPath": "build-packet.md",
        "packetSha256": packet_sha,
        "generatedAt": timestamp,
        "planArtifacts": plan_artifacts,
        "checklist": checklist,
        "warnings": warnings,
        "approval": {"by": gate.get("by"), "approvedAt": gate.get("approvedAt")},
    }
    _refresh_stages_in_state(root, state, now)
    save_campaign_state(root, state, now=now)
    return {
        "campaignId": campaign_id,
        "generated": True,
        "reused": False,
        "packetPath": "build-packet.md",
        "packetSha256": packet_sha,
        "generatedAt": timestamp,
        "planArtifacts": plan_artifacts,
        "checklist": checklist,
        "warnings": warnings,
        "gate": {
            "status": "approved",
            "by": gate.get("by"),
            "approvedAt": gate.get("approvedAt"),
            "note": gate.get("note"),
            "artifacts": gate_artifacts,
        },
    }


# ---------------------------------------------------------------------------
# Memory candidates, promotion and rejection


def _compact_evidence(evidence: Any) -> dict[str, Any] | None:
    if not isinstance(evidence, dict):
        return None
    keys = (
        "bundleCount",
        "truncated",
        "contentTruncated",
        "acceptanceEligibleCount",
        "assertions",
        "latestBundleAt",
        "runId",
        "taskRev",
    )
    return {key: evidence.get(key) for key in keys if key in evidence}


def _task_brief(task: Any) -> dict[str, Any] | None:
    if not isinstance(task, dict):
        return None
    keys = (
        "taskId",
        "projectId",
        "phase",
        "rev",
        "goalVersion",
        "accepted",
        "acceptanceReason",
        "finalApproval",
    )
    return {key: task.get(key) for key in keys if key in task}


def remember(
    root: str | os.PathLike[str],
    campaign_id: str,
    *,
    kind: str,
    title: str,
    body: str,
    tags: list[str] | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    if kind not in memory.VALID_KINDS:
        raise DeliveryError("--kind 必须是 decision 或 lesson")
    clean_title = validate_title(title)
    if not isinstance(body, str):
        raise DeliveryError("--body 必须是文本")
    clean_body = body.strip()
    if not clean_body:
        raise DeliveryError("记忆正文不能为空")
    if len(clean_body.encode("utf-8")) > MAX_BODY_BYTES:
        raise DeliveryError(f"记忆正文过大（最多 {MAX_BODY_BYTES} 字节）")
    if "\x00" in clean_body:
        raise DeliveryError("记忆正文不能包含 NUL")
    clean_tags = validate_tags(tags or [])
    state = load_campaign_state(root, campaign_id)
    view = analyze_campaign(root, state)
    link = view["link"]

    def evidence_ref(relative: str) -> dict[str, Any] | None:
        path = _campaign_path(root, campaign_id, relative, resolve=True)
        if not path.is_file():
            return None
        try:
            raw = read_limited_bytes(path, MAX_RESPONSE_BYTES, relative)
        except DeliveryError:
            return None
        return {"path": relative, "sha256": sha256_bytes(raw), "bytes": len(raw)}

    task_ref = evidence_ref("evidence/task.json")
    bundles_ref = evidence_ref("evidence/evidence-bundles.json")
    summary_ref = evidence_ref("evidence/summary.json")
    evidence_warnings = [item for item in view["warnings"] if item.startswith("证据文件")]
    link_on_current_plan = bool(link is not None and link.get("currentPlan"))
    has_task_evidence = bool(
        link_on_current_plan
        and (task_ref is not None or bundles_ref is not None)
        and not evidence_warnings
    )
    origin = "sinan_evidence" if has_task_evidence else "manual_review"
    if origin == "sinan_evidence":
        origin_note = (
            "已读取本活动保存的 Sinan 任务/证据原文；内容仍是人工回顾，不是自动验证结论。"
        )
    elif evidence_warnings:
        origin_note = (
            "已保存的 Sinan 证据缺失或与同步记录不一致：按手工回顾来源处理，不是已验证事实。"
        )
    elif link is not None and not link_on_current_plan:
        origin_note = (
            "已链接任务属于旧计划或当前计划门禁已失效：旧任务验收不作为当前计划证据，"
            "本次按手工回顾来源处理。"
        )
    else:
        origin_note = (
            "没有已保存的 Sinan 证据（未链接任务或证据文件缺失）：这是手工回顾来源，不是已验证事实。"
        )

    current_artifacts: list[dict[str, Any]] = []
    for artifact in view["artifacts"]:
        if not artifact.get("exists"):
            continue
        if artifact.get("approved"):
            approval_status = "approved"
        elif artifact.get("approvedSha256"):
            approval_status = "stale"
        else:
            approval_status = "unapproved"
        entry = {
            "role": artifact["role"],
            "path": artifact["path"],
            "sha256": artifact.get("sha256"),
            "bytes": artifact.get("bytes"),
            "approvalStatus": approval_status,
        }
        if artifact.get("error"):
            entry["error"] = artifact["error"]
        current_artifacts.append(entry)

    approved_plan = None
    gate = view["gate"]
    if gate["status"] != "not_approved":
        approved_plan = {
            "status": gate["status"],
            "by": gate.get("by"),
            "approvedAt": gate.get("approvedAt"),
            "artifacts": gate.get("artifacts", []),
        }

    evidence: dict[str, Any] | None = None
    if link_on_current_plan and (task_ref or bundles_ref or summary_ref):
        evidence = {
            "taskJson": task_ref,
            "bundlesJson": bundles_ref,
            "summaryJson": summary_ref,
        }
        bundle_summary = _compact_evidence(link.get("evidence") if link else None)
        if bundle_summary:
            evidence["bundleSummary"] = bundle_summary
            evidence["note"] = "证据来自 Sinan 只读 API 的原始响应；本工具未独立验证其真实性。"
        else:
            evidence["note"] = "已保存任务响应；尚未 sync 证据包，或证据摘要缺失。"
    sources = {
        "origin": origin,
        "originNote": origin_note,
        "campaign": {"id": campaign_id, "title": state.get("title")},
        "artifacts": current_artifacts,
        "approvedPlan": approved_plan,
        "task": _task_brief(link.get("task")) if link_on_current_plan else None,
        "evidence": evidence,
    }
    candidate = memory.create_candidate(
        root,
        kind=kind,
        title=clean_title,
        body=clean_body,
        tags=clean_tags,
        campaign_id=campaign_id,
        campaign_title=str(state.get("title") or campaign_id),
        sources=sources,
        now=now,
    )
    candidate_id = candidate["id"]
    try:
        ids = state.get("memoryCandidates") if isinstance(state.get("memoryCandidates"), list) else []
        ids = list(ids)
        if candidate_id not in ids:
            ids.append(candidate_id)
        state["memoryCandidates"] = ids
        _refresh_stages_in_state(root, state, now)
        save_campaign_state(root, state, now=now)
    except (DeliveryError, OSError) as exc:
        raise DeliveryError(
            f"候选已创建（memory/candidates/{candidate_id}.json），但更新活动阶段失败: {exc}"
        ) from exc
    return {
        "campaignId": campaign_id,
        "candidateId": candidate_id,
        "status": "pending",
        "path": f"memory/candidates/{candidate_id}.json",
        "origin": origin,
        "candidate": candidate,
        "note": "候选不会进入 decisions.md/lessons.md，也不会被注入提示词；需显式 promote 才晋升。",
    }


def _best_effort_campaign_stage_update(
    root: str | os.PathLike[str], candidate: dict[str, Any], now: str | None
) -> list[str]:
    warnings: list[str] = []
    campaign = candidate.get("campaign") if isinstance(candidate.get("campaign"), dict) else {}
    campaign_id = campaign.get("id")
    if not isinstance(campaign_id, str):
        return warnings
    try:
        validate_campaign_id(campaign_id)
        state = load_campaign_state(root, campaign_id)
        _refresh_stages_in_state(root, state, now)
        save_campaign_state(root, state, now=now)
    except (DeliveryError, OSError) as exc:
        warnings.append(f"无法更新活动 {campaign_id} 的阶段记录: {exc}")
    return warnings


def promote_memory(
    root: str | os.PathLike[str],
    candidate_id: str,
    *,
    by: str,
    note: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    result = memory.promote_candidate(
        root, candidate_id, by=by, note=note, now=now
    )
    result["campaignWarnings"] = _best_effort_campaign_stage_update(
        root, result["candidate"], now
    )
    return result


def reject_memory(
    root: str | os.PathLike[str],
    candidate_id: str,
    *,
    by: str,
    reason: str,
    now: str | None = None,
) -> dict[str, Any]:
    result = memory.reject_candidate(
        root, candidate_id, by=by, reason=reason, now=now
    )
    result["campaignWarnings"] = _best_effort_campaign_stage_update(
        root, result["candidate"], now
    )
    return result
