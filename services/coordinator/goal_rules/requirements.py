"""Identify read-only, acceptance and unresolved requirements."""

from __future__ import annotations

import re

from .common import _clip
from .patterns import (
    _AC_RANGE_RE,
    _AC_TOKEN_RE,
    _BARE_SENSITIVE_WRITE_RE,
    _EVENT_AUDIT_RE,
    _EXAMPLE_CUE_RE,
    _NEGATIVE_TEST_CUES,
    _NEGATIVE_TEST_CUE_RE,
    _NEW_DELIVERABLE_RE,
    _OLD_TIME_RE,
    _READ_EXPLORATION_RE,
    _STOP_ITEMS,
)
from .state import Compilation
from .text import _clean_label, _inside_spans, _quote_span


def scan_read_and_requirements(state: Compilation) -> None:
    permission_spans = list(state._dedicated_spans)
    # Add generic permission verb spans from allow/deny objects to avoid
    # duplicating requirement candidates inside permission clauses.
    for obj in list(state._allow_objects.values()) + list(state._deny_objects.values()):
        permission_spans.append((obj["start"], obj["start"] + max(1, len(obj["quote"]))))
    for seg in state.segments:
        if seg.question:
            continue
        example_positions = [
            match.start() for match in _EXAMPLE_CUE_RE.finditer(seg.text)
        ]
        # Read-only exploration of unmapped objects (e.g. scheduler).
        for match in _READ_EXPLORATION_RE.finditer(seg.text):
            absolute = seg.start + match.start()
            if _inside_spans(absolute, state.citation_spans):
                continue
            if any(cue < match.start() for cue in example_positions):
                continue
            if re.search(
                r"(?:不要|禁止|不得|不能|不可|严禁)\s*$",
                seg.text[: match.start()],
            ):
                continue
            label = match.group(1)
            quote, qs, qe = _quote_span(
                state.requirement,
                seg.start + match.start(),
                seg.start + match.end(),
            )
            key = state._clause(
                kind="REQUIREMENT",
                polarity="REQUIRE",
                subject="DEVELOPMENT",
                statement=(
                    f"Read-only exploration of “{_clip(label, 80)}” is permitted "
                    "(for example to understand a sorting basis); it grants no write "
                    "permission and must be bound to file-level paths before acceptance."
                ),
                object_ref=None,
                conditions=["read-only inspection; no write permission"],
                source_kind="EXPLICIT",
                quote=quote,
                start=qs,
                end=qe,
                confidence="MEDIUM",
                rationale="read-only exploration of an unmapped object does not authorize writes",
                priority=30,
            )
            state._question(
                f"Map “{_clip(label, 80)}” to file-level path(s) for acceptance "
                "binding; reading it for understanding grants no write permission.",
                "UNMAPPED_OBJECT",
                related_keys=[key],
                anchor=absolute,
                priority=30,
            )
        # Event n / audit rev
        event_match = _EVENT_AUDIT_RE.search(seg.text)
        if event_match and not _inside_spans(
            seg.start + event_match.start(), state.citation_spans
        ):
            quote, qs, qe = _quote_span(state.requirement, seg.start, seg.end)
            key = state._clause(
                kind="REQUIREMENT",
                polarity="REQUIRE",
                subject="UNKNOWN",
                statement=(
                    "Event sequence n (事件 n) and audit revision (审计 rev) are "
                    "distinct tracks and must not be compared directly; each track "
                    "must be bound and verified separately."
                ),
                object_ref=None,
                conditions=["bind event and audit tracks separately"],
                source_kind="EXPLICIT",
                quote=quote,
                start=qs,
                end=qe,
                confidence="MEDIUM",
                rationale="requested separation of event sequence and audit revision tracks",
                priority=35,
            )
            state._question(
                "Map 事件 n and 审计 rev to their concrete event/audit tracks and "
                "verification before acceptance; do not compare them directly.",
                "UNMAPPED_OBJECT",
                related_keys=[key],
                anchor=seg.start + event_match.start(),
                priority=35,
            )
        # Negative tests / counterexamples
        categories: list[tuple[str, str]] = []
        for category, pattern in _NEGATIVE_TEST_CUES.items():
            if pattern.search(seg.text):
                categories.append((category, pattern.search(seg.text).group(0)))
        negative_cue = _NEGATIVE_TEST_CUE_RE.search(seg.text)
        if categories or negative_cue:
            labels = {
                "out_of_order": "out-of-order events (错序)",
                "cross_task": "cross-task mixing (跨任务)",
                "query_side_effect": "query side effects (查询副作用)",
                "fabricated_time": "fabricated timestamps (伪造时间)",
            }
            listed = [labels[category] for category, _ in categories]
            if not listed:
                listed = ["counterexample/negative cases (反例)"]
            quote, qs, qe = _quote_span(state.requirement, seg.start, seg.end)
            state._clause(
                kind="REQUIREMENT",
                polarity="REQUIRE",
                subject="UNKNOWN",
                statement=(
                    "Negative/acceptance tests must cover: " + ", ".join(listed) + "."
                ),
                object_ref=None,
                conditions=["negative test coverage"],
                source_kind="EXPLICIT",
                quote=quote,
                start=qs,
                end=qe,
                confidence="MEDIUM",
                rationale="negative test requirements are verification obligations, not permissions",
                priority=36,
            )
        # Old records lacking time display unknown
        old_time = _OLD_TIME_RE.search(seg.text)
        if old_time and not _inside_spans(
            seg.start + old_time.start(), state.citation_spans
        ):
            quote, qs, qe = _quote_span(state.requirement, seg.start, seg.end)
            state._clause(
                kind="REQUIREMENT",
                polarity="REQUIRE",
                subject="UNKNOWN",
                statement=(
                    "Records without a trustworthy time must display unknown (未知) "
                    "rather than a fabricated timestamp; preserve relative ordering "
                    "and original sequence."
                ),
                object_ref=None,
                conditions=["unknown time display; no fabricated timestamps"],
                source_kind="EXPLICIT",
                quote=quote,
                start=qs,
                end=qe,
                confidence="MEDIUM",
                rationale="explicit acceptance requirement for missing/legacy timestamps",
                priority=37,
            )
        # Deliverable requirements (new timeline/feature etc.)
        for match in _NEW_DELIVERABLE_RE.finditer(seg.text):
            absolute = seg.start + match.start()
            if _inside_spans(absolute, state.citation_spans):
                continue
            if any(cue < match.start() for cue in example_positions):
                continue
            if span_is_permission(state, absolute, seg.start + match.end()):
                continue
            label = _clean_label(match.group(1))
            if not label or label.lower() in _STOP_ITEMS:
                continue
            quote, qs, qe = _quote_span(
                state.requirement,
                seg.start + match.start(),
                seg.start + match.end(),
            )
            state._clause(
                kind="REQUIREMENT",
                polarity="REQUIRE",
                subject="UNKNOWN",
                statement=(
                    f"Deliver “{_clip(label, 80)}” as a requirement; any write "
                    "permission must come from explicit ALLOW clauses."
                ),
                object_ref=None,
                conditions=["deliverable requirement; no implicit write permission"],
                source_kind="EXPLICIT",
                quote=quote,
                start=qs,
                end=qe,
                confidence="MEDIUM",
                rationale="deliverable description is not a write allowance",
                priority=38,
            )
        # Bare sensitive write mentions (no allow/deny grammar): abstain.
        for match in _BARE_SENSITIVE_WRITE_RE.finditer(seg.text):
            absolute = seg.start + match.start()
            if _inside_spans(absolute, state.citation_spans):
                continue
            if any(cue < match.start() for cue in example_positions):
                continue
            if span_is_permission(state, absolute, seg.start + match.end()):
                continue
            label = match.group(1)
            quote, qs, qe = _quote_span(
                state.requirement,
                seg.start + match.start(),
                seg.start + match.end(),
            )
            key = state._clause(
                kind="REQUIREMENT",
                polarity="UNKNOWN",
                subject="UNKNOWN",
                statement=(
                    f"Write action on “{_clip(label, 80)}” was mentioned without an "
                    "explicit ALLOW/DENY boundary; no permission is granted."
                ),
                object_ref=None,
                conditions=["explicit permission boundary required"],
                source_kind="EXPLICIT",
                quote=quote,
                start=qs,
                end=qe,
                confidence="LOW",
                rationale="bare write mention is ambiguous and does not authorize writes",
                priority=12,
            )
            state._question(
                f"Write action on “{_clip(label, 80)}” has no explicit allow/deny "
                "scope and the object is not mapped to file-level paths; clarify the "
                "boundary.",
                "UNMAPPED_OBJECT",
                related_keys=[key],
                anchor=absolute,
                priority=18,
            )
            state._block("bare_sensitive_write")


