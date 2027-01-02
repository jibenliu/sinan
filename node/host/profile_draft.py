"""Host-owned starter profile. Clients can review it but cannot supply files or commands."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
import tempfile
import time
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from node.assertion_pack import validate_pack
from node.core.application.verifier import DeterministicVerifier, load_assertion_pack
from node.delivery_profiles import DeliveryProfileError, profile_for_delivery_type
from node.workspace import LocalWorkspaceManager, WorkspaceError

from .discovery import validate_profile_for_source
from .errors import HostError

OUTPUT = "docs/analysis.md"
CHECKS = ("file_exists", "path_scope", "material_citations", "markdown_sections")
WORKSPACE_CHECK = "AGENTWORK"
DRAFT_KINDS = ("analysis", "workspace")
VALID_FOR_SECONDS = 600

# An analysis-only profile needs source context, not installed dependencies,
# build products or local caches. These basenames are excluded from both the
# copyability preflight and the isolated workspace copy (at any depth).
ANALYSIS_WORKSPACE_EXCLUDES = (
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".agentconsistency",
    ".venv",
    "venv",
    "node_modules",
    "target",
    "dist",
    "build",
    "cache",
    ".cache",
    "coverage",
    ".tox",
    ".nox",
    ".next",
    ".nuxt",
    ".turbo",
    ".parcel-cache",
    ".gradle",
)
ANALYSIS_SYMLINK_POLICY = "skip"


def stale_draft() -> HostError:
    return HostError(
        "DRAFT_STALE", "Project or validation changed. Inspect and validate again.", status=409
    )


def _file_identity(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise stale_draft()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def check_copy_source(
    root: Path,
    *,
    exclude: tuple[str, ...] | list[str] = (),
    symlink_policy: str = "reject",
) -> None:
    """Use the provider's symlink check without reading or copying project files."""
    try:
        LocalWorkspaceManager._scan_source(
            root,
            set(exclude) | {".git"},
            symlink_policy=symlink_policy,
        )
    except (OSError, WorkspaceError) as error:
        raise HostError("DRAFT_INVALID", "Cannot prepare an isolated copy.", status=422) from error


