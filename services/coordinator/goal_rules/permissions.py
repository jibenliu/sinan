"""Scan explicit grants, prohibitions, exceptions and agent permissions."""

from __future__ import annotations

import re
from typing import Any

from .common import _Segment, _clip
from .paths import (
    extract_categories,
    extract_paths,
    is_broad_path,
    is_unsafe_path,
    looks_like_path,
)
from .patterns import (
    _AGENT_READONLY_RE,
    _AGENT_WRITE_ALLOW_RE,
    _AGENT_WRITE_DENY_RE,
    _ALLOW_VERB_CN_RE,
    _ALLOW_VERB_EN_RE,
    _BARE_ALLOW_VERB_CN_RE,
    _BARE_ALLOW_VERB_EN_RE,
    _CATEGORY_PATTERNS,
    _DENY_VERB_CN_RE,
    _DENY_VERB_EN_RE,
    _EXAMPLE_CUE_RE,
    _EXCEPTION_CUE_RE,
    _KEEP_UNCHANGED_CN_RE,
    _KEEP_UNCHANGED_EN_RE,
    _QUERY_READONLY_RE,
    _QUERY_WRITEBACK_ALLOW_RE,
    _QUERY_WRITEBACK_DENY_RE,
    _SENSITIVE_OBJECT_TERMS,
)
from .permission_items import extract_permission_items
from .state import Compilation
from .text import _clean_label, _inside_spans, _quote_span


def scan_dedicated(state: Compilation) -> None:
    for seg in state.segments:
        if seg.question:
            if looks_permission_like(seg.text):
                state._has_permission_like_text = True
                state._block("question_requirement")
                state._question(
                    "The requirement segment is a question rather than a "
                    "confirmed boundary; clarify the intended contract before "
                    "freezing the goal.",
                    "QUESTION_NOT_CONTRACT",
                    anchor=seg.start,
                    priority=15,
                )
                state._warning(
                    "QUESTION_NOT_CONTRACT: question segments are not converted "
                    "into permission candidates."
                )
            continue
        example_positions = [
            match.start()
            for match in _EXAMPLE_CUE_RE.finditer(seg.text)
        ]
        for label, regex, span_kind in (
            ("query_wb_allow", _QUERY_WRITEBACK_ALLOW_RE, "query_writeback_allow"),
            ("query_deny", _QUERY_WRITEBACK_DENY_RE, "query_writeback_deny"),
            ("agent_deny", _AGENT_WRITE_DENY_RE, "agent_write_deny"),
            ("agent_ro", _AGENT_READONLY_RE, "agent_readonly"),
            ("query_ro", _QUERY_READONLY_RE, "query_readonly"),
            ("agent_allow", _AGENT_WRITE_ALLOW_RE, "agent_write_allow"),
        ):
            for match in regex.finditer(seg.text):
                if _inside_spans(seg.start + match.start(), state.citation_spans):
                    record_ignored_permission(
                        state,
                        seg,
                        match.start(),
                        match.end(),
                        allow=span_kind == "agent_write_allow",
                        reason="citation",
                    )
                    continue
                if any(
                    cue < match.start()
                    for cue in example_positions
                ):
                    record_ignored_permission(
                        state,
                        seg,
                        match.start(),
                        match.end(),
                        allow=span_kind == "agent_write_allow",
                        reason="example",
                    )
                    continue
                absolute = (seg.start + match.start(), seg.start + match.end())
                item = (seg, match)
                if span_kind == "query_writeback_deny":
                    state._query_writeback_deny.append(item)
                elif span_kind == "query_writeback_allow":
                    state._query_writeback_allow.append(item)
                elif span_kind == "agent_write_deny":
                    state._agent_write_deny.append(item)
                elif span_kind == "agent_readonly":
                    state._agent_readonly.append(item)
                elif span_kind == "query_readonly":
                    state._query_readonly.append(item)
                elif span_kind == "agent_write_allow":
                    state._agent_write_allow.append(item)
                state._dedicated_spans.append(absolute)


