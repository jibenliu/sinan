"""Default-deny write policy derivation for managed Codex/Claude turns.

Goal allow/deny ``path:`` clauses become a :class:`WritePolicy`: deny always
wins and only the allowed paths may be written.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.core.application.guard.common import (
    ALLOWED_ALLOW_PHASES,
    ALLOWED_SUBJECTS,
    READ_ACTIONS,
    WRITE_ACTIONS,
    _extract_object_path,
    _normalize_rel_path,
)


@dataclass(frozen=True)
class PathRule:
    path: str
    directory: bool = False
    clause_id: str | None = None
    object_ref: str | None = None


@dataclass(frozen=True)
class WritePolicy:
    """Default-deny file write boundary derived from goal clauses."""

    allowed: tuple[PathRule, ...] = ()
    denied: tuple[PathRule, ...] = ()
    non_file_constraints: tuple[str, ...] = ()
    invalid_paths: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()

    @property
    def allowed_write_paths(self) -> tuple[str, ...]:
        return tuple(sorted({rule.path for rule in self.allowed}))

    @property
    def denied_paths(self) -> tuple[str, ...]:
        return tuple(sorted({rule.path for rule in self.denied}))

    @property
    def read_only(self) -> bool:
        return not self.allowed

    def is_denied_path(self, path: str) -> bool:
        normalized = _normalize_rel_path(path)
        for rule in self.denied:
            if normalized == rule.path or normalized.startswith(rule.path + "/"):
                return True
        return False

    def is_allowed_path(
        self,
        path: str,
        *,
        directory_rules: frozenset[str] | None = None,
    ) -> bool:
        normalized = _normalize_rel_path(path)
        dirs = set(directory_rules or ())
        dirs.update(rule.path for rule in self.allowed if rule.directory)
        for rule in self.allowed:
            if normalized == rule.path:
                return True
            if rule.path in dirs and normalized.startswith(rule.path + "/"):
                return True
        return False

    def allows_change(
        self,
        path: str,
        *,
        directory_rules: frozenset[str] | None = None,
    ) -> bool:
        return self.is_allowed_path(
            path,
            directory_rules=directory_rules,
        ) and not self.is_denied_path(path)

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowedWritePaths": list(self.allowed_write_paths),
            "deniedPaths": list(self.denied_paths),
            "nonFileConstraints": list(self.non_file_constraints),
            "invalidPaths": list(self.invalid_paths),
            "conflicts": list(self.conflicts),
        }


def _normalized_action(clause: Mapping[str, Any]) -> str:
    action = clause.get("action")
    return action.strip().lower() if isinstance(action, str) else ""


def _clause_label(clause: Mapping[str, Any]) -> str:
    clause_id = clause.get("clauseId")
    return str(clause_id) if isinstance(clause_id, str) and clause_id else "?"


def derive_write_policy(goal: Mapping[str, Any]) -> WritePolicy:
    """Extract the default-deny path write policy from goal clauses."""

    if not isinstance(goal, Mapping):
        raise ValueError("goal must be an object")
    allowed: list[PathRule] = []
    denied: list[PathRule] = []
    non_file: list[str] = []
    invalid: list[str] = []
    for polarity_name, clauses in (
        ("ALLOW", goal.get("allow") or []),
        ("DENY", goal.get("deny") or []),
    ):
        if not isinstance(clauses, Sequence) or isinstance(clauses, (str, bytes)):
            invalid.append(f"{polarity_name} clauses must be an array")
            continue
        for clause in clauses:
            if not isinstance(clause, Mapping):
                invalid.append(f"{polarity_name} clause must be an object")
                continue
            label = _clause_label(clause)
            object_ref = clause.get("objectRef")
            if not isinstance(object_ref, str) or not object_ref:
                invalid.append(f"clause {label}: objectRef is required")
                continue
            action = _normalized_action(clause)
            subject = str(clause.get("subject", "")).strip().upper()
            phase = str(clause.get("phase", "")).strip().upper()
            if not object_ref.startswith("path:"):
                non_file.append(
                    f"{label}: objectRef={object_ref} action={action or '?'} "
                    f"subject={subject or '?'} (not a file path)"
                )
                continue
            try:
                extracted = _extract_object_path(object_ref)
            except ValueError as error:
                invalid.append(f"{label}: {object_ref}: {error}")
                continue
            assert extracted is not None
            path, is_directory, _fragment = extracted
            if polarity_name == "DENY":
                if action in READ_ACTIONS:
                    non_file.append(
                        f"{label}: objectRef={object_ref} denies a read "
                        "action; not a write boundary"
                    )
                    continue
                denied.append(
                    PathRule(
                        path=path,
                        directory=is_directory,
                        clause_id=label,
                        object_ref=object_ref,
                    )
                )
            else:
                if action not in WRITE_ACTIONS:
                    non_file.append(
                        f"{label}: objectRef={object_ref} action={action or '?'} "
                        "is not an allow-write action; not granted as file "
                        "write scope"
                    )
                    continue
                if subject and subject not in ALLOWED_SUBJECTS:
                    non_file.append(
                        f"{label}: objectRef={object_ref} subject={subject or '?'} "
                        "is not an agent/development write grant"
                    )
                    continue
                if phase not in ALLOWED_ALLOW_PHASES:
                    non_file.append(
                        f"{label}: objectRef={object_ref} phase={phase or '?'} "
                        "is outside the implementation write scope"
                    )
                    continue
                allowed.append(
                    PathRule(
                        path=path,
                        directory=is_directory,
                        clause_id=label,
                        object_ref=object_ref,
                    )
                )

    # Deterministic ordering and deduplication of rules.
    def _rule_key(rule: PathRule) -> tuple[str, bool, str]:
        return (rule.path, rule.directory, rule.clause_id or "")

    allowed = sorted(
        {(rule.path, rule.directory): rule for rule in allowed}.values(),
        key=_rule_key,
    )
    denied = sorted(
        {(rule.path, rule.directory): rule for rule in denied}.values(),
        key=_rule_key,
    )

    conflicts: list[str] = []
    for allow_rule in allowed:
        for deny_rule in denied:
            if (
                allow_rule.path == deny_rule.path
                or allow_rule.path.startswith(deny_rule.path + "/")
            ):
                conflicts.append(
                    f"allow {allow_rule.path!r} conflicts with deny "
                    f"{deny_rule.path!r}"
                )
    non_file_sorted = tuple(sorted(set(non_file)))
    invalid_sorted = tuple(sorted(set(invalid)))
    conflicts_sorted = tuple(sorted(set(conflicts)))
    return WritePolicy(
        allowed=tuple(allowed),
        denied=tuple(denied),
        non_file_constraints=non_file_sorted,
        invalid_paths=invalid_sorted,
        conflicts=conflicts_sorted,
    )


def _is_dir_rule(
    work: Path,
    policy: WritePolicy,
) -> frozenset[str]:
    directories: set[str] = set()
    for rule in policy.allowed:
        if rule.directory or (work / rule.path).is_dir():
            directories.add(rule.path)
    return frozenset(directories)


def _path_allowed(
    path: str,
    policy: WritePolicy,
    directory_rules: frozenset[str],
) -> bool:
    return policy.allows_change(path, directory_rules=directory_rules)
