"""Strict authoring validator for deterministic verifier assertion packs.

Stage 20A adds a read-only authoring kit around the existing operator-defined
``--assertion-pack`` path: a strict JSON/schema check against the assertion
kinds actually evaluated by ``node.core.application.verifier``. It does **not**
evaluate assertions, change verifier semantics, write files, upload packs or
change approval/guard/authority rules.

Usage:
    python -m node.assertion_pack --check PATH... [--json]
    python -m node.assertion_pack --list-kinds [--json]

Exit code 0 means every checked pack passed; 1 means invalid/unreadable pack(s)
or ``--list-kinds`` failure; argparse usage errors exit 2.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

# Keep this list aligned with DeterministicVerifier._evaluate_assertion in
# node/core/application/verifier.py. The validator never executes assertions.
KINDS: dict[str, dict[str, Any]] = {
    "file_sha256": {
        "description": "File exists and its SHA-256 equals expected.",
        "path": True,
        "expected": "sha256",
        "parameters": False,
    },
    "file_exists": {
        "description": "File exists in the workspace snapshot (fixed expected true).",
        "path": True,
        "expected": "forbidden",
        "parameters": False,
    },
    "file_absent": {
        "description": "File is absent from the workspace snapshot (fixed expected false).",
        "path": True,
        "expected": "forbidden",
        "parameters": False,
    },
    "file_contains": {
        "description": "File contains expected non-empty text.",
        "path": True,
        "expected": "text",
        "parameters": False,
    },
    "file_not_contains": {
        "description": "File does not contain expected non-empty text.",
        "path": True,
        "expected": "text",
        "parameters": False,
    },
    "file_not_modified": {
        "description": "File is unchanged relative to the baseline (fixed expected true).",
        "path": True,
        "expected": "forbidden",
        "parameters": False,
    },
    "path_scope": {
        "description": "Every changed path starts with one of the allowed path prefixes.",
        "path": False,
        "expected": "prefixes",
        "parameters": True,
        "parameterFields": ("requireChange",),
    },
    "no_path_changes": {
        "description": "No protected file or descendant of a protected directory changed.",
        "path": False,
        "expected": "paths",
        "parameters": False,
    },
    "manifest_digest": {
        "description": "Workspace manifest digest equals expected sha256:... value.",
        "path": False,
        "expected": "sha256",
        "parameters": False,
    },
    "workspace_rev": {
        "description": "Workspace revision (for example W1) equals expected.",
        "path": False,
        "expected": "workspace_rev",
        "parameters": False,
    },
    "json_equals": {
        "description": "JSON value at a target-produced evidence path/pointer equals expected.",
        "path": True,
        "expected": "json",
        "parameters": True,
    },
    "tests_pass": {
        "description": "Registered local test suite: every expected test ID passes on the candidate.",
        "path": False,
        "expected": "test_ids",
        "parameters": True,
        "parameterFields": ("suite", "scopePaths"),
        "requiredParameters": True,
    },
    "tests_fixed": {
        "description": "Registered local test suite: expected test IDs fail on W0 and pass on W1.",
        "path": False,
        "expected": "test_ids",
        "parameters": True,
        "parameterFields": ("suite", "scopePaths"),
        "requiredParameters": True,
    },
    "tests_preserve": {
        "description": "Registered local test suite: expected test IDs pass on W0 and remain passing on W1.",
        "path": False,
        "expected": "test_ids",
        "parameters": True,
        "parameterFields": ("suite", "scopePaths"),
        "requiredParameters": True,
    },
    "material_citations": {
        "description": "File cites every material id in the task Goal sourceRefs and no unknown material ids.",
        "path": True,
        "expected": "forbidden",
        "parameters": False,
    },
    "markdown_sections": {
        "description": "File has a Markdown heading matching each expected section keyword.",
        "path": True,
        "expected": "section_keywords",
        "parameters": False,
    },
}

TOP_LEVEL_FIELDS = ("acceptanceId", "title", "description", "assertions")
ASSERTION_FIELDS = ("assertionId", "kind", "path", "expected", "parameters")
PARAMETER_FIELDS = ("pointer",)
_TEST_PARAMETER_FIELDS = ("suite", "scopePaths")
_MAX_ID_CHARS = 128
_MAX_PATH_CHARS = 1024
_MAX_POINTER_CHARS = 512
_MAX_TEXT_EXPECTED_CHARS = 100_000
_MAX_LIST_PATH_ITEMS = 10_000
_MAX_TEST_CASES = 512
_MAX_TEST_CASE_ID_CHARS = 512
_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._:-]{0,127}$")
_SUITE_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_WORKSPACE_REV_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")

_MISSING = object()


class _DuplicateKey(ValueError):
    pass


class _NonFinite(ValueError):
    pass


@dataclass
class PackResult:
    """Validation result for one pack path; no files are written."""

    path: str
    assertions: int = 0
    acceptance_id: str | None = None
    errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    ids: list[tuple[str, str]] = field(default_factory=list, repr=False)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "ok": self.ok,
            "assertions": self.assertions,
            "acceptanceId": self.acceptance_id,
            "errors": [dict(error) for error in self.errors],
            "warnings": [dict(warning) for warning in self.warnings],
        }


def _issue(
    path: str,
    message: str,
    *,
    field: str | None = None,
    line: int | None = None,
    column: int | None = None,
) -> dict[str, Any]:
    issue: dict[str, Any] = {"path": path, "message": message}
    if field is not None:
        issue["field"] = field
    if line is not None:
        issue["line"] = line
    if column is not None:
        issue["column"] = column
    return issue


def _human_issue(issue: Mapping[str, Any]) -> str:
    path = issue.get("path", "<pack>")
    if issue.get("line") is not None:
        column = issue.get("column")
        where = f"{path}:{issue['line']}" + (
            f":{column}" if column is not None else ""
        )
        return f"{where}: {issue.get('message', 'invalid pack')}"
    if issue.get("field"):
        return f"{path}: {issue['field']}: {issue.get('message', 'invalid pack')}"
    return f"{path}: {issue.get('message', 'invalid pack')}"


def _duplicate_key_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document: dict[str, Any] = {}
    for key, value in pairs:
        if key in document:
            raise _DuplicateKey(f"duplicate JSON object key {key!r}")
        document[key] = value
    return document


def _reject_constant(value: str) -> Any:
    raise _NonFinite(f"non-finite JSON number {value!r} is not allowed")


def _parse_json_text(text: str) -> tuple[Any | None, dict[str, Any] | None]:
    try:
        return (
            json.loads(
                text,
                object_pairs_hook=_duplicate_key_hook,
                parse_constant=_reject_constant,
            ),
            None,
        )
    except json.JSONDecodeError as error:
        return None, {
            "message": f"invalid JSON: {error.msg}",
            "line": error.lineno,
            "column": error.colno,
        }
    except (ValueError, RecursionError) as error:
        return None, {"message": f"invalid JSON: {error}"}


def _path_value_error(value: Any, *, allow_prefix: bool = False) -> str | None:
    """Return a clear error for an unsafe/invalid repo-relative path value."""

    if not isinstance(value, str):
        return "must be a string"
    if not value:
        return "must not be empty"
    if len(value) > _MAX_PATH_CHARS:
        return f"must be at most {_MAX_PATH_CHARS} characters"
    if value != value.strip():
        return "must not have leading or trailing whitespace"
    if "\x00" in value:
        return "must not contain NUL"
    if any(ord(ch) < 32 or ord(ch) == 127 or 128 <= ord(ch) <= 159 for ch in value):
        return "must not contain control characters"
    if value.startswith("/") or "\\" in value:
        return "must be repo-relative (no leading '/' or backslash)"
    if _WINDOWS_DRIVE_RE.match(value):
        return "must be repo-relative (no Windows drive prefix)"
    checked = value
    if allow_prefix and checked.endswith("/"):
        checked = checked[:-1]
    if not checked:
        return "must not be empty"
    if "//" in checked:
        return "must not contain empty path segments"
    parts = checked.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return "must not contain empty, '.' or '..' path segments"
    return None


def _identifier_error(value: Any, label: str) -> str | None:
    if not isinstance(value, str):
        return f"{label} must be a string"
    if not value:
        return f"{label} must not be empty"
    if len(value) > _MAX_ID_CHARS:
        return f"{label} must be at most {_MAX_ID_CHARS} characters"
    if _ID_RE.fullmatch(value) is None:
        return (
            f"{label} must start with a letter/digit/underscore and contain only "
            "letters, digits, '.', '_', ':', '-'"
        )
    return None


def _validate_expected(
    expected: Any,
    expected_kind: str,
    *,
    field_name: str,
) -> list[tuple[str, str]]:
    """Return (field, message) errors for a kind-specific expected value."""

    errors: list[tuple[str, str]] = []
    if expected_kind == "sha256":
        if not isinstance(expected, str) or _SHA256_RE.fullmatch(expected) is None:
            errors.append(
                (
                    field_name,
                    "must be a 'sha256:<64 lowercase hex>' digest (for example "
                    "'sha256:' + 64 hex chars)",
                )
            )
    elif expected_kind == "text":
        if not isinstance(expected, str) or not expected:
            errors.append(
                (field_name, "must be a non-empty string of text to match")
            )
        elif len(expected) > _MAX_TEXT_EXPECTED_CHARS:
            errors.append(
                (
                    field_name,
                    f"must be at most {_MAX_TEXT_EXPECTED_CHARS} characters",
                )
            )
    elif expected_kind == "workspace_rev":
        if not isinstance(expected, str) or _WORKSPACE_REV_RE.fullmatch(expected) is None:
            errors.append(
                (
                    field_name,
                    "must be a non-empty revision token such as 'W0' or 'W1' "
                    "(letters, digits, '.', '_', ':', '-')",
                )
            )
    elif expected_kind in {"paths", "prefixes"}:
        if not isinstance(expected, list):
            errors.append(
                (
                    field_name,
                    "must be a non-empty array of repo-relative path strings",
                )
            )
        elif not expected:
            errors.append(
                (
                    field_name,
                    "must be a non-empty array of repo-relative path strings",
                )
            )
        elif len(expected) > _MAX_LIST_PATH_ITEMS:
            errors.append(
                (field_name, f"must contain at most {_MAX_LIST_PATH_ITEMS} paths")
            )
        else:
            for index, item in enumerate(expected):
                problem = _path_value_error(item, allow_prefix=True)
                if problem is not None:
                    errors.append((f"{field_name}[{index}]", problem))
    elif expected_kind == "json":
        # Any JSON value (including null) is legal; the key must be present.
        pass
    elif expected_kind == "test_ids":
        if not isinstance(expected, list) or not 1 <= len(expected) <= _MAX_TEST_CASES:
            errors.append(
                (
                    field_name,
                    f"must be a non-empty array of 1..{_MAX_TEST_CASES} test case IDs",
                )
            )
        else:
            seen: set[str] = set()
            for index, item in enumerate(expected):
                problem = None
                if not isinstance(item, str) or not item:
                    problem = "must be a non-empty test case ID string"
                elif len(item) > _MAX_TEST_CASE_ID_CHARS:
                    problem = f"must be at most {_MAX_TEST_CASE_ID_CHARS} characters"
                elif item != item.strip():
                    problem = "must not have leading or trailing whitespace"
                elif any(ord(ch) < 32 or ord(ch) == 127 for ch in item):
                    problem = "must not contain control characters"
                elif item in seen:
                    problem = f"duplicate test case ID {item!r}"
                if problem is not None:
                    errors.append((f"{field_name}[{index}]", problem))
                else:
                    seen.add(item)
    elif expected_kind == "section_keywords":
        if not isinstance(expected, list) or not 1 <= len(expected) <= 64:
            errors.append(
                (field_name, "must be a non-empty array of 1..64 section keywords")
            )
        else:
            seen_sections: set[str] = set()
            for index, item in enumerate(expected):
                problem = None
                if not isinstance(item, str) or not item:
                    problem = "must be a non-empty section keyword string"
                elif len(item) > 128:
                    problem = "must be at most 128 characters"
                elif item != item.strip():
                    problem = "must not have leading or trailing whitespace"
                elif any(ord(ch) < 32 or ord(ch) == 127 for ch in item):
                    problem = "must not contain control characters"
                elif item in seen_sections:
                    problem = f"duplicate section keyword {item!r}"
                elif any(not part.strip() for part in item.split("|")):
                    problem = "must not contain empty '|' alternatives"
                if problem is not None:
                    errors.append((f"{field_name}[{index}]", problem))
                else:
                    seen_sections.add(item)
    else:  # pragma: no cover - internal schema guard
        errors.append((field_name, f"internal validator expected kind {expected_kind!r}"))
    return errors


def _validate_parameters(
    parameters: Any,
    spec: Mapping[str, Any],
) -> list[tuple[str, str]]:
    errors: list[tuple[str, str]] = []
    allowed_fields = tuple(spec.get("parameterFields", PARAMETER_FIELDS))
    if not isinstance(parameters, dict):
        return [
            (
                "parameters",
                "must be a JSON object (allowed parameters: "
                + ", ".join(allowed_fields)
                + ")",
            )
        ]
    unknown = sorted(set(parameters) - set(allowed_fields))
    for key in unknown:
        errors.append(
            (
                f"parameters.{key}",
                "unknown parameter; allowed parameters: " + ", ".join(allowed_fields),
            )
        )
    if "requireChange" in parameters and type(parameters["requireChange"]) is not bool:
        errors.append(("parameters.requireChange", "must be a boolean"))
    if "pointer" in parameters:
        pointer = parameters["pointer"]
        if not isinstance(pointer, str):
            errors.append(("parameters.pointer", "must be a string JSON pointer"))
        elif len(pointer) > _MAX_POINTER_CHARS:
            errors.append(
                (
                    "parameters.pointer",
                    f"must be at most {_MAX_POINTER_CHARS} characters",
                )
            )
        elif pointer not in {"", "/"} and not pointer.startswith("/"):
            errors.append(
                (
                    "parameters.pointer",
                    "must be '' (document root) or start with '/' (for example "
                    "'/expected/value')",
                )
            )
        elif any(ord(ch) < 32 or ord(ch) == 127 for ch in pointer):
            errors.append(
                ("parameters.pointer", "must not contain control characters")
            )
    if "suite" in parameters:
        suite = parameters["suite"]
        if not isinstance(suite, str) or _SUITE_ID_RE.fullmatch(suite) is None:
            errors.append(
                (
                    "parameters.suite",
                    "must be a registered suite name (letters, digits, '.', '_', '-')",
                )
            )
    if "scopePaths" in parameters:
        scopes = parameters["scopePaths"]
        if (
            not isinstance(scopes, list)
            or not 1 <= len(scopes) <= 128
            or len(set(scopes)) != len(scopes)
        ):
            errors.append(
                (
                    "parameters.scopePaths",
                    "must be a non-empty unique array of repo-relative path prefixes",
                )
            )
        else:
            for index, item in enumerate(scopes):
                problem = _path_value_error(item, allow_prefix=True)
                if problem is not None:
                    errors.append((f"parameters.scopePaths[{index}]", problem))
    if spec.get("requiredParameters"):
        for required in allowed_fields:
            if required not in parameters:
                errors.append(
                    (
                        f"parameters.{required}",
                        f"missing required parameter {required!r}",
                    )
                )
    return errors


def _validate_assertion(
    item: Any,
    index: int,
    *,
    path: str,
    seen_ids: dict[str, int],
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    errors: list[dict[str, Any]] = []
    ids: list[tuple[str, str]] = []
    prefix = f"assertions[{index}]"
    if not isinstance(item, dict):
        errors.append(
            _issue(path, "assertion must be a JSON object", field=prefix)
        )
        return errors, ids

    unknown = sorted(set(item) - set(ASSERTION_FIELDS))
    for key in unknown:
        errors.append(
            _issue(
                path,
                "unknown assertion field; allowed fields: "
                + ", ".join(ASSERTION_FIELDS),
                field=f"{prefix}.{key}",
            )
        )

    assertion_id = item.get("assertionId", _MISSING)
    if assertion_id is _MISSING:
        errors.append(
            _issue(path, "missing required field 'assertionId'", field=f"{prefix}.assertionId")
        )
    else:
        problem = _identifier_error(assertion_id, "assertionId")
        if problem is not None:
            errors.append(_issue(path, problem, field=f"{prefix}.assertionId"))
        if isinstance(assertion_id, str) and assertion_id:
            ids.append((assertion_id, f"{prefix}.assertionId"))
            if assertion_id in seen_ids:
                errors.append(
                    _issue(
                        path,
                        f"duplicate assertionId {assertion_id!r} (first at "
                        f"assertions[{seen_ids[assertion_id]}])",
                        field=f"{prefix}.assertionId",
                    )
                )
            else:
                seen_ids[assertion_id] = index

    kind = item.get("kind", _MISSING)
    if kind is _MISSING:
        errors.append(
            _issue(path, "missing required field 'kind'", field=f"{prefix}.kind")
        )
        return errors, ids
    if not isinstance(kind, str):
        errors.append(_issue(path, "kind must be a string", field=f"{prefix}.kind"))
        return errors, ids
    if kind not in KINDS:
        errors.append(
            _issue(
                path,
                f"unsupported kind {kind!r}; supported kinds: "
                + ", ".join(sorted(KINDS)),
                field=f"{prefix}.kind",
            )
        )
        return errors, ids

    spec = KINDS[kind]
    has_path = spec["path"]
    expected_kind = spec["expected"]
    allows_parameters = spec["parameters"]

    if not has_path and "path" in item:
        errors.append(
            _issue(
                path,
                f"field 'path' is not used by kind {kind!r}; remove it",
                field=f"{prefix}.path",
            )
        )
    if expected_kind == "forbidden" and "expected" in item:
        errors.append(
            _issue(
                path,
                f"kind {kind!r} has a fixed expected result and does not accept "
                "'expected'; remove it (see --list-kinds)",
                field=f"{prefix}.expected",
            )
        )
    if not allows_parameters and "parameters" in item:
        errors.append(
            _issue(
                path,
                f"kind {kind!r} does not accept 'parameters'; only json_equals "
                "uses parameters.pointer",
                field=f"{prefix}.parameters",
            )
        )
    elif spec.get("requiredParameters") and "parameters" not in item:
        errors.append(
            _issue(
                path,
                "missing required field 'parameters'",
                field=f"{prefix}.parameters",
            )
        )

    if has_path:
        if "path" not in item:
            errors.append(
                _issue(path, "missing required field 'path'", field=f"{prefix}.path")
            )
        else:
            problem = _path_value_error(item["path"])
            if problem is not None:
                errors.append(_issue(path, problem, field=f"{prefix}.path"))

    if expected_kind != "forbidden":
        if "expected" not in item:
            errors.append(
                _issue(
                    path,
                    "missing required field 'expected'",
                    field=f"{prefix}.expected",
                )
            )
        else:
            for field_name, message in _validate_expected(
                item["expected"], expected_kind, field_name=f"{prefix}.expected"
            ):
                errors.append(_issue(path, message, field=field_name))

    if allows_parameters and "parameters" in item:
        for field_name, message in _validate_parameters(item["parameters"], spec):
            errors.append(
                _issue(
                    path,
                    message,
                    field=f"{prefix}.{field_name}",
                )
            )
    return errors, ids


def _validate_document(
    path: str,
    document: Any,
    *,
    assertions_count: int = 0,
) -> PackResult:
    result = PackResult(path=path, assertions=assertions_count)
    if not isinstance(document, dict):
        result.errors.append(
            _issue(
                path,
                "top-level JSON value must be an object with an 'assertions' array",
            )
        )
        return result

    for key in sorted(set(document) - set(TOP_LEVEL_FIELDS)):
        result.errors.append(
            _issue(
                path,
                "unknown top-level field; allowed fields: "
                + ", ".join(TOP_LEVEL_FIELDS),
                field=key,
            )
        )
    acceptance_id = document.get("acceptanceId", _MISSING)
    if acceptance_id is not _MISSING:
        problem = _identifier_error(acceptance_id, "acceptanceId")
        if problem is not None:
            result.errors.append(
                _issue(path, problem, field="acceptanceId")
            )
        elif isinstance(acceptance_id, str):
            result.acceptance_id = acceptance_id
    for key in ("title", "description"):
        if key in document and not isinstance(document[key], str):
            result.errors.append(
                _issue(path, f"{key} must be a string", field=key)
            )

    assertions = document.get("assertions", _MISSING)
    if assertions is _MISSING:
        result.errors.append(
            _issue(
                path,
                "missing required field 'assertions' (must be a non-empty array)",
                field="assertions",
            )
        )
        return result
    if not isinstance(assertions, list) or not assertions:
        result.errors.append(
            _issue(
                path,
                "assertions must be a non-empty array of assertion objects",
                field="assertions",
            )
        )
        return result
    result.assertions = len(assertions)
    seen_ids: dict[str, int] = {}
    for index, item in enumerate(assertions):
        assertion_errors, ids = _validate_assertion(
            item, index, path=path, seen_ids=seen_ids
        )
        result.errors.extend(assertion_errors)
        result.ids.extend(ids)

    if result.acceptance_id is not None and not any(
        assertion_id == result.acceptance_id
        for assertion_id, _field in result.ids
    ):
        result.warnings.append(
            _issue(
                path,
                f"acceptanceId {result.acceptance_id!r} has no assertion with "
                "the exact same assertionId; E2 requires an assertion id equal "
                "to each goal acceptanceRef (T42 uses ACxx primary ids)",
                field="acceptanceId",
            )
        )
    return result


def validate_pack(path: str | Path) -> PackResult:
    """Strictly validate one pack path read-only; never writes anything."""

    display = str(path)
    result = PackResult(path=display)
    try:
        raw = Path(path).read_bytes()
    except OSError as error:
        result.errors.append(
            _issue(display, f"cannot read assertion pack: {error}")
        )
        return result
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        result.errors.append(
            _issue(
                display,
                f"assertion pack is not valid UTF-8: {error}",
            )
        )
        return result
    document, parse_error = _parse_json_text(text)
    if parse_error is not None:
        message = parse_error["message"]
        result.errors.append(
            _issue(
                display,
                message,
                line=parse_error.get("line"),
                column=parse_error.get("column"),
            )
        )
        return result
    assertions_count = (
        len(document.get("assertions", []))
        if isinstance(document, dict) and isinstance(document.get("assertions"), list)
        else 0
    )
    return _validate_document(display, document, assertions_count=assertions_count)


def check_paths(paths: Sequence[str | Path]) -> dict[str, Any]:
    """Validate all paths; report every pack's errors plus cross-pack duplicates."""

    results: list[PackResult] = []
    seen_global: dict[str, str] = {}
    seen_origin: dict[str, str] = {}
    for raw_path in paths:
        result = validate_pack(raw_path)
        # Within-pack duplicates are already errors; check cross-pack duplicates
        # for the first occurrence of each id in this pack.
        local_seen: set[str] = set()
        for assertion_id, field_name in result.ids:
            if assertion_id in local_seen:
                continue
            local_seen.add(assertion_id)
            if assertion_id in seen_global:
                result.errors.append(
                    _issue(
                        result.path,
                        f"duplicate assertionId {assertion_id!r} also used in "
                        f"{seen_global[assertion_id]} ({seen_origin[assertion_id]})",
                        field=field_name,
                    )
                )
            else:
                seen_global[assertion_id] = result.path
                seen_origin[assertion_id] = field_name
        results.append(result)
    errors = [
        dict(error) for result in results for error in result.errors
    ]
    warnings = [
        dict(warning) for result in results for warning in result.warnings
    ]
    return {
        "ok": not errors,
        "checked": len(results),
        "packs": [result.to_public_dict() for result in results],
        "errors": errors,
        "warnings": warnings,
    }


