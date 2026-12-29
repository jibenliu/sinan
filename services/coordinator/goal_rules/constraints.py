"""Resolve conflicts and assign stable candidate identifiers."""

from __future__ import annotations

from typing import Any

from .common import MAX_CLAUSES, MAX_QUESTIONS, MAX_WARNINGS, _clip
from .state import Compilation
from .text import _quote_span


def add_implied_clauses(state: Compilation) -> None:
    write_allow_entries = [
        obj
        for obj in state._allow_objects.values()
        if obj["allow"]
    ]
    if write_allow_entries:
        write_allow_entries.sort(key=lambda item: item["start"])
        derived = [obj["key"] for obj in write_allow_entries]
        parent = write_allow_entries[0]
        p_quote, p_start, p_end = _quote_span(
            state.requirement,
            parent["start"],
            parent["start"] + len(parent["quote"]),
        )
        state._clause(
            kind="REQUIREMENT",
            polarity="REQUIRE",
            subject="DEVELOPMENT",
            statement=(
                "Write allowances are limited to the isolated workspace; writes "
                "outside the isolated workspace are not authorized."
            ),
            object_ref=None,
            conditions=["only inside the isolated workspace"],
            source_kind="IMPLIED",
            quote=p_quote,
            start=p_start,
            end=p_end,
            derived_from_keys=derived,
            confidence="HIGH",
            rationale="implied by explicit write ALLOW clause(s)",
            group=1,
            priority=10,
        )
        state._clause(
            kind="REQUIREMENT",
            polarity="REQUIRE",
            subject="DEVELOPMENT",
            statement=(
                "Protected files must remain unchanged; no ALLOW clause authorizes "
                "modifying protected paths."
            ),
            object_ref=None,
            conditions=["protected files must remain unchanged"],
            source_kind="IMPLIED",
            quote=p_quote,
            start=p_start,
            end=p_end,
            derived_from_keys=derived,
            confidence="HIGH",
            rationale="implied by explicit write ALLOW clause(s)",
            group=1,
            priority=20,
        )
    if state._query_readonly_keys:
        parent_seg, parent_match = state._query_readonly[0]
        quote, qs, qe = _quote_span(
            state.requirement,
            parent_seg.start + parent_match.start(),
            parent_seg.start + parent_match.end(),
        )
        state._clause(
            kind="DENY",
            polarity="DENY",
            subject="QUERY",
            statement=(
                "No query writeback: query paths must not mutate datastore/business "
                "rows or sorting fields."
            ),
            object_ref=None,
            conditions=["no query writeback"],
            source_kind="IMPLIED",
            quote=quote,
            start=qs,
            end=qe,
            derived_from_keys=list(state._query_readonly_keys),
            confidence="HIGH",
            rationale="implied by read-only query requirement",
            group=1,
            priority=30,
        )
    if state._agent_readonly_keys:
        parent_seg, parent_match = state._agent_readonly[0]
        quote, qs, qe = _quote_span(
            state.requirement,
            parent_seg.start + parent_match.start(),
            parent_seg.start + parent_match.end(),
        )
        state._clause(
            kind="DENY",
            polarity="DENY",
            subject="AGENT",
            statement=(
                "Agent writes are denied for the whole task: the agent must not "
                "write files, modify state, or perform mutating actions."
            ),
            object_ref=None,
            conditions=["agent read-only"],
            source_kind="IMPLIED",
            quote=quote,
            start=qs,
            end=qe,
            derived_from_keys=list(state._agent_readonly_keys),
            confidence="HIGH",
            rationale="implied by agent read-only requirement",
            group=1,
            priority=40,
        )


def detect_conflicts(state: Compilation) -> None:
    common = sorted(set(state._allow_objects) & set(state._deny_objects))
    for object_key in common:
        allow = state._allow_objects[object_key]
        deny = state._deny_objects[object_key]
        label = deny["objectRef"] or (
            object_key.removeprefix("unmapped:")
            if object_key.startswith("unmapped:")
            else object_key
        )
        anchor = min(allow["start"], deny["start"])
        state._block("conflicting_allow_deny")
        state._question(
            f"“{_clip(label, 80)}” is both allowed and denied; confirm the final "
            "boundary (DENY should win or one clause must be removed).",
            "CONFLICTING_ALLOW_DENY",
            related_keys=[allow["key"], deny["key"]],
            anchor=anchor,
            priority=10,
        )
        state._warning(
            f"CONFLICTING_ALLOW_DENY: allow and deny clauses target “"
            f"{_clip(label, 80)}”."
        )


