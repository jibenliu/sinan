"""Scenario Pack v1 registry for controlled-execution templates.

Scenario Packs are static, advisory starting templates: they carry a default
instruction, a P3-shaped goal template, a risk level, an honest acceptance
note and fixed approval metadata.  They are never executable, never modify
permissions/approvals and never override the task goal or deployment
verifiers.  Built-in packs ship as JSON files in this package; an optional
custom directory (``AC_SCENARIO_PACKS_DIR``) is validated defensively at load
time and malformed/duplicate packs are ignored with warnings.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from .goal_compiler import (
    CompileValidationError,
    _digest,
    _validate_goal_value,
)


SCHEMA_VERSION = "1"
MAX_PACK_BYTES = 48 * 1024
MAX_REGISTRY_BYTES = 112 * 1024
MAX_PACKS = 32
MAX_TAGS = 16
MAX_TAG_CHARS = 40
MAX_NAME_CHARS = 120
MAX_DESCRIPTION_CHARS = 1000
MAX_INSTRUCTION_CHARS = 8000
MAX_ACCEPTANCE_NOTE_CHARS = 1000
MAX_WARNINGS = 64
MAX_WARNING_CHARS = 300
BUILTIN_PACK_IDS = (
    "controlled-fix",
    "dual-approval",
    "frontend-change",
    "read-only-query",
)

_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_SEMVER_RE = re.compile(
    r"^\d+(?:\.\d+){1,2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
_PACK_FIELDS = {
    "schemaVersion",
    "id",
    "version",
    "name",
    "description",
    "riskLevel",
    "tags",
    "defaultInstruction",
    "goalTemplate",
    "approvalPolicy",
    "acceptanceNote",
}
_PACK_REQUIRED_FIELDS = set(_PACK_FIELDS)
_PACK_ALLOWED_FIELDS = _PACK_FIELDS | {"templateDigest"}
_RISK_LEVELS = {"LOW", "MEDIUM", "HIGH"}
_APPROVAL_POLICY = {"correction": "required", "final": "required"}
_APPROVAL_POLICY_FIELDS = {
    "correction",
    "final",
    "makerChecker",
    "requiredApprovals",
}
_REQUIRED_APPROVALS_DEFAULT = 1
_REQUIRED_APPROVALS_MIN = 1
_REQUIRED_APPROVALS_MAX = 5


class ScenarioPackError(ValueError):
    """Invalid scenario pack definition (custom packs are skipped safely)."""


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _require_text(
    value: Any,
    label: str,
    *,
    max_chars: int,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str):
        raise ScenarioPackError(f"{label} must be a string")
    if "\x00" in value:
        raise ScenarioPackError(f"{label} must not contain NUL")
    if not allow_empty and not value.strip():
        raise ScenarioPackError(f"{label} must not be empty")
    if len(value) > max_chars:
        raise ScenarioPackError(
            f"{label} must be at most {max_chars} characters"
        )
    return value


def validate_scenario_pack(
    value: Any,
    *,
    source: str = "<pack>",
) -> dict[str, Any]:
    """Validate one pack definition and return the normalized full pack.

    The returned pack includes the derived ``templateDigest`` (sha256 of the
    canonical ``goalTemplate``).  Input files must not contain
    ``templateDigest`` or any other unknown/executable field.
    """
    if not isinstance(value, dict):
        raise ScenarioPackError(f"{source}: pack must be a JSON object")
    unknown = sorted(set(value) - _PACK_ALLOWED_FIELDS)
    if unknown:
        raise ScenarioPackError(
            f"{source}: unknown field(s): " + ", ".join(unknown)
        )
    missing = sorted(_PACK_REQUIRED_FIELDS - set(value))
    if missing:
        raise ScenarioPackError(
            f"{source}: missing field(s): " + ", ".join(missing)
        )
    if value["schemaVersion"] != SCHEMA_VERSION:
        raise ScenarioPackError(
            f'{source}: schemaVersion must be "{SCHEMA_VERSION}"'
        )
    pack_id = value["id"]
    if not isinstance(pack_id, str) or not _SLUG_RE.match(pack_id):
        raise ScenarioPackError(
            f"{source}: id must be a lowercase slug (a-z, 0-9, hyphen)"
        )
    version = value["version"]
    if not isinstance(version, str) or not _SEMVER_RE.match(version):
        raise ScenarioPackError(
            f"{source}: version must be semver-ish (e.g. 1.0.0)"
        )
    if len(version) > 64:
        raise ScenarioPackError(f"{source}: version is too long")
    name = _require_text(
        value["name"],
        f"{source}: name",
        max_chars=MAX_NAME_CHARS,
    )
    description = _require_text(
        value["description"],
        f"{source}: description",
        max_chars=MAX_DESCRIPTION_CHARS,
    )
    risk_level = value["riskLevel"]
    if risk_level not in _RISK_LEVELS:
        raise ScenarioPackError(
            f"{source}: riskLevel must be LOW, MEDIUM or HIGH"
        )
    raw_tags = value["tags"]
    if not isinstance(raw_tags, list) or len(raw_tags) > MAX_TAGS:
        raise ScenarioPackError(
            f"{source}: tags must be an array of at most {MAX_TAGS} strings"
        )
    tags: list[str] = []
    for index, tag in enumerate(raw_tags):
        cleaned = _require_text(
            tag,
            f"{source}: tags[{index}]",
            max_chars=MAX_TAG_CHARS,
        ).strip()
        if cleaned and cleaned not in tags:
            tags.append(cleaned)
    default_instruction = _require_text(
        value["defaultInstruction"],
        f"{source}: defaultInstruction",
        max_chars=MAX_INSTRUCTION_CHARS,
    )
    approval = value["approvalPolicy"]
    if not isinstance(approval, dict):
        raise ScenarioPackError(
            f"{source}: approvalPolicy must be an object"
        )
    unknown_approval = sorted(set(approval) - _APPROVAL_POLICY_FIELDS)
    if unknown_approval:
        raise ScenarioPackError(
            f"{source}: unknown approvalPolicy field(s): "
            + ", ".join(unknown_approval)
        )
    for field, expected in _APPROVAL_POLICY.items():
        if field not in approval:
            raise ScenarioPackError(
                f"{source}: approvalPolicy.{field} is required"
            )
        if approval.get(field) != expected:
            raise ScenarioPackError(
                f'{source}: approvalPolicy.{field} must be "{expected}"'
            )
    maker_checker = approval.get("makerChecker", False)
    if not isinstance(maker_checker, bool):
        raise ScenarioPackError(
            f"{source}: approvalPolicy.makerChecker must be a boolean"
        )
    required_approvals = approval.get(
        "requiredApprovals",
        _REQUIRED_APPROVALS_DEFAULT,
    )
    if isinstance(required_approvals, bool) or not isinstance(
        required_approvals, int
    ):
        raise ScenarioPackError(
            f"{source}: approvalPolicy.requiredApprovals must be an integer"
        )
    if not (
        _REQUIRED_APPROVALS_MIN
        <= required_approvals
        <= _REQUIRED_APPROVALS_MAX
    ):
        raise ScenarioPackError(
            f"{source}: approvalPolicy.requiredApprovals must be between "
            f"{_REQUIRED_APPROVALS_MIN} and {_REQUIRED_APPROVALS_MAX}"
        )
    if required_approvals > 1 and not maker_checker:
        raise ScenarioPackError(
            f"{source}: approvalPolicy.requiredApprovals > 1 requires "
            "makerChecker=true"
        )
    acceptance_note = _require_text(
        value["acceptanceNote"],
        f"{source}: acceptanceNote",
        max_chars=MAX_ACCEPTANCE_NOTE_CHARS,
    )
    goal_template = value["goalTemplate"]
    if not isinstance(goal_template, dict):
        raise ScenarioPackError(f"{source}: goalTemplate must be an object")
    # Normalize shorthand string sourceRefs into goal-schema objects so the
    # template is always a valid P3 Goal shape.
    normalized_goal = copy.deepcopy(goal_template)
    if isinstance(normalized_goal.get("sourceRefs"), list):
        normalized_goal["sourceRefs"] = [
            {"ref": item}
            if isinstance(item, str)
            else item
            for item in normalized_goal["sourceRefs"]
        ]
    try:
        _validate_goal_value(
            normalized_goal,
            label="goalTemplate",
            allow_digest=False,
        )
    except CompileValidationError as error:
        raise ScenarioPackError(
            f"{source}: invalid goalTemplate: {error}"
        ) from error
    if not normalized_goal["acceptanceRefs"]:
        raise ScenarioPackError(
            f"{source}: goalTemplate.acceptanceRefs must not be empty"
        )
    if not normalized_goal["sourceRefs"]:
        raise ScenarioPackError(
            f"{source}: goalTemplate.sourceRefs must not be empty"
        )
    # Node P0 treats goal.instructionRef as the authoritative instruction
    # text handed to the agent, so a pack template must carry the same text
    # as defaultInstruction.  Placeholder refs such as
    # ``scenario:<id>@<version>:instruction`` are not runnable and are
    # rejected rather than silently normalized (the derived templateDigest
    # then always covers the actual instruction text).
    instruction_ref = normalized_goal["instructionRef"]
    if instruction_ref != default_instruction:
        hint = ""
        if instruction_ref.startswith("scenario:"):
            hint = (
                " (scenario:* placeholder refs are not runnable; use the "
                "defaultInstruction text)"
            )
        raise ScenarioPackError(
            f"{source}: goalTemplate.instructionRef must equal "
            f"defaultInstruction so agents receive runnable instruction text"
            f"{hint}"
        )
    template_digest = _digest(normalized_goal)
    if "templateDigest" in value:
        supplied_digest = value["templateDigest"]
        if (
            not isinstance(supplied_digest, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", supplied_digest)
        ):
            raise ScenarioPackError(
                f"{source}: templateDigest must be a sha256:<64 hex> string"
            )
        if supplied_digest != template_digest:
            raise ScenarioPackError(
                f"{source}: templateDigest does not match goalTemplate"
            )
    pack = {
        "schemaVersion": SCHEMA_VERSION,
        "id": pack_id,
        "version": version,
        "name": name,
        "description": description,
        "riskLevel": risk_level,
        "tags": tags,
        "defaultInstruction": default_instruction,
        "goalTemplate": normalized_goal,
        "approvalPolicy": {
            "correction": "required",
            "final": "required",
            "makerChecker": maker_checker,
            "requiredApprovals": required_approvals,
        },
        "acceptanceNote": acceptance_note,
        "templateDigest": template_digest,
    }
    if len(_canonical(pack).encode("utf-8")) > MAX_PACK_BYTES:
        raise ScenarioPackError(
            f"{source}: pack exceeds the maximum size of {MAX_PACK_BYTES} bytes"
        )
    return pack


class ScenarioPackRegistry:
    """Validated built-in + custom scenario pack catalog (read-only)."""

    def __init__(
        self,
        packs: list[dict[str, Any]],
        *,
        warnings: list[str] | None = None,
        builtin_count: int = 0,
        custom_count: int = 0,
        custom_dir: str | None = None,
    ) -> None:
        self._packs = {pack["id"]: pack for pack in packs}
        self._ordered = sorted(self._packs.values(), key=lambda item: item["id"])
        self.warnings = list(warnings or [])
        self.builtin_count = builtin_count
        self.custom_count = custom_count
        self.custom_dir = custom_dir

    def list_packs(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(pack) for pack in self._ordered]

    def get(self, pack_id: str) -> dict[str, Any] | None:
        if not isinstance(pack_id, str):
            return None
        pack = self._packs.get(pack_id)
        return copy.deepcopy(pack) if pack is not None else None

    def has(self, pack_id: str) -> bool:
        return isinstance(pack_id, str) and pack_id in self._packs

    def count(self) -> int:
        return len(self._ordered)

    def status(self) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "count": len(self._ordered),
            "builtinCount": self.builtin_count,
            "customCount": self.custom_count,
            "warnings": list(self.warnings),
        }


def _default_builtin_dir() -> Path:
    return Path(__file__).resolve().parent / "scenario_packs"


def _warn(warnings: list[str], message: str) -> None:
    if len(warnings) >= MAX_WARNINGS:
        return
    clipped = _clip(message, MAX_WARNING_CHARS)
    if clipped not in warnings:
        warnings.append(clipped)


def load_scenario_packs(
    custom_dir: str | os.PathLike[str] | None = None,
    *,
    builtin_dir: str | os.PathLike[str] | None = None,
) -> ScenarioPackRegistry:
    """Load built-in packs then optional validated custom packs.

    Built-in packs are authoritative and always loaded; an invalid built-in
    pack is a programming/packaging error and raises.  Custom packs are
    defensive: missing directories, invalid JSON, schema violations, duplicate
    ids and oversized/capped entries are skipped with bounded warnings.
    """
    warnings: list[str] = []
    packs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    total_bytes = 0
    package_dir = Path(builtin_dir) if builtin_dir is not None else _default_builtin_dir()
    builtin_files = sorted(package_dir.glob("*.json"))
    if not builtin_files:
        raise ScenarioPackError(
            f"no built-in scenario packs found in {package_dir}"
        )
    for path in builtin_files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pack = validate_scenario_pack(data, source=f"built-in {path.name}")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ScenarioPackError) as error:
            raise ScenarioPackError(
                f"invalid built-in scenario pack {path.name}: {error}"
            ) from error
        if pack["id"] in seen_ids:
            raise ScenarioPackError(
                f"duplicate built-in scenario pack id: {pack['id']}"
            )
        seen_ids.add(pack["id"])
        packs.append(pack)
        total_bytes += len(_canonical(pack).encode("utf-8"))
    builtin_count = len(packs)

    custom_count = 0
    custom_dir_text: str | None = None
    if custom_dir is not None and str(custom_dir).strip():
        custom_path = Path(custom_dir)
        custom_dir_text = str(custom_path)
        if not custom_path.exists() or not custom_path.is_dir():
            _warn(
                warnings,
                f"custom scenario pack directory not found or not a directory: {custom_path}",
            )
        else:
            try:
                custom_files = sorted(
                    path for path in custom_path.glob("*.json") if path.is_file()
                )
            except OSError as error:
                _warn(
                    warnings,
                    f"cannot list custom scenario pack directory: {error}",
                )
                custom_files = []
            if len(custom_files) == 0:
                _warn(
                    warnings,
                    f"custom scenario pack directory contains no *.json files: {custom_path}",
                )
            for path in custom_files:
                if len(packs) >= MAX_PACKS:
                    _warn(
                        warnings,
                        f"scenario pack count cap ({MAX_PACKS}) reached; skipped {path.name}",
                    )
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    pack = validate_scenario_pack(data, source=path.name)
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
                    _warn(warnings, f"skipped {path.name}: cannot load pack: {error}")
                    continue
                except ScenarioPackError as error:
                    _warn(warnings, f"skipped {path.name}: {error}")
                    continue
                pack_id = pack["id"]
                if pack_id in seen_ids:
                    if pack_id in BUILTIN_PACK_IDS:
                        _warn(
                            warnings,
                            f"skipped {path.name}: duplicate id “{pack_id}” conflicts with a built-in pack; built-in wins",
                        )
                    else:
                        _warn(
                            warnings,
                            f"skipped {path.name}: duplicate scenario pack id “{pack_id}”",
                        )
                    continue
                pack_bytes = len(_canonical(pack).encode("utf-8"))
                if total_bytes + pack_bytes > MAX_REGISTRY_BYTES:
                    _warn(
                        warnings,
                        f"skipped {path.name}: scenario pack registry size cap "
                        f"({MAX_REGISTRY_BYTES} bytes) reached",
                    )
                    continue
                seen_ids.add(pack_id)
                packs.append(pack)
                total_bytes += pack_bytes
                custom_count += 1

    return ScenarioPackRegistry(
        packs,
        warnings=warnings,
        builtin_count=builtin_count,
        custom_count=custom_count,
        custom_dir=custom_dir_text,
    )


def load_registry_from_env() -> ScenarioPackRegistry:
    """Load the registry using ``AC_SCENARIO_PACKS_DIR`` when configured."""
    raw = os.environ.get("AC_SCENARIO_PACKS_DIR")
    custom = raw.strip() if isinstance(raw, str) and raw.strip() else None
    return load_scenario_packs(custom)


def scenario_pack_origin_from_row(
    row: Mapping[str, Any] | Any,
    *,
    registry: ScenarioPackRegistry | None = None,
) -> dict[str, Any] | None:
    """Return the stable task origin projection from a task row.

    Returns ``None`` for tasks created without a scenario pack.  The stored
    id/version/name/risk/templateDigest snapshot is used so the origin stays
    stable even if custom packs later change; a matching loaded registry is
    only used as a fallback for legacy rows missing snapshot columns.
    """
    try:
        keys = row.keys()
    except AttributeError:
        keys = row
    def field(name: str) -> Any:
        if name not in keys:
            return None
        try:
            return row[name]
        except (KeyError, IndexError, TypeError):
            return None

    pack_id = field("scenario_pack_id")
    if not isinstance(pack_id, str) or not pack_id:
        return None
    version = field("scenario_pack_version")
    name = field("scenario_pack_name")
    risk_level = field("scenario_pack_risk_level")
    template_digest = field("scenario_pack_template_digest")
    if registry is not None:
        pack = registry.get(pack_id)
        if pack is not None and (version is None or pack["version"] == version):
            name = name or pack["name"]
            risk_level = risk_level or pack["riskLevel"]
            template_digest = template_digest or pack["templateDigest"]
    return {
        "id": pack_id,
        "version": version,
        "name": name,
        "riskLevel": risk_level,
        "templateDigest": template_digest,
    }


__all__ = [
    "SCHEMA_VERSION",
    "ScenarioPackError",
    "ScenarioPackRegistry",
    "load_scenario_packs",
    "load_registry_from_env",
    "scenario_pack_origin_from_row",
    "validate_scenario_pack",
]
