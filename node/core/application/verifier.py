from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from node.core.application.check_registry import (
    DEFAULT_REGISTRY,
    CheckContext,
    CheckRegistry,
)
from node.core.domain.requirement_plan import RequirementRun
from node.core.ports.workspace import WorkspaceHandle, WorkspacePort
from node.test_runs import TestSuiteRunner


Mutation = Callable[[Path], None]


@dataclass(frozen=True)
class AssertionSpec:
    assertion_id: str
    kind: str
    path: str | None = None
    expected: Any = None
    parameters: dict[str, Any] = field(default_factory=dict)
    requirement: RequirementRun | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "assertionId": self.assertion_id,
            "kind": self.kind,
            "path": self.path,
            "expected": self.expected,
            "parameters": self.parameters,
        }


@dataclass(frozen=True)
class VerifierReport:
    verifier_version: str
    workspace_id: str
    workspace_rev: str
    manifest_digest: str
    assertion_results: list[dict[str, Any]]
    all_pass: bool
    has_unknown: bool
    failing_assertion_ids: list[str]
    report_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "verifierVersion": self.verifier_version,
            "workspaceId": self.workspace_id,
            "workspaceRev": self.workspace_rev,
            "manifestDigest": self.manifest_digest,
            "assertionResults": self.assertion_results,
            "allPass": self.all_pass,
            "hasUnknown": self.has_unknown,
            "failingAssertionIds": self.failing_assertion_ids,
            "reportDigest": self.report_digest,
        }

    def to_bundle_assertions(self) -> list[dict[str, Any]]:
        return self.assertion_results


@dataclass(frozen=True)
class CounterfactualReport:
    triggered: bool
    failing_assertion_ids: list[str]
    assertion_results: list[dict[str, Any]]
    report: VerifierReport

    def to_dict(self) -> dict[str, Any]:
        return {
            "triggered": self.triggered,
            "failingAssertionIds": self.failing_assertion_ids,
            "assertionResults": self.assertion_results,
            "report": self.report.to_dict(),
        }


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(
        _canonical_json(value).encode("utf-8")
    ).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _manifest(
    root: Path,
    exclude_names: Sequence[str] = (),
) -> list[dict[str, Any]]:
    excluded = set(exclude_names) | {".git"}
    entries = []
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        kept_dirs = []
        for name in dirnames:
            candidate = Path(directory) / name
            if name in excluded:
                continue
            if candidate.is_symlink():
                raise ValueError(f"verifier input contains a symlink: {candidate}")
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in filenames:
            if name in excluded:
                continue
            path = Path(directory) / name
            if path.is_symlink():
                raise ValueError(f"verifier input contains a symlink: {path}")
            if not path.is_file():
                continue
            entries.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "size": path.stat().st_size,
                    "sha256": _sha256_file(path),
                }
            )
    entries.sort(key=lambda entry: entry["path"])
    return entries


