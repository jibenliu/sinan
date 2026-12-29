"""Form the suggested goal only from eligible candidate clauses."""

from __future__ import annotations

import copy
from typing import Any

from .common import CompileValidationError, MAX_REF_ITEMS, _clip
from .state import Compilation
from .validation import _validate_goal_value


def acceptance_refs_inferred(
    state: Compilation,
    ac_refs: list[tuple[str, int, int, str]],
) -> list[str]:
    ordered: list[str] = []
    for ref in state.input_acceptance_refs:
        if ref not in ordered:
            ordered.append(ref)
    if state.base_goal:
        for ref in state.base_goal["acceptanceRefs"]:
            if ref not in ordered:
                ordered.append(ref)
    for ref, _, _, _ in ac_refs:
        if ref not in ordered:
            ordered.append(ref)
    return ordered[:MAX_REF_ITEMS]


def source_refs_inferred(state: Compilation) -> list[dict[str, Any]]:
    ordered: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(ref: Any) -> None:
        if isinstance(ref, str):
            normalized = {"ref": ref}
        elif isinstance(ref, dict):
            normalized = {"ref": ref["ref"]}
            if "locator" in ref:
                normalized["locator"] = ref["locator"]
        else:
            return
        key = (normalized["ref"], normalized.get("locator", ""))
        if key in seen:
            return
        seen.add(key)
        ordered.append(normalized)

    for ref in state.input_source_refs:
        add(ref)
    if state.base_goal:
        for ref in state.base_goal["sourceRefs"]:
            add(ref)
    add({"ref": "requirement", "locator": f"chars:0-{len(state.requirement)}"})
    return ordered[:MAX_REF_ITEMS]