def _kind_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name in sorted(KINDS):
        spec = KINDS[name]
        required = ["assertionId", "kind"]
        if spec["path"]:
            required.append("path")
        if spec["expected"] != "forbidden":
            required.append("expected")
        if spec.get("requiredParameters"):
            required.append("parameters")
        optional: list[str] = []
        if spec["parameters"] and not spec.get("requiredParameters"):
            optional.append("parameters")
        row: dict[str, Any] = {
            "kind": name,
            "description": spec["description"],
            "requiredFields": required,
            "optionalFields": optional,
            "expectedFormat": (
                "none (fixed expected result; omit 'expected')"
                if spec["expected"] == "forbidden"
                else spec["expected"]
            ),
        }
        fields = spec.get("parameterFields")
        if fields:
            row["parameterFields"] = list(fields)
        rows.append(row)
    return rows


def _list_kinds_text() -> str:
    lines = ["Supported deterministic assertion kinds:", ""]
    for row in _kind_rows():
        fields = "required: " + ", ".join(row["requiredFields"])
        if row["optionalFields"]:
            fields += "; optional: " + ", ".join(row["optionalFields"])
        if row.get("parameterFields"):
            fields += "; parameters: " + ", ".join(row["parameterFields"])
        lines.append(f"- {row['kind']} — {row['description']}")
        lines.append(f"  {fields}; expected: {row['expectedFormat']}")
    return "\n".join(lines)


