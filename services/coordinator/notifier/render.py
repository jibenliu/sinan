"""Approval event rendering: deep links, titles, plain/markdown payloads.

Extracted from :mod:`services.coordinator.notifier`. Rendering reads only
the whitelisted enrichment fields assembled by the outbox worker; goal
instructions, bound facts, decision reasons and other free text are never
included in payloads.
"""

from __future__ import annotations

import urllib.parse
from typing import Any, Callable

from .common import (
    SCHEMA_VERSION,
    NotificationConfigError,
    _bounded_text,
    _clean,
    _escape_markdown,
    _safe_kind,
)
from .config import NotifierConfig


def build_deep_link(
    public_url: str | None,
    task_id: Any,
    approval_id: Any,
) -> str | None:
    """Return ``{public_url}/?task=<id>&approval=<id>`` (URL-encoded)."""
    if not public_url or not task_id or not approval_id:
        return None
    task = urllib.parse.quote(_clean(task_id), safe="")
    approval = urllib.parse.quote(_clean(approval_id), safe="")
    if not task or not approval:
        return None
    return f"{public_url.rstrip('/')}/?task={task}&approval={approval}"


def _event_title(
    event: str,
    kind: str,
    required_approvals: int = 1,
) -> str:
    quorum_suffix = (
        f" ({required_approvals} approvals)"
        if required_approvals > 1
        else ""
    )
    if event == "ApprovalOpened":
        return f"Approval required: {kind}{quorum_suffix}"
    if event == "ApprovalDecided":
        return f"Approval decided: {kind}{quorum_suffix}"
    if event == "ApprovalDecisionRecorded":
        return f"Approval decision recorded: {kind}"
    if event == "ApprovalSuperseded":
        return f"Approval superseded: {kind}"
    return f"Approval notification: {kind}"


def _plain_lines(
    *,
    event: str,
    title: str,
    task_id: str,
    approval_id: str,
    project_id: str,
    kind: str,
    creator: str,
    phase: str,
    goal_version: str,
    choice: str | None,
    actor: str | None,
    expires_at: str | None,
    approval_state: str | None,
    deep_link: str | None,
    required_approvals: int = 1,
    decision_count: int = 0,
    escape: Callable[[str], str] | None = None,
) -> list[str]:
    def value(text: str) -> str:
        return escape(text) if escape is not None else text

    lines = [title]
    lines.append(f"Task: {value(task_id or 'unknown')}")
    lines.append(f"Project: {value(project_id or 'unknown')}")
    lines.append(f"Approval: {value(approval_id or 'unknown')}")
    lines.append(f"Kind: {value(kind)}")
    if approval_state:
        lines.append(f"Approval state: {value(approval_state)}")
    lines.append(f"Phase: {value(phase or 'unknown')}")
    lines.append(f"Goal version: {value(goal_version or 'unknown')}")
    lines.append(f"Creator: {value(creator or 'unknown')}")
    if event in {"ApprovalDecided", "ApprovalDecisionRecorded"}:
        if choice:
            lines.append(f"Choice: {value(choice)}")
        if actor:
            if event == "ApprovalDecisionRecorded":
                lines.append(f"Recorded by: {value(actor)}")
            else:
                lines.append(f"Decided by: {value(actor)}")
    if event == "ApprovalDecisionRecorded" or required_approvals > 1:
        lines.append(f"Approvals required: {required_approvals}")
        lines.append(
            f"Progress: {decision_count}/{required_approvals}"
        )
    if expires_at:
        lines.append(f"Expires: {value(expires_at)}")
    if deep_link:
        lines.append(f"Open: {deep_link}")
    return lines


def _plain_text(
    *,
    event: str,
    title: str,
    task_id: str,
    approval_id: str,
    project_id: str,
    kind: str,
    creator: str,
    phase: str,
    goal_version: str,
    choice: str | None,
    actor: str | None,
    expires_at: str | None,
    approval_state: str | None,
    deep_link: str | None,
    required_approvals: int = 1,
    decision_count: int = 0,
    escape: Callable[[str], str] | None = None,
) -> str:
    return _bounded_text(
        "\n".join(
            _plain_lines(
                event=event,
                title=title,
                task_id=task_id,
                approval_id=approval_id,
                project_id=project_id,
                kind=kind,
                creator=creator,
                phase=phase,
                goal_version=goal_version,
                choice=choice,
                actor=actor,
                expires_at=expires_at,
                approval_state=approval_state,
                deep_link=deep_link,
                required_approvals=required_approvals,
                decision_count=decision_count,
                escape=escape,
            )
        )
    )