def span_is_permission(state: Compilation, start: int, end: int) -> bool:
    for span_start, span_end in state._permission_scan_spans:
        if start < span_end and span_start < end:
            return True
    for obj in list(state._allow_objects.values()) + list(state._deny_objects.values()):
        quote = obj["quote"]
        if obj["start"] <= start < obj["start"] + len(quote):
            return True
    for span_start, span_end in state._dedicated_spans:
        if start < span_end and span_start < end:
            return True
    return False


def scan_ac_refs(state: Compilation) -> list[tuple[str, int, int, str]]:
    results: list[tuple[str, int, int, str]] = []
    seen: set[str] = set()
    consumed_ranges: list[tuple[int, int]] = []
    for match in _AC_RANGE_RE.finditer(state.requirement):
        low, high = int(match.group(1)), int(match.group(2))
        consumed_ranges.append((match.start(), match.end()))
        if low <= high and high - low <= 64:
            refs = [
                f"AC{index:0{len(match.group(1))}d}"
                for index in range(low, high + 1)
            ]
        else:
            refs = [match.group(0)]
        for ref in refs:
            if ref in seen:
                continue
            seen.add(ref)
            results.append(
                (ref, match.start(), match.end(), state.requirement[match.start() : match.end()])
            )
    for match in _AC_TOKEN_RE.finditer(state.requirement):
        if any(
            start <= match.start() < end for start, end in consumed_ranges
        ):
            continue
        ref = match.group(0)
        if ref in seen:
            continue
        seen.add(ref)
        results.append(
            (ref, match.start(), match.end(), ref)
        )
    results.sort(key=lambda item: (item[1], item[0]))
    return results