def record_ignored_permission(
    state: Compilation,
    seg: _Segment,
    start: int,
    end: int,
    *,
    allow: bool,
    reason: str,
) -> None:
    state._has_permission_like_text = True
    excerpt = _clip(seg.text[start:end], 100)
    if reason == "citation":
        state._question(
            "Permission-like text inside a quotation was ignored; restate the "
            "actual boundary outside the quotation.",
            "CITED_PERMISSION_IGNORED",
            anchor=seg.start + start,
            priority=25,
        )
        state._warning(
            "CITED_PERMISSION_IGNORED: quoted permission-like text was not "
            "converted into a permission candidate."
        )
    else:
        state._question(
            "Permission-like text in an example/citation context was ignored; "
            "restate the actual boundary explicitly.",
            "EXAMPLE_PERMISSION_IGNORED",
            anchor=seg.start + start,
            priority=25,
        )
        state._warning(
            "EXAMPLE_PERMISSION_IGNORED: example/citation permission-like text "
            "was not converted into a permission candidate."
        )
    if not allow:
        state._cited_deny = True
        state._block("ignored_deny")


def looks_permission_like(text: str) -> bool:
    if re.search(
        r"允许|禁止|不得|不要|不能|只读|只修改|仅修改|修改|写入|删除|"
        r"\ballow|\bforbid|\bdo\s+not|must\s+not|read[- ]?only|\bwrite\b|\bmodify\b",
        text,
        re.IGNORECASE,
    ):
        return True
    return False