def _render_event(
    config: NotifierConfig,
    *,
    event: str,
    delivery_id: str,
    outbox_id: int,
    occurred_at: str,
    task_id: Any,
    approval_id: Any,
    project_id: Any = None,
    creator: Any = None,
    phase: Any = None,
    goal_version: Any = None,
    kind: Any = None,
    choice: Any = None,
    actor: Any = None,
    expires_at: Any = None,
    approval_state: Any = None,
    required_approvals: int = 1,
    decision_count: int = 0,
    approvals_remaining: int | None = None,
    decision_id: Any = None,
) -> dict[str, Any]:
    task = _clean(task_id)
    approval = _clean(approval_id)
    project = _clean(project_id)
    creator_value = _clean(creator)
    phase_value = _clean(phase)
    goal_value = _clean(goal_version)
    safe_kind = _safe_kind(kind)
    choice_value = _clean(choice) if choice is not None else None
    actor_value = _clean(actor) if actor is not None else None
    expires_value = _clean(expires_at) if expires_at is not None else None
    state_value = _clean(approval_state) if approval_state is not None else None
    required_int = max(1, int(required_approvals or 1))
    decision_count_int = max(0, int(decision_count or 0))
    if approvals_remaining is None:
        if event in {"ApprovalOpened", "ApprovalDecisionRecorded"}:
            remaining_int = max(0, required_int - decision_count_int)
        else:
            remaining_int = 0
    else:
        remaining_int = max(0, int(approvals_remaining))
    decision_id_value = (
        _clean(decision_id) if decision_id is not None else None
    )
    title = _event_title(event, safe_kind, required_int)
    deep_link = build_deep_link(config.public_url, task, approval)

    if config.format == "generic":
        text = _plain_text(
            event=event,
            title=title,
            task_id=task,
            approval_id=approval,
            project_id=project,
            kind=safe_kind,
            creator=creator_value,
            phase=phase_value,
            goal_version=goal_value,
            choice=choice_value,
            actor=actor_value,
            expires_at=expires_value,
            approval_state=state_value,
            deep_link=deep_link,
            required_approvals=required_int,
            decision_count=decision_count_int,
        )
        payload: dict[str, Any] = {
            "schemaVersion": SCHEMA_VERSION,
            "event": event,
            "deliveryId": delivery_id,
            "outboxId": int(outbox_id),
            "occurredAt": occurred_at,
            "taskId": task or None,
            "projectId": project or None,
            "approvalId": approval or None,
            "kind": safe_kind,
            "creator": creator_value or None,
            "phase": phase_value or None,
            "goalVersion": goal_value or None,
            "requiredApprovals": required_int,
            "decisionCount": decision_count_int,
            "approvalsRemaining": remaining_int,
        }
        if event in {"ApprovalDecided", "ApprovalDecisionRecorded"}:
            if choice_value is not None:
                payload["choice"] = choice_value
            if actor_value is not None:
                payload["actor"] = actor_value
        if decision_id_value:
            payload["decisionId"] = decision_id_value
        if expires_value is not None:
            payload["expiresAt"] = expires_value
        if deep_link is not None:
            payload["deepLink"] = deep_link
        payload["title"] = title
        payload["text"] = text
        return payload

    if config.format == "slack":
        esc = _escape_markdown
        text = _plain_text(
            event=event,
            title=title,
            task_id=task,
            approval_id=approval,
            project_id=project,
            kind=safe_kind,
            creator=creator_value,
            phase=phase_value,
            goal_version=goal_value,
            choice=choice_value,
            actor=actor_value,
            expires_at=expires_value,
            approval_state=state_value,
            deep_link=deep_link,
            required_approvals=required_int,
            decision_count=decision_count_int,
            escape=esc,
        )
        fields = [
            {"type": "mrkdwn", "text": f"*Task:* {esc(task or 'unknown')}"},
            {
                "type": "mrkdwn",
                "text": f"*Approval:* {esc(approval or 'unknown')}",
            },
            {"type": "mrkdwn", "text": f"*Kind:* {esc(safe_kind)}"},
            {
                "type": "mrkdwn",
                "text": f"*Project:* {esc(project or 'unknown')}",
            },
        ]
        if approval_state:
            fields.append(
                {
                    "type": "mrkdwn",
                    "text": f"*State:* {esc(state_value or '')}",
                }
            )
        if required_int > 1 or event == "ApprovalDecisionRecorded":
            fields.append(
                {
                    "type": "mrkdwn",
                    "text": f"*Approvals required:* {required_int}",
                }
            )
            fields.append(
                {
                    "type": "mrkdwn",
                    "text": (
                        f"*Progress:* {decision_count_int}/{required_int}"
                    ),
                }
            )
        if event in {"ApprovalDecided", "ApprovalDecisionRecorded"} and choice_value:
            fields.append(
                {
                    "type": "mrkdwn",
                    "text": f"*Choice:* {esc(choice_value)}",
                }
            )
        blocks: list[dict[str, Any]] = [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": title[:150]},
            },
            {"type": "section", "fields": fields[:10]},
            {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        ]
        if deep_link:
            blocks.append(
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {
                                "type": "plain_text",
                                "text": "Open approval",
                            },
                            "url": deep_link,
                            "style": "primary",
                        }
                    ],
                }
            )
        return {"text": text, "blocks": blocks}

    if config.format == "teams":
        esc = _escape_markdown
        text = _plain_text(
            event=event,
            title=title,
            task_id=task,
            approval_id=approval,
            project_id=project,
            kind=safe_kind,
            creator=creator_value,
            phase=phase_value,
            goal_version=goal_value,
            choice=choice_value,
            actor=actor_value,
            expires_at=expires_value,
            approval_state=state_value,
            deep_link=deep_link,
            required_approvals=required_int,
            decision_count=decision_count_int,
            escape=esc,
        )
        facts = [
            {"name": "Task", "value": esc(task or "unknown")},
            {"name": "Project", "value": esc(project or "unknown")},
            {"name": "Approval", "value": esc(approval or "unknown")},
            {"name": "Kind", "value": esc(safe_kind)},
        ]
        if approval_state:
            facts.append(
                {"name": "State", "value": esc(state_value or "")}
            )
        if event in {"ApprovalDecided", "ApprovalDecisionRecorded"}:
            if choice_value:
                facts.append({"name": "Choice", "value": esc(choice_value)})
            if actor_value:
                facts.append(
                    {
                        "name": (
                            "Recorded by"
                            if event == "ApprovalDecisionRecorded"
                            else "Decided by"
                        ),
                        "value": esc(actor_value),
                    }
                )
        if required_int > 1 or event == "ApprovalDecisionRecorded":
            facts.append(
                {"name": "Approvals required", "value": str(required_int)}
            )
            facts.append(
                {
                    "name": "Progress",
                    "value": f"{decision_count_int}/{required_int}",
                }
            )
        if expires_value:
            facts.append({"name": "Expires", "value": esc(expires_value)})
        section: dict[str, Any] = {
            "activityTitle": title,
            "facts": facts[:12],
            "text": text,
        }
        payload = {
            "@type": "MessageCard",
            "@context": "http://schema.org/extensions",
            "summary": title[:120],
            "themeColor": "D93F0B",
            "title": title,
            "sections": [section],
        }
        if deep_link:
            payload["potentialAction"] = [
                {
                    "@type": "OpenUri",
                    "name": "Open approval",
                    "targets": [{"os": "default", "uri": deep_link}],
                }
            ]
        return payload

    if config.format == "feishu":
        text = _plain_text(
            event=event,
            title=title,
            task_id=task,
            approval_id=approval,
            project_id=project,
            kind=safe_kind,
            creator=creator_value,
            phase=phase_value,
            goal_version=goal_value,
            choice=choice_value,
            actor=actor_value,
            expires_at=expires_value,
            approval_state=state_value,
            deep_link=deep_link,
            required_approvals=required_int,
            decision_count=decision_count_int,
        )
        return {"msg_type": "text", "content": {"text": text}}

    if config.format == "dingtalk":
        esc = _escape_markdown
        text = _plain_text(
            event=event,
            title=title,
            task_id=task,
            approval_id=approval,
            project_id=project,
            kind=safe_kind,
            creator=creator_value,
            phase=phase_value,
            goal_version=goal_value,
            choice=choice_value,
            actor=actor_value,
            expires_at=expires_value,
            approval_state=state_value,
            deep_link=deep_link,
            required_approvals=required_int,
            decision_count=decision_count_int,
            escape=esc,
        )
        if deep_link:
            text = _bounded_text(text + f"\n[Open approval]({deep_link})")
        return {
            "msgtype": "markdown",
            "markdown": {"title": title[:100], "text": text},
        }

    raise NotificationConfigError("unsupported notification format")


def build_payload(
    config: NotifierConfig,
    *,
    event: str,
    delivery_id: str,
    outbox_id: int,
    occurred_at: str,
    task_id: Any,
    approval_id: Any,
    project_id: Any = None,
    creator: Any = None,
    phase: Any = None,
    goal_version: Any = None,
    kind: Any = None,
    choice: Any = None,
    actor: Any = None,
    expires_at: Any = None,
    approval_state: Any = None,
    required_approvals: int = 1,
    decision_count: int = 0,
    approvals_remaining: int | None = None,
    decision_id: Any = None,
) -> dict[str, Any]:
    """Build a bounded webhook payload for one approval event."""
    return _render_event(
        config,
        event=event,
        delivery_id=delivery_id,
        outbox_id=outbox_id,
        occurred_at=occurred_at,
        task_id=task_id,
        approval_id=approval_id,
        project_id=project_id,
        creator=creator,
        phase=phase,
        goal_version=goal_version,
        kind=kind,
        choice=choice,
        actor=actor,
        expires_at=expires_at,
        approval_state=approval_state,
        required_approvals=required_approvals,
        decision_count=decision_count,
        approvals_remaining=approvals_remaining,
        decision_id=decision_id,
    )
