"""State owned by a single compilation, including candidate provenance."""

from __future__ import annotations

import re
from typing import Any

from .common import (
    MAX_QUESTION_CHARS,
    MAX_RATIONALE_CHARS,
    MAX_STATEMENT_CHARS,
    MAX_WARNING_CHARS,
    _Segment,
    _clip,
)
from .text import _citation_spans, _split_segments


class Compilation:
    def __init__(
        self,
        requirement: str,
        *,
        base_goal: dict[str, Any] | None,
        acceptance_refs: list[str] | None,
        source_refs: list[str] | None,
        actor: str | None,
    ) -> None:
        self.requirement = requirement
        self.base_goal = base_goal
        self.input_acceptance_refs = acceptance_refs or []
        self.input_source_refs = source_refs or []
        self.actor = actor
        self.segments = _split_segments(requirement)
        self.citation_spans = _citation_spans(requirement)
        self._clauses: list[dict[str, Any]] = []
        self._questions: list[dict[str, Any]] = []
        self._warnings: list[str] = []
        self._blocking = False
        self._blocking_reasons: list[str] = []
        self._counter = 0
        self._query_readonly: list[tuple[_Segment, re.Match[str]]] = []
        self._query_writeback_deny: list[tuple[_Segment, re.Match[str]]] = []
        self._query_writeback_allow: list[tuple[_Segment, re.Match[str]]] = []
        self._agent_readonly: list[tuple[_Segment, re.Match[str]]] = []
        self._agent_write_deny: list[tuple[_Segment, re.Match[str]]] = []
        self._agent_write_allow: list[tuple[_Segment, re.Match[str]]] = []
        self._dedicated_spans: list[tuple[int, int]] = []
        self._permission_scan_spans: list[tuple[int, int]] = []
        self._allow_objects: dict[str, dict[str, Any]] = {}
        self._deny_objects: dict[str, dict[str, Any]] = {}
        self._query_readonly_keys: list[str] = []
        self._agent_readonly_keys: list[str] = []
        self._write_allow_keys: list[str] = []
        self._cited_allow = False
        self._cited_deny = False
        self._has_permission_like_text = False
        self._query_writeback_allow_conflict = False

    # ------------------------------------------------------------------ utils

    def _next_temp(self) -> str:
        self._counter += 1
        return f"tmp-{self._counter}"

    def _warning(self, message: str) -> None:
        message = _clip(message, MAX_WARNING_CHARS)
        if message not in self._warnings:
            self._warnings.append(message)

    def _block(self, reason: str) -> None:
        self._blocking = True
        if reason not in self._blocking_reasons:
            self._blocking_reasons.append(reason)

    def _question(
        self,
        question: str,
        reason: str,
        *,
        related_keys: list[str] | None = None,
        anchor: int | None = None,
        priority: int = 50,
    ) -> None:
        question = _clip(question, MAX_QUESTION_CHARS)
        related = list(related_keys or [])
        for existing in self._questions:
            if existing["reason"] == reason and existing["question"] == question:
                for key in related:
                    if key not in existing["relatedKeys"]:
                        existing["relatedKeys"].append(key)
                existing["anchor"] = min(
                    existing["anchor"],
                    anchor if anchor is not None else existing["anchor"],
                )
                return
        self._questions.append(
            {
                "question": question,
                "reason": reason,
                "relatedKeys": related,
                "anchor": anchor if anchor is not None else 0,
                "priority": priority,
                "order": len(self._questions),
            }
        )

    def _clause(
        self,
        *,
        kind: str,
        polarity: str,
        subject: str,
        statement: str,
        object_ref: str | None,
        conditions: list[str],
        source_kind: str,
        quote: str,
        start: int,
        end: int,
        derived_from_keys: list[str] | None = None,
        confidence: str,
        rationale: str,
        group: int = 0,
        priority: int = 50,
    ) -> str:
        key = self._next_temp()
        statement = _clip(statement, MAX_STATEMENT_CHARS)
        rationale = _clip(rationale, MAX_RATIONALE_CHARS)
        self._clauses.append(
            {
                "key": key,
                "kind": kind,
                "polarity": polarity,
                "subject": subject,
                "statement": statement,
                "objectRef": object_ref,
                "conditions": [_clip(item, 120) for item in conditions][:4],
                "sourceKind": source_kind,
                "quote": quote,
                "start": start,
                "end": end,
                "derivedFromKeys": list(derived_from_keys or []),
                "confidence": confidence,
                "rationale": rationale,
                "group": group,
                "priority": priority,
                "order": len(self._clauses),
            }
        )
        return key

    def _register_object(
        self,
        *,
        allow: bool,
        object_key: str,
        kind: str,
        statement: str,
        subject: str,
        object_ref: str | None,
        conditions: list[str],
        quote: str,
        start: int,
        end: int,
        confidence: str,
        rationale: str,
        allow_key: str | None = None,
    ) -> str:
        key = self._clause(
            kind=kind,
            polarity="ALLOW" if allow else "DENY",
            subject=subject,
            statement=statement,
            object_ref=object_ref,
            conditions=conditions,
            source_kind="EXPLICIT",
            quote=quote,
            start=start,
            end=end,
            confidence=confidence,
            rationale=rationale,
            group=0,
            priority=20,
        )
        bucket = self._allow_objects if allow else self._deny_objects
        bucket[object_key] = {
            "key": key,
            "objectRef": object_ref,
            "start": start,
            "quote": quote,
            "allow": allow,
        }
        if allow and subject in {"DEVELOPMENT", "AGENT"}:
            self._write_allow_keys.append(key)
        return key
