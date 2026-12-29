"""Versioned, data-driven delivery profiles for task planning and the web UI.

The shared contract lives in ``contracts/delivery_profiles/v1.json`` and is also
consumed by ``clients/web/server/`` (read-only) and the browser wizard. This
package loads and strictly validates that contract, renders locale-aware
instructions from it, and resolves project-profile overrides.

The loader and compatibility facade live in this ``__init__``; the immutable
data model, constants and embedded defaults live in
:mod:`node.delivery_profiles.contract`, and strict parsing/validation lives in
:mod:`node.delivery_profiles.parser`. Every historical module-level name is
re-exported from ``node.delivery_profiles``.

Built-in profiles (v1):

* ``code@v1`` — normal code-change delivery (default; no output path).
* ``analysis-doc@v1`` — technical-analysis Markdown delivery (default output
  ``docs/analysis.md``; section keywords and citation policy come from the
  profile, not from planner/UI magic strings).

A project profile (``--project-profile``) may select/enable profiles or
override safe fields inside its ``deliveryProfiles`` mapping::

    "deliveryProfiles": {
      "analysis-doc": {
        "version": "1",
        "defaultOutputPath": "reports/design.md",
        "allowedWriteScopes": ["reports/"]
      }
    }

Identity/routing fields (``id``, ``version``, ``deliveryType`` and
``legacySourceRefSuffix``) are not overridable. ``enabled: false`` disables a
profile in the resolved catalog (``code`` cannot be disabled).

If the shared contract file is absent (for example a deployment image that only
copies ``node/``), the identical built-in defaults embedded in
:mod:`node.delivery_profiles.contract` are used so the node never depends on a
missing file at runtime. When the file exists but is invalid, loading fails
closed with ``DeliveryProfileError``.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Mapping

# This package lives in ``node/delivery_profiles/``; ``PACKAGE_ROOT`` keeps its
# historical value (the ``node/`` package root) so ``REPO_ROOT`` and
# ``DEFAULT_DATA_PATH`` are unchanged.
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE_ROOT.parent
DEFAULT_DATA_PATH = REPO_ROOT / "contracts" / "delivery_profiles" / "v1.json"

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
from node.delivery_profiles.parser import (
    _localized_field,
    _parse_acceptance_checks,
    _parse_catalog,
    _parse_citation_policy,
    _parse_material_policy,
    _parse_profile,
    _parse_sections,
    _read_catalog_file,
    _reject_unknown,
    _require_mapping,
    _validate_template,
)


_DEFAULT_CATALOG: DeliveryProfileCatalog | None = None


def load_delivery_profiles(
    path: str | Path | None = None,
) -> DeliveryProfileCatalog:
    """Load and strictly validate the shared DeliveryProfile contract.

    ``path`` loads that file explicitly (invalid/missing files raise). Without
    ``path`` the shared ``contracts/delivery_profiles/v1.json`` is loaded; if it
    is absent, the identical embedded built-in defaults are used.
    """

    global _DEFAULT_CATALOG
    if path is not None:
        return _read_catalog_file(Path(path))
    if _DEFAULT_CATALOG is None:
        if DEFAULT_DATA_PATH.is_file():
            _DEFAULT_CATALOG = _read_catalog_file(DEFAULT_DATA_PATH)
        else:
            _DEFAULT_CATALOG = _parse_catalog(
                _FALLBACK_DOCUMENT, source="builtin"
            )
    return _DEFAULT_CATALOG


def known_delivery_types(
    catalog: DeliveryProfileCatalog | None = None,
) -> tuple[str, ...]:
    active = catalog or load_delivery_profiles()
    return active.delivery_types()


def profile_for_delivery_type(
    delivery_type: str,
    *,
    catalog: DeliveryProfileCatalog | None = None,
) -> DeliveryProfile | None:
    active = catalog or load_delivery_profiles()
    return active.by_delivery_type(delivery_type)


def profile_for_legacy_source_ref(
    source_ref: str,
    *,
    catalog: DeliveryProfileCatalog | None = None,
) -> DeliveryProfile | None:
    """Return the profile whose legacy sourceRef suffix matches ``source_ref``."""

    if not isinstance(source_ref, str) or not source_ref:
        return None
    active = catalog or load_delivery_profiles()
    for profile in active.profiles:
        suffix = profile.legacy_source_ref_suffix
        if suffix and source_ref.endswith(suffix):
            return profile
    return None


DELIVERY_PROFILE_SOURCE_REF_PREFIX = "delivery-profile:"


def profile_for_source_ref(
    source_ref: str,
    *,
    catalog: DeliveryProfileCatalog | None = None,
) -> DeliveryProfile | None:
    """Resolve a current ``delivery-profile:<id>@v<version>`` sourceRef.

    This is the provenance convention written by the simple-mode wizard. An
    unknown id/version returns ``None`` so callers fall back to explicit
    ``deliveryType`` or ``code``.
    """

    if not isinstance(source_ref, str) or not source_ref.startswith(
        DELIVERY_PROFILE_SOURCE_REF_PREFIX
    ):
        return None
    ref = source_ref[len(DELIVERY_PROFILE_SOURCE_REF_PREFIX):].strip()
    if not ref:
        return None
    active = catalog or load_delivery_profiles()
    return active.get(ref)


def _merge_profile_document(
    base: Mapping[str, Any], override: Mapping[str, Any]
) -> dict[str, Any]:
    merged = copy.deepcopy(dict(base))
    for key in ("instructionTemplate", "materialPolicy"):
        if key in override:
            current = merged.get(key)
            value = override[key]
            if isinstance(value, Mapping) and isinstance(current, Mapping):
                merged[key] = {**current, **copy.deepcopy(dict(value))}
            else:
                merged[key] = copy.deepcopy(value)
    if "citationPolicy" in override:
        current = merged.get("citationPolicy")
        value = override["citationPolicy"]
        if isinstance(value, Mapping) and isinstance(current, Mapping):
            combined = {**current, **copy.deepcopy(dict(value))}
            if isinstance(value.get("instruction"), Mapping):
                base_instruction = current.get("instruction")
                combined["instruction"] = {
                    **(
                        copy.deepcopy(dict(base_instruction))
                        if isinstance(base_instruction, Mapping)
                        else {}
                    ),
                    **copy.deepcopy(dict(value["instruction"])),
                }
            merged["citationPolicy"] = combined
        else:
            merged["citationPolicy"] = copy.deepcopy(value)
    for key in (
        "defaultOutputPath",
        "outputPattern",
        "allowedWriteScopes",
        "requiredSections",
        "defaultAcceptanceChecks",
    ):
        if key in override:
            merged[key] = copy.deepcopy(override[key])
    return merged


def apply_delivery_profile_overrides(
    catalog: DeliveryProfileCatalog,
    overrides: Mapping[str, Any],
) -> DeliveryProfileCatalog:
    """Apply a project profile ``deliveryProfiles`` mapping to ``catalog``.

    Keys name a built-in profile id. ``version`` pins/validates the built-in
    version, ``enabled`` (default true) selects it, and the safe fields listed
    in ``_OVERRIDABLE_FIELDS`` replace/merge the built-in values. Identity and
    routing fields cannot be overridden; unknown fields and unsafe paths fail
    closed.
    """

    if overrides is None:
        return catalog
    if not isinstance(overrides, Mapping):
        raise DeliveryProfileError("deliveryProfiles must be an object")
    replacements: dict[str, DeliveryProfile | None] = {}
    for key, raw in overrides.items():
        if not isinstance(key, str) or not key.strip():
            raise DeliveryProfileError(
                "deliveryProfiles keys must be profile identifiers"
            )
        base = catalog.get(key)
        if base is None:
            raise DeliveryProfileError(f"unknown delivery profile {key!r}")
        entry = _require_mapping(raw, f"deliveryProfiles[{key!r}]")
        _reject_unknown(entry, _PROJECT_OVERRIDE_FIELDS, f"deliveryProfiles[{key!r}]")
        if "version" in entry:
            version = entry["version"]
            if not isinstance(version, str) or version != base.version:
                raise DeliveryProfileError(
                    f"deliveryProfiles[{key!r}].version must match the "
                    f"built-in version {base.version!r}"
                )
        enabled = entry.get("enabled", True)
        if not isinstance(enabled, bool):
            raise DeliveryProfileError(
                f"deliveryProfiles[{key!r}].enabled must be a boolean"
            )
        if base.id == "code" and not enabled:
            raise DeliveryProfileError("delivery profile 'code' cannot be disabled")
        override_fields = {
            field_name: value
            for field_name, value in entry.items()
            if field_name not in {"enabled", "version"}
        }
        document = _merge_profile_document(base.to_dict(), override_fields)
        profile = _parse_profile(document, source="project")
        if profile.ref != base.ref:
            raise DeliveryProfileError(
                f"deliveryProfiles[{key!r}] cannot change profile identity"
            )
        replacements[base.ref] = profile if enabled else None
    profiles: list[DeliveryProfile] = []
    disabled: set[str] = set(catalog.disabled_ids)
    for base in catalog.profiles:
        if base.ref in replacements:
            replacement = replacements[base.ref]
            if replacement is None:
                disabled.add(base.id)
                continue
            profiles.append(replacement)
        else:
            if base.id in disabled:
                continue
            profiles.append(base)
    if not any(profile.id == "code" for profile in profiles):
        raise DeliveryProfileError("delivery profile 'code' must be enabled")
    return DeliveryProfileCatalog(
        schema_version=catalog.schema_version,
        profiles=tuple(profiles),
        disabled_ids=frozenset(disabled),
    )


def _project_override_mapping(
    profile_or_path: Any,
) -> Mapping[str, Any]:
    if isinstance(profile_or_path, Mapping):
        if set(profile_or_path) <= _PROJECT_PROFILE_FIELDS and (
            "schemaVersion" in profile_or_path
            or "deliveryProfiles" in profile_or_path
        ):
            overrides = profile_or_path.get("deliveryProfiles", {})
            if overrides is None:
                return {}
            if not isinstance(overrides, Mapping):
                raise DeliveryProfileError(
                    "project profile deliveryProfiles must be an object"
                )
            return overrides
        return profile_or_path
    from node.workspace.project_profile import load_project_profile

    if isinstance(profile_or_path, (str, os.PathLike)):
        loaded = load_project_profile(profile_or_path)
    elif hasattr(profile_or_path, "path"):
        loaded = load_project_profile(profile_or_path.path)
    else:
        raise DeliveryProfileError(
            "project delivery profiles require a project profile path, "
            "ProjectProfile or deliveryProfiles mapping"
        )
    try:
        document = json.loads(Path(loaded.path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise DeliveryProfileError(
            f"cannot read project profile deliveryProfiles: {error}"
        ) from error
    if not isinstance(document, Mapping):
        raise DeliveryProfileError("project profile must be a JSON object")
    overrides = document.get("deliveryProfiles", {})
    if overrides is None:
        return {}
    if not isinstance(overrides, Mapping):
        raise DeliveryProfileError("project profile deliveryProfiles must be an object")
    return overrides


def resolve_project_delivery_profiles(
    profile_or_path: Any,
    *,
    catalog: DeliveryProfileCatalog | None = None,
) -> DeliveryProfileCatalog:
    """Resolve the built-in catalog with a project profile's overrides.

    Accepts a project profile file path, a loaded ``ProjectProfile`` object or
    a project profile document / raw ``deliveryProfiles`` mapping. File and
    object inputs are validated by ``load_project_profile`` before overrides are
    applied.
    """

    overrides = _project_override_mapping(profile_or_path)
    base = catalog if catalog is not None else load_delivery_profiles()
    return apply_delivery_profile_overrides(base, overrides)


def clear_delivery_profile_cache() -> None:
    """Drop the cached default catalog (used by tests and long-lived tools)."""

    global _DEFAULT_CATALOG
    _DEFAULT_CATALOG = None
