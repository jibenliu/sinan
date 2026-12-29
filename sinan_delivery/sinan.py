"""Read-only integration with Sinan's existing REST API.

Only two user-facing endpoints are called, both with GET:

* ``GET /v1/tasks/{taskId}``
* ``GET /v1/tasks/{taskId}/evidence-bundles``

This module never creates tasks, posts approvals or calls any control endpoint.
The delivery MVP does not import Sinan's Python modules; it only consumes the
JSON projection over HTTP.
"""

from __future__ import annotations

import json
import os
import re
import socket
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .delivery import _refresh_stages_in_state, analyze_campaign
from .errors import DeliveryError
from .store import (
    HTTP_DEFAULT_TIMEOUT,
    HTTP_MAX_TIMEOUT,
    MAX_GOAL_INSTRUCTION_CHARS,
    MAX_RESPONSE_BYTES,
    atomic_write_bytes,
    decode_utf8,
    ensure_within,
    existing_campaign_dir,
    json_bytes,
    load_campaign_state,
    load_config,
    normalize_api_url,
    now_iso,
    read_limited_bytes,
    save_campaign_state,
    sha256_bytes,
    utc_now,
    validate_actor,
    validate_positive_timeout,
    validate_project_id,
    validate_task_id,
)

Transport = Callable[[str, str, dict[str, str], float, int], tuple[int, bytes]]
MAX_SUMMARY_APPROVALS = 100


# ---------------------------------------------------------------------------
# HTTP: GET only, no redirects, no credentials beyond optional X-Actor


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def default_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    timeout: float,
    max_bytes: int,
) -> tuple[int, bytes]:
    """Read-only stdlib transport.  It refuses any method other than GET."""

    if method != "GET":
        raise DeliveryError("内部错误：只读客户端不允许非 GET 请求")
    request = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect()
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            status = int(response.status)
            body = response.read(max_bytes + 1)
            return status, body
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        try:
            exc.close()
        except Exception:
            pass
        return code, b""
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise DeliveryError(f"网络请求超时（{timeout:g} 秒）") from exc
        raise DeliveryError(f"网络错误：无法连接或请求失败（{reason}）") from exc
    except (socket.timeout, TimeoutError) as exc:
        raise DeliveryError(f"网络请求超时（{timeout:g} 秒）") from exc
    except OSError as exc:
        raise DeliveryError(f"网络错误：{exc.strerror or exc}") from exc


