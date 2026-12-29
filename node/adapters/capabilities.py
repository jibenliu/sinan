"""Stdlib loader/validator for harness capability manifests (v1).

Run from the repository root::

    python -m node.adapters.capabilities --check
    python -m node.adapters.capabilities --json
    python -m node.adapters.capabilities --check \
        --manifest node/adapters/reference/capability.json

The runtime validator below implements the JSON-Schema subset used by
``contracts/harness/v1/capability-manifest.schema.json`` without third-party
dependencies. Tests additionally use the repository's existing ``jsonschema``
dependency to independently validate the built-in/reference manifests.

The manifest is a *declaration*: it does not make capability claims true.
Conformance tests check declared capabilities against adapter methods.
See docs/adapters.md for the tested scenarios and their limits.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "contracts/harness/v1/capability-manifest.schema.json"
BUILTIN_MANIFESTS = (
    REPO_ROOT / "node/adapters/codex/capability.json",
    REPO_ROOT / "node/adapters/claude/capability.json",
)
PROVENANCE_TAGS = ("C", "T", "R", "E", "U")
CAPABILITY_KEYS = (
    "steer",
    "cancel",
    "writeBoundary",
    "hooks",
    "nativeApproval",
    "resume",
    "toolEvents",
    "streaming",
    "usage",
)


class ManifestError(ValueError):
    """Raised when a manifest file cannot be read or parsed as JSON."""


def load_schema(path: Path | str = SCHEMA_PATH) -> dict[str, Any]:
    schema_path = Path(path)
    try:
        raw = schema_path.read_text(encoding="utf-8")
        value = json.loads(raw)
    except (OSError, json.JSONDecodeError) as error:
        raise ManifestError(f"cannot load schema {schema_path}: {error}") from error
    if not isinstance(value, dict):
        raise ManifestError(f"schema {schema_path} must be a JSON object")
    return value


def load_manifest(path: Path | str) -> dict[str, Any]:
    manifest_path = Path(path)
    try:
        raw = manifest_path.read_text(encoding="utf-8")
        value = json.loads(raw)
    except (OSError, json.JSONDecodeError) as error:
        raise ManifestError(f"cannot load manifest {manifest_path}: {error}") from error
    if not isinstance(value, dict):
        raise ManifestError(f"manifest {manifest_path} must be a JSON object")
    return value


def _is_type(value: Any, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "null":
        return value is None
    return True


def _describe(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if value is None:
        return "null"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__


def _resolve_ref(root: dict[str, Any], ref: str) -> dict[str, Any]:
    if not ref.startswith("#/"):
        raise ManifestError(f"unsupported schema $ref: {ref}")
    target: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(target, dict) or part not in target:
            raise ManifestError(f"unresolved schema $ref: {ref}")
        target = target[part]
    if not isinstance(target, dict):
        raise ManifestError(f"schema $ref is not an object: {ref}")
    return target


def _validate_schema(
    value: Any,
    spec: dict[str, Any],
    root: dict[str, Any],
    path: str,
    errors: list[str],
) -> None:
    if "$ref" in spec:
        _validate_schema(value, _resolve_ref(root, spec["$ref"]), root, path, errors)
        return
    if "const" in spec and value != spec["const"]:
        errors.append(f"{path}: must equal {spec['const']!r}")
    if "enum" in spec and value not in spec["enum"]:
        errors.append(f"{path}: must be one of {spec['enum']!r}")
    expected_type = spec.get("type")
    if expected_type is not None:
        names = [expected_type] if isinstance(expected_type, str) else expected_type
        if not any(_is_type(value, name) for name in names):
            errors.append(
                f"{path}: expected {'|'.join(names)}, got {_describe(value)}"
            )
            return

    if isinstance(value, dict):
        properties = spec.get("properties", {})
        for key in spec.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required property {key!r}")
        for key, child in value.items():
            if key in properties:
                _validate_schema(
                    child, properties[key], root, f"{path}.{key}", errors
                )
            elif spec.get("additionalProperties") is False:
                errors.append(f"{path}: unknown property {key!r}")
            elif isinstance(spec.get("additionalProperties"), dict):
                _validate_schema(
                    child,
                    spec["additionalProperties"],
                    root,
                    f"{path}.{key}",
                    errors,
                )

    if isinstance(value, list):
        if "minItems" in spec and len(value) < spec["minItems"]:
            errors.append(
                f"{path}: expected at least {spec['minItems']} item(s), "
                f"got {len(value)}"
            )
        if "maxItems" in spec and len(value) > spec["maxItems"]:
            errors.append(
                f"{path}: expected at most {spec['maxItems']} item(s), "
                f"got {len(value)}"
            )
        if spec.get("uniqueItems") is True:
            seen: set[str] = set()
            for index, item in enumerate(value):
                marker = json.dumps(item, sort_keys=True, separators=(",", ":"))
                if marker in seen:
                    errors.append(f"{path}: duplicate item at index {index}")
                seen.add(marker)
        if "items" in spec:
            for index, item in enumerate(value):
                _validate_schema(
                    item, spec["items"], root, f"{path}[{index}]", errors
                )

    if isinstance(value, str):
        if "minLength" in spec and len(value) < spec["minLength"]:
            errors.append(
                f"{path}: expected at least {spec['minLength']} character(s)"
            )
        if "maxLength" in spec and len(value) > spec["maxLength"]:
            errors.append(
                f"{path}: expected at most {spec['maxLength']} character(s)"
            )
        if "pattern" in spec:
            try:
                match = re.search(spec["pattern"], value)
            except re.error as error:
                errors.append(f"{path}: schema pattern error: {error}")
            else:
                if match is None:
                    errors.append(
                        f"{path}: does not match pattern {spec['pattern']!r}"
                    )


def _semantic_errors(manifest: dict[str, Any]) -> list[str]:
    """Checks the strict schema cannot express (provenance honesty)."""

    errors: list[str] = []
    capabilities = manifest.get("capabilities")
    evidence = manifest.get("evidence")
    if not isinstance(capabilities, dict) or not isinstance(evidence, dict):
        return errors
    entries = evidence.get("capabilities")
    if not isinstance(entries, dict):
        return errors
    expected = {key for key in capabilities if isinstance(key, str)}
    actual = {key for key in entries if isinstance(key, str)}
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing:
        errors.append(
            "evidence.capabilities: missing provenance for "
            + ", ".join(missing)
        )
    if extra:
        errors.append(
            "evidence.capabilities: provenance for unknown capability "
            + ", ".join(extra)
        )
    limitations = manifest.get("limitations")
    for key in sorted(expected & actual):
        entry = entries.get(key)
        if not isinstance(entry, dict):
            continue
        tags = entry.get("provenance")
        if not isinstance(tags, list):
            continue
        if any(tag not in PROVENANCE_TAGS for tag in tags):
            continue  # schema reports the enum error
        if "U" in tags:
            if not isinstance(entry.get("note"), str) or not entry[
                "note"
            ].strip():
                errors.append(
                    f"evidence.capabilities.{key}: U requires an explicit note"
                )
            if not (isinstance(limitations, list) and limitations):
                errors.append(
                    f"evidence.capabilities.{key}: U requires top-level "
                    "limitations"
                )
        if ("R" in tags or "E" in tags) and not entry.get("refs"):
            errors.append(
                f"evidence.capabilities.{key}: R/E requires evidence refs"
            )
    if not evidence.get("matrix"):
        errors.append("evidence.matrix: missing matrix reference")
    reviewed_at = evidence.get("reviewedAt")
    if isinstance(reviewed_at, str):
        try:
            date.fromisoformat(reviewed_at)
        except ValueError:
            errors.append(
                f"evidence.reviewedAt: invalid calendar date {reviewed_at!r}"
            )
    # A positive claim cannot rest only on C/U provenance. Native-method
    # claims need at least default-test (T) or stronger evidence; the
    # high-risk "real integration" claims need recorded real/evidence (R/E).
    # This is an evidence-tag floor, NOT proof that the implementation or
    # hooks exist; conformance tests cover built-ins/reference, a future
    # registry/certification must inspect third-party code.
    for key, claimed in (
        ("steer", capabilities.get("steer") == "native"),
        ("cancel", capabilities.get("cancel") == "native"),
        (
            "writeBoundary",
            capabilities.get("writeBoundary")
            in {"native-sandbox", "guard-only"},
        ),
        ("resume", capabilities.get("resume") == "durable"),
    ):
        if not claimed:
            continue
        entry = entries.get(key)
        tags = entry.get("provenance") if isinstance(entry, dict) else None
        if isinstance(tags, list) and not ({"T", "R", "E"} & set(tags)):
            errors.append(
                f"evidence.capabilities.{key}: declared "
                f"{capabilities.get(key)!r} requires T/R/E evidence, not "
                "only C/U"
            )
    for key, claimed in (
        ("hooks", capabilities.get("hooks") is True),
        ("nativeApproval", capabilities.get("nativeApproval") == "native"),
        ("toolEvents", capabilities.get("toolEvents") is True),
        ("streaming", capabilities.get("streaming") is True),
        ("usage", capabilities.get("usage") is True),
    ):
        if not claimed:
            continue
        entry = entries.get(key)
        tags = entry.get("provenance") if isinstance(entry, dict) else None
        if isinstance(tags, list) and "R" not in tags:
            errors.append(
                f"evidence.capabilities.{key}: declared "
                f"{capabilities.get(key)!r} requires R (recorded real) "
                "evidence; a manifest alone cannot prove it"
            )
    return errors


def validate_manifest(
    manifest: Any,
    *,
    schema: dict[str, Any] | None = None,
) -> list[str]:
    """Return human-readable errors for one manifest (empty list = valid)."""

    if not isinstance(manifest, dict):
        return ["$: manifest must be a JSON object"]
    schema_value = schema if schema is not None else load_schema()
    errors: list[str] = []
    _validate_schema(manifest, schema_value, schema_value, "$", errors)
    errors.extend(_semantic_errors(manifest))
    return errors


def validate_manifest_file(
    path: Path | str,
    *,
    schema: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    try:
        manifest = load_manifest(path)
    except ManifestError as error:
        return None, [str(error)]
    return manifest, validate_manifest(manifest, schema=schema)


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _capability_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    evidence = manifest.get("evidence", {})
    entries = evidence.get("capabilities", {})
    provenance = {
        key: entry.get("provenance", [])
        for key, entry in entries.items()
        if isinstance(entry, dict)
    }
    return {
        "harness": manifest.get("harness"),
        "adapter": (manifest.get("adapter") or {}).get("id"),
        "capabilities": manifest.get("capabilities", {}),
        "provenance": provenance,
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m node.adapters.capabilities",
        description=(
            "Validate Sinan harness capability manifests. Built-ins are "
            "codex and claude; use --manifest for extras such as the "
            "test-only reference adapter. No model or CLI is started."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate manifests and print a PASS/FAIL report (default)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print a machine-readable JSON report instead of text",
    )
    parser.add_argument(
        "--manifest",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "additional manifest path to validate (repeatable); e.g. "
            "node/adapters/reference/capability.json"
        ),
    )
    parser.add_argument(
        "--schema",
        default=str(SCHEMA_PATH),
        metavar="PATH",
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(argv)


def run(argv: Sequence[str] | None = None) -> tuple[int, dict[str, Any], str]:
    """Evaluate manifests; return (exit_code, json_report, text_report)."""

    args = _parse_args(argv)
    schema_path = Path(args.schema)
    try:
        schema = load_schema(schema_path)
    except ManifestError as error:
        report = {
            "ok": False,
            "schema": str(schema_path),
            "manifests": [],
            "errors": [str(error)],
            "summary": {"checked": 0, "valid": 0, "invalid": 0},
        }
        return 1, report, f"error: {error}\n"

    paths = [*BUILTIN_MANIFESTS, *[Path(item) for item in args.manifest]]
    results: list[dict[str, Any]] = []
    for path in paths:
        manifest, errors = validate_manifest_file(path, schema=schema)
        display = _display_path(path)
        if manifest is None:
            results.append(
                {
                    "path": display,
                    "valid": False,
                    "errors": errors,
                }
            )
            continue
        results.append(
            {
                "path": display,
                "valid": not errors,
                "errors": errors,
                **_capability_summary(manifest),
            }
        )
    valid = sum(1 for item in results if item["valid"])
    report = {
        "ok": valid == len(results),
        "schema": _display_path(schema_path),
        "manifests": results,
        "summary": {
            "checked": len(results),
            "valid": valid,
            "invalid": len(results) - valid,
        },
    }
    lines = [
        "capability manifests: "
        f"{len(results)} checked, {valid} valid, {len(results) - valid} invalid"
    ]
    for item in results:
        if item["valid"]:
            caps = item.get("capabilities", {})
            lines.append(
                f"[ok] {item.get('harness')} — {item['path']} "
                f"(steer={caps.get('steer')}, cancel={caps.get('cancel')}, "
                f"writeBoundary={caps.get('writeBoundary')})"
            )
        else:
            lines.append(f"[fail] {item['path']}")
            for error in item["errors"]:
                lines.append(f"  - {error}")
    return (0 if report["ok"] else 1), report, "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    code, report, text = run(argv)
    if "--json" in (list(argv) if argv is not None else sys.argv[1:]):
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(text, end="")
    return code


if __name__ == "__main__":
    sys.exit(main())
