"""One immutable write root and one disjoint test root for a code starter."""
from __future__ import annotations

import re
from typing import Any

_SEGMENT = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*")


def setup_path(value: Any, *, directory: bool) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 120 and value.endswith("/") == directory
            and all(_SEGMENT.fullmatch(part) for part in value.removesuffix("/").split("/")))


def separate_roots(write: Any, tests: Any) -> bool:
    return (setup_path(write, directory=True) and setup_path(tests, directory=True)
            and not write.casefold().startswith(tests.casefold())
            and not tests.casefold().startswith(write.casefold()))


def code_starter_entry(catalog: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Find the single CODEUNIT group even when the catalog has other groups."""
    if not isinstance(catalog, list):
        return None
    entries = [
        item for item in catalog
        if isinstance(item, dict) and item.get("acceptanceId") == "CODEUNIT"
    ]
    return entries[0] if len(entries) == 1 else None


def code_roots(catalog: list[dict[str, Any]]) -> tuple[str, str] | None:
    item = code_starter_entry(catalog)
    if item is None:
        return None
    targets = item.get("targets")
    if not isinstance(targets, list) or item.get("assertionCount") != len(targets) or len(targets) != 3:
        return None
    paths = {}
    for target in targets:
        if not isinstance(target, dict) or not isinstance(target.get("kind"), str):
            return None
        values = target.get("paths")
        if not isinstance(values, list) or len(values) != 1 or not setup_path(values[0], directory=True):
            return None
        paths[target["kind"]] = values[0]
    root = paths.get("path_scope")
    if not root or paths.get("tests_preserve") != root:
        return None
    tests = paths.get("no_path_changes")
    if separate_roots(root, tests) and item.get("paths") in ([root, tests], [tests, root]):
        return root, tests
    return None


def code_goal_allowed(goal: dict[str, Any], root: str) -> bool:
    allowed = goal.get("allow")
    if (goal.get("acceptanceRefs") != ["CODEUNIT"] or not isinstance(allowed, list)
            or len(allowed) != 1 or not isinstance(allowed[0], dict)):
        return False
    ref = allowed[0].get("objectRef")
    if not isinstance(ref, str) or not ref.startswith("path:" + root):
        return False
    if any(char in "*#?\\" or ord(char) < 32 or ord(char) == 127 for char in ref):
        return False
    parts = ref[5:].removesuffix("/").split("/")
    return all(part not in ("", ".", "..") and part.strip() == part for part in parts)


def code_goal_allowed_for_catalog(
    goal: dict[str, Any],
    catalog: list[dict[str, Any]],
) -> bool:
    """Allow an explicit generic check while keeping CODEUNIT scope rules."""
    roots = code_roots(catalog)
    if roots is None:
        # A malformed CODEUNIT entry must fail closed rather than turning into
        # an unrestricted generic check.
        return not any(
            isinstance(item, dict) and item.get("acceptanceId") == "CODEUNIT"
            for item in (catalog if isinstance(catalog, list) else [])
        )
    selected = goal.get("acceptanceRefs")
    if isinstance(selected, list) and selected:
        catalog_ids = {
            item.get("acceptanceId") for item in catalog if isinstance(item, dict)
        }
        generic_ids = catalog_ids - {"CODEUNIT"}
        if "CODEUNIT" not in selected and set(selected) <= generic_ids:
            return True
    return code_goal_allowed(goal, roots[0])