def scan_permissions(state: Compilation) -> None:
    for seg in state.segments:
        if seg.question:
            continue
        example_positions = [
            match.start()
            for match in _EXAMPLE_CUE_RE.finditer(seg.text)
        ]
        # Keep-unchanged patterns are conservative prohibitions.
        keep_matches: list[tuple[int, int, str]] = []
        for regex in (_KEEP_UNCHANGED_CN_RE, _KEEP_UNCHANGED_EN_RE):
            for match in regex.finditer(seg.text):
                chosen = None
                for group_index, group in enumerate(match.groups(), start=1):
                    if group is not None and group.strip():
                        chosen = (group, match.start(group_index), match.end(group_index))
                        break
                if chosen is None:
                    continue
                group, group_start, group_end = chosen
                if _inside_spans(seg.start + match.start(), state.citation_spans) or any(
                    cue < match.start() for cue in example_positions
                ):
                    record_ignored_permission(
                        state,
                        seg,
                        match.start(),
                        match.end(),
                        allow=False,
                        reason="citation",
                    )
                    continue
                label = _clean_label(group)
                if not label:
                    continue
                if not (
                    any(term in label.lower() for term in _SENSITIVE_OBJECT_TERMS)
                    or looks_like_path(label)
                    or any(
                        pattern.search(label)
                        for _, pattern, _ in _CATEGORY_PATTERNS
                    )
                ):
                    continue
                keep_matches.append((group_start, group_end, group))
        for start, end, raw_scope in keep_matches:
            scope_text = raw_scope.strip()
            if not scope_text:
                continue
            leading = len(raw_scope) - len(raw_scope.lstrip())
            abs_start = seg.start + start + leading
            state._permission_scan_spans.append((abs_start, abs_start + len(scope_text)))
            extract_permission_items(
                state,
                scope_text,
                abs_start,
                allow=False,
                verb_text="keep unchanged",
            )

        # Generic allow/deny verbs with scope extents.
        verbs: list[dict[str, Any]] = []
        deny_spans: list[tuple[int, int]] = []
        for regex in (_DENY_VERB_CN_RE, _DENY_VERB_EN_RE):
            for match in regex.finditer(seg.text):
                if overlaps_any(match.start(), match.end(), deny_spans):
                    continue
                deny_spans.append((match.start(), match.end()))
                verbs.append(
                    {
                        "start": match.start(),
                        "end": match.end(),
                        "allow": False,
                        "text": match.group(0),
                        "bare": False,
                    }
                )
        allow_spans: list[tuple[int, int]] = []
        for regex in (_ALLOW_VERB_CN_RE, _ALLOW_VERB_EN_RE):
            for match in regex.finditer(seg.text):
                if overlaps_any(match.start(), match.end(), deny_spans):
                    continue
                if overlaps_any(match.start(), match.end(), allow_spans):
                    continue
                allow_spans.append((match.start(), match.end()))
                verbs.append(
                    {
                        "start": match.start(),
                        "end": match.end(),
                        "allow": True,
                        "text": match.group(0),
                        "bare": False,
                    }
                )
        # Bare write/create allowances only count when followed by a path
        # or semantic category; they never create unmapped ALLOW clauses.
        for regex in (_BARE_ALLOW_VERB_CN_RE, _BARE_ALLOW_VERB_EN_RE):
            for match in regex.finditer(seg.text):
                if overlaps_any(match.start(), match.end(), deny_spans) or overlaps_any(
                    match.start(), match.end(), allow_spans
                ):
                    continue
                previous = seg.text[match.start() - 1] if match.start() > 0 else " "
                if previous.isalnum() or (
                    "\u4e00" <= previous <= "\u9fff"
                ):
                    continue
                window = seg.text[match.end() :]
                window_paths = extract_paths(state, window, 0)
                window_categories = extract_categories(state, window, 0, [])
                if not window_paths and not window_categories:
                    continue
                verbs.append(
                    {
                        "start": match.start(),
                        "end": match.end(),
                        "allow": True,
                        "text": match.group(0),
                        "bare": True,
                    }
                )
        verbs.sort(key=lambda item: (item["start"], item["allow"]))
        dedicated_boundaries: list[int] = []
        for source_list in (
            state._query_writeback_deny,
            state._query_writeback_allow,
            state._agent_write_deny,
            state._agent_readonly,
            state._agent_write_allow,
        ):
            for boundary_seg, boundary_match in source_list:
                if boundary_seg.start == seg.start:
                    dedicated_boundaries.append(boundary_match.start())
        for index, verb in enumerate(verbs):
            scope_end = (
                verbs[index + 1]["start"]
                if index + 1 < len(verbs)
                else len(seg.text)
            )
            for boundary in dedicated_boundaries:
                if verb["end"] <= boundary < scope_end:
                    scope_end = boundary
            state._permission_scan_spans.append(
                (seg.start + verb["start"], seg.start + scope_end)
            )
            if _inside_spans(seg.start + verb["start"], state.citation_spans):
                record_ignored_permission(
                    state,
                    seg,
                    verb["start"],
                    verb["end"],
                    allow=verb["allow"],
                    reason="citation",
                )
                continue
            if any(cue < verb["start"] for cue in example_positions):
                record_ignored_permission(
                    state,
                    seg,
                    verb["start"],
                    verb["end"],
                    allow=verb["allow"],
                    reason="example",
                )
                continue
            if not verb["allow"] and overlaps_any(
                seg.start + verb["start"],
                seg.start + verb["end"],
                state._dedicated_spans,
            ):
                # Dedicated query/agent writeback rules cover this phrase.
                continue
            if verb["allow"] and overlaps_any(
                seg.start + verb["start"],
                seg.start + verb["end"],
                state._dedicated_spans,
            ):
                continue
            scope_start = verb["end"]
            scope = seg.text[scope_start:scope_end]
            leading = len(scope) - len(scope.lstrip())
            scope_clean = scope.strip()
            if not scope_clean:
                continue
            abs_scope_start = seg.start + scope_start + leading
            # Dedicated query read-only/agent clauses can live inside an
            # allow scope, but must not be treated as objects themselves.
            if verb["allow"] and verb["bare"]:
                paths = extract_paths(state, scope_clean, abs_scope_start)
                categories = extract_categories(
                    state,
                    scope_clean,
                    abs_scope_start,
                    [
                        (start - abs_scope_start, end - abs_scope_start)
                        for _, start, end, _ in paths
                    ],
                )
                if not paths and not categories:
                    continue
            prefix_clause = re.split(
                r"[，,；;。!！?？\n]",
                seg.text[: verb["start"]],
            )[-1]
            agent_mentioned = bool(
                re.search(
                    r"\bagent\b|智能体|代理",
                    scope_clean + " " + prefix_clause,
                    re.IGNORECASE,
                )
            )
            if verb["allow"] and agent_mentioned:
                if state._agent_readonly or state._agent_write_deny:
                    state._block("agent_allow_conflict")
                    state._question(
                        "The requirement both declares the agent read-only/forbids "
                        "agent writes and allows an agent write; confirm which is "
                        "intended.",
                        "CONFLICTING_AGENT_WRITE",
                        anchor=abs_scope_start,
                        priority=15,
                    )
                    state._warning(
                        "CONFLICTING_AGENT_WRITE: agent write allowance was not "
                        "converted into an ALLOW candidate."
                    )
                    continue
                # Explicit agent write allowance.
                cleaned_scope = re.sub(
                    r"^\s*(?:the\s+)?(?:agent|智能体|代理)\s*",
                    "",
                    scope_clean,
                    flags=re.IGNORECASE,
                )
                extract_agent_allow(
                    state,
                    cleaned_scope,
                    abs_scope_start,
                    seg,
                    verb,
                )
                continue
            if not verb["allow"] and agent_mentioned:
                if state._agent_write_deny:
                    continue
                # Handled by generic extraction with agent subject below.
                cleaned_scope = re.sub(
                    r"^\s*(?:the\s+)?(?:agent|智能体|代理)\s*",
                    "",
                    scope_clean,
                    flags=re.IGNORECASE,
                )
                if cleaned_scope != scope_clean or verb["text"]:
                    extract_agent_deny(
                        state,
                        cleaned_scope,
                        abs_scope_start,
                        seg,
                        verb,
                    )
                continue
            extract_permission_items(
                state,
                scope_clean,
                abs_scope_start,
                allow=verb["allow"],
                verb_text=verb["text"],
            )


