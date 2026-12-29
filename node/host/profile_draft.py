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
VALID_FOR_SECONDS = 600


def stale_draft() -> HostError:
    return HostError(
        "DRAFT_STALE", "Project or validation changed. Inspect and validate again.", status=409
    )


def _file_identity(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        raise stale_draft()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def check_copy_source(root: Path) -> None:
    """Use the provider's symlink check without reading or copying project files."""
    try:
        LocalWorkspaceManager._scan_source(root, {".git"})
    except (OSError, WorkspaceError) as error:
        raise HostError("DRAFT_INVALID", "Cannot prepare an isolated copy.", status=422) from error


@dataclass(frozen=True)
class ProfileDraft:
    revision: str
    profile: dict[str, Any]
    pack: dict[str, Any]
    runner: dict[str, Any] | None = None

    def preview(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "profile": self.profile,
            "pack": self.pack,
        }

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
        check_copy_source(source["path"])
        try:
            with tempfile.TemporaryDirectory(dir=data_dir) as temporary:
                root = Path(temporary)
                path = self.write(root)
                pack_path = root / "checks.json"
                if not validate_pack(pack_path).ok:
                    raise ValueError("invalid checks")
                validate_profile_for_source(path, source=source)
                specs = load_assertion_pack(pack_path)
                if tuple(spec.kind for spec in specs) != CHECKS:
                    raise ValueError("unexpected starter checks")
                fixture = root / "sample"
                fixture.mkdir()
                manager = LocalWorkspaceManager(root / "workspaces")
                handle = manager.prepare(str(fixture))
                verifier = DeterministicVerifier(manager)
                working = Path(handle.working_copy)
                report = working / OUTPUT
                report.parent.mkdir()
                citation = "material:0123456789abcdef"
                sections = next(spec for spec in specs if spec.kind == "markdown_sections")
                headings = [s.split("|")[0] for s in sections.expected]
                report.write_text("".join(f"# {s}\n" for s in headings) + citation, encoding="utf-8")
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
        except (HostError, OSError, ValueError, WorkspaceError) as error:
            raise HostError(
                "DRAFT_INVALID", "Cannot validate the document profile or isolated copy.", status=422
            ) from error


def build_draft(source: dict[str, Any], hints: list[dict[str, str]]) -> ProfileDraft:
    """Bind a fixed template to the inspected source and its root markers."""
    root = source["path"]
    if not hints:
        raise stale_draft()
    try:
        contract = profile_for_delivery_type("analysis")
        if (
            contract is None or contract.ref != "analysis-doc@v1"
            or contract.default_output_path != OUTPUT
            or set(contract.default_acceptance_checks) != set(CHECKS)
            or not contract.required_sections
        ):
            raise DeliveryProfileError("unsupported analysis profile")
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
        "workspace": {"defaultMode": "isolated_copy", "allowedModes": ["isolated_copy"]},
        "assertionPacks": ["checks.json"],
    }
    pack = {
        "acceptanceId": "ANALYSISDOC",
        "assertions": [
            {"assertionId": "ANALYSISDOC", "kind": "file_exists", "path": OUTPUT},
            {"assertionId": "ANALYSISDOC-SCOPE", "kind": "path_scope", "expected": [OUTPUT]},
            {"assertionId": "ANALYSISDOC-CITATIONS", "kind": "material_citations", "path": OUTPUT},
            {
                "assertionId": "ANALYSISDOC-SECTIONS", "kind": "markdown_sections",
                "path": OUTPUT, "expected": list(contract.required_sections),
            },
        ],
    }
    inputs = [
        source["fingerprint"], source["git_remote_identity"], source["dirty"], source["warnings"],
        hints, identity, profile, pack,
    ]
    revision = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    return ProfileDraft(revision, profile, pack)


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
