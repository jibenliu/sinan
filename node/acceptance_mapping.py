"""Explicit, case-sensitive ownership for imported deterministic assertions."""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from node import assertion_pack
from node.core.application.verifier import AssertionSpec, DeterministicVerifier


_ID = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,63}")


@dataclass(frozen=True, kw_only=True)
class MappedAssertionSpec(AssertionSpec):
    """Local selection metadata. Inherit the legacy verifier's wire format."""

    acceptance_id: str


def parent_id(spec: AssertionSpec) -> str | None:
    return spec.acceptance_id if isinstance(spec, MappedAssertionSpec) else None


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{field}: invalid acceptance/v1 ID {value!r}")
    return value


def _read_document(path: str | Path) -> Any:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ValueError(f"{path}: {error}") from error
    document, error = assertion_pack._parse_json_text(text)
    if error:
        raise ValueError(f"{path}: {error['message']}")
    # JSON exponents can overflow to infinity without invoking parse_constant.
    try:
        json.dumps(document, allow_nan=False)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{path}: {error}") from error
    return document


def _load_owners(mapping_path: str | Path) -> dict[str, str]:
    mapping = _read_document(mapping_path)
    if not isinstance(mapping, dict) or not 1 <= len(mapping) <= 32:
        raise ValueError(f"{mapping_path}: expected 1–32 parent IDs with check arrays")
    owners: dict[str, str] = {}
    for parent, checks in mapping.items():
        _identifier(parent, f"{mapping_path}: parent")
        if not isinstance(checks, list) or not 1 <= len(checks) <= 16:
            raise ValueError(f"{mapping_path}: {parent} requires 1–16 check IDs")
        for index, value in enumerate(checks):
            field = f"{mapping_path}: {parent}[{index}]"
            check = _identifier(value, field)
            if check in owners:
                raise ValueError(f"{field}: {check} already assigned to {owners[check]}")
            if len(owners) >= 128:
                raise ValueError(f"{field}: {check} exceeds the 128-check limit")
            owners[check] = parent
    return owners


def load_mapped_assertions(
    paths: Sequence[str | Path],
    mapping_path: str | Path,
    *,
    required_refs: Collection[str] | None = None,
) -> list[AssertionSpec]:
    """Validate the entire import before optionally selecting required parents.

    The mapping is a JSON object of parent ID to an array of exact assertion IDs.
    Pack metadata and ID prefixes never participate in ownership.
    """
    owners = _load_owners(mapping_path)
    seen: dict[str, str] = {}
    mapped: list[AssertionSpec] = []
    for path in paths:
        # Validate and normalize the very same snapshot, even for mutable files.
        document = _read_document(path)
        result = assertion_pack._validate_document(str(path), document)
        if result.errors:
            raise ValueError("\n".join(map(assertion_pack._human_issue, result.errors)))
        for spec in DeterministicVerifier._normalize(document["assertions"]):
            check = _identifier(spec.assertion_id, f"{path}: assertionId")
            if check in seen:
                raise ValueError(f"{path}: duplicate assertionId {check} in {seen[check]}")
            seen[check] = str(path)
            if check in owners:
                mapped.append(MappedAssertionSpec(**vars(spec), acceptance_id=owners[check]))

    errors = []
    if unassigned := seen.keys() - owners.keys():
        errors.append("unassigned checks: " + ", ".join(sorted(unassigned)))
    if unknown := owners.keys() - seen.keys():
        errors.append("unknown checks: " + ", ".join(sorted(unknown)))
    if errors:
        raise ValueError(f"{mapping_path}: " + "; ".join(errors))
    if required_refs is None:
        return mapped
    return select_mapped_assertions(mapped, required_refs)


def select_mapped_assertions(
    specs: Sequence[AssertionSpec], required_refs: Collection[str]
) -> list[AssertionSpec]:
    """Select all checks for each required parent in the original pack order."""
    if (
        not isinstance(required_refs, Collection)
        or isinstance(required_refs, (str, bytes, Mapping))
        or not required_refs
    ):
        raise ValueError("acceptanceRefs must be a non-empty collection of parent IDs")
    required: set[str] = set()
    for index, ref in enumerate(required_refs):
        _identifier(ref, f"acceptanceRefs[{index}]")
        if ref in required:
            raise ValueError(f"acceptanceRefs[{index}]: duplicate required parent {ref}")
        required.add(ref)

    selected = []
    found = set()
    for spec in specs:
        parent = parent_id(spec)
        if parent is None:
            raise ValueError(f"unassigned check: {spec.assertion_id}")
        if parent in required:
            selected.append(spec)
            found.add(parent)
    if missing := required - found:
        raise ValueError("acceptanceRefs: missing required parents: " + ", ".join(sorted(missing)))
    return selected
