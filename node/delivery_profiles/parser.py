"""Strict parsing and validation for delivery profile contracts.

All functions validate untrusted or project-override JSON and fail closed with
``DeliveryProfileError``. They operate only on the immutable value objects in
``node.delivery_profiles.contract`` and are re-exported by
``node.delivery_profiles`` for backward compatibility.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from node.core.application.check_registry import supported_kinds as registered_check_kinds

from node.delivery_profiles.contract import (
    CitationPolicy,
    DELIVERY_TYPES,
    DeliveryProfile,
    DeliveryProfileCatalog,
    DeliveryProfileError,
    MaterialPolicy,
    SCHEMA_VERSION,
    _CITATION_POLICY_FIELDS,
    _CONTROL_RE,
    _DEFAULT_MATERIAL_ID_PATTERN,
    _FALLBACK_DOCUMENT,
    _LEGACY_SUFFIX_RE,
    _MATERIAL_POLICY_DEFAULTS,
    _MATERIAL_POLICY_FIELDS,
    _MATERIAL_POLICY_RANGES,
    _MAX_ACCEPTANCE_CHECKS,
    _MAX_PROFILES,
    _MAX_SCOPES,
    _MAX_SECTIONS,
    _OVERRIDABLE_FIELDS,
    _PLACEHOLDER_RE,
    _PROFILE_FIELDS,
    _PROFILE_ID_RE,
    _PROJECT_OVERRIDE_FIELDS,
    _PROJECT_PROFILE_FIELDS,
    _SECTION_MAX_CHARS,
    _TEMPLATE_MAX_CHARS,
    _TOP_FIELDS,
    _VERSION_RE,
    _WINDOWS_DRIVE_RE,
    _localized,
    _localized_default,
    _path_error,
    _scope_covers,
)


def _require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise DeliveryProfileError(f"{label} must be an object")
    return value


def _reject_unknown(
    value: Mapping[str, Any], allowed: frozenset[str], label: str
) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise DeliveryProfileError(
            f"{label} has unknown field(s): " + ", ".join(unknown)
        )


def _localized_field(
    value: Any,
    label: str,
    *,
    required: bool,
) -> dict[str, str]:
    mapping = _require_mapping(value, label)
    _reject_unknown(mapping, frozenset({"en", "zh"}), label)
    result: dict[str, str] = {}
    for language in ("en", "zh"):
        text = mapping.get(language)
        if not isinstance(text, str):
            raise DeliveryProfileError(f"{label}.{language} must be a string")
        if len(text) > _TEMPLATE_MAX_CHARS:
            raise DeliveryProfileError(
                f"{label}.{language} must be at most {_TEMPLATE_MAX_CHARS} characters"
            )
        if _CONTROL_RE.search(text):
            raise DeliveryProfileError(
                f"{label}.{language} must not contain control characters"
            )
        if required and not text.strip():
            raise DeliveryProfileError(
                f"{label}.{language} must not be empty"
            )
        result[language] = text
    return result


def _validate_template(
    template: Mapping[str, str],
    label: str,
    *,
    analysis: bool,
) -> None:
    for language, text in template.items():
        names = set(_PLACEHOLDER_RE.findall(text))
        unknown = sorted(names - {"path", "sections"})
        if unknown:
            raise DeliveryProfileError(
                f"{label}.{language} uses unknown placeholder(s): "
                + ", ".join("{" + name + "}" for name in unknown)
            )
    if analysis:
        missing = {"path", "sections"} - set(_PLACEHOLDER_RE.findall(template["en"]))
        if missing:
            raise DeliveryProfileError(
                f"{label}.en must reference "
                + " and ".join("{" + name + "}" for name in sorted(missing))
            )
        missing = {"path", "sections"} - set(_PLACEHOLDER_RE.findall(template["zh"]))
        if missing:
            raise DeliveryProfileError(
                f"{label}.zh must reference "
                + " and ".join("{" + name + "}" for name in sorted(missing))
            )


def _parse_sections(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > _MAX_SECTIONS:
        raise DeliveryProfileError(
            f"{label} must be an array of at most {_MAX_SECTIONS} section keywords"
        )
    sections: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item:
            raise DeliveryProfileError(
                f"{label}[{index}] must be a non-empty section keyword"
            )
        if len(item) > _SECTION_MAX_CHARS:
            raise DeliveryProfileError(
                f"{label}[{index}] must be at most {_SECTION_MAX_CHARS} characters"
            )
        if item != item.strip():
            raise DeliveryProfileError(
                f"{label}[{index}] must not have leading or trailing whitespace"
            )
        if _CONTROL_RE.search(item):
            raise DeliveryProfileError(
                f"{label}[{index}] must not contain control characters"
            )
        if any(not part.strip() for part in item.split("|")):
            raise DeliveryProfileError(
                f"{label}[{index}] must not contain empty '|' alternatives"
            )
        if item in seen:
            raise DeliveryProfileError(
                f"{label}[{index}] duplicates section keyword {item!r}"
            )
        seen.add(item)
        sections.append(item)
    return tuple(sections)


def _parse_citation_policy(
    value: Any, label: str, *, delivery_type: str
) -> CitationPolicy:
    mapping = _require_mapping(value, label)
    _reject_unknown(mapping, _CITATION_POLICY_FIELDS, label)
    mode = mapping.get("mode")
    if mode not in {"none", "required"}:
        raise DeliveryProfileError(f"{label}.mode must be 'none' or 'required'")
    pattern = mapping.get("materialIdPattern", _DEFAULT_MATERIAL_ID_PATTERN)
    if not isinstance(pattern, str) or not pattern or len(pattern) > 256:
        raise DeliveryProfileError(
            f"{label}.materialIdPattern must be a non-empty pattern string"
        )
    try:
        compiled = re.compile(pattern)
    except re.error as error:
        raise DeliveryProfileError(
            f"{label}.materialIdPattern is not a valid regular expression: {error}"
        ) from error
    if compiled.search("material:0123456789abcdef") is None:
        raise DeliveryProfileError(
            f"{label}.materialIdPattern must match material ids such as "
            "'material:0123456789abcdef'"
        )
    instruction = _localized_field(
        mapping.get("instruction"),
        f"{label}.instruction",
        required=(mode == "required"),
    )
    if delivery_type == "analysis" and mode != "required":
        raise DeliveryProfileError(
            f"{label}.mode must be 'required' for analysis delivery profiles"
        )
    if delivery_type == "code" and mode != "none":
        raise DeliveryProfileError(
            f"{label}.mode must be 'none' for code delivery profiles"
        )
    return CitationPolicy(
        mode=mode,
        material_id_pattern=pattern,
        instruction=instruction,
    )


def _parse_material_policy(
    value: Any, label: str, *, delivery_type: str
) -> MaterialPolicy:
    mapping = _require_mapping(value, label)
    _reject_unknown(mapping, _MATERIAL_POLICY_FIELDS, label)
    missing = sorted(_MATERIAL_POLICY_FIELDS - set(mapping))
    if missing:
        raise DeliveryProfileError(
            f"{label} is missing field(s): " + ", ".join(missing)
        )
    attach = mapping["attachResolvedMaterials"]
    if not isinstance(attach, bool):
        raise DeliveryProfileError(
            f"{label}.attachResolvedMaterials must be a boolean"
        )
    numbers: dict[str, int] = {}
    for name, (low, high) in _MATERIAL_POLICY_RANGES.items():
        raw = mapping[name]
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise DeliveryProfileError(f"{label}.{name} must be an integer")
        if raw < low or raw > high:
            raise DeliveryProfileError(
                f"{label}.{name} must be between {low} and {high}"
            )
        numbers[name] = raw
    if numbers["promptBudgetChars"] > numbers["instructionMaxChars"]:
        raise DeliveryProfileError(
            f"{label}.promptBudgetChars must not exceed instructionMaxChars"
        )
    if numbers["appendixLimitChars"] > numbers["promptBudgetChars"]:
        raise DeliveryProfileError(
            f"{label}.appendixLimitChars must not exceed promptBudgetChars"
        )
    if delivery_type == "analysis" and not attach:
        raise DeliveryProfileError(
            f"{label}.attachResolvedMaterials must be true for analysis delivery profiles"
        )
    return MaterialPolicy(
        attach_resolved_materials=attach,
        max_materials=numbers["maxMaterials"],
        prompt_budget_chars=numbers["promptBudgetChars"],
        instruction_max_chars=numbers["instructionMaxChars"],
        excerpt_max_chars=numbers["excerptMaxChars"],
        appendix_limit_chars=numbers["appendixLimitChars"],
    )


def _parse_acceptance_checks(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > _MAX_ACCEPTANCE_CHECKS:
        raise DeliveryProfileError(
            f"{label} must be an array of at most {_MAX_ACCEPTANCE_CHECKS} "
            "check kinds"
        )
    supported = set(registered_check_kinds())
    checks: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or item not in supported:
            raise DeliveryProfileError(
                f"{label}[{index}] must be a CheckRegistry kind; supported kinds: "
                + ", ".join(sorted(supported))
            )
        if item in checks:
            raise DeliveryProfileError(
                f"{label}[{index}] duplicates check kind {item!r}"
            )
        checks.append(item)
    return tuple(checks)


def _parse_profile(item: Any, *, source: str) -> DeliveryProfile:
    mapping = _require_mapping(item, "delivery profile")
    profile_id = mapping.get("id")
    label = (
        f"delivery profile {profile_id!r}"
        if isinstance(profile_id, str) and profile_id
        else "delivery profile"
    )
    _reject_unknown(mapping, _PROFILE_FIELDS, label)
    if not isinstance(profile_id, str) or not _PROFILE_ID_RE.fullmatch(profile_id):
        raise DeliveryProfileError(
            f"{label}.id must be a lowercase profile identifier (for example "
            "'analysis-doc')"
        )
    version = mapping.get("version")
    if not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
        raise DeliveryProfileError(f"{label}.version must be a string such as '1'")
    delivery_type = mapping.get("deliveryType")
    if delivery_type not in DELIVERY_TYPES:
        raise DeliveryProfileError(
            f"{label}.deliveryType must be one of: " + ", ".join(DELIVERY_TYPES)
        )
    analysis = delivery_type == "analysis"

    default_output_path = mapping.get("defaultOutputPath")
    if default_output_path is not None:
        problem = _path_error(default_output_path)
        if problem is not None:
            raise DeliveryProfileError(
                f"{label}.defaultOutputPath {problem}"
            )
    if analysis and not isinstance(default_output_path, str):
        raise DeliveryProfileError(
            f"{label}.defaultOutputPath is required for analysis delivery profiles"
        )
    if not analysis and default_output_path is not None:
        raise DeliveryProfileError(
            f"{label}.defaultOutputPath must be null for code delivery profiles"
        )

    output_pattern = mapping.get("outputPattern")
    if output_pattern is not None:
        if not isinstance(output_pattern, str) or not output_pattern:
            raise DeliveryProfileError(
                f"{label}.outputPattern must be a non-empty regular expression string"
            )
        if len(output_pattern) > 512:
            raise DeliveryProfileError(
                f"{label}.outputPattern must be at most 512 characters"
            )
        if not (output_pattern.startswith("^") and output_pattern.endswith("$")):
            raise DeliveryProfileError(
                f"{label}.outputPattern must be anchored with '^' and '$'"
            )
        try:
            compiled_pattern = re.compile(output_pattern)
        except re.error as error:
            raise DeliveryProfileError(
                f"{label}.outputPattern is not a valid regular expression: {error}"
            ) from error
    else:
        compiled_pattern = None
    if analysis and compiled_pattern is None:
        raise DeliveryProfileError(
            f"{label}.outputPattern is required for analysis delivery profiles"
        )
    if not analysis and compiled_pattern is not None:
        raise DeliveryProfileError(
            f"{label}.outputPattern must be null for code delivery profiles"
        )
    if analysis and compiled_pattern is not None and isinstance(default_output_path, str):
        if compiled_pattern.fullmatch(default_output_path) is None:
            raise DeliveryProfileError(
                f"{label}.defaultOutputPath {default_output_path!r} must match "
                "outputPattern"
            )

    scopes_raw = mapping.get("allowedWriteScopes")
    if not isinstance(scopes_raw, list) or len(scopes_raw) > _MAX_SCOPES:
        raise DeliveryProfileError(
            f"{label}.allowedWriteScopes must be an array of at most "
            f"{_MAX_SCOPES} repo-relative paths"
        )
    scopes: list[str] = []
    for index, scope in enumerate(scopes_raw):
        problem = _path_error(scope, allow_prefix=True)
        if problem is not None:
            raise DeliveryProfileError(
                f"{label}.allowedWriteScopes[{index}] {problem}"
            )
        if scope in scopes:
            raise DeliveryProfileError(
                f"{label}.allowedWriteScopes[{index}] duplicates {scope!r}"
            )
        scopes.append(scope)
    if analysis and not scopes:
        raise DeliveryProfileError(
            f"{label}.allowedWriteScopes must not be empty for analysis delivery profiles"
        )
    if analysis and isinstance(default_output_path, str):
        if not any(_scope_covers(scope, default_output_path) for scope in scopes):
            raise DeliveryProfileError(
                f"{label}.allowedWriteScopes must cover defaultOutputPath "
                f"{default_output_path!r}"
            )

    template = _localized_field(
        mapping.get("instructionTemplate"),
        f"{label}.instructionTemplate",
        required=analysis,
    )
    _validate_template(
        template, f"{label}.instructionTemplate", analysis=analysis
    )

    required_sections = _parse_sections(
        mapping.get("requiredSections"),
        f"{label}.requiredSections",
    )
    if analysis and not required_sections:
        raise DeliveryProfileError(
            f"{label}.requiredSections must not be empty for analysis delivery profiles"
        )

    citation_policy = _parse_citation_policy(
        mapping.get("citationPolicy"),
        f"{label}.citationPolicy",
        delivery_type=delivery_type,
    )
    default_acceptance_checks = _parse_acceptance_checks(
        mapping.get("defaultAcceptanceChecks"),
        f"{label}.defaultAcceptanceChecks",
    )
    material_policy = _parse_material_policy(
        mapping.get("materialPolicy"),
        f"{label}.materialPolicy",
        delivery_type=delivery_type,
    )

    legacy_suffix = mapping.get("legacySourceRefSuffix")
    if legacy_suffix is not None:
        if not isinstance(legacy_suffix, str) or not _LEGACY_SUFFIX_RE.fullmatch(
            legacy_suffix
        ):
            raise DeliveryProfileError(
                f"{label}.legacySourceRefSuffix must be null or a '#'-prefixed "
                "identifier token"
            )

    return DeliveryProfile(
        id=profile_id,
        version=version,
        delivery_type=delivery_type,
        default_output_path=default_output_path,
        output_pattern=output_pattern,
        allowed_write_scopes=tuple(scopes),
        instruction_template=template,
        required_sections=required_sections,
        citation_policy=citation_policy,
        default_acceptance_checks=default_acceptance_checks,
        material_policy=material_policy,
        legacy_source_ref_suffix=legacy_suffix,
        source=source,
    )


def _parse_catalog(document: Any, *, source: str = "builtin") -> DeliveryProfileCatalog:
    mapping = _require_mapping(document, "delivery profiles document")
    _reject_unknown(mapping, _TOP_FIELDS, "delivery profiles document")
    if mapping.get("schemaVersion") != SCHEMA_VERSION:
        raise DeliveryProfileError(
            f"delivery profiles schemaVersion must be {SCHEMA_VERSION!r}"
        )
    raw_profiles = mapping.get("profiles")
    if (
        not isinstance(raw_profiles, list)
        or not 1 <= len(raw_profiles) <= _MAX_PROFILES
    ):
        raise DeliveryProfileError(
            f"delivery profiles must contain 1 to {_MAX_PROFILES} profiles"
        )
    profiles: list[DeliveryProfile] = []
    seen_refs: set[str] = set()
    for item in raw_profiles:
        profile = _parse_profile(item, source=source)
        if profile.ref in seen_refs:
            raise DeliveryProfileError(
                f"duplicate delivery profile {profile.ref}"
            )
        seen_refs.add(profile.ref)
        profiles.append(profile)
    return DeliveryProfileCatalog(
        schema_version=SCHEMA_VERSION,
        profiles=tuple(profiles),
        disabled_ids=frozenset(),
    )


def _read_catalog_file(path: Path) -> DeliveryProfileCatalog:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as error:
        raise DeliveryProfileError(
            f"cannot read delivery profiles: {error}"
        ) from error
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as error:
        raise DeliveryProfileError(
            f"delivery profiles is not valid JSON: {error}"
        ) from error
    return _parse_catalog(document, source="builtin")
