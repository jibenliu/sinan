"""Shared, human-approved memory and the asynchronous candidate workflow.

Only ``memory/decisions.md`` and ``memory/lessons.md`` are ever read for prompt
injection.  Candidate files live outside those files and are never treated as
facts until a person explicitly promotes them.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .errors import DeliveryError
from .store import (
    CANDIDATE_ID_RE,
    MEMORY_PROMPT_CHARS,
    MEMORY_PROMPT_ENTRIES,
    atomic_write_json,
    atomic_write_text,
    candidate_path,
    decode_utf8,
    memory_dir,
    memory_header,
    now_iso,
    read_limited_bytes,
    read_text_limited,
    sha256_bytes,
    validate_campaign_id,
    validate_candidate_id,
    validate_human_name,
    compact_stamp,
)

VALID_KINDS = ("decision", "lesson")
VALID_STATUSES = ("pending", "promoted", "rejected")
CANDIDATE_MARKER = "<!-- sinan-delivery-candidate: {candidate_id} -->"
MAX_MEMORY_FILE_BYTES = 2_000_000
MAX_REVIEW_NOTE_CHARS = 2000

_HEADING_RE = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.MULTILINE)
_TIMESTAMP_RE = re.compile(r"^[-*][ \t]*批准时间[:：][ \t]*(\S+)", re.MULTILINE)
_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9_]{2,}")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")


# ---------------------------------------------------------------------------
# Memory retrieval / prompt selection


def _tokenize(text: str) -> set[str]:
    lowered = text.lower()
    tokens = set(_ASCII_WORD_RE.findall(lowered))
    for run in _CJK_RUN_RE.findall(text):
        # CJK text has no spaces; overlapping bigrams are a cheap, dependency-free
        # relevance signal.  Single-character runs still contribute the char.
        if len(run) == 1:
            tokens.add(run)
        else:
            for index in range(len(run) - 1):
                tokens.add(run[index : index + 2])
    return tokens


def _parse_memory_blocks(text: str, *, source: str, start_order: int) -> list[dict[str, Any]]:
    matches = list(_HEADING_RE.finditer(text))
    blocks: list[dict[str, Any]] = []
    for position, match in enumerate(matches):
        end = matches[position + 1].start() if position + 1 < len(matches) else len(text)
        block_text = text[match.start() : end].strip()
        if not block_text:
            continue
        timestamp_match = _TIMESTAMP_RE.search(block_text)
        blocks.append(
            {
                "text": block_text,
                "source": source,
                "timestamp": timestamp_match.group(1) if timestamp_match else "",
                "order": start_order + position,
                "tokens": _tokenize(block_text),
            }
        )
    return blocks


def load_approved_memory_blocks(root: str | os.PathLike[str] | Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Read only the two approved-memory files; return blocks and warnings."""

    base = memory_dir(root)
    blocks: list[dict[str, Any]] = []
    warnings: list[str] = []
    order = 0
    for kind, filename in (("decision", "decisions.md"), ("lesson", "lessons.md")):
        path = base / filename
        if not path.exists():
            warnings.append(f"共享记忆文件缺失: memory/{filename}")
            continue
        if not path.is_file():
            warnings.append(f"共享记忆路径不是普通文件: memory/{filename}")
            continue
        try:
            text = read_text_limited(
                path, MAX_MEMORY_FILE_BYTES, f"共享记忆 memory/{filename}", strip_bom=True
            )
        except DeliveryError as exc:
            warnings.append(str(exc))
            continue
        parsed = _parse_memory_blocks(text, source=f"memory/{filename}", start_order=order)
        blocks.extend(parsed)
        order += len(parsed)
    return blocks, warnings


