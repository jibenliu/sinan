"""Apply the rule phases in order and assemble the reviewable response."""

from __future__ import annotations

from typing import Any

from .common import COMPILER_VERSION, POLICY, _clip, _digest
from .constraints import (
    add_implied_clauses,
    detect_base_conflicts,
    detect_conflicts,
    finalize_clauses,
    finalize_questions,
    finalize_warnings,
)
from .draft import build_suggested_goal
from .paths import extract_categories, extract_paths, is_broad_path, is_unsafe_path
from .permissions import scan_dedicated, scan_permissions
from .requirements import (
    scan_ac_refs,
    scan_ambiguous_readonly,
    scan_read_and_requirements,
)
from .state import Compilation
from .text import _quote_span


def build_candidates(state: Compilation) -> dict[str, Any]:
    scan_dedicated(state)
    scan_permissions(state)

    # Dedicated query / agent / keep requirements.
    for seg, match in state._query_readonly:
        quote, qs, qe = _quote_span(
            state.requirement,
            seg.start + match.start(),
            seg.start + match.end(),
        )
        key = state._clause(
            kind="REQUIREMENT",
            polarity="REQUIRE",
            subject="QUERY",
            statement=(
                "只读查询 (read-only query) is required: query endpoints may "
                "read/project existing data but must not write back business data "
                "or sorting fields."
            ),
            object_ref=None,
            conditions=["read-only query runtime behavior"],
            source_kind="EXPLICIT",
            quote=quote,
            start=qs,
            end=qe,
            confidence="HIGH",
            rationale="query read-only requirement constrains runtime query behavior",
            priority=5,
        )
        state._query_readonly_keys.append(key)
    for seg, match in state._query_writeback_deny:
        quote, qs, qe = _quote_span(
            state.requirement,
            seg.start + match.start(),
            seg.start + match.end(),
        )
        state._register_object(
            allow=False,
            object_key="query:writeback",
            kind="DENY",
            statement=(
                "Query writeback is explicitly forbidden: query endpoints must not "
                "write back business data or sorting fields."
            ),
            subject="QUERY",
            object_ref=None,
            conditions=[],
            quote=quote,
            start=qs,
            end=qe,
            confidence="HIGH",
            rationale="explicit query writeback prohibition",
        )
    for seg, match in state._query_writeback_allow:
        if state._query_readonly or state._query_writeback_deny:
            state._block("query_writeback_allow")
            state._question(
                "The requirement appears to allow query writeback, which "
                "conflicts with read-only query semantics; confirm whether query "
                "writeback is forbidden or limited to an explicit non-query path.",
                "CONFLICTING_QUERY_WRITEBACK",
                anchor=seg.start + match.start(),
                priority=14,
            )
            state._warning(
                "CONFLICTING_QUERY_WRITEBACK: a query writeback allowance was not "
                "converted into an ALLOW candidate."
            )
        else:
            state._block("query_writeback_allow")
            quote, qs, qe = _quote_span(
                state.requirement,
                seg.start + match.start(),
                seg.start + match.end(),
            )
            state._clause(
                kind="REQUIREMENT",
                polarity="UNKNOWN",
                subject="UNKNOWN",
                statement=(
                    "An explicit query writeback allowance cannot be compiled "
                    "safely; restate an explicit non-query write path or forbid "
                    "query writeback."
                ),
                object_ref=None,
                conditions=["explicit query writeback boundary required"],
                source_kind="EXPLICIT",
                quote=quote,
                start=qs,
                end=qe,
                confidence="LOW",
                rationale="query writeback requires explicit confirmation",
                priority=12,
            )
            state._question(
                "The requirement appears to allow query writeback; clarify the "
                "exact write target or forbid query writeback.",
                "CONFLICTING_QUERY_WRITEBACK",
                anchor=seg.start + match.start(),
                priority=14,
            )
            state._warning(
                "CONFLICTING_QUERY_WRITEBACK: a query writeback allowance was not "
                "converted into an ALLOW candidate."
            )
    for seg, match in state._agent_readonly:
        quote, qs, qe = _quote_span(
            state.requirement,
            seg.start + match.start(),
            seg.start + match.end(),
        )
        key = state._clause(
            kind="REQUIREMENT",
            polarity="REQUIRE",
            subject="AGENT",
            statement=(
                "Agent 全程只读 (agent read-only) is required: the agent may only "
                "read; it must not write files, modify state, or perform mutating "
                "actions for the whole task."
            ),
            object_ref=None,
            conditions=["agent read-only for the whole task"],
            source_kind="EXPLICIT",
            quote=quote,
            start=qs,
            end=qe,
            confidence="HIGH",
            rationale="agent read-only requirement constrains agent actions",
            priority=6,
        )
        state._agent_readonly_keys.append(key)
    for seg, match in state._agent_write_deny:
        raw_rest = seg.text[match.end() :]
        leading = len(raw_rest) - len(raw_rest.lstrip())
        rest = raw_rest.strip().strip("，,。；; ")
        rest_start = seg.start + match.end() + leading
        paths = extract_paths(state, rest, rest_start)
        categories = extract_categories(
            state,
            rest,
            rest_start,
            [(s - rest_start, e - rest_start) for _, s, e, _ in paths],
        )
        if paths or categories:
            for normalized, start, end, raw in paths:
                quote, qs, qe = _quote_span(state.requirement, start, end)
                if is_broad_path(normalized) or is_unsafe_path(normalized):
                    state._block("unbounded_deny")
                    state._question(
                        f"Agent deny target “{_clip(raw, 80)}” must be a finite "
                        "workspace-relative path.",
                        "UNBOUNDED_OBJECT",
                        anchor=start,
                    )
                    continue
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
                        f"The agent must not write {object_ref} "
                        f"({_clip(matched, 80)})."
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
        else:
            quote, qs, qe = _quote_span(
                state.requirement,
                seg.start + match.start(),
                seg.start + match.end(),
            )
            state._register_object(
                allow=False,
                object_key="agent:write",
                kind="DENY",
                statement=(
                    "Agent writes are forbidden: the agent must not write, modify, "
                    "or delete files or state."
                ),
                subject="AGENT",
                object_ref=None,
                conditions=[],
                quote=quote,
                start=qs,
                end=qe,
                confidence="HIGH",
                rationale="explicit agent write prohibition",
            )
    for seg, match in state._agent_write_allow:
        if state._agent_readonly or state._agent_write_deny:
            state._block("agent_allow_conflict")
            state._question(
                "The requirement both declares the agent read-only/forbids agent "
                "writes and allows an agent write; confirm which is intended.",
                "CONFLICTING_AGENT_WRITE",
                anchor=seg.start + match.start(),
                priority=15,
            )
            state._warning(
                "CONFLICTING_AGENT_WRITE: agent write allowance was not converted "
                "into an ALLOW candidate."
            )
            continue
        raw_rest = seg.text[match.end() :]
        leading = len(raw_rest) - len(raw_rest.lstrip())
        rest = raw_rest.strip().strip("，,。；; ")
        rest_start = seg.start + match.end() + leading
        paths = extract_paths(state, rest, rest_start)
        categories = extract_categories(
            state,
            rest,
            rest_start,
            [(s - rest_start, e - rest_start) for _, s, e, _ in paths],
        )
        if paths or categories:
            for normalized, start, end, raw in paths:
                quote, qs, qe = _quote_span(state.requirement, start, end)
                if is_broad_path(normalized) or is_unsafe_path(normalized):
                    state._block("unbounded_allow")
                    state._question(
                        f"Agent write target “{_clip(raw, 80)}” is unbounded or "
                        "unsafe; bind it to workspace-relative paths.",
                        "UNBOUNDED_ALLOW",
                        anchor=start,
                    )
                    continue
                state._register_object(
                    allow=True,
                    object_key=f"path:{normalized}",
                    kind="ALLOW",
                    statement=(
                        f"Allow AGENT writes only to path:{normalized} "
                        "(explicitly allowed by the requirement)."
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
                        f"Allow AGENT writes only to {object_ref} "
                        f"({_clip(matched, 80)})."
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
        else:
            quote, qs, qe = _quote_span(
                state.requirement,
                seg.start + match.start(),
                seg.start + match.end(),
            )
            state._register_object(
                allow=True,
                object_key="agent:write",
                kind="ALLOW",
                statement=(
                    "The requirement explicitly allows an agent write; confirm the "
                    "agent scope and bind it to finite paths."
                ),
                subject="AGENT",
                object_ref=None,
                conditions=["bind agent write scope to finite paths"],
                quote=quote,
                start=qs,
                end=qe,
                confidence="LOW",
                rationale="explicit agent write allowance without path binding",
            )
            state._block("agent_allow_unbound")

    scan_read_and_requirements(state)

    # Acceptance refs.
    ac_refs = scan_ac_refs(state)
    for ref, start, end, quote in ac_refs:
        q, qs, qe = _quote_span(state.requirement, start, end)
        state._clause(
            kind="ACCEPTANCE_REF",
            polarity="REQUIRE",
            subject="UNKNOWN",
            statement=f"Acceptance criterion {ref} is referenced by the requirement.",
            object_ref=None,
            conditions=[],
            source_kind="EXPLICIT",
            quote=q,
            start=qs,
            end=qe,
            confidence="HIGH",
            rationale="AC reference inferred only from an explicit AC\\d+ pattern",
            priority=40,
        )

    # Bare read-only ambiguity.
    covered: list[tuple[int, int]] = []
    for seg, match in (
        state._query_readonly + state._agent_readonly
    ):
        covered.append((seg.start + match.start(), seg.start + match.end()))
    scan_ambiguous_readonly(state, covered)

    # Implied constraints.
    add_implied_clauses(state)

    # Conflicts between explicit allow/deny objects.
    detect_conflicts(state)

    # Base-goal conflict check (base clauses vs compiled clauses).
    detect_base_conflicts(state)

    # No clauses at all: abstain with manual contract question.
    if not state._clauses:
        state._question(
            "No deterministic clauses could be extracted from the requirement; "
            "manual contract required.",
            "NO_CLAUSE_MATCHED",
            anchor=0,
            priority=90,
        )
        state._warning(
            "COMPILER_ABSTAINED: no deterministic clauses were recognized; "
            "manual contract required."
        )

    # Finalize clauses (ordered, capped), ids and sources.
    clauses = finalize_clauses(state)
    questions = finalize_questions(state, clauses)
    suggested = build_suggested_goal(state, clauses, ac_refs)
    warnings = finalize_warnings(state)

    response: dict[str, Any] = {
        "schemaVersion": "1",
        "compilerVersion": COMPILER_VERSION,
        "inputDigest": _digest(
            {
                "requirement": state.requirement,
                "baseGoal": state.base_goal,
                "acceptanceRefs": state.input_acceptance_refs,
                "sourceRefs": state.input_source_refs,
            }
        ),
        "generatedAt": "",
        "policy": POLICY,
        "requiresConfirmation": True,
        "clauses": clauses,
        "unresolvedQuestions": questions,
        "warnings": warnings,
    }
    if suggested is not None:
        response["suggestedGoal"] = suggested
    return response