class DeterministicVerifier:
    """Fixed, static verifier over a frozen workspace.

    It evaluates explicitly supplied assertions; it never asks a model for a
    verdict. Source, expected/actual values and evidence references are
    normalized for E2 bundle registration.
    """

    def __init__(
        self,
        workspace_manager: WorkspacePort,
        *,
        verifier_version: str = "verifier@1.0.0",
        test_runner: TestSuiteRunner | None = None,
        check_registry: CheckRegistry | None = None,
    ) -> None:
        self.workspace_manager = workspace_manager
        self.verifier_version = verifier_version
        self.test_runner = test_runner
        self.check_registry = check_registry or DEFAULT_REGISTRY

    def verify(
        self,
        workspace: WorkspaceHandle,
        assertions: list[AssertionSpec] | list[dict[str, Any]],
        *,
        goal_materials: Sequence[str] | None = None,
    ) -> VerifierReport:
        specs = self._normalize(assertions)
        snapshot = self.workspace_manager.snapshot(workspace)
        baseline = self.workspace_manager.baseline_snapshot(workspace)
        current_map = {entry["path"]: entry for entry in snapshot["files"]}
        baseline_map = {entry["path"]: entry for entry in baseline}
        return self._evaluate(
            workspace_id=workspace.workspace_id,
            workspace_rev=snapshot["workspaceRev"],
            manifest_digest=snapshot["manifestDigest"],
            working_copy=Path(workspace.working_copy),
            current_map=current_map,
            baseline_map=baseline_map,
            specs=specs,
            workspace=workspace,
            goal_materials=tuple(goal_materials or ()),
        )

    def counterfactual_check(
        self,
        workspace: WorkspaceHandle,
        assertions: list[AssertionSpec] | list[dict[str, Any]],
        mutate: Mutation,
    ) -> CounterfactualReport:
        specs = self._normalize(assertions)
        baseline = self.workspace_manager.baseline_snapshot(workspace)
        baseline_map = {entry["path"]: entry for entry in baseline}
        get_excludes = getattr(self.workspace_manager, "manifest_excludes", None)
        excludes = tuple(get_excludes(workspace)) if callable(get_excludes) else ()
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / "work"
            excluded = set(excludes) | {".git"}
            shutil.copytree(
                workspace.working_copy,
                copy,
                ignore=lambda _directory, names: {
                    name for name in names if name in excluded
                },
            )
            self._make_writable(copy)
            mutate(copy)
            current = _manifest(copy, excludes)
            current_map = {entry["path"]: entry for entry in current}
            manifest_digest = _digest(current)
            workspace_rev = (
                "W0"
                if manifest_digest == workspace.baseline_digest
                else "W1"
            )
            report = self._evaluate(
                workspace_id=workspace.workspace_id,
                workspace_rev=workspace_rev,
                manifest_digest=manifest_digest,
                working_copy=copy,
                current_map=current_map,
                baseline_map=baseline_map,
                specs=specs,
                workspace=workspace,
                goal_materials=(),
            )
        return CounterfactualReport(
            triggered=bool(report.failing_assertion_ids),
            failing_assertion_ids=report.failing_assertion_ids,
            assertion_results=report.assertion_results,
            report=report,
        )

    def _evaluate(
        self,
        *,
        workspace_id: str,
        workspace_rev: str,
        manifest_digest: str,
        working_copy: Path,
        current_map: dict[str, dict[str, Any]],
        baseline_map: dict[str, dict[str, Any]],
        specs: list[AssertionSpec],
        workspace: WorkspaceHandle | None,
        goal_materials: Sequence[str] = (),
    ) -> VerifierReport:
        added = sorted(set(current_map) - set(baseline_map))
        deleted = sorted(set(baseline_map) - set(current_map))
        modified = sorted(
            path
            for path in set(current_map) & set(baseline_map)
            if current_map[path] != baseline_map[path]
        )
        changed = set(added) | set(modified) | set(deleted)
        results = []
        for spec in specs:
            status, expected, actual = self._evaluate_assertion(
                spec,
                current_map=current_map,
                baseline_map=baseline_map,
                changed=changed,
                working_copy=working_copy,
                workspace_rev=workspace_rev,
                manifest_digest=manifest_digest,
                workspace=workspace,
                goal_materials=goal_materials,
            )
            inputs_digest = _digest(
                {
                    "verifierVersion": self.verifier_version,
                    "workspaceId": workspace_id,
                    "manifestDigest": manifest_digest,
                    "assertion": spec.to_dict(),
                    **({"requirementDigest": spec.requirement.digest} if spec.requirement else {}),
                }
            )
            results.append(
                {
                    "assertionId": spec.assertion_id,
                    "inputsDigest": inputs_digest,
                    "expected": expected,
                    "actual": actual,
                    "status": status,
                    "source": "INDEPENDENT_VERIFIER",
                    "evidenceRef": (
                        f"verifier:{self.verifier_version}:{workspace_id}:"
                        f"{spec.assertion_id}:{inputs_digest.split(':', 1)[-1][:16]}"
                    ),
                    "verifierVersion": self.verifier_version,
                }
            )
        failing = [
            result["assertionId"]
            for result in results
            if result["status"] == "FAIL"
        ]
        return VerifierReport(
            verifier_version=self.verifier_version,
            workspace_id=workspace_id,
            workspace_rev=workspace_rev,
            manifest_digest=manifest_digest,
            assertion_results=results,
            all_pass=bool(results) and all(result["status"] == "PASS" for result in results),
            has_unknown=any(result["status"] == "UNKNOWN" for result in results),
            failing_assertion_ids=failing,
            report_digest=_digest(results),
        )

    def _evaluate_assertion(
        self,
        spec: AssertionSpec,
        *,
        current_map: dict[str, dict[str, Any]],
        baseline_map: dict[str, dict[str, Any]],
        changed: set[str],
        working_copy: Path,
        workspace_rev: str,
        manifest_digest: str,
        workspace: WorkspaceHandle | None,
        goal_materials: Sequence[str] = (),
    ) -> tuple[str, Any, Any]:
        """Dispatch one assertion through the shared CheckRegistry.

        Status values, expected/actual payloads and error strings are kept
        identical to the previous inline implementation; adding a kind now means
        registering an evaluator (see ``node.core.application.check_registry``).
        """

        exclude_names: set[str] = set()
        getter = getattr(self.workspace_manager, "manifest_excludes", None)
        if workspace is not None and callable(getter):
            exclude_names = set(getter(workspace))
        excluded_path = bool(
            isinstance(spec.path, str)
            and any(part in exclude_names for part in spec.path.split("/"))
        )
        context = CheckContext(
            kind=spec.kind,
            working_copy=working_copy,
            assertion_id=spec.assertion_id,
            path=spec.path,
            expected=spec.expected,
            parameters=spec.parameters,
            requirement=spec.requirement,
            current_map=current_map,
            baseline_map=baseline_map,
            changed=frozenset(changed),
            workspace_rev=workspace_rev,
            manifest_digest=manifest_digest,
            workspace=workspace,
            goal_materials=tuple(goal_materials),
            test_runner=self.test_runner,
            excluded_path=excluded_path,
        )
        return self.check_registry.evaluate(context)

    @staticmethod
    def _normalize(
        assertions: list[AssertionSpec] | list[dict[str, Any]],
    ) -> list[AssertionSpec]:
        specs = []
        for assertion in assertions:
            if isinstance(assertion, AssertionSpec):
                specs.append(assertion)
            else:
                specs.append(
                    AssertionSpec(
                        assertion_id=assertion["assertionId"],
                        kind=assertion["kind"],
                        path=assertion.get("path"),
                        expected=assertion.get("expected"),
                        parameters=assertion.get("parameters") or {},
                    )
                )
        if not specs:
            raise ValueError("at least one assertion is required")
        return specs

    @staticmethod
    def _make_writable(root: Path) -> None:
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"counterfactual copy contains a symlink: {path}")
            if path.is_dir():
                path.chmod(path.stat().st_mode | 0o700)
            elif path.is_file():
                path.chmod(path.stat().st_mode | 0o600)


def load_assertion_pack(path: str | Path) -> list[AssertionSpec]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assertions = data.get("assertions")
    if not isinstance(assertions, list) or not assertions:
        raise ValueError("assertion pack requires a non-empty assertions array")
    return DeterministicVerifier._normalize(assertions)
