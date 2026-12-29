"""Data model, constants and embedded defaults for delivery profiles.

The shared contract lives in ``contracts/delivery_profiles/v1.json``. This
module holds the immutable value objects and schema constants used by the
strict parser and the public loader facade (``node.delivery_profiles``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

SCHEMA_VERSION = "1"

DELIVERY_TYPES = ("code", "analysis")

_PROFILE_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){0,2}$")
_LEGACY_SUFFIX_RE = re.compile(r"^#[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TEMPLATE_MAX_CHARS = 4000
_SECTION_MAX_CHARS = 128
_MAX_SECTIONS = 64
_MAX_SCOPES = 64
_MAX_ACCEPTANCE_CHECKS = 32
_MAX_PROFILES = 32

_TOP_FIELDS = frozenset({"schemaVersion", "profiles"})
_PROFILE_FIELDS = frozenset(
    {
        "id",
        "version",
        "deliveryType",
        "defaultOutputPath",
        "outputPattern",
        "allowedWriteScopes",
        "instructionTemplate",
        "requiredSections",
        "citationPolicy",
        "defaultAcceptanceChecks",
        "materialPolicy",
        "legacySourceRefSuffix",
    }
)
_OVERRIDABLE_FIELDS = frozenset(
    {
        "defaultOutputPath",
        "outputPattern",
        "allowedWriteScopes",
        "instructionTemplate",
        "requiredSections",
        "citationPolicy",
        "defaultAcceptanceChecks",
        "materialPolicy",
    }
)
_PROJECT_OVERRIDE_FIELDS = _OVERRIDABLE_FIELDS | frozenset({"enabled", "version"})
_PROJECT_PROFILE_FIELDS = frozenset(
    {
        "schemaVersion",
        "projectId",
        "source",
        "baseRef",
        "workspace",
        "outputDir",
        "assertionPacks",
        "assertionMapping",
        "testRunnerConfig",
        "deliveryProfiles",
    }
)
_CITATION_POLICY_FIELDS = frozenset({"mode", "materialIdPattern", "instruction"})
_MATERIAL_POLICY_FIELDS = frozenset(
    {
        "attachResolvedMaterials",
        "maxMaterials",
        "promptBudgetChars",
        "instructionMaxChars",
        "excerptMaxChars",
        "appendixLimitChars",
    }
)
_MATERIAL_POLICY_DEFAULTS: dict[str, Any] = {
    "attachResolvedMaterials": True,
    "maxMaterials": 8,
    "promptBudgetChars": 7400,
    "instructionMaxChars": 8000,
    "excerptMaxChars": 500,
    "appendixLimitChars": 7400,
}
_MATERIAL_POLICY_RANGES = {
    "maxMaterials": (1, 32),
    "promptBudgetChars": (128, 8000),
    "instructionMaxChars": (256, 8000),
    "excerptMaxChars": (0, 4000),
    "appendixLimitChars": (0, 8000),
}
_DEFAULT_MATERIAL_ID_PATTERN = "material:[0-9a-f]{16}"


class DeliveryProfileError(ValueError):
    """A DeliveryProfile contract or project override is invalid or unsafe."""


def _localized_default(locale: str) -> str:
    if isinstance(locale, str) and locale.strip().lower().startswith("zh"):
        return "zh"
    return "en"


def _localized(mapping: Mapping[str, str], locale: str) -> str:
    language = _localized_default(locale)
    return str(mapping.get(language) or mapping.get("en") or mapping.get("zh") or "")


def _path_error(value: Any, *, allow_prefix: bool = False) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    if not value:
        return "must not be empty"
    if len(value) > 1024:
        return "must be at most 1024 characters"
    if value != value.strip():
        return "must not have leading or trailing whitespace"
    if "\x00" in value:
        return "must not contain NUL"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return "must not contain control characters"
    if value.startswith("/") or "\\" in value:
        return "must be repo-relative (no leading '/' or backslash)"
    if _WINDOWS_DRIVE_RE.match(value):
        return "must be repo-relative (no Windows drive prefix)"
    checked = value[:-1] if allow_prefix and value.endswith("/") else value
    if not checked:
        return "must not be empty"
    if "//" in checked:
        return "must not contain empty path segments"
    if any(part in {"", ".", ".."} for part in checked.split("/")):
        return "must not contain empty, '.' or '..' path segments"
    return None


def _scope_covers(scope: str, path: str) -> bool:
    base = scope[:-1] if scope.endswith("/") else scope
    return path == base or path.startswith(base + "/")



@dataclass(frozen=True)
class CitationPolicy:
    mode: str
    material_id_pattern: str
    instruction: Mapping[str, str]

    def instruction_for(self, locale: str = "en") -> str:
        return _localized(self.instruction, locale)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "materialIdPattern": self.material_id_pattern,
            "instruction": dict(self.instruction),
        }


@dataclass(frozen=True)
class MaterialPolicy:
    attach_resolved_materials: bool = True
    max_materials: int = 8
    prompt_budget_chars: int = 7400
    instruction_max_chars: int = 8000
    excerpt_max_chars: int = 500
    appendix_limit_chars: int = 2200

    def to_dict(self) -> dict[str, Any]:
        return {
            "attachResolvedMaterials": self.attach_resolved_materials,
            "maxMaterials": self.max_materials,
            "promptBudgetChars": self.prompt_budget_chars,
            "instructionMaxChars": self.instruction_max_chars,
            "excerptMaxChars": self.excerpt_max_chars,
            "appendixLimitChars": self.appendix_limit_chars,
        }


@dataclass(frozen=True)
class DeliveryProfile:
    id: str
    version: str
    delivery_type: str
    default_output_path: str | None
    output_pattern: str | None
    allowed_write_scopes: tuple[str, ...]
    instruction_template: Mapping[str, str]
    required_sections: tuple[str, ...]
    citation_policy: CitationPolicy
    default_acceptance_checks: tuple[str, ...]
    material_policy: MaterialPolicy
    legacy_source_ref_suffix: str | None = None
    source: str = "builtin"

    @property
    def ref(self) -> str:
        return f"{self.id}@v{self.version}"

    def instruction(self, locale: str = "en", *, path: str | None = None) -> str:
        """Render the localized instruction template plus the citation policy.

        Only ``{path}`` and ``{sections}`` are substituted. ``|``-separated
        section alternatives are displayed as ``/`` (for example
        ``结论|Conclusion`` -> ``结论/Conclusion``) so the instruction matches
        the ``markdown_sections`` assertion keywords.
        """

        language = _localized_default(locale)
        target = path or self.default_output_path or ""
        sections = ("、" if language == "zh" else ", ").join(
            section.replace("|", "/") for section in self.required_sections
        )
        template = _localized(self.instruction_template, locale)
        text = template.replace("{path}", target).replace("{sections}", sections)
        if self.citation_policy.mode == "required":
            citation = self.citation_policy.instruction_for(locale)
            if citation and citation not in text:
                if language == "zh":
                    text = f"{text}{citation}"
                else:
                    text = f"{text} {citation}".strip()
        return text.strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "deliveryType": self.delivery_type,
            "defaultOutputPath": self.default_output_path,
            "outputPattern": self.output_pattern,
            "allowedWriteScopes": list(self.allowed_write_scopes),
            "instructionTemplate": dict(self.instruction_template),
            "requiredSections": list(self.required_sections),
            "citationPolicy": self.citation_policy.to_dict(),
            "defaultAcceptanceChecks": list(self.default_acceptance_checks),
            "materialPolicy": self.material_policy.to_dict(),
            "legacySourceRefSuffix": self.legacy_source_ref_suffix,
        }


@dataclass(frozen=True)
class DeliveryProfileCatalog:
    schema_version: str
    profiles: tuple[DeliveryProfile, ...]
    disabled_ids: frozenset[str] = field(default_factory=frozenset)

    def get(self, key: str) -> DeliveryProfile | None:
        """Resolve a profile by id, ``id@v<version>`` or ``id@<version>``."""

        if not isinstance(key, str) or not key.strip():
            return None
        text = key.strip()
        if "@" in text:
            profile_id, _, raw_version = text.partition("@")
            version = raw_version[1:] if raw_version.startswith("v") else raw_version
            for profile in self.profiles:
                if profile.id == profile_id and profile.version == version:
                    return profile
            return None
        for profile in self.profiles:
            if profile.id == text:
                return profile
        return None

    def require(self, key: str) -> DeliveryProfile:
        profile = self.get(key)
        if profile is None:
            raise DeliveryProfileError(f"unknown delivery profile {key!r}")
        return profile

    def by_delivery_type(self, delivery_type: str) -> DeliveryProfile | None:
        for profile in self.profiles:
            if profile.delivery_type == delivery_type:
                return profile
        return None

    def delivery_types(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(profile.delivery_type for profile in self.profiles))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "profiles": [profile.to_dict() for profile in self.profiles],
        }



# Embedded copy of contracts/delivery_profiles/v1.json used only when that file
# is absent (for example a deployment image that only copies node/). Tests in
# node/tests/test_delivery_profiles.py assert it stays identical to the file.
_FALLBACK_DOCUMENT: dict[str, Any] = {
    "schemaVersion": "1",
    "profiles": [
        {
            "id": "code",
            "version": "1",
            "deliveryType": "code",
            "defaultOutputPath": None,
            "outputPattern": None,
            "allowedWriteScopes": [],
            "instructionTemplate": {"en": "", "zh": ""},
            "requiredSections": [],
            "citationPolicy": {
                "mode": "none",
                "materialIdPattern": _DEFAULT_MATERIAL_ID_PATTERN,
                "instruction": {"en": "", "zh": ""},
            },
            "defaultAcceptanceChecks": [],
            "materialPolicy": dict(_MATERIAL_POLICY_DEFAULTS),
            "legacySourceRefSuffix": None,
        },
        {
            "id": "analysis-doc",
            "version": "1",
            "deliveryType": "analysis",
            "defaultOutputPath": "docs/analysis.md",
            "outputPattern": (
                r"^(?:(?!\.{1,2}/)[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+\.[mM][dD]$"
            ),
            "allowedWriteScopes": ["docs/analysis.md"],
            "instructionTemplate": {
                "en": (
                    "This task is technical analysis only. Write the full analysis "
                    "to Markdown at {path}; do not modify source code, tests, "
                    "configuration, or any other files. Organize the document with "
                    "Markdown headings covering at least these sections: {sections}."
                ),
                "zh": (
                    "本次只做技术方案分析。请把完整分析写入 {path} 这个 Markdown 文件；"
                    "不得修改源码、测试、配置或其他文件。请用 Markdown 标题组织文档，"
                    "至少覆盖：{sections}。"
                ),
            },
            "requiredSections": [
                "结论|Conclusion",
                "目标|Scope",
                "设计|Design",
                "测试|Test",
                "历史|History",
                "风险|Risk",
                "参考|Reference",
            ],
            "citationPolicy": {
                "mode": "required",
                "materialIdPattern": _DEFAULT_MATERIAL_ID_PATTERN,
                "instruction": {
                    "en": "Cite every provided reference material ID and do not invent IDs.",
                    "zh": "请引用本次提供的每个 material id，不要编造未提供的 id。",
                },
            },
            "defaultAcceptanceChecks": [
                "file_exists",
                "path_scope",
                "material_citations",
                "markdown_sections",
            ],
            "materialPolicy": dict(_MATERIAL_POLICY_DEFAULTS),
            "legacySourceRefSuffix": "#analysis-doc-profile",
        },
    ],
}