def _check_text(report: Mapping[str, Any]) -> str:
    lines: list[str] = []
    for pack in report["packs"]:
        if pack["ok"]:
            acceptance = (
                f", acceptanceId {pack['acceptanceId']}"
                if pack.get("acceptanceId")
                else ""
            )
            lines.append(
                f"OK {pack['path']} ({pack['assertions']} assertions{acceptance})"
            )
        for issue in pack["errors"]:
            lines.append(f"ERROR {_human_issue(issue)}")
        for issue in pack["warnings"]:
            lines.append(f"WARNING {_human_issue(issue)}")
    error_count = len(report["errors"])
    warning_count = len(report["warnings"])
    lines.append(
        f"{report['checked']} pack(s) checked: "
        f"{report['checked'] - sum(1 for p in report['packs'] if not p['ok'])} valid, "
        f"{sum(1 for p in report['packs'] if not p['ok'])} invalid, "
        f"{error_count} error(s), {warning_count} warning(s)"
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m node.assertion_pack",
        description=(
            "Read-only strict validator for deterministic verifier assertion "
            "packs (operator --assertion-pack files)."
        ),
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check",
        nargs="+",
        metavar="PATH",
        help="validate one or more JSON assertion pack files",
    )
    mode.add_argument(
        "--list-kinds",
        action="store_true",
        help="list supported assertion kinds, fields and expected formats",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit machine-readable JSON (for --check or --list-kinds)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.list_kinds:
        rows = _kind_rows()
        if args.json:
            print(
                json.dumps(
                    {"ok": True, "kinds": rows},
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print(_list_kinds_text())
        return 0
    report = check_paths(list(args.check))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(_check_text(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