def _get_json(
    api_url: str,
    path: str,
    *,
    actor: str | None,
    timeout: float,
    transport: Transport | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> tuple[Any, bytes]:
    base = normalize_api_url(api_url)
    if not path.startswith("/"):
        raise DeliveryError("内部错误：API 路径必须以 / 开头")
    url = base + path
    headers = {
        "Accept": "application/json",
        "User-Agent": "sinan-delivery-mvp/0.1",
    }
    if actor is not None:
        headers["X-Actor"] = validate_actor(actor)
    chosen: Transport = transport or default_transport
    try:
        result = chosen("GET", url, headers, timeout, max_bytes)
    except DeliveryError:
        raise
    except Exception as exc:
        raise DeliveryError(
            f"网络错误：GET {path} 失败（{type(exc).__name__}）"
        ) from exc
    try:
        status, body = result
    except (TypeError, ValueError) as exc:
        raise DeliveryError("内部错误：transport 返回值格式无效") from exc
    if isinstance(status, bool) or not isinstance(status, int):
        raise DeliveryError("内部错误：transport 返回的 HTTP 状态码无效")
    if isinstance(body, bytearray):
        body = bytes(body)
    if not isinstance(body, bytes):
        raise DeliveryError("内部错误：transport 返回的 body 必须是 bytes")
    if len(body) > max_bytes:
        raise DeliveryError(f"响应过大（超过 {max_bytes} 字节）：GET {path}")
    if status != 200:
        if status == 401:
            raise DeliveryError(
                f"未认证（401）：GET {path}。开发模式需要 --actor / SINAN_ACTOR 发送 X-Actor；"
                "受信任模式需要浏览器会话（Cookie/Authorization），本工具不支持也不保存这些凭据。"
            )
        if status == 403:
            raise DeliveryError(
                f"被拒绝（403）：GET {path}。请检查 actor 的项目访问权限，或当前是否处于 dev 身份模式。"
            )
        if status == 404:
            raise DeliveryError(
                f"未找到（404）：GET {path}。请确认 taskId、API base 与当前身份对该任务的访问权。"
            )
        if 300 <= status < 400:
            raise DeliveryError(
                f"服务器返回重定向（HTTP {status}）：GET {path}。本工具不跟随重定向（避免把身份头带到其他主机）。"
            )
        if status >= 500:
            raise DeliveryError(f"服务器错误（HTTP {status}）：GET {path}")
        raise DeliveryError(f"请求失败（HTTP {status}）：GET {path}")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DeliveryError(f"GET {path} 返回的不是合法 UTF-8 JSON（HTTP {status}）") from exc
    return data, body


def _task_segment(task_id: str) -> str:
    return quote(validate_task_id(task_id), safe="-._:")


def task_path(task_id: str) -> str:
    return f"/v1/tasks/{_task_segment(task_id)}"


def bundles_path(task_id: str) -> str:
    return f"/v1/tasks/{_task_segment(task_id)}/evidence-bundles"


# ---------------------------------------------------------------------------
# Response summarisation: truth comes from FINAL approval state, not phase alone


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _integer(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return default


def _normalize_approval(raw: dict[str, Any]) -> dict[str, Any]:
    decisions = raw.get("decisions") if isinstance(raw.get("decisions"), list) else []
    last: dict[str, Any] = (
        decisions[-1] if decisions and isinstance(decisions[-1], dict) else {}
    )
    choice = _string(raw.get("choice")) or _string(last.get("choice"))
    decided_by = (
        _string(raw.get("decidedBy"))
        or _string(raw.get("actor"))
        or _string(last.get("actor"))
    )
    return {
        "approvalId": _string(raw.get("approvalId")),
        "kind": _string(raw.get("kind")),
        "state": _string(raw.get("state")),
        "choice": choice,
        "decidedBy": decided_by,
        "decidedAt": _string(last.get("decidedAt")),
        "decisionCount": _integer(raw.get("decisionCount"), len(decisions)),
        "requiredApprovals": _integer(raw.get("requiredApprovals"), 1),
        "approvalsRemaining": _integer(raw.get("approvalsRemaining"), 0),
        "decisionReason": _string(raw.get("decisionReason")),
        "taskRev": _string(raw.get("taskRev")),
        "approvalRev": _string(raw.get("approvalRev")),
    }


def _acceptance_decision(
    phase: str, final: dict[str, Any] | None
) -> tuple[bool, str]:
    """Acceptance requires BOTH phase DONE and the newest FINAL = DECIDED/ACCEPT."""

    if final is None:
        return (
            False,
            "响应中没有 FINAL 审批记录；不能仅凭任务阶段判断已接受。",
        )
    state = final.get("state")
    choice = final.get("choice")
    if phase == "DONE" and state == "DECIDED" and choice == "ACCEPT":
        return True, "task phase=DONE 且最新 FINAL 审批为 DECIDED/ACCEPT。"
    if phase == "DONE":
        if state == "DECIDED":
            return (
                False,
                f"task phase=DONE，但最新 FINAL 审批为 DECIDED/{choice or '无选择'}，"
                "不是 DECIDED/ACCEPT；不判定为已接受。",
            )
        return (
            False,
            f"task phase=DONE，但最新 FINAL 审批状态为 {state or '未知'}（非 DECIDED/ACCEPT）；"
            "不判定为已接受。",
        )
    if state == "DECIDED" and choice == "ACCEPT":
        return (
            False,
            f"最新 FINAL 审批为 DECIDED/ACCEPT，但 task phase={phase}（非 DONE）；不判定为已接受。",
        )
    if state == "DECIDED":
        return (
            False,
            f"最新 FINAL 审批为 DECIDED/{choice or '无选择'}（非 ACCEPT）；任务尚未被接受。",
        )
    return (
        False,
        f"最新 FINAL 审批状态为 {state or '未知'}；等待人工 FINAL 审批，任务当前 phase={phase}。",
    )


def summarize_task(payload: Any) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(payload, dict):
        raise DeliveryError("任务响应不是 JSON 对象")
    task_id = payload.get("taskId")
    phase = payload.get("phase")
    if not isinstance(task_id, str) or not task_id:
        raise DeliveryError("任务响应缺少 taskId")
    if not isinstance(phase, str) or not phase:
        raise DeliveryError("任务响应缺少 phase，无法如实记录任务阶段")
    warnings: list[str] = []
    approvals: list[dict[str, Any]] = []
    raw_approvals = payload.get("approvals")
    if isinstance(raw_approvals, list):
        for item in raw_approvals:
            if isinstance(item, dict):
                approvals.append(_normalize_approval(item))
            else:
                warnings.append("任务响应的 approvals 中有非对象项，已忽略")
        if len(raw_approvals) > MAX_SUMMARY_APPROVALS:
            warnings.append(
                f"approvals 超过 {MAX_SUMMARY_APPROVALS} 条，摘要仅保留最新 "
                f"{MAX_SUMMARY_APPROVALS} 条（原文保存在 evidence/task.json）"
            )
            approvals = approvals[:MAX_SUMMARY_APPROVALS]
    else:
        warnings.append(
            "任务响应没有 approvals 列表；无法检查 FINAL 审批，不判定为已接受"
        )
    finals = [item for item in approvals if item.get("kind") == "FINAL"]
    final = finals[0] if finals else None
    accepted, reason = _acceptance_decision(phase, final)

    instruction = ""
    goal = payload.get("goal")
    if isinstance(goal, dict):
        ref = goal.get("instructionRef")
        if isinstance(ref, str):
            first_line = ref.strip().splitlines()[0] if ref.strip() else ""
            instruction = first_line[:MAX_GOAL_INSTRUCTION_CHARS]
    policy = payload.get("approvalPolicy")
    policy_summary = None
    if isinstance(policy, dict):
        policy_summary = {
            key: policy.get(key)
            for key in ("correction", "final", "makerChecker", "requiredApprovals")
            if key in policy
        }
    summary = {
        "taskId": task_id,
        "projectId": _string(payload.get("projectId")),
        "phase": phase,
        "rev": _string(payload.get("rev")),
        "goalVersion": _string(payload.get("goalVersion")),
        "creator": _string(payload.get("creator")),
        "goalInstruction": instruction,
        "approvalPolicy": policy_summary,
        "approvals": approvals,
        "finalApproval": final,
        "accepted": accepted,
        "acceptanceReason": reason,
        "finalSelection": "newest FINAL: first FINAL entry in approvals[] (Sinan lists newest first)",
    }
    return summary, warnings


def summarize_bundles(
    payload: Any, task_id: str
) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(payload, dict):
        raise DeliveryError("证据响应不是 JSON 对象")
    response_task = payload.get("taskId")
    if not isinstance(response_task, str) or response_task != task_id:
        raise DeliveryError("证据响应 taskId 缺失或与已链接任务不一致")
    raw_bundles = payload.get("bundles")
    if not isinstance(raw_bundles, list):
        raise DeliveryError("证据响应缺少 bundles 列表")
    status_keys = ("PASS", "FAIL", "UNKNOWN", "OTHER")
    totals = {key: 0 for key in status_keys}
    summaries: list[dict[str, Any]] = []
    acceptance_eligible = 0
    latest_at: str | None = None
    for index, bundle in enumerate(raw_bundles):
        if not isinstance(bundle, dict):
            raise DeliveryError(f"证据响应 bundles[{index}] 不是对象")
        assertions = bundle.get("assertions") if isinstance(bundle.get("assertions"), list) else []
        per_bundle = {key: 0 for key in status_keys}
        for assertion in assertions:
            raw_status = assertion.get("status") if isinstance(assertion, dict) else None
            status = raw_status.upper() if isinstance(raw_status, str) else "OTHER"
            if status not in per_bundle:
                status = "OTHER"
            per_bundle[status] += 1
            totals[status] += 1
        eligible = bundle.get("acceptanceEligible") is True
        if eligible:
            acceptance_eligible += 1
        created_at = _string(bundle.get("createdAt"))
        if created_at and (latest_at is None or created_at > latest_at):
            latest_at = created_at
        unresolved = bundle.get("unresolvedEffects")
        missing = bundle.get("missingAssertions")
        summaries.append(
            {
                "bundleId": _string(bundle.get("bundleId")),
                "runId": _string(bundle.get("runId")),
                "goalVersion": _string(bundle.get("goalVersion")),
                "acceptanceEligible": eligible,
                "digest": _string(bundle.get("digest")),
                "createdAt": created_at,
                "assertionCount": len(assertions),
                "assertionCounts": {key: value for key, value in per_bundle.items() if value},
                "unresolvedEffectsCount": len(unresolved) if isinstance(unresolved, list) else 0,
                "missingAssertionsCount": len(missing) if isinstance(missing, list) else 0,
                "projectionTruncated": bundle.get("projectionTruncated") is True,
                "assertionsTruncated": bundle.get("assertionsTruncated") is True,
                "contentRef": _string(bundle.get("contentRef")),
                "contentDigest": _string(bundle.get("contentDigest")),
            }
        )
    truncated = payload.get("truncated") is True
    content_truncated = payload.get("contentTruncated") is True
    warnings: list[str] = []
    if truncated:
        warnings.append(
            "证据列表被 Q10 截断（truncated=true）；摘要仅基于本次返回页，需人工复核完整性"
        )
    if content_truncated:
        warnings.append(
            "部分证据包字段被投影截断（contentTruncated=true）；本工具未自动拉取 Q13 原文"
        )
    summary = {
        "taskId": _string(payload.get("taskId")),
        "taskRev": _string(payload.get("taskRev")),
        "runId": _string(payload.get("runId")),
        "bundleCount": len(raw_bundles),
        "truncated": truncated,
        "contentTruncated": content_truncated,
        "acceptanceEligibleCount": acceptance_eligible,
        "assertions": {**totals, "total": sum(totals.values())},
        "latestBundleAt": latest_at,
        "bundles": summaries,
    }
    return summary, warnings


# ---------------------------------------------------------------------------
# Local evidence helpers


def _write_campaign_bytes(
    root: str | os.PathLike[str], campaign_id: str, relative: str, payload: bytes
) -> None:
    base = existing_campaign_dir(root, campaign_id)
    target = base / relative
    ensure_within(base, target, what="活动文件路径")
    atomic_write_bytes(target, payload)


def _resolve_setting(
    explicit: str | None,
    env_name: str,
    config: dict[str, Any],
    config_key: str,
) -> str | None:
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    env_value = os.environ.get(env_name)
    if isinstance(env_value, str) and env_value.strip():
        return env_value.strip()
    cfg_value = config.get(config_key)
    if isinstance(cfg_value, str) and cfg_value.strip():
        return cfg_value.strip()
    return None


def resolve_link_settings(
    root: str | os.PathLike[str],
    *,
    api_url: str | None,
    project_id: str | None,
    actor: str | None,
) -> tuple[str, str, str | None]:
    config = load_config(root)
    resolved_api = _resolve_setting(api_url, "SINAN_API_URL", config, "apiUrl")
    resolved_project = _resolve_setting(
        project_id, "SINAN_PROJECT_ID", config, "projectId"
    )
    resolved_actor = _resolve_setting(actor, "SINAN_ACTOR", config, "actor")
    if not resolved_api:
        raise DeliveryError(
            "缺少 API URL：请传 --api-url、设置 SINAN_API_URL，或在 init 时写入 --api-url"
        )
    if not resolved_project:
        raise DeliveryError(
            "缺少 project：请传 --project、设置 SINAN_PROJECT_ID，或在 init 时写入 --project"
        )
    normalized_api = normalize_api_url(resolved_api)
    normalized_project = validate_project_id(resolved_project)
    normalized_actor = validate_actor(resolved_actor) if resolved_actor else None
    return normalized_api, normalized_project, normalized_actor


def _validate_task_identity(
    payload: dict[str, Any],
    summary: dict[str, Any],
    *,
    expected_task_id: str,
    expected_project_id: str,
) -> None:
    if summary.get("taskId") != expected_task_id:
        raise DeliveryError("任务响应 taskId 与请求的 taskId 不一致；未保存证据")
    if "projectId" in payload and payload.get("projectId") not in (None, ""):
        if payload.get("projectId") != expected_project_id:
            raise DeliveryError(
                f"任务 projectId 与期望项目不匹配（期望 {expected_project_id}）；未保存证据"
            )


def _link_plan_snapshot(gate: Any) -> list[dict[str, Any]]:
    """Freeze the plan-artifact digests into a link so later plan changes are visible."""

    if not isinstance(gate, dict):
        return []
    snapshot: list[dict[str, Any]] = []
    for item in gate.get("artifacts", []):
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        path = item.get("path")
        digest = item.get("sha256")
        if isinstance(role, str) and isinstance(path, str) and isinstance(digest, str):
            snapshot.append({"role": role, "path": path, "sha256": digest})
    return snapshot


def _archive_evidence(
    root: str | os.PathLike[str],
    campaign_id: str,
    *,
    previous_task_id: str | None,
    now: str | None,
) -> dict[str, Any] | None:
    """Move tool-managed evidence files aside so a new link never loses old bytes."""

    base = existing_campaign_dir(root, campaign_id)
    evidence_dir = base / "evidence"
    names = ("task.json", "evidence-bundles.json", "summary.json")
    existing = [
        name
        for name in names
        if (evidence_dir / name).exists() and (evidence_dir / name).is_file()
    ]
    if not existing:
        return None
    raw_label = previous_task_id if isinstance(previous_task_id, str) else "unlinked"
    label = re.sub(r"[^A-Za-z0-9._-]", "_", raw_label)[:80] or "unlinked"
    stamp = utc_now(now).strftime("%Y%m%dT%H%M%SZ")
    archive_root = evidence_dir / "archive"
    ensure_within(base, archive_root, what="证据归档路径")
    archive_root.mkdir(parents=True, exist_ok=True)
    index = 1
    while True:
        suffix = "" if index == 1 else f"-{index}"
        directory = archive_root / f"{stamp}-{label}{suffix}"
        if not directory.exists():
            break
        index += 1
        if index > 1000:
            raise DeliveryError("无法为旧证据选择唯一的归档目录")
    ensure_within(base, directory, what="证据归档路径")
    directory.mkdir(parents=False)
    moved: list[str] = []
    for name in existing:
        target = directory / name
        os.replace(evidence_dir / name, target)
        moved.append(f"evidence/archive/{directory.name}/{name}")
    return {"directory": f"evidence/archive/{directory.name}", "files": moved}


# ---------------------------------------------------------------------------
# link-task and sync


def link_task(
    root: str | os.PathLike[str],
    campaign_id: str,
    task_id: str,
    *,
    api_url: str | None = None,
    project_id: str | None = None,
    actor: str | None = None,
    timeout: float | None = None,
    now: str | None = None,
    transport: Transport | None = None,
) -> dict[str, Any]:
    """Link an already user-created Sinan task after reading it with GET."""

    state = load_campaign_state(root, campaign_id)
    view = analyze_campaign(root, state)
    if not view["gate"]["fresh"]:
        if view["gate"]["status"] == "not_approved":
            raise DeliveryError(
                f"link-task 前必须完成 approve-plan：请先运行 approve-plan {campaign_id} --by <姓名>"
            )
        raise DeliveryError(
            f"P 阶段门禁已失效（{view['gate']['reason']}）；请先人工复核并重新 approve-plan"
        )
    handoff = view["handoff"]
    if not (
        handoff.get("present")
        and handoff.get("planMatches")
        and handoff.get("status") in ("ready", "edited")
    ):
        raise DeliveryError(
            f"link-task 前必须先完成 handoff（build-packet.md 需与已批准计划一致）："
            f"请先运行 handoff {campaign_id}"
        )
    gate_artifacts = _link_plan_snapshot(view.get("gate"))
    task = validate_task_id(task_id)
    resolved_api, resolved_project, resolved_actor = resolve_link_settings(
        root, api_url=api_url, project_id=project_id, actor=actor
    )
    timeout_value = validate_positive_timeout(
        HTTP_DEFAULT_TIMEOUT if timeout is None else timeout,
        field="--timeout",
        maximum=HTTP_MAX_TIMEOUT,
    )
    payload, raw = _get_json(
        resolved_api,
        task_path(task),
        actor=resolved_actor,
        timeout=timeout_value,
        transport=transport,
    )
    summary, warnings = summarize_task(payload)
    _validate_task_identity(
        payload,
        summary,
        expected_task_id=task,
        expected_project_id=resolved_project,
    )

    timestamp = now_iso(now)
    old_link = state.get("link") if isinstance(state.get("link"), dict) else None
    archive = _archive_evidence(
        root,
        campaign_id,
        previous_task_id=old_link.get("taskId") if old_link else None,
        now=now,
    )
    _write_campaign_bytes(root, campaign_id, "evidence/task.json", raw)
    raw_ref = {
        "task": {
            "path": "evidence/task.json",
            "sha256": sha256_bytes(raw),
            "bytes": len(raw),
        }
    }
    new_link: dict[str, Any] = {
        "taskId": task,
        "apiUrl": resolved_api,
        "projectId": resolved_project,
        "actor": resolved_actor,
        "linkedAt": timestamp,
        "lastSyncedAt": None,
        "task": summary,
        "raw": raw_ref,
        "sync": None,
        "planArtifacts": gate_artifacts,
    }
    if archive:
        new_link["previousEvidenceArchive"] = archive["directory"]
    state["link"] = new_link
    _refresh_stages_in_state(root, state, now)
    save_campaign_state(root, state, now=now)
    return {
        "campaignId": campaign_id,
        "taskId": task,
        "projectId": resolved_project,
        "apiUrl": resolved_api,
        "actor": resolved_actor,
        "linkedAt": timestamp,
        "task": summary,
        "accepted": summary["accepted"],
        "acceptanceReason": summary["acceptanceReason"],
        "evidencePath": "evidence/task.json",
        "evidenceSha256": raw_ref["task"]["sha256"],
        "evidenceBytes": raw_ref["task"]["bytes"],
        "archivedEvidence": archive,
        "warnings": warnings,
        "note": "任务已链接（只读 GET）；还需 sync 获取 evidence-bundles 与最新任务状态。",
    }


def _validate_sync_link(link: Any) -> tuple[str, str, str | None, str]:
    if not isinstance(link, dict):
        raise DeliveryError(
            "尚未 link-task：请先在 Sinan 创建任务，然后运行 link-task <campaign> <taskId> ..."
        )
    api_url = link.get("apiUrl")
    project_id = link.get("projectId")
    actor = link.get("actor")
    task_id = link.get("taskId")
    if not isinstance(api_url, str) or not isinstance(project_id, str):
        raise DeliveryError("已保存的 link 信息不完整（缺少 apiUrl/projectId）；请重新 link-task")
    if not isinstance(task_id, str):
        raise DeliveryError("已保存的 link 信息不完整（缺少 taskId）；请重新 link-task")
    return (
        normalize_api_url(api_url),
        validate_project_id(project_id),
        validate_actor(actor) if isinstance(actor, str) and actor else None,
        validate_task_id(task_id),
    )


def sync_task(
    root: str | os.PathLike[str],
    campaign_id: str,
    *,
    timeout: float | None = None,
    now: str | None = None,
    transport: Transport | None = None,
) -> dict[str, Any]:
    """Re-read task + evidence bundles.  Fetch both before writing either."""

    state = load_campaign_state(root, campaign_id)
    link = state.get("link")
    api_url, project_id, actor, task_id = _validate_sync_link(link)
    view = analyze_campaign(root, state)
    link_view = view.get("link")
    if not isinstance(link_view, dict) or not link_view.get("currentPlan"):
        reason = (
            link_view.get("currentPlanReason")
            if isinstance(link_view, dict)
            else "当前活动没有可用于当前计划的既有链接。"
        )
        raise DeliveryError(
            "不能 sync 旧任务："
            + str(reason or "链接任务不属于当前计划")
            + " 请按当前计划在 Sinan 创建新任务并重新 link-task。"
        )
    timeout_value = validate_positive_timeout(
        HTTP_DEFAULT_TIMEOUT if timeout is None else timeout,
        field="--timeout",
        maximum=HTTP_MAX_TIMEOUT,
    )
    task_payload, task_raw = _get_json(
        api_url,
        task_path(task_id),
        actor=actor,
        timeout=timeout_value,
        transport=transport,
    )
    task_summary, task_warnings = summarize_task(task_payload)
    _validate_task_identity(
        task_payload,
        task_summary,
        expected_task_id=task_id,
        expected_project_id=project_id,
    )
    bundles_payload, bundles_raw = _get_json(
        api_url,
        bundles_path(task_id),
        actor=actor,
        timeout=timeout_value,
        transport=transport,
    )
    evidence_summary, evidence_warnings = summarize_bundles(bundles_payload, task_id)

    timestamp = now_iso(now)
    warnings = list(task_warnings) + list(evidence_warnings)
    raw_refs = {
        "task": {
            "path": "evidence/task.json",
            "sha256": sha256_bytes(task_raw),
            "bytes": len(task_raw),
        },
        "evidenceBundles": {
            "path": "evidence/evidence-bundles.json",
            "sha256": sha256_bytes(bundles_raw),
            "bytes": len(bundles_raw),
        },
    }
    sync_summary = {
        "schemaVersion": 1,
        "campaignId": campaign_id,
        "fetchedAt": timestamp,
        "apiUrl": api_url,
        "projectId": project_id,
        "actor": actor,
        "taskId": task_id,
        "task": task_summary,
        "evidence": evidence_summary,
        "raw": raw_refs,
        "warnings": warnings,
    }
    summary_bytes = json_bytes(sync_summary)
    summary_sha = sha256_bytes(summary_bytes)

    _write_campaign_bytes(root, campaign_id, "evidence/task.json", task_raw)
    _write_campaign_bytes(root, campaign_id, "evidence/evidence-bundles.json", bundles_raw)
    _write_campaign_bytes(root, campaign_id, "evidence/summary.json", summary_bytes)
    updated_link = dict(link)
    updated_link.update(
        {
            "lastSyncedAt": timestamp,
            "task": task_summary,
            "raw": raw_refs,
            "sync": {
                "fetchedAt": timestamp,
                "summaryPath": "evidence/summary.json",
                "summarySha256": summary_sha,
                "summary": sync_summary,
            },
        }
    )
    state["link"] = updated_link
    _refresh_stages_in_state(root, state, now)
    save_campaign_state(root, state, now=now)
    return {
        "campaignId": campaign_id,
        "taskId": task_id,
        "fetchedAt": timestamp,
        "task": task_summary,
        "evidence": evidence_summary,
        "accepted": task_summary["accepted"],
        "acceptanceReason": task_summary["acceptanceReason"],
        "finalApproval": task_summary["finalApproval"],
        "warnings": warnings,
        "summaryPath": "evidence/summary.json",
        "summarySha256": summary_sha,
        "evidencePaths": {
            "task": "evidence/task.json",
            "bundles": "evidence/evidence-bundles.json",
            "summary": "evidence/summary.json",
        },
        "summary": sync_summary,
    }