@dataclass(frozen=True)
class ProfileDraft:
    revision: str
    profile: dict[str, Any]
    pack: dict[str, Any]
    runner: dict[str, Any] | None = None
    kind: str = "analysis"

    def preview(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "revision": self.revision,
            "profile": self.profile,
            "pack": self.pack,
        }

    @property
    def workspace_exclude(self) -> tuple[str, ...]:
        workspace = self.profile.get("workspace")
        if not isinstance(workspace, dict):
            return ()
        raw = workspace.get("exclude")
        if not isinstance(raw, list):
            return ()
        return tuple(item for item in raw if isinstance(item, str) and item)

    @property
    def workspace_symlink_policy(self) -> str:
        workspace = self.profile.get("workspace")
        if not isinstance(workspace, dict):
            return "reject"
        raw = workspace.get("symlinkPolicy")
        return raw if raw in ("reject", "skip") else "reject"

    def write(self, directory: Path) -> Path:
        """Only called in fresh, private Host directories."""
        files = {"checks.json": self.pack, "project.json": self.profile}
        if self.runner is not None:
            files["runner.json"] = self.runner
        for name, doc in files.items():
            with (directory / name).open("x", encoding="utf-8") as stream:
                json.dump(doc, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
        return directory / "project.json"

    def validate(self, data_dir: Path, source: dict[str, Any]) -> None:
        """Exercise the actual profile reader and verifier on disposable examples."""
        check_copy_source(
            source["path"],
            exclude=self.workspace_exclude,
            symlink_policy=self.workspace_symlink_policy,
        )
        try:
            with tempfile.TemporaryDirectory(dir=data_dir) as temporary:
                root = Path(temporary)
                path = self.write(root)
                pack_path = root / "checks.json"
                if not validate_pack(pack_path).ok:
                    raise ValueError("invalid checks")
                validate_profile_for_source(path, source=source)
                specs = load_assertion_pack(pack_path)
                fixture = root / "sample"
                fixture.mkdir()
                manager = LocalWorkspaceManager(root / "workspaces")
                handle = manager.prepare(str(fixture))
                verifier = DeterministicVerifier(manager)
                analysis_specs = [
                    spec for spec in specs
                    if spec.assertion_id == "ANALYSISDOC"
                    or spec.assertion_id.startswith("ANALYSISDOC-")
                ]
                if tuple(spec.kind for spec in analysis_specs) != CHECKS:
                    raise ValueError("unexpected starter checks")
                agent_specs = [
                    spec for spec in specs
                    if spec.assertion_id == WORKSPACE_CHECK
                ]
                if self.kind == "workspace":
                    if (
                        len(agent_specs) != 1
                        or agent_specs[0].kind != "workspace_rev"
                        or agent_specs[0].expected != "W1"
                        or len(specs) != len(analysis_specs) + 1
                    ):
                        raise ValueError("unexpected workspace checks")
                    before = verifier.verify(handle, agent_specs)
                    if before.failing_assertion_ids != [WORKSPACE_CHECK]:
                        raise ValueError("unexpected workspace baseline verdict")
                elif agent_specs or len(specs) != len(analysis_specs):
                    raise ValueError("unexpected analysis checks")
                _verify_analysis_samples(verifier, handle, analysis_specs)
                if self.kind == "workspace":
                    after = verifier.verify(handle, agent_specs)
                    if not after.all_pass:
                        raise ValueError("unexpected workspace change verdict")
        except (HostError, OSError, ValueError, WorkspaceError) as error:
            raise HostError(
                "DRAFT_INVALID", "Cannot validate the project profile or isolated copy.", status=422
            ) from error


def _verify_analysis_samples(
    verifier: DeterministicVerifier,
    handle: Any,
    specs: list[Any],
) -> None:
    working = Path(handle.working_copy)
    report = working / OUTPUT
    report.parent.mkdir(parents=True, exist_ok=True)
    citation = "material:0123456789abcdef"
    sections = next(spec for spec in specs if spec.kind == "markdown_sections")
    headings = [section.split("|")[0] for section in sections.expected]
    report.write_text("".join(f"# {heading}\n" for heading in headings) + citation, encoding="utf-8")
    good = verifier.verify(handle, specs, goal_materials=[citation])
    report.write_text("Incomplete document", encoding="utf-8")
    (working / "outside.txt").touch()
    bad = verifier.verify(handle, specs, goal_materials=[citation])
    report.unlink()
    missing = verifier.verify(handle, specs)
    if (
        not good.all_pass or bad.has_unknown
        or set(bad.failing_assertion_ids) != {
            "ANALYSISDOC-SCOPE", "ANALYSISDOC-SECTIONS", "ANALYSISDOC-CITATIONS",
        }
        or "ANALYSISDOC" not in missing.failing_assertion_ids
    ):
        raise ValueError("unexpected sample verdict")


def _analysis_contract() -> Any:
    contract = profile_for_delivery_type("analysis")
    if (
        contract is None or contract.ref != "analysis-doc@v1"
        or contract.default_output_path != OUTPUT
        or set(contract.default_acceptance_checks) != set(CHECKS)
        or not contract.required_sections
    ):
        raise DeliveryProfileError("unsupported analysis profile")
    return contract


def _analysis_assertions(contract: Any) -> list[dict[str, Any]]:
    return [
        {"assertionId": "ANALYSISDOC", "kind": "file_exists", "path": OUTPUT},
        {"assertionId": "ANALYSISDOC-SCOPE", "kind": "path_scope", "expected": [OUTPUT]},
        {"assertionId": "ANALYSISDOC-CITATIONS", "kind": "material_citations", "path": OUTPUT},
        {
            "assertionId": "ANALYSISDOC-SECTIONS", "kind": "markdown_sections",
            "path": OUTPUT, "expected": list(contract.required_sections),
        },
    ]


def workspace_extra_assertions(contract: Any | None = None) -> list[dict[str, Any]]:
    """Checks shared by generated code profiles and the general workspace."""
    if contract is None:
        contract = _analysis_contract()
    return [
        {
            "assertionId": WORKSPACE_CHECK,
            "kind": "workspace_rev",
            "expected": "W1",
        },
        *_analysis_assertions(contract),
    ]


def build_draft(source: dict[str, Any], hints: list[dict[str, str]]) -> ProfileDraft:
    """Bind a fixed template to the inspected source and its root markers."""
    root = source["path"]
    if not hints:
        raise stale_draft()
    try:
        contract = _analysis_contract()
        docs = root / "docs"
        if os.path.lexists(docs) and (docs.is_symlink() or not docs.is_dir()):
            raise HostError("DRAFT_OUTPUT_BLOCKED", "Cannot create docs/analysis.md.", status=422)
        if os.path.lexists(root / OUTPUT):
            raise HostError("DRAFT_OUTPUT_BLOCKED", "docs/analysis.md is already present.", status=422)
        identity = [_file_identity(root)] + [_file_identity(root / h["marker"]) for h in hints]
    except (OSError, DeliveryProfileError) as error:
        raise HostError("DRAFT_UNAVAILABLE", "Cannot load the document profile.", status=422) from error

    profile = {
        "schemaVersion": "1",
        "source": str(root),
        "workspace": {
            "defaultMode": "isolated_copy",
            "allowedModes": ["isolated_copy"],
            "exclude": list(ANALYSIS_WORKSPACE_EXCLUDES),
            "symlinkPolicy": ANALYSIS_SYMLINK_POLICY,
        },
        "outputPolicy": {"applyToSource": True},
        "assertionPacks": ["checks.json"],
    }
    pack = {
        "acceptanceId": "ANALYSISDOC",
        "assertions": _analysis_assertions(contract),
    }
    inputs = [
        source["fingerprint"], source["git_remote_identity"], source["dirty"], source["warnings"],
        hints, identity, profile, pack,
    ]
    revision = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    return ProfileDraft(revision, profile, pack)


def build_workspace_draft(source: dict[str, Any]) -> ProfileDraft:
    """Bind the generic code-and-document workspace to any directory."""
    root = source["path"]
    try:
        contract = _analysis_contract()
    except DeliveryProfileError as error:
        raise HostError(
            "DRAFT_UNAVAILABLE", "Cannot load the workspace profile.", status=422
        ) from error
    profile = {
        "schemaVersion": "1",
        "source": str(root),
        "workspace": {
            "defaultMode": "isolated_copy",
            "allowedModes": ["isolated_copy"],
            "exclude": list(ANALYSIS_WORKSPACE_EXCLUDES),
            "symlinkPolicy": ANALYSIS_SYMLINK_POLICY,
        },
        "outputPolicy": {"applyToSource": True},
        "assertionPacks": ["checks.json"],
    }
    pack = {
        "acceptanceId": WORKSPACE_CHECK,
        "assertions": workspace_extra_assertions(contract),
    }
    inputs = [
        "workspace-v1",
        source["fingerprint"],
        source["git_remote_identity"],
        source["dirty"],
        source["warnings"],
        profile,
        pack,
    ]
    revision = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    return ProfileDraft(revision, profile, pack, kind="workspace")


@dataclass(frozen=True)
class Validation:
    draft: ProfileDraft
    expires: float
    binding: tuple[str, ...]
    summary: dict[str, Any] | None


class DraftValidations:
    """Short-lived, single-use validation receipts. Access under the Host lock."""

    def __init__(self) -> None:
        self.pending: dict[str, Validation] = {}

    def issue(self, draft: ProfileDraft, *, binding: tuple[str, ...] = (),
              summary: dict[str, Any] | None = None) -> str:
        receipt = secrets.token_hex(32)
        if len(self.pending) >= 64:
            self.pending.pop(next(iter(self.pending)))
        self.pending[receipt] = Validation(draft, time.monotonic() + VALID_FOR_SECONDS, binding, deepcopy(summary))
        return receipt

    def previous_code_check(self, revision: str, binding: tuple[str, ...]) -> dict[str, Any] | None:
        for receipt, entry in self.pending.items():
            if (entry.summary and entry.draft.revision == revision and entry.binding == binding
                    and entry.expires > time.monotonic()):
                return {"validationId": receipt, "validation": deepcopy(entry.summary)}
        return None

    def consume(self, receipt: Any, revision: str, *, binding: tuple[str, ...] = ()) -> Validation:
        entry = self.pending.pop(receipt, None) if isinstance(receipt, str) else None
        if (not entry or entry.draft.revision != revision or entry.binding != binding
                or entry.expires <= time.monotonic()):
            raise stale_draft()
        return entry