def detect_base_conflicts(state: Compilation) -> None:
    if not state.base_goal:
        return
    base_allow = {
        clause["objectRef"]
        for clause in state.base_goal["allow"]
        if clause["polarity"] == "ALLOW"
    }
    base_deny = {
        clause["objectRef"]
        for clause in state.base_goal["deny"]
        if clause["polarity"] == "DENY"
    }
    new_allow = {
        obj["objectRef"]
        for obj in state._allow_objects.values()
        if obj["objectRef"]
    }
    new_deny = {
        obj["objectRef"]
        for obj in state._deny_objects.values()
        if obj["objectRef"]
    }
    conflicts = sorted(
        (base_allow & new_deny) | (base_deny & new_allow) | (base_allow & base_deny)
    )
    for object_ref in conflicts:
        state._block("base_conflict")
        state._question(
            f"Base goal and/or new clauses conflict for “{_clip(object_ref, 80)}”; "
            "confirm the intended allow/deny boundary before loading a draft.",
            "CONFLICTING_ALLOW_DENY",
            anchor=0,
            priority=11,
        )
        state._warning(
            f"CONFLICTING_ALLOW_DENY: base/new clauses disagree on "
            f"“{_clip(object_ref, 80)}”."
        )


def finalize_clauses(state: Compilation) -> list[dict[str, Any]]:
    drafts = sorted(
        state._clauses,
        key=lambda item: (
            item["group"],
            item["priority"] if item["group"] else 0,
            item["start"],
            item["order"],
        ),
    )
    # Explicit clauses are ordered by span, then priority for ties.
    explicit = sorted(
        [item for item in drafts if item["group"] == 0],
        key=lambda item: (item["start"], item["priority"], item["order"]),
    )
    implied = sorted(
        [item for item in drafts if item["group"] == 1],
        key=lambda item: (item["priority"], item["order"]),
    )
    ordered = explicit + implied
    if len(ordered) > MAX_CLAUSES:
        state._warning(
            f"CLAUSE_CAP: candidate list was capped at {MAX_CLAUSES} clauses."
        )
        ordered = ordered[:MAX_CLAUSES]
    id_by_key: dict[str, str] = {}
    for index, draft in enumerate(ordered, start=1):
        id_by_key[draft["key"]] = f"cand-{index}"
    state._id_by_key = id_by_key
    result: list[dict[str, Any]] = []
    for draft in ordered:
        derived = [
            id_by_key[key]
            for key in draft["derivedFromKeys"]
            if key in id_by_key
        ]
        result.append(
            {
                "candidateId": id_by_key[draft["key"]],
                "kind": draft["kind"],
                "polarity": draft["polarity"],
                "subject": draft["subject"],
                "statement": draft["statement"],
                "objectRef": draft["objectRef"],
                "conditions": list(draft["conditions"]),
                "source": {
                    "kind": draft["sourceKind"],
                    "quote": draft["quote"],
                    "start": draft["start"],
                    "end": draft["end"],
                    "derivedFrom": derived,
                },
                "confidence": draft["confidence"],
                "requiresConfirmation": True,
                "rationale": draft["rationale"],
            }
        )
    return result


def finalize_questions(
    state: Compilation,
    clauses: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    id_by_key = getattr(state, "_id_by_key", {})
    kept_ids = {clause["candidateId"] for clause in clauses}
    ordered = sorted(
        state._questions,
        key=lambda item: (item["anchor"], item["priority"], item["order"]),
    )
    if len(ordered) > MAX_QUESTIONS:
        state._warning(
            f"QUESTION_CAP: unresolved question list was capped at {MAX_QUESTIONS}."
        )
        ordered = ordered[:MAX_QUESTIONS]
    result: list[dict[str, Any]] = []
    for index, item in enumerate(ordered, start=1):
        related = [
            id_by_key[key]
            for key in item["relatedKeys"]
            if key in id_by_key and id_by_key[key] in kept_ids
        ]
        result.append(
            {
                "questionId": f"q-{index}",
                "question": item["question"],
                "reason": item["reason"],
                "relatedCandidateIds": related,
            }
        )
    return result


def finalize_warnings(state: Compilation) -> list[str]:
    warnings: list[str] = []
    for item in state._warnings:
        if item not in warnings:
            warnings.append(item)
    return warnings[:MAX_WARNINGS]
