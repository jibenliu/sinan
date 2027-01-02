"""Assertion loading and acceptance-catalog helpers for the node runner."""

from __future__ import annotations

from dataclasses import asdict, replace
import json
from typing import Any

from node.acceptance_mapping import load_mapped_assertions, parent_id
from node.core.application.verifier import AssertionSpec, load_assertion_pack
from node.core.domain.code_starter import code_roots
from node.core.domain.requirement_plan import RequirementRun, build_plan, digest_of
from node.core.domain.requirement_topics import TOPICS
from node.test_runs import TestSuiteRunner


def suite_identity(runner, suite):
    # Preserve fifth-stage receipts for unchanged single modules.
    data = asdict(suite)
    for key in ("joint_suites", "read_sources", "module_dependencies"):
        if not data[key]:
            del data[key]
    if suite.joint_suites:
        data["related"] = [asdict(runner.suites[p.suite]) for p in suite.joint_suites]
    return data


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


def acceptance_catalog_for_specs(specs: list[AssertionSpec], test_runner: TestSuiteRunner | None = None) -> list[dict[str, Any]]:
    """Group specs by explicit parent or legacy ACxx prefix for the simple-mode check cards.

    The coordinator pins the members during creation. Public node listings
    expose the count and targets, while execution uses the original pack.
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
                "targets": [],
                "assertionIds": [],
            }
            entry = groups[acceptance_id]
        else:
            entry["assertionCount"] += 1
        paths: set[str] = set()
        path = getattr(spec, "path", None)
        if isinstance(path, str) and path:
            paths.add(path[:240])
        kind = str(getattr(spec, "kind", "") or "")
        expected = getattr(spec, "expected", None)
        if kind in {"path_scope", "no_path_changes"} and isinstance(expected, list):
            for item in expected:
                if isinstance(item, str) and item:
                    paths.add(item[:240])
        if kind in {"tests_pass", "tests_fixed", "tests_preserve"}:
            parameters = getattr(spec, "parameters", None) or {}
            scopes = parameters.get("scopePaths")
            if isinstance(scopes, list):
                for item in scopes:
                    if isinstance(item, str) and item:
                        paths.add(item[:240])
        entry["assertionIds"].append(assertion_id)
        entry["paths"].update(paths)
        if len(entry["targets"]) < 32:
            entry["targets"].append({"kind": kind, "paths": sorted(paths)[:16]})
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
            "assertionIds": entry["assertionIds"],
        }
        if len(entry["targets"]) == entry["assertionCount"]:
            item["targets"] = entry["targets"]
        if entry["paths"]:
            item["paths"] = sorted(entry["paths"])[:16]
        out.append(item)
        if len(out) >= 32:
            break
    code_entry = next(
        (
            item for item in out
            if item.get("acceptanceId") == "CODEUNIT"
        ),
        None,
    )
    code_specs = [
        spec for spec in (specs or [])
        if (
            parent_id(spec)
            or str(getattr(spec, "assertion_id", "") or "").split("-", 1)[0].strip().upper()
        ) == "CODEUNIT"
    ]
    if (test_runner and code_entry is not None and code_roots(out)
            and len(code_specs) == 3
            and set(code_entry["assertionIds"]) == {
                "CODEUNIT", "CODEUNIT-TESTS", "CODEUNIT-PROTECTED",
            }):
        spec = next(s for s in code_specs if s.kind == "tests_preserve")
        suite = test_runner.suites.get(spec.parameters.get("suite"))
        cases = spec.expected
        if (spec.assertion_id == "CODEUNIT-TESTS" and suite and suite.pinned_test_source_digest
                and isinstance(cases, list) and cases and all(isinstance(k, str) for k in cases)
                and len(set(cases)) == len(cases) and set(suite.case_topics).issubset(cases)):
            counts = {key: sum(key in row for row in suite.case_topics.values()) for key in TOPICS}
            code_entry["requirementChecks"] = {
                "version": "1", "caseCount": len(cases),
                "fingerprint": digest_of([
                    [s.to_dict() for s in code_specs],
                    suite_identity(test_runner, suite),
                ]),
                "topics": {k: v for k, v in counts.items() if v},
                **({"exampleFunction": suite.example_function} if suite.example_function else {}),
                **({"exampleIntegerRange": list(suite.integer_range)} if suite.integer_range else {}),
            }
            if suite.joint_suites:
                source, tests = code_roots(out)
                rows = [(source, tests, len(cases))]
                rows.extend((p.source, test_runner.suites[p.suite].test_paths[0], len(p.cases))
                            for p in suite.joint_suites)
                code_entry["requirementChecks"]["modules"] = [
                    {"source": src, "tests": path, "caseCount": count, "dependsOn": list(edges)}
                    for (src, path, count), edges in zip(rows, suite.module_dependencies, strict=True)
                ]
    return out


def bind_requirements(task: dict, specs: list[AssertionSpec], test_runner: TestSuiteRunner | None):
    """Never send examples to another module or adapter after a configuration change."""
    review = task.get("requirementReview")
    if not review:
        return specs
    catalog = acceptance_catalog_for_specs(specs, test_runner)
    checks = next(
        (
            item.get("requirementChecks") for item in catalog
            if item.get("requirementChecks")
        ),
        None,
    )
    try:
        plan, examples = build_plan(task["goal"]["instructionRef"], checks)
    except (ValueError, KeyError):
        plan, examples = {}, []
    # An empty suite cannot match a registered suite. Make a stale plan
    # inconclusive before any test process launches, even with a changed pack.
    matches = bool(plan and plan["digest"] == review.get("digest"))
    sources = tuple(m["source"] for m in checks.get("modules", [])) if matches else ()
    return [
        replace(s, requirement=RequirementRun(review.get("digest", ""), examples if matches else [],
                                             s.parameters.get("suite") if matches else "", sources))
        if s.kind in {"tests_preserve", "tests_fixed", "tests_pass"} else s for s in specs
    ]


def _load_assertions(paths: list[str], mapping: str | None = None) -> list[AssertionSpec]:
    if mapping is not None:
        return load_mapped_assertions(paths, mapping)
    specs: list[AssertionSpec] = []
    for path in paths:
        specs.extend(load_assertion_pack(path))
    return specs