def scan_ambiguous_readonly(
    state: Compilation,
    covered_spans: list[tuple[int, int]],
) -> None:
    pattern = re.compile(r"只读|read[- ]?only", re.IGNORECASE)
    first: re.Match[str] | None = None
    for match in pattern.finditer(state.requirement):
        absolute = match.start()
        if any(
            start <= absolute < end for start, end in covered_spans
        ):
            continue
        if _inside_spans(absolute, state.citation_spans):
            continue
        if any(seg.start <= absolute < seg.end and seg.question for seg in state.segments):
            continue
        if any(
            seg.start <= absolute < seg.end
            and any(
                cue < absolute - seg.start
                for cue in (
                    m.start() for m in _EXAMPLE_CUE_RE.finditer(seg.text)
                )
            )
            for seg in state.segments
        ):
            continue
        first = match
        break
    if first is None:
        return
    state._has_permission_like_text = True
    quote, qs, qe = _quote_span(state.requirement, first.start(), first.end())
    key = state._clause(
        kind="REQUIREMENT",
        polarity="UNKNOWN",
        subject="UNKNOWN",
        statement=(
            "只读 (read-only) was requested but its scope is unclear; confirm "
            "whether this means query read-only (QUERY) or agent read-only (AGENT)."
        ),
        object_ref=None,
        conditions=["clarify read-only subject and scope"],
        source_kind="EXPLICIT",
        quote=quote,
        start=qs,
        end=qe,
        confidence="LOW",
        rationale="unqualified read-only declaration is ambiguous",
        priority=11,
    )
    state._question(
        "只读范围不明确：是“查询只读（QUERY）”还是“Agent 全程只读（AGENT）”？"
        "请明确只读的主体与作用范围。",
        "AMBIGUOUS_READ_ONLY_SCOPE",
        related_keys=[key],
        anchor=first.start(),
        priority=16,
    )
    state._warning(
        "AMBIGUOUS_READ_ONLY_SCOPE: bare read-only wording was abstained; qualify "
        "it as read-only query or agent read-only."
    )
    state._block("ambiguous_readonly")
