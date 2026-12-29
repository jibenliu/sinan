"""Resolve explicit permission objects within one matched scope."""

from __future__ import annotations

import re

from .common import _clip
from .paths import (
    extract_categories,
    extract_paths,
    is_broad_path,
    is_unsafe_path,
    split_items,
)
from .patterns import _BROAD_ITEM_CUES, _BROAD_OBJECT_RE, _EXCEPTION_CUE_RE, _STOP_ITEMS
from .state import Compilation
from .text import _clean_label, _quote_span


def extract_permission_items(
    state: Compilation,
    scope: str,
    scope_start: int,
    *,
    allow: bool,
    verb_text: str,
) -> None:
    if not scope:
        return
    # Query-writeback allowance is never compiled into an ALLOW.
    query_writeback = bool(
        re.search(
            r"查询回填|回填|write-?back|write\s+back",
            scope + " " + verb_text,
            re.IGNORECASE,
        )
    )
    if allow and query_writeback:
        state._query_writeback_allow_conflict = True
        state._block("query_writeback_allow")
        state._question(
            "The requirement appears to allow query writeback, which conflicts "
            "with read-only query semantics; restate whether query writeback is "
            "forbidden or limited to an explicit non-query path.",
            "CONFLICTING_QUERY_WRITEBACK",
            anchor=scope_start,
        )
        state._warning(
            "CONFLICTING_QUERY_WRITEBACK: a query writeback allowance was not "
            "converted into an ALLOW candidate."
        )
        return
    if _EXCEPTION_CUE_RE.search(scope):
        state._block("exception_scope")
        state._question(
            "A permission clause contains an exception/unless qualifier; "
            "restate explicit allow/deny paths without exceptions before "
            "freezing the goal.",
            "EXCEPTION_UNSUPPORTED",
            anchor=scope_start,
        )
        state._warning(
            "EXCEPTION_UNSUPPORTED: permission clause with an exception was "
            "not converted into an ALLOW/DENY candidate."
        )
        state._clause(
            kind="REQUIREMENT",
            polarity="UNKNOWN",
            subject="UNKNOWN",
            statement=(
                "A permission clause with an exception/unless qualifier "
                "cannot be compiled conservatively; explicit allow/deny "
                "paths are required."
            ),
            object_ref=None,
            conditions=["explicit paths without exceptions required"],
            source_kind="EXPLICIT",
            quote=_quote_span(state.requirement, scope_start, scope_start + len(scope))[0],
            start=_quote_span(state.requirement, scope_start, scope_start + len(scope))[1],
            end=_quote_span(state.requirement, scope_start, scope_start + len(scope))[2],
            confidence="LOW",
            rationale="EXCEPTION_UNSUPPORTED",
            priority=10,
        )
        return

    raw_paths = extract_paths(state, scope, scope_start)
    path_spans = [
        (start - scope_start, end - scope_start)
        for _, start, end, _ in raw_paths
    ]
    categories = extract_categories(state, scope, scope_start, path_spans)

    added = False
    for normalized, start, end, raw in raw_paths:
        quote, q_start, q_end = _quote_span(state.requirement, start, end)
        if is_broad_path(normalized):
            state._block("unbounded_allow" if allow else "unbounded_deny")
            state._question(
                f"The {('allowed' if allow else 'denied')} object “{_clip(raw, 80)}” "
                "is unbounded and cannot be bound to finite paths; list concrete "
                "files or directories.",
                "UNBOUNDED_ALLOW" if allow else "UNBOUNDED_OBJECT",
                anchor=start,
            )
            state._warning(
                f"{'UNBOUNDED_ALLOW' if allow else 'UNBOUNDED_OBJECT'}: "
                f"unbounded object “{_clip(raw, 80)}” was not converted into a "
                "path permission."
            )
            if allow:
                state._clause(
                    kind="REQUIREMENT",
                    polarity="UNKNOWN",
                    subject="UNKNOWN",
                    statement=(
                        f"An unbounded write allowance was requested "
                        f"({_clip(raw, 80)}); it cannot be represented as a "
                        "finite path permission and no ALLOW candidate was generated."
                    ),
                    object_ref=None,
                    conditions=["finite path binding required"],
                    source_kind="EXPLICIT",
                    quote=quote,
                    start=q_start,
                    end=q_end,
                    confidence="LOW",
                    rationale="UNBOUNDED_ALLOW",
                    priority=10,
                )
            else:
                state._register_object(
                    allow=False,
                    object_key=f"unbounded:{normalized}",
                    kind="DENY",
                    statement=(
                        f"Do not modify the unbounded object "
                        f"“{_clip(raw, 80)}”; bind it to concrete paths before "
                        "a goal can be formed."
                    ),
                    subject="DEVELOPMENT",
                    object_ref=None,
                    conditions=[],
                    quote=quote,
                    start=q_start,
                    end=q_end,
                    confidence="MEDIUM",
                    rationale="UNBOUNDED_OBJECT",
                )
            added = True
            continue
        if is_unsafe_path(normalized):
            state._block("unsafe_path")
            state._question(
                f"Path “{_clip(raw, 80)}” is absolute or contains parent traversal; "
                "it cannot be bound to the isolated workspace. Use a workspace-relative "
                "path.",
                "UNSAFE_PATH",
                anchor=start,
            )
            state._warning(
                f"UNSAFE_PATH: path “{_clip(raw, 80)}” was not converted into an "
                "ALLOW/DENY permission."
            )
            state._clause(
                kind="REQUIREMENT",
                polarity="UNKNOWN",
                subject="UNKNOWN",
                statement=(
                    f"Path “{_clip(raw, 80)}” is outside the workspace-relative "
                    "binding model; no permission was generated for it."
                ),
                object_ref=None,
                conditions=["workspace-relative path required"],
                source_kind="EXPLICIT",
                quote=quote,
                start=q_start,
                end=q_end,
                confidence="LOW",
                rationale="UNSAFE_PATH",
                priority=10,
            )
            added = True
            continue
        object_ref = f"path:{normalized}"
        if allow:
            state._register_object(
                allow=True,
                object_key=object_ref,
                kind="ALLOW",
                statement=(
                    f"Allow DEVELOPMENT writes only to {object_ref} "
                    f"(explicitly allowed by the requirement)."
                ),
                subject="DEVELOPMENT",
                object_ref=object_ref,
                conditions=[],
                quote=quote,
                start=q_start,
                end=q_end,
                confidence="HIGH",
                rationale="explicit path-level write allowance",
            )
        else:
            state._register_object(
                allow=False,
                object_key=object_ref,
                kind="DENY",
                statement=(
                    f"Do not modify {object_ref} (explicitly forbidden by the "
                    "requirement)."
                ),
                subject="DEVELOPMENT",
                object_ref=object_ref,
                conditions=[],
                quote=quote,
                start=q_start,
                end=q_end,
                confidence="HIGH",
                rationale="explicit path-level write prohibition",
            )
        added = True

    for object_ref, start, end, matched in categories:
        if allow and object_ref == "path:query" and state._query_writeback_allow_conflict:
            continue
        quote, q_start, q_end = _quote_span(state.requirement, start, end)
        if allow:
            state._register_object(
                allow=True,
                object_key=object_ref,
                kind="ALLOW",
                statement=(
                    f"Allow DEVELOPMENT writes only to {object_ref} "
                    f"({_clip(matched, 80)}; explicit semantic area)."
                ),
                subject="DEVELOPMENT",
                object_ref=object_ref,
                conditions=[],
                quote=quote,
                start=q_start,
                end=q_end,
                confidence="HIGH",
                rationale="explicit semantic area allowance; bind to concrete files before execution",
            )
        else:
            state._register_object(
                allow=False,
                object_key=object_ref,
                kind="DENY",
                statement=(
                    f"Do not modify {object_ref} ({_clip(matched, 80)}; explicit "
                    "semantic area)."
                ),
                subject="DEVELOPMENT",
                object_ref=object_ref,
                conditions=[],
                quote=quote,
                start=q_start,
                end=q_end,
                confidence="HIGH",
                rationale="explicit semantic area prohibition",
            )
        added = True

    if added:
        return

    # No path/category: treat the scope as a list of named objects.
    items = split_items(state, scope, scope_start)
    if not items:
        items = [(scope.strip(), scope_start, scope_start + len(scope.strip()))]
    for raw_item, start, end in items:
        label = _clean_label(raw_item)
        if not label:
            continue
        lowered = label.lower()
        if any(
            dedicated in lowered
            for dedicated in (
                "agent",
                "智能体",
                "代理",
                "只读查询",
                "查询回填",
                "read-only query",
                "writeback",
                "write back",
            )
        ):
            continue
        if lowered in _STOP_ITEMS or not label:
            continue
        if _BROAD_OBJECT_RE.match(label) or any(
            cue in lowered for cue in _BROAD_ITEM_CUES
        ):
            state._block("unbounded_allow" if allow else "unbounded_deny")
            state._question(
                f"The {('allowed' if allow else 'denied')} object “{_clip(label, 80)}” "
                "is unbounded and must be bound to concrete files or directories.",
                "UNBOUNDED_ALLOW" if allow else "UNBOUNDED_OBJECT",
                anchor=start,
            )
            state._warning(
                f"{'UNBOUNDED_ALLOW' if allow else 'UNBOUNDED_OBJECT'}: "
                f"unbounded object “{_clip(label, 80)}” was not converted into a "
                "path permission."
            )
            quote, q_start, q_end = _quote_span(state.requirement, start, end)
            if allow:
                state._clause(
                    kind="REQUIREMENT",
                    polarity="UNKNOWN",
                    subject="UNKNOWN",
                    statement=(
                        f"An unbounded write allowance was requested "
                        f"({_clip(label, 80)}); no ALLOW candidate was generated."
                    ),
                    object_ref=None,
                    conditions=["finite path binding required"],
                    source_kind="EXPLICIT",
                    quote=quote,
                    start=q_start,
                    end=q_end,
                    confidence="LOW",
                    rationale="UNBOUNDED_ALLOW",
                    priority=10,
                )
            else:
                state._register_object(
                    allow=False,
                    object_key=f"unbounded:{label}",
                    kind="DENY",
                    statement=(
                        f"Do not modify the unbounded object “{_clip(label, 80)}”; "
                        "bind it to concrete paths before a goal can be formed."
                    ),
                    subject="DEVELOPMENT",
                    object_ref=None,
                    conditions=[],
                    quote=quote,
                    start=q_start,
                    end=q_end,
                    confidence="MEDIUM",
                    rationale="UNBOUNDED_OBJECT",
                )
            continue
        quote, q_start, q_end = _quote_span(state.requirement, start, end)
        if allow:
            key = state._register_object(
                allow=True,
                object_key=f"unmapped:{label}",
                kind="ALLOW",
                statement=(
                    f"Allow DEVELOPMENT writes to “{_clip(label, 80)}” only after "
                    "it is mapped to file-level paths; no path permission is granted yet."
                ),
                subject="DEVELOPMENT",
                object_ref=None,
                conditions=["bind to file-level paths"],
                quote=quote,
                start=q_start,
                end=q_end,
                confidence="LOW",
                rationale="explicit allowance for an unmapped object",
            )
            state._question(
                f"Object “{_clip(label, 80)}” is not mapped to a file-level path; "
                "specify the concrete file(s)/directory before freezing the goal.",
                "UNMAPPED_OBJECT",
                related_keys=[key],
                anchor=start,
                priority=20,
            )
            state._warning(
                f"UNMAPPED_OBJECT: allowed object “{_clip(label, 80)}” requires "
                "file-level binding before it can become a path permission."
            )
        else:
            key = state._register_object(
                allow=False,
                object_key=f"unmapped:{label}",
                kind="DENY",
                statement=(
                    f"Do not modify “{_clip(label, 80)}”; bind this object to "
                    "file-level paths before execution."
                ),
                subject="DEVELOPMENT",
                object_ref=None,
                conditions=[],
                quote=quote,
                start=q_start,
                end=q_end,
                confidence="MEDIUM",
                rationale="explicit prohibition for an unmapped object",
            )
            state._question(
                f"Denied object “{_clip(label, 80)}” is not mapped to file-level "
                "paths; specify the concrete file(s)/directory so the prohibition "
                "can be enforced.",
                "UNMAPPED_OBJECT",
                related_keys=[key],
                anchor=start,
                priority=20,
            )
            state._warning(
                f"UNMAPPED_OBJECT: denied object “{_clip(label, 80)}” requires "
                "file-level binding before the prohibition can be enforced."
            )
            state._block("unmapped_deny")