def overlaps_any(
    start: int,
    end: int,
    spans: list[tuple[int, int]],
) -> bool:
    return any(start < span_end and span_start < end for span_start, span_end in spans)


def extract_agent_allow(
    state: Compilation,
    scope: str,
    scope_start: int,
    seg: _Segment,
    verb: dict[str, Any],
) -> None:
    if not scope:
        return
    if _EXCEPTION_CUE_RE.search(scope):
        state._block("exception_scope")
        state._question(
            "A permission clause contains an exception/unless qualifier; "
            "restate explicit allow/deny paths without exceptions.",
            "EXCEPTION_UNSUPPORTED",
            anchor=scope_start,
        )
        return
    paths = extract_paths(state, scope, scope_start)
    categories = extract_categories(
        state,
        scope,
        scope_start,
        [(s - scope_start, e - scope_start) for _, s, e, _ in paths],
    )
    for normalized, start, end, raw in paths:
        quote, qs, qe = _quote_span(state.requirement, start, end)
        if is_broad_path(normalized) or is_unsafe_path(normalized):
            state._block("unbounded_allow")
            state._question(
                f"Agent write target “{_clip(raw, 80)}” is unbounded or unsafe; "
                "bind it to workspace-relative paths.",
                "UNBOUNDED_ALLOW",
                anchor=start,
            )
            continue
        state._register_object(
            allow=True,
            object_key=f"path:{normalized}",
            kind="ALLOW",
            statement=(
                f"Allow AGENT writes only to path:{normalized} (explicitly "
                "allowed by the requirement)."
            ),
            subject="AGENT",
            object_ref=f"path:{normalized}",
            conditions=[],
            quote=quote,
            start=qs,
            end=qe,
            confidence="HIGH",
            rationale="explicit agent write allowance",
        )
    for object_ref, start, end, matched in categories:
        quote, qs, qe = _quote_span(state.requirement, start, end)
        state._register_object(
            allow=True,
            object_key=object_ref,
            kind="ALLOW",
            statement=(
                f"Allow AGENT writes only to {object_ref} ({_clip(matched, 80)})."
            ),
            subject="AGENT",
            object_ref=object_ref,
            conditions=[],
            quote=quote,
            start=qs,
            end=qe,
            confidence="HIGH",
            rationale="explicit agent semantic area allowance",
        )


def extract_agent_deny(
    state: Compilation,
    scope: str,
    scope_start: int,
    seg: _Segment,
    verb: dict[str, Any],
) -> None:
    if not scope:
        return
    paths = extract_paths(state, scope, scope_start)
    categories = extract_categories(
        state,
        scope,
        scope_start,
        [(s - scope_start, e - scope_start) for _, s, e, _ in paths],
    )
    for normalized, start, end, raw in paths:
        if is_broad_path(normalized) or is_unsafe_path(normalized):
            state._block("unbounded_deny")
            state._question(
                f"Agent deny target “{_clip(raw, 80)}” must be a finite "
                "workspace-relative path.",
                "UNBOUNDED_OBJECT",
                anchor=start,
            )
            continue
        quote, qs, qe = _quote_span(state.requirement, start, end)
        state._register_object(
            allow=False,
            object_key=f"path:{normalized}",
            kind="DENY",
            statement=(
                f"The agent must not write path:{normalized} (explicitly "
                "forbidden by the requirement)."
            ),
            subject="AGENT",
            object_ref=f"path:{normalized}",
            conditions=[],
            quote=quote,
            start=qs,
            end=qe,
            confidence="HIGH",
            rationale="explicit agent write prohibition",
        )
    for object_ref, start, end, matched in categories:
        quote, qs, qe = _quote_span(state.requirement, start, end)
        state._register_object(
            allow=False,
            object_key=object_ref,
            kind="DENY",
            statement=(
                f"The agent must not write {object_ref} ({_clip(matched, 80)})."
            ),
            subject="AGENT",
            object_ref=object_ref,
            conditions=[],
            quote=quote,
            start=qs,
            end=qe,
            confidence="HIGH",
            rationale="explicit agent semantic area prohibition",
        )
