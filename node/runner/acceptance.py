"""Assertion loading and acceptance-catalog helpers for the node runner."""

from __future__ import annotations

import json
from typing import Any

from node.acceptance_mapping import load_mapped_assertions, parent_id
from node.core.application.verifier import AssertionSpec, load_assertion_pack


def goal_material_refs(goal: dict[str, Any] | None) -> list[str]:
    """Material snapshot ids persisted in the task Goal sourceRefs."""
    result: list[str] = []
    for item in (goal or {}).get("sourceRefs") or []:
        ref = item.get("ref") if isinstance(item, dict) else item
        if (
            isinstance(ref, str)
            and ref.startswith("material:")
            and ref not in result
        ):
            result.append(ref)
    return result


def _assertion_summary(spec: AssertionSpec) -> str:
    """One human-readable line for a deterministic assertion spec."""
    kind = str(getattr(spec, "kind", "") or "")
    path = getattr(spec, "path", None)
    expected = getattr(spec, "expected", None)

    def clip(value: Any, limit: int = 110) -> str:
        text = str(value)
        return text if len(text) <= limit else text[: limit - 1] + "…"

    if kind == "file_contains" and path:
        return f"{path} contains {clip(json.dumps(str(expected), ensure_ascii=False))}"
    if kind == "file_not_contains" and path:
        return f"{path} does not contain {clip(json.dumps(str(expected), ensure_ascii=False))}"
    if kind == "file_exists" and path:
        return f"{path} exists"
    if kind == "file_absent" and path:
        return f"{path} is absent"
    if kind == "file_sha256" and path:
        return f"{path} matches SHA-256 {clip(expected, 24)}"
    if kind == "file_not_modified" and path:
        return f"{path} is unchanged"
    if kind == "path_scope":
        return f"changed paths stay inside {clip(expected)}"
    if kind == "no_path_changes":
        return f"protected paths unchanged: {clip(expected)}"
    if kind == "manifest_digest":
        return f"manifest digest equals {clip(expected, 24)}"
    if kind == "workspace_rev":
        return f"workspace revision equals {clip(expected)}"
    if kind == "json_equals" and path:
        return f"{path} matches JSON selector {clip(expected)}"
    if kind in {"tests_pass", "tests_fixed", "tests_preserve"}:
        suite = (getattr(spec, "parameters", None) or {}).get("suite", "?")
        count = len(expected) if isinstance(expected, list) else 0
        phrase = {
            "tests_pass": "pass",
            "tests_fixed": "fail on W0 and pass on W1",
            "tests_preserve": "pass on W0 and W1",
        }[kind]
        return f"suite {clip(suite, 40)}: {count} test case(s) {phrase}"
    if kind == "material_citations" and path:
        return f"{path} cites every task material reference"
    if kind == "markdown_sections" and path:
        return f"{path} has required Markdown sections {clip(expected)}"
    return f"{kind or 'assertion'} {path or ''}".strip()


def acceptance_catalog_for_specs(specs: list[AssertionSpec]) -> list[dict[str, Any]]:
    """Group specs by explicit parent or legacy ACxx prefix for the simple-mode check cards.

    The catalog is descriptive metadata only; it never changes which
    assertionIds are evaluated (E2 still requires exact acceptance refs).
    """
    groups: dict[str, dict[str, Any]] = {}
    for spec in specs or []:
        assertion_id = str(getattr(spec, "assertion_id", "") or "").strip()
        if not assertion_id:
            continue
        acceptance_id = parent_id(spec) or assertion_id.split("-", 1)[0].strip().upper()
        if not acceptance_id:
            continue
        summary = _assertion_summary(spec)
        entry = groups.get(acceptance_id)
        if entry is None:
            groups[acceptance_id] = {
                "acceptanceId": acceptance_id,
                "summary": summary,
                "assertionCount": 1,
                "paths": set(),
            }
            entry = groups[acceptance_id]
        else:
            entry["assertionCount"] += 1
        path = getattr(spec, "path", None)
        if isinstance(path, str) and path:
            entry["paths"].add(path[:240])
        kind = str(getattr(spec, "kind", "") or "")
        expected = getattr(spec, "expected", None)
        if kind in {"path_scope", "no_path_changes"} and isinstance(expected, list):
            for item in expected:
                if isinstance(item, str) and item:
                    entry["paths"].add(item[:240])
        if kind in {"tests_pass", "tests_fixed", "tests_preserve"}:
            parameters = getattr(spec, "parameters", None) or {}
            scopes = parameters.get("scopePaths")
            if isinstance(scopes, list):
                for item in scopes:
                    if isinstance(item, str) and item:
                        entry["paths"].add(item[:240])
    out: list[dict[str, Any]] = []
    for acceptance_id in sorted(groups):
        entry = groups[acceptance_id]
        summary = entry["summary"]
        if entry["assertionCount"] > 1:
            summary = f"{summary} (+{entry['assertionCount'] - 1} more check"
            summary += "s)" if entry["assertionCount"] > 2 else ")"
        item: dict[str, Any] = {
            "acceptanceId": acceptance_id,
            "summary": summary[:240],
            "assertionCount": entry["assertionCount"],
        }
        if entry["paths"]:
            item["paths"] = sorted(entry["paths"])[:16]
        out.append(item)
        if len(out) >= 32:
            break
    return out


def _load_assertions(paths: list[str], mapping: str | None = None) -> list[AssertionSpec]:
    if mapping is not None:
        return load_mapped_assertions(paths, mapping)
    specs: list[AssertionSpec] = []
    for path in paths:
        specs.extend(load_assertion_pack(path))
    return specs