def build_suggested_goal(
    state: Compilation,
    clauses: list[dict[str, Any]],
    ac_refs: list[tuple[str, int, int, str]],
) -> dict[str, Any] | None:
    if not clauses:
        return None
    if state._blocking and any(
        clause["kind"] in {"ALLOW", "DENY"} for clause in clauses
    ):
        state._warning(
            "SUGGESTED_GOAL_OMITTED: unresolved permission questions must be "
            "confirmed before loading a draft."
        )
    acceptance_refs = acceptance_refs_inferred(state, ac_refs)
    if not acceptance_refs:
        state._warning(
            "NO_ACCEPTANCE_REFS: suggestedGoal omitted because no acceptance "
            "refs were provided or inferred from AC\\d+ patterns."
        )
        return None
    if state._blocking:
        return None

    allow_entries: list[dict[str, Any]] = []
    deny_entries: list[dict[str, Any]] = []
    seen_allow: set[tuple[str, str, str, str]] = set()
    seen_deny: set[tuple[str, str, str, str]] = set()
    used_ids: set[str] = set()
    id_counter = 0

    def next_clause_id() -> str:
        nonlocal id_counter
        while True:
            id_counter += 1
            candidate = f"C-{id_counter}"
            if candidate not in used_ids:
                return candidate

    def add_goal_clause(
        *,
        allow: bool,
        subject: str,
        object_ref: str,
        action: str,
        phase: str,
        conditions: list[str],
        exceptions: list[str],
        source_ref: str,
        clause_id: str | None = None,
    ) -> None:
        polarity = "ALLOW" if allow else "DENY"
        dedupe_key = (subject, polarity, object_ref, action)
        bucket_seen = seen_allow if allow else seen_deny
        if dedupe_key in bucket_seen:
            return
        bucket_seen.add(dedupe_key)
        cid = clause_id or next_clause_id()
        while cid in used_ids and not clause_id:
            cid = next_clause_id()
        used_ids.add(cid)
        entry: dict[str, Any] = {
            "clauseId": cid,
            "sourceRef": source_ref,
            "subject": subject,
            "polarity": polarity,
            "objectRef": object_ref,
            "action": action,
            "phase": phase,
            "conditions": list(conditions),
            "exceptions": list(exceptions),
        }
        if state.actor:
            entry["confirmedBy"] = state.actor
        (allow_entries if allow else deny_entries).append(entry)

    # Base clauses are preserved first (a draft must not silently drop the
    # user's existing boundaries).
    if state.base_goal:
        for clause in state.base_goal["allow"]:
            entry = copy.deepcopy(clause)
            if state.actor:
                entry["confirmedBy"] = state.actor
            used_ids.add(entry["clauseId"])
            seen_allow.add(
                (
                    entry["subject"],
                    entry["polarity"],
                    entry["objectRef"],
                    entry["action"],
                )
            )
            allow_entries.append(entry)
        for clause in state.base_goal["deny"]:
            entry = copy.deepcopy(clause)
            if state.actor:
                entry["confirmedBy"] = state.actor
            used_ids.add(entry["clauseId"])
            seen_deny.add(
                (
                    entry["subject"],
                    entry["polarity"],
                    entry["objectRef"],
                    entry["action"],
                )
            )
            deny_entries.append(entry)

    for clause in clauses:
        candidate_id = clause["candidateId"]
        source = clause["source"]
        source_ref = f"requirement#chars:{source['start']}-{source['end']}"
        kind = clause["kind"]
        polarity = clause["polarity"]
        subject = clause["subject"]
        object_ref = clause["objectRef"]
        if kind == "ALLOW" and polarity == "ALLOW":
            if subject not in {"DEVELOPMENT", "RUNTIME", "AGENT", "USER"}:
                continue
            mapped_object = object_ref
            if mapped_object is None:
                continue
            if subject == "DEVELOPMENT" and mapped_object.startswith("path:"):
                add_goal_clause(
                    allow=True,
                    subject="DEVELOPMENT",
                    object_ref=mapped_object,
                    action="write",
                    phase="IMPLEMENT",
                    conditions=[
                        "only inside the isolated workspace",
                        "protected files must remain unchanged",
                    ],
                    exceptions=[],
                    source_ref=source_ref,
                    clause_id=candidate_id,
                )
            elif subject == "AGENT" and mapped_object.startswith("path:"):
                add_goal_clause(
                    allow=True,
                    subject="AGENT",
                    object_ref=mapped_object,
                    action="write",
                    phase="IMPLEMENT",
                    conditions=["only inside the isolated workspace"],
                    exceptions=[],
                    source_ref=source_ref,
                    clause_id=candidate_id,
                )
        elif kind == "DENY" and polarity == "DENY":
            if subject == "DEVELOPMENT" and object_ref and object_ref.startswith("path:"):
                add_goal_clause(
                    allow=False,
                    subject="DEVELOPMENT",
                    object_ref=object_ref,
                    action="write",
                    phase="IMPLEMENT",
                    conditions=[],
                    exceptions=[],
                    source_ref=source_ref,
                    clause_id=candidate_id,
                )
            elif subject == "QUERY":
                add_goal_clause(
                    allow=False,
                    subject="RUNTIME",
                    object_ref="datastore:business-rows",
                    action="write",
                    phase="RUNTIME",
                    conditions=[
                        "no query writeback; queries must not write back business data or sorting fields"
                    ],
                    exceptions=[],
                    source_ref=source_ref,
                )
            elif subject == "AGENT":
                mapped_agent_object = (
                    object_ref
                    if object_ref and object_ref.startswith("path:")
                    else "path:*"
                )
                add_goal_clause(
                    allow=False,
                    subject="AGENT",
                    object_ref=mapped_agent_object,
                    action="write",
                    phase="IMPLEMENT",
                    conditions=[
                        "agent read-only for the whole task; no writes are permitted"
                    ],
                    exceptions=[],
                    source_ref=source_ref,
                    clause_id=(
                        candidate_id
                        if object_ref and object_ref.startswith("path:")
                        else None
                    ),
                )
            elif object_ref and object_ref.startswith("path:"):
                add_goal_clause(
                    allow=False,
                    subject=(
                        subject
                        if subject in {"DEVELOPMENT", "RUNTIME", "AGENT", "USER"}
                        else "DEVELOPMENT"
                    ),
                    object_ref=object_ref,
                    action="write",
                    phase="IMPLEMENT",
                    conditions=[],
                    exceptions=[],
                    source_ref=source_ref,
                )

    if not allow_entries and not deny_entries:
        state._warning(
            "NO_PERMISSION_CLAUSES: no bindable ALLOW/DENY permission candidates "
            "were extracted; suggestedGoal omitted."
        )
        return None

    goal: dict[str, Any] = {
        "instructionRef": state.requirement,
        "allow": allow_entries,
        "deny": deny_entries,
        "acceptanceRefs": acceptance_refs,
        "sourceRefs": source_refs_inferred(state),
    }
    if state.base_goal and "sopRef" in state.base_goal:
        goal["sopRef"] = state.base_goal["sopRef"]
    try:
        _validate_goal_value(goal, label="suggestedGoal", allow_digest=False)
    except CompileValidationError as error:
        state._warning(
            f"SUGGESTED_GOAL_INVALID: suggestedGoal omitted ({_clip(str(error), 120)})."
        )
        return None
    return goal
