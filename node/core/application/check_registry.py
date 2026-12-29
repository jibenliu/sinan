"""Unified registry for deterministic assertion/check kinds.

``DeterministicVerifier`` used to inline every assertion kind in one method.
This module keeps that exact evaluation behaviour (status strings, expected /
actual payloads, read-error and missing-file semantics) but exposes it as a
registry: ``kind -> evaluator`` plus authoring metadata. The verifier now
dispatches through :class:`CheckRegistry`, and unknown kinds still return
``("UNKNOWN", expected, "unsupported assertion kind: ...")``.

The registry is the single place to add a deterministic check kind. Existing
metadata stays aligned with the authoring validator in ``node/assertion_pack.py``
(``KINDS``); ``node/tests/test_check_registry.py`` asserts the two do not drift.

Adapter boundaries
------------------
* **Local test kinds** (``tests_pass`` / ``tests_fixed`` / ``tests_preserve``)
  are registered here and delegate to :class:`node.test_runs.TestSuiteRunner`.
  They keep their existing required parameters (``suite``, ``scopePaths``) and
  W0/W1 execution semantics.
* **ACCEPTANCE_V1 probes** (``node/verification/probes``) keep their own
  runner, comparator and evidence pipeline. They are not rewritten as
  deterministic kinds; :func:`probe_check_to_result` documents the projection
  boundary from one ``run_probes`` check row to the same
  ``(status, expected, actual)`` tuple used here, so a future adapter can
  surface probe evidence through this interface without changing the probe
  contract.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from node.core.domain.requirement_plan import RequirementRun
from node.core.ports.workspace import WorkspaceHandle
from node.test_runs import TEST_KINDS, TestSuiteRunner

MATERIAL_REF_RE = re.compile(r"material:[0-9a-f]{16}")
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MISSING = object()

CheckResult = tuple[str, Any, Any]
CheckEvaluator = Callable[["CheckContext"], CheckResult]


def _json_pointer(value: Any, pointer: str) -> Any:
    if pointer in {"", "/"}:
        return value
    if not pointer.startswith("/"):
        return _MISSING
    current = value
    for raw_token in pointer[1:].split("/"):
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict):
            if token not in current:
                return _MISSING
            current = current[token]
        elif isinstance(current, list):
            try:
                index = int(token)
            except ValueError:
                return _MISSING
            if index < 0 or index >= len(current):
                return _MISSING
            current = current[index]
        else:
            return _MISSING
    return current


@dataclass(frozen=True)
class CheckContext:
    """Everything a deterministic evaluator may read for one assertion."""

    kind: str
    working_copy: Path
    assertion_id: str = ""
    path: str | None = None
    expected: Any = None
    parameters: Mapping[str, Any] = field(default_factory=dict)
    current_map: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    baseline_map: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    changed: frozenset[str] = field(default_factory=frozenset)
    workspace_rev: str = ""
    manifest_digest: str = ""
    workspace: WorkspaceHandle | None = None
    goal_materials: tuple[str, ...] = ()
    test_runner: TestSuiteRunner | None = None
    requirement: RequirementRun | None = field(default=None, repr=False)
    excluded_path: bool = False


@dataclass(frozen=True)
class CheckKind:
    """Authoring/runtime metadata for one registered check kind."""

    kind: str
    description: str
    requires_path: bool
    expected_format: str
    allows_parameters: bool = False
    parameter_fields: tuple[str, ...] = ()
    requires_parameters: bool = False
    category: str = "deterministic"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "category": self.category,
            "description": self.description,
            "requiresPath": self.requires_path,
            "expectedFormat": self.expected_format,
            "allowsParameters": self.allows_parameters,
            "parameterFields": list(self.parameter_fields),
            "requiresParameters": self.requires_parameters,
        }


@dataclass(frozen=True)
class CheckDefinition:
    metadata: CheckKind
    evaluator: CheckEvaluator

    @property
    def kind(self) -> str:
        return self.metadata.kind


class CheckRegistry:
    """Ordered ``kind -> evaluator`` registry with describe metadata."""

    def __init__(self) -> None:
        self._definitions: dict[str, CheckDefinition] = {}

    def register(
        self,
        kind: str,
        evaluator: CheckEvaluator,
        *,
        description: str,
        requires_path: bool = False,
        expected_format: str = "forbidden",
        allows_parameters: bool = False,
        parameter_fields: Sequence[str] = (),
        requires_parameters: bool = False,
        category: str = "deterministic",
        replace: bool = False,
    ) -> None:
        if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind):
            raise ValueError(f"invalid check kind {kind!r}")
        if not callable(evaluator):
            raise ValueError(f"evaluator for check kind {kind!r} must be callable")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"check kind {kind!r} requires a description")
        if not isinstance(expected_format, str) or not expected_format:
            raise ValueError(f"check kind {kind!r} requires an expected format")
        if not isinstance(category, str) or not category:
            raise ValueError(f"check kind {kind!r} requires a category")
        if kind in self._definitions and not replace:
            raise ValueError(f"check kind {kind!r} is already registered")
        fields = tuple(parameter_fields)
        if any(not isinstance(item, str) or not item for item in fields):
            raise ValueError(f"check kind {kind!r} parameter fields must be strings")
        metadata = CheckKind(
            kind=kind,
            description=description,
            requires_path=bool(requires_path),
            expected_format=expected_format,
            allows_parameters=bool(allows_parameters),
            parameter_fields=fields,
            requires_parameters=bool(requires_parameters),
            category=category,
        )
        self._definitions[kind] = CheckDefinition(metadata=metadata, evaluator=evaluator)

    def get(self, kind: str) -> CheckDefinition | None:
        return self._definitions.get(kind)

    def supported_kinds(self) -> tuple[str, ...]:
        return tuple(sorted(self._definitions))

    def describe(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for kind in sorted(self._definitions):
            definition = self._definitions[kind]
            row = definition.metadata.to_dict()
            module = getattr(definition.evaluator, "__module__", "")
            name = getattr(
                definition.evaluator,
                "__name__",
                type(definition.evaluator).__name__,
            )
            row["evaluator"] = f"{module}.{name}" if module else name
            rows.append(row)
        return rows

    def evaluate(self, context: CheckContext) -> CheckResult:
        definition = self._definitions.get(context.kind)
        if definition is None:
            return (
                "UNKNOWN",
                context.expected,
                f"unsupported assertion kind: {context.kind}",
            )
        return definition.evaluator(context)


# ---------------------------------------------------------------------------
# Deterministic evaluators. Each returns (status, expected, actual) exactly as
# the previous inline verifier implementation did.
# ---------------------------------------------------------------------------


def check_file_sha256(context: CheckContext) -> CheckResult:
    path = context.path
    entry = context.current_map.get(path) if path is not None else None
    actual = entry["sha256"] if entry else None
    return (
        "PASS" if actual == context.expected else "FAIL",
        context.expected,
        actual,
    )


def check_file_exists(context: CheckContext) -> CheckResult:
    path = context.path
    actual = (context.current_map.get(path) if path is not None else None) is not None
    return ("PASS" if actual else "FAIL", True, actual)


def check_file_absent(context: CheckContext) -> CheckResult:
    path = context.path
    actual = (context.current_map.get(path) if path is not None else None) is not None
    return ("PASS" if not actual else "FAIL", False, actual)


def check_file_contains(context: CheckContext) -> CheckResult:
    if context.path is None:
        return "UNKNOWN", context.expected, "assertion path is missing"
    if context.excluded_path:
        return "FAIL", context.expected, None
    file_path = context.working_copy / context.path
    try:
        text = file_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "FAIL", context.expected, None
    except (OSError, UnicodeDecodeError) as error:
        return "UNKNOWN", context.expected, f"read error: {error}"
    present = str(context.expected) in text
    expect_present = context.kind == "file_contains"
    return (
        "PASS" if present == expect_present else "FAIL",
        expect_present,
        present,
    )


def check_file_not_modified(context: CheckContext) -> CheckResult:
    unchanged = context.path not in context.changed if context.path is not None else False
    return ("PASS" if unchanged else "FAIL", True, unchanged)


def check_path_scope(context: CheckContext) -> CheckResult:
    allowed = context.expected if isinstance(context.expected, list) else []
    if context.parameters.get("requireChange") is True and not context.changed:
        return "FAIL", allowed, {"reasonCode": "NO_CHANGES"}
    outside = sorted(
        item
        for item in context.changed
        if not any(item.startswith(prefix) for prefix in allowed)
    )
    return ("PASS" if not outside else "FAIL", allowed, outside)


def check_no_path_changes(context: CheckContext) -> CheckResult:
    protected = context.expected if isinstance(context.expected, list) else []
    exact = set(protected)
    directories = tuple(path for path in protected if isinstance(path, str) and path.endswith("/"))
    hit = sorted(path for path in context.changed if path in exact or path.startswith(directories))
    return ("PASS" if not hit else "FAIL", protected, hit)


def check_manifest_digest(context: CheckContext) -> CheckResult:
    return (
        "PASS" if context.manifest_digest == context.expected else "FAIL",
        context.expected,
        context.manifest_digest,
    )


def check_workspace_rev(context: CheckContext) -> CheckResult:
    return (
        "PASS" if context.workspace_rev == context.expected else "FAIL",
        context.expected,
        context.workspace_rev,
    )


def check_json_equals(context: CheckContext) -> CheckResult:
    if context.path is None:
        return "UNKNOWN", context.expected, "assertion path is missing"
    if context.excluded_path:
        return "FAIL", context.expected, None
    file_path = context.working_copy / context.path
    try:
        document = json.loads(file_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "FAIL", context.expected, None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return "UNKNOWN", context.expected, f"read error: {error}"
    pointer = (
        context.parameters.get("pointer", "")
        if isinstance(context.parameters, Mapping)
        else ""
    )
    actual = _json_pointer(document, pointer)
    if actual is _MISSING:
        return "FAIL", context.expected, None
    return (
        "PASS" if actual == context.expected else "FAIL",
        context.expected,
        actual,
    )


def check_markdown_sections(context: CheckContext) -> CheckResult:
    if context.path is None:
        return "UNKNOWN", context.expected, "assertion path is missing"
    if context.excluded_path:
        return (
            "FAIL",
            context.expected,
            {"headings": [], "missing": context.expected if isinstance(context.expected, list) else []},
        )
    file_path = context.working_copy / context.path
    try:
        text = file_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return (
            "FAIL",
            context.expected,
            {"headings": [], "missing": context.expected},
        )
    except (OSError, UnicodeDecodeError) as error:
        return "UNKNOWN", context.expected, f"read error: {error}"
    headings = [
        match.group(1).strip()
        for line in text.splitlines()
        if (match := HEADING_RE.match(line))
    ]
    normalized = [
        re.sub(r"\s+", " ", heading).strip().lower() for heading in headings
    ]
    expected_sections = (
        context.expected if isinstance(context.expected, list) else []
    )
    missing = []
    for keyword in expected_sections:
        alternatives = [
            re.sub(r"\s+", " ", part).strip().lower()
            for part in str(keyword).split("|")
            if part.strip()
        ]
        if not any(
            alternative in heading
            for alternative in alternatives
            for heading in normalized
        ):
            missing.append(keyword)
    actual = {
        "headings": headings[:100],
        "headingsTruncated": len(headings) > 100,
        "missing": missing,
    }
    return ("PASS" if not missing else "FAIL", context.expected, actual)


def check_material_citations(context: CheckContext) -> CheckResult:
    materials = list(context.goal_materials)
    if context.path is None:
        return "UNKNOWN", True, "assertion path is missing"
    if context.excluded_path:
        return (
            "FAIL",
            True,
            {"materialRefs": materials, "cited": [], "missing": materials, "unknown": []},
        )
    file_path = context.working_copy / context.path
    try:
        text = file_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return (
            "FAIL",
            True,
            {
                "materialRefs": materials,
                "cited": [],
                "missing": materials,
                "unknown": [],
            },
        )
    except (OSError, UnicodeDecodeError) as error:
        return "UNKNOWN", True, f"read error: {error}"
    expected_refs = list(dict.fromkeys(materials))
    cited = sorted(set(MATERIAL_REF_RE.findall(text)))
    missing = [ref for ref in expected_refs if ref not in cited]
    unknown = [ref for ref in cited if ref not in expected_refs]
    actual = {
        "materialRefs": expected_refs,
        "cited": cited,
        "missing": missing,
        "unknown": unknown,
    }
    return ("PASS" if not missing and not unknown else "FAIL", True, actual)


def check_tests(context: CheckContext) -> CheckResult:
    """Delegate ``tests_pass``/``tests_fixed``/``tests_preserve`` to a runner."""

    if context.test_runner is None:
        return (
            "UNKNOWN",
            context.expected,
            {"reasonCode": "TEST_RUNNER_NOT_CONFIGURED"},
        )
    if context.workspace is None:
        return (
            "UNKNOWN",
            context.expected,
            {"reasonCode": "BASELINE_UNAVAILABLE"},
        )
    return context.test_runner.evaluate(
        context.kind,
        context.expected,
        context.parameters,
        context.workspace,
        [
            {"path": path, **entry}
            for path, entry in sorted(context.baseline_map.items())
        ],
        **({"requirement": context.requirement} if context.requirement else {}),
        **({"changed": context.changed} if context.requirement and context.requirement.sources else {}),
    )


# ---------------------------------------------------------------------------
# ACCEPTANCE_V1 probe adapter boundary (documentation + small projection only).
# ---------------------------------------------------------------------------


def probe_check_to_result(probe: Mapping[str, Any]) -> CheckResult:
    """Project one ACCEPTANCE_V1 ``run_probes`` check row onto a check result.

    ``node.verification.probes.run_probes`` returns ``{"checks": [...],
    "evidence": [...]}`` rows carrying ``status`` (PASS/FAIL/UNKNOWN),
    ``reasonCode``, observations and evidence ids. ACCEPTANCE_V1 keeps its own
    runner and evidence store; this helper is the documented adapter boundary
    for surfacing a probe row with the same ``(status, expected, actual)``
    shape as deterministic checks (for example from a future registered kind).
    """

    if not isinstance(probe, Mapping):
        return "UNKNOWN", None, "probe result must be an object"
    raw_status = probe.get("status")
    status = raw_status if raw_status in {"PASS", "FAIL", "UNKNOWN"} else "UNKNOWN"
    expected = {
        "checkId": probe.get("checkId"),
        "instanceId": probe.get("instanceId"),
        "criterionId": probe.get("criterionId"),
        "probeRef": probe.get("probeRef"),
        "comparatorRef": probe.get("comparatorRef"),
    }
    evidence_ids = probe.get("evidenceIds")
    actual = {
        "status": status,
        "reasonCode": probe.get("reasonCode"),
        "baselineStatus": probe.get("baselineStatus"),
        "baselineEstablished": probe.get("baselineEstablished"),
        "regression": probe.get("regression"),
        "alreadyPresent": probe.get("alreadyPresent"),
        "observation": probe.get("observation"),
        "baselineObservation": probe.get("baselineObservation"),
        "evidenceIds": list(evidence_ids) if isinstance(evidence_ids, list) else [],
    }
    return status, expected, actual


# ---------------------------------------------------------------------------
# Built-in registrations.
# ---------------------------------------------------------------------------


def _register_builtin_checks(registry: CheckRegistry) -> None:
    static_checks = (
        (
            "file_sha256",
            check_file_sha256,
            "File exists and its SHA-256 equals expected.",
            True,
            "sha256",
        ),
        (
            "file_exists",
            check_file_exists,
            "File exists in the workspace snapshot (fixed expected true).",
            True,
            "forbidden",
        ),
        (
            "file_absent",
            check_file_absent,
            "File is absent from the workspace snapshot (fixed expected false).",
            True,
            "forbidden",
        ),
        (
            "file_contains",
            check_file_contains,
            "File contains expected non-empty text.",
            True,
            "text",
        ),
        (
            "file_not_contains",
            check_file_contains,
            "File does not contain expected non-empty text.",
            True,
            "text",
        ),
        (
            "file_not_modified",
            check_file_not_modified,
            "File is unchanged relative to the baseline (fixed expected true).",
            True,
            "forbidden",
        ),
        (
            "path_scope",
            check_path_scope,
            "Every changed path starts with one of the allowed path prefixes.",
            False,
            "prefixes",
        ),
        (
            "no_path_changes",
            check_no_path_changes,
            "No protected file or descendant of a protected directory changed.",
            False,
            "paths",
        ),
        (
            "manifest_digest",
            check_manifest_digest,
            "Workspace manifest digest equals expected sha256:... value.",
            False,
            "sha256",
        ),
        (
            "workspace_rev",
            check_workspace_rev,
            "Workspace revision (for example W1) equals expected.",
            False,
            "workspace_rev",
        ),
        (
            "material_citations",
            check_material_citations,
            "File cites every material id in the task Goal sourceRefs and no unknown material ids.",
            True,
            "forbidden",
        ),
        (
            "markdown_sections",
            check_markdown_sections,
            "File has a Markdown heading matching each expected section keyword.",
            True,
            "section_keywords",
        ),
    )
    for kind, evaluator, description, requires_path, expected_format in static_checks:
        registry.register(
            kind,
            evaluator,
            description=description,
            requires_path=requires_path,
            expected_format=expected_format,
            allows_parameters=kind == "path_scope",
            parameter_fields=("requireChange",) if kind == "path_scope" else (),
            category="deterministic",
        )
    registry.register(
        "json_equals",
        check_json_equals,
        description=(
            "JSON value at a target-produced evidence path/pointer equals expected."
        ),
        requires_path=True,
        expected_format="json",
        allows_parameters=True,
        parameter_fields=("pointer",),
        category="deterministic",
    )
    test_descriptions = {
        "tests_pass": (
            "Registered local test suite: every expected test ID passes on the candidate."
        ),
        "tests_fixed": (
            "Registered local test suite: expected test IDs fail on W0 and pass on W1."
        ),
        "tests_preserve": (
            "Registered local test suite: expected test IDs pass on W0 and remain passing on W1."
        ),
    }
    for kind in sorted(TEST_KINDS):
        registry.register(
            kind,
            check_tests,
            description=test_descriptions[kind],
            requires_path=False,
            expected_format="test_ids",
            allows_parameters=True,
            parameter_fields=("suite", "scopePaths"),
            requires_parameters=True,
            category="tests",
        )


def create_default_registry() -> CheckRegistry:
    registry = CheckRegistry()
    _register_builtin_checks(registry)
    return registry


DEFAULT_REGISTRY = create_default_registry()


def supported_kinds(registry: CheckRegistry | None = None) -> tuple[str, ...]:
    """Return the registered check kinds (sorted)."""

    return (registry or DEFAULT_REGISTRY).supported_kinds()


def describe(registry: CheckRegistry | None = None) -> list[dict[str, Any]]:
    """Return metadata rows for every registered check kind."""

    return (registry or DEFAULT_REGISTRY).describe()