def build_memory_section(
    root: str | os.PathLike[str] | Path,
    query: str,
    *,
    limit_chars: int = MEMORY_PROMPT_CHARS,
    max_entries: int = MEMORY_PROMPT_ENTRIES,
) -> dict[str, Any]:
    """Select recent/relevant approved memory up to a character budget.

    Candidates are never read here.  Only the human-promoted entries appended
    to decisions.md / lessons.md can enter a prompt.
    """

    if limit_chars < 0:
        raise DeliveryError("记忆注入上限不能为负数")
    blocks, warnings = load_approved_memory_blocks(root)
    query_tokens = _tokenize(query)
    scored = []
    for block in blocks:
        overlap = len(query_tokens & block["tokens"])
        scored.append((overlap, block))
    # Keyword relevance first, then recency (promoted entries carry ISO
    # timestamps; order is the fallback for manually written entries).
    scored.sort(
        key=lambda pair: (pair[0], pair[1]["timestamp"], pair[1]["order"]),
        reverse=True,
    )

    selected: list[str] = []
    used = 0
    truncated = False
    for overlap, block in scored:
        if len(selected) >= max_entries:
            truncated = True
            break
        text = block["text"].strip()
        if not text:
            continue
        separator = 2 if selected else 0
        remaining = limit_chars - used - separator
        if remaining <= 0:
            truncated = True
            break
        if len(text) <= remaining:
            selected.append(text)
            used += separator + len(text)
            continue
        # A partial block is still useful when there is meaningful room.
        suffix = "\n…（按记忆注入上限截断）"
        if remaining > len(suffix) + 80:
            selected.append(text[: remaining - len(suffix)].rstrip() + suffix)
            used = limit_chars
            truncated = True
            break
    if len(selected) < len(scored):
        truncated = True
    if not selected:
        body = "（暂无已批准共享记忆）"
        if blocks:
            body = "（已批准共享记忆存在，但均超出本次注入上限，本次未注入）"
    else:
        body = "\n\n".join(selected)
        if truncated:
            body += "\n\n（更多已批准记忆未注入；仅注入上述经人工晋升的条目。）"
    return {
        "text": body,
        "selected": len(selected),
        "available": len(blocks),
        "truncated": truncated,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Candidate files


def _validate_review_text(value: Any, field: str, *, max_len: int) -> str:
    if not isinstance(value, str):
        raise DeliveryError(f"{field} 必须是文本")
    text = value.strip()
    if not text:
        raise DeliveryError(f"{field} 不能为空")
    if len(text) > max_len:
        raise DeliveryError(f"{field} 过长（最多 {max_len} 字符）")
    if "\x00" in text:
        raise DeliveryError(f"{field} 不能包含 NUL")
    return text


def validate_candidate(candidate: Any, *, expected_id: str | None = None) -> dict[str, Any]:
    if not isinstance(candidate, dict):
        raise DeliveryError("候选文件格式无效（应为 JSON 对象）")
    cid = candidate.get("id")
    validate_candidate_id(cid)
    if expected_id is not None and cid != expected_id:
        raise DeliveryError("候选文件 id 与文件名不一致")
    if candidate.get("schemaVersion") != 1:
        raise DeliveryError("候选文件 schemaVersion 不受支持")
    if candidate.get("kind") not in VALID_KINDS:
        raise DeliveryError("候选文件的 kind 无效")
    for key in ("title", "body"):
        if not isinstance(candidate.get(key), str) or not candidate.get(key, "").strip():
            raise DeliveryError(f"候选文件缺少 {key}")
    if candidate.get("status") not in VALID_STATUSES:
        raise DeliveryError("候选文件 status 无效")
    if not isinstance(candidate.get("createdAt"), str):
        raise DeliveryError("候选文件缺少 createdAt")
    if not isinstance(candidate.get("sources"), dict):
        raise DeliveryError("候选文件缺少 sources")
    if not isinstance(candidate.get("campaign"), dict):
        raise DeliveryError("候选文件缺少 campaign")
    return candidate


def create_candidate(
    root: str | os.PathLike[str] | Path,
    *,
    kind: str,
    title: str,
    body: str,
    tags: list[str],
    campaign_id: str,
    campaign_title: str,
    sources: dict[str, Any],
    now: str | None = None,
) -> dict[str, Any]:
    if kind not in VALID_KINDS:
        raise DeliveryError("kind 必须是 decision 或 lesson")
    validate_campaign_id(campaign_id)
    timestamp = now_iso(now)
    digest_input = "\0".join(
        [kind, title, body, campaign_id, timestamp]
    ).encode("utf-8")
    candidate_id = f"cand-{compact_stamp(now)}-{sha256_bytes(digest_input)[:8]}"
    target = candidate_path(root, candidate_id)
    if target.exists():
        raise DeliveryError(
            f"候选已存在（相同内容在同一秒内重复创建）: {candidate_id}；请稍后重试"
        )
    candidate = {
        "schemaVersion": 1,
        "id": candidate_id,
        "kind": kind,
        "title": title,
        "body": body,
        "tags": list(tags),
        "status": "pending",
        "createdAt": timestamp,
        "campaign": {"id": campaign_id, "title": campaign_title},
        "sources": sources,
        "review": None,
    }
    validate_candidate(candidate, expected_id=candidate_id)
    atomic_write_json(target, candidate)
    return candidate


def load_candidate(
    root: str | os.PathLike[str] | Path, candidate_id: str
) -> dict[str, Any]:
    cid = validate_candidate_id(candidate_id)
    path = candidate_path(root, cid)
    if not path.exists():
        raise DeliveryError(f"候选不存在: {cid}")
    candidate = load_candidate_file(path)
    return candidate


def load_candidate_file(path: Path, *, expected_id: str | None = None) -> dict[str, Any]:
    from .store import read_json_file

    try:
        candidate = read_json_file(path, f"候选文件 {path.name}", limit=4_000_000)
    except DeliveryError as exc:
        raise DeliveryError(f"候选文件损坏: memory/candidates/{path.name}: {exc}") from exc
    inferred = expected_id
    if inferred is None and path.name.endswith(".json"):
        inferred = path.name[:-5]
    try:
        validate_candidate(candidate, expected_id=inferred)
    except DeliveryError as exc:
        raise DeliveryError(f"候选文件无效: memory/candidates/{path.name}: {exc}") from exc
    return candidate


def list_candidates(
    root: str | os.PathLike[str] | Path, *, strict: bool = True
) -> tuple[list[dict[str, Any]], list[str]]:
    base = memory_dir(root) / "candidates"
    candidates: list[dict[str, Any]] = []
    errors: list[str] = []
    if not base.exists():
        message = "候选目录缺失: memory/candidates/"
        if strict:
            raise DeliveryError(message)
        return candidates, [message]
    if not base.is_dir():
        message = "候选路径不是目录: memory/candidates/"
        if strict:
            raise DeliveryError(message)
        return candidates, [message]
    for path in sorted(base.iterdir(), key=lambda item: item.name):
        if not path.name.endswith(".json"):
            continue
        candidate_id = path.name[:-5]
        if not CANDIDATE_ID_RE.fullmatch(candidate_id):
            message = f"候选文件名非法: memory/candidates/{path.name}"
            errors.append(message)
            continue
        try:
            safe_path = candidate_path(root, candidate_id)
        except DeliveryError as exc:
            errors.append(f"候选文件路径无效: memory/candidates/{path.name}: {exc}")
            continue
        try:
            candidates.append(load_candidate_file(safe_path, expected_id=candidate_id))
        except DeliveryError as exc:
            errors.append(str(exc))
    if errors and strict:
        raise DeliveryError("存在无法读取的候选文件: " + "; ".join(errors))
    candidates.sort(key=lambda item: (item.get("createdAt", ""), item.get("id", "")))
    return candidates, errors


def candidate_counts(
    root: str | os.PathLike[str] | Path,
    *,
    campaign_id: str | None = None,
) -> dict[str, Any]:
    candidates, errors = list_candidates(root, strict=False)
    counts = {"pending": 0, "promoted": 0, "rejected": 0}
    for candidate in candidates:
        if campaign_id is not None and candidate.get("campaign", {}).get("id") != campaign_id:
            continue
        status = candidate.get("status")
        if status in counts:
            counts[status] += 1
    return {
        "pending": counts["pending"],
        "promoted": counts["promoted"],
        "rejected": counts["rejected"],
        "total": sum(counts.values()),
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Promotion / rejection


def _fmt_list(values: Any) -> str:
    if isinstance(values, list):
        return ", ".join(str(value) for value in values) or "（无）"
    return "（无）"


def render_memory_entry(
    candidate: dict[str, Any],
    *,
    by: str,
    at: str,
    note: str | None = None,
) -> str:
    """Build the human-readable approved memory block, preserving evidence refs."""

    cid = candidate["id"]
    kind_label = "决策" if candidate["kind"] == "decision" else "教训"
    sources = candidate.get("sources") or {}
    campaign = candidate.get("campaign") or {}
    lines: list[str] = [
        CANDIDATE_MARKER.format(candidate_id=cid),
        f"## {candidate['title']}",
        "",
        f"- 类型: {kind_label}",
        f"- 标签: {_fmt_list(candidate.get('tags'))}",
        f"- 批准人: {by}",
        f"- 批准时间: {at}",
        f"- 来源活动: {campaign.get('id', '?')} — {campaign.get('title', '')}",
        f"- 候选文件: memory/candidates/{cid}.json",
    ]
    origin = sources.get("origin")
    origin_note = sources.get("originNote")
    if origin == "sinan_evidence":
        lines.append("- 来源类型: Sinan 任务与已保存证据（内容为人工回顾）")
    else:
        lines.append("- 来源类型: 手工回顾（无 Sinan 任务/证据验证）")
    if origin_note:
        lines.append(f"- 来源说明: {origin_note}")
    if note:
        lines.append(f"- 晋升备注: {note}")

    approved_plan = sources.get("approvedPlan")
    if isinstance(approved_plan, dict):
        lines.append(
            "- 已批准计划: 批准人 {}，时间 {}，状态 {}".format(
                approved_plan.get("by", "?"),
                approved_plan.get("approvedAt", "?"),
                approved_plan.get("status", "?"),
            )
        )
        for artifact in approved_plan.get("artifacts", []) or []:
            if not isinstance(artifact, dict):
                continue
            lines.append(
                "  - 工件: {} ({}) sha256:{}".format(
                    artifact.get("role", "?"),
                    artifact.get("path", "?"),
                    artifact.get("sha256", "?"),
                )
            )
    artifacts = sources.get("artifacts")
    if isinstance(artifacts, list) and artifacts:
        lines.append("- 当前工件摘要:")
        for artifact in artifacts:
            if not isinstance(artifact, dict):
                continue
            lines.append(
                "  - {} ({}) sha256:{}，门禁: {}".format(
                    artifact.get("role", "?"),
                    artifact.get("path", "?"),
                    artifact.get("sha256", "?"),
                    artifact.get("approvalStatus", "unapproved"),
                )
            )
    task = sources.get("task")
    if isinstance(task, dict):
        final = task.get("finalApproval")
        final_text = "（无 FINAL 审批记录）"
        if isinstance(final, dict):
            final_text = "{}/{}/{} by {}".format(
                final.get("kind", "FINAL"),
                final.get("state", "?"),
                final.get("choice", "?"),
                final.get("decidedBy") or "?",
            )
        lines.append(
            "- 任务摘要: taskId={}，phase={}，是否已接受={}；最终审批: {}；原因: {}".format(
                task.get("taskId", "?"),
                task.get("phase", "?"),
                "是" if task.get("accepted") is True else "否",
                final_text,
                task.get("acceptanceReason", "?"),
            )
        )
    evidence = sources.get("evidence")
    if isinstance(evidence, dict):
        raw_refs = []
        for key in ("taskJson", "bundlesJson", "summaryJson"):
            ref = evidence.get(key)
            if isinstance(ref, dict) and ref.get("path"):
                raw_refs.append(
                    "{} sha256:{}".format(ref.get("path"), ref.get("sha256", "?"))
                )
        if raw_refs:
            lines.append("- 证据引用: " + "；".join(raw_refs))
        bundle_summary = evidence.get("bundleSummary")
        if isinstance(bundle_summary, dict):
            lines.append(
                "- 证据包摘要: bundles={}，assertions PASS={} FAIL={} UNKNOWN={}，truncated={}".format(
                    bundle_summary.get("bundleCount", "?"),
                    bundle_summary.get("assertions", {}).get("PASS", 0),
                    bundle_summary.get("assertions", {}).get("FAIL", 0),
                    bundle_summary.get("assertions", {}).get("UNKNOWN", 0),
                    bundle_summary.get("truncated", "?"),
                )
            )
        note_text = evidence.get("note")
        if note_text:
            lines.append(f"- 证据说明: {note_text}")
    lines.extend(["", candidate["body"].strip(), ""])
    return "\n".join(lines)


def _validate_note(note: Any) -> str | None:
    if note is None:
        return None
    text = str(note).strip()
    if not text:
        return None
    if len(text) > MAX_REVIEW_NOTE_CHARS:
        raise DeliveryError(f"备注过长（最多 {MAX_REVIEW_NOTE_CHARS} 字符）")
    if "\x00" in text:
        raise DeliveryError("备注不能包含 NUL")
    return text


def promote_candidate(
    root: str | os.PathLike[str] | Path,
    candidate_id: str,
    *,
    by: str,
    note: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Append a pending candidate to approved memory after explicit human review."""

    human = validate_human_name(by)
    clean_note = _validate_note(note)
    candidate = load_candidate(root, candidate_id)
    if candidate["status"] == "promoted":
        raise DeliveryError(
            f"候选已经晋升: {candidate_id}（{candidate.get('review', {}).get('at', '?')}）"
        )
    if candidate["status"] == "rejected":
        raise DeliveryError(f"候选已被拒绝，不能晋升: {candidate_id}")
    if candidate["status"] != "pending":
        raise DeliveryError(f"候选状态不可晋升: {candidate['status']}")

    timestamp = now_iso(now)
    filename = "decisions.md" if candidate["kind"] == "decision" else "lessons.md"
    destination = memory_dir(root) / filename
    marker = CANDIDATE_MARKER.format(candidate_id=candidate["id"])
    header = memory_header(candidate["kind"])
    if destination.exists():
        if not destination.is_file():
            raise DeliveryError(f"共享记忆路径不是文件: memory/{filename}")
        current = read_text_limited(
            destination, MAX_MEMORY_FILE_BYTES, f"共享记忆 memory/{filename}", strip_bom=True
        )
    else:
        current = header
    appended = False
    if marker not in current:
        block = render_memory_entry(candidate, by=human, at=timestamp, note=clean_note)
        new_text = current.rstrip() + "\n\n" + block + "\n"
        atomic_write_text(destination, new_text)
        appended = True

    updated = dict(candidate)
    updated["status"] = "promoted"
    updated["review"] = {
        "by": human,
        "at": timestamp,
        "note": clean_note,
        "destination": f"memory/{filename}",
    }
    atomic_write_json(candidate_path(root, candidate_id), updated)
    return {
        "candidate": updated,
        "candidateId": candidate_id,
        "status": "promoted",
        "memoryPath": f"memory/{filename}",
        "appended": appended,
        "by": human,
        "at": timestamp,
    }


def reject_candidate(
    root: str | os.PathLike[str] | Path,
    candidate_id: str,
    *,
    by: str,
    reason: str,
    now: str | None = None,
) -> dict[str, Any]:
    human = validate_human_name(by)
    clean_reason = _validate_review_text(reason, "--reason", max_len=MAX_REVIEW_NOTE_CHARS)
    candidate = load_candidate(root, candidate_id)
    if candidate["status"] == "rejected":
        raise DeliveryError(f"候选已被拒绝: {candidate_id}")
    if candidate["status"] == "promoted":
        raise DeliveryError(f"候选已经晋升，不能拒绝: {candidate_id}")
    timestamp = now_iso(now)
    updated = dict(candidate)
    updated["status"] = "rejected"
    updated["review"] = {"by": human, "at": timestamp, "reason": clean_reason}
    atomic_write_json(candidate_path(root, candidate_id), updated)
    return {
        "candidate": updated,
        "candidateId": candidate_id,
        "status": "rejected",
        "by": human,
        "at": timestamp,
        "reason": clean_reason,
    }
