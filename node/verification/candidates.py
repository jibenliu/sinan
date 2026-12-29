"""Immutable replay inputs indexed independently of a run's current workspace."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from node.core.ports.workspace import WorkspaceHandle
from node.storage.sqlite.store import CANDIDATE_LOOKUP, LocalNodeStore
from node.workspace.local import (
    LocalWorkspaceManager,
    WorkspaceError,
    _canonical_json,
    _digest,
)


class CandidateError(WorkspaceError):
    """The requested baseline or sealed candidate cannot be established."""


@contextmanager
def _guard() -> Iterator[None]:
    try:
        yield
    except CandidateError:
        raise
    except (WorkspaceError, OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        raise CandidateError("candidate archive missing, invalid or inaccessible") from exc


@dataclass(frozen=True)
class SealedCandidate:
    candidate_id: str
    run_id: str
    generation: int
    contract_digest: str
    candidate_digest: str
    handle: WorkspaceHandle
    baseline_dir: Path
    candidate_dir: Path
    evidence_dir: Path
    sealed_at: str

    @property
    def workspace_id(self) -> str:
        return self.handle.workspace_id

    @property
    def workspace_rev(self) -> str:
        return self.handle.workspace_rev

    @property
    def baseline_digest(self) -> str:
        return self.handle.baseline_digest

    def binding(self) -> dict[str, str]:
        """Only these fields belong in an attempt registration."""
        return {
            "contractDigest": self.contract_digest,
            "baselineDigest": self.baseline_digest,
            "candidateDigest": self.candidate_digest,
            "workspaceRev": self.workspace_rev,
            "artifactRef": self.candidate_id,
        }


def _require_digest(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise CandidateError("invalid digest")


def _require_id(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise CandidateError("invalid archive identifier")


def _directory(path: Path, *, create: bool = False) -> Path:
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise CandidateError("invalid archive directory")
    return path


def _run_directory(manager: LocalWorkspaceManager, run_id: str, *, create: bool = False) -> Path:
    _require_id(run_id)
    root = _directory(manager.root).resolve()
    archive = _directory(root / "acceptance", create=create)
    return _directory(archive / run_id, create=create)


def _file(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CandidateError("unsafe file in candidate archive")


def _walk_error(error: OSError) -> None:
    raise error


def _tree(
    root: Path, *, freeze: bool = False, readonly: bool = False, sealed: bool = False,
) -> str:
    """Bind directory structure and executable bits omitted by the wire manifest."""
    _directory(root)
    layout: dict[str, int] = {}
    for directory, dirs, files in os.walk(root, onerror=_walk_error):
        parent = Path(directory)
        for name in dirs:
            _directory(parent / name)
        for path in [parent, *(parent / name for name in files)]:
            if path != parent:
                _file(path)
            mode = path.lstat().st_mode
            if (readonly or (sealed and path != parent)) and mode & 0o222:
                raise CandidateError("replay input is writable")
            layout[path.relative_to(root).as_posix()] = mode & ~0o222
            if freeze:
                path.chmod(stat.S_IMODE(mode) & ~0o222)
    return _digest(layout)


def _verify_copy(snapshot: Path, expected_digest: str, layout: str) -> Path:
    source = _directory(_directory(snapshot) / "input")
    manifest_path = source / "manifest.json"
    _file(manifest_path)
    if (source.stat().st_mode | manifest_path.stat().st_mode) & 0o222:
        raise CandidateError("input manifest is writable")
    manifest = LocalWorkspaceManager._read_baseline_manifest(manifest_path)
    work = source / "work"
    if (
        _digest(manifest) != expected_digest
        or _tree(work, readonly=True) != layout
        or LocalWorkspaceManager._manifest(work) != manifest
    ):
        raise CandidateError("replay input differs from the recorded manifest")
    return work


def _publish_copy(
    snapshot: Path, source: Path, manifest: list[dict[str, Any]], layout: str,
) -> None:
    # A crash between rename and index insertion leaves a complete snapshot.
    # Only a matching, read-only snapshot may be adopted on retry.
    digest = _digest(manifest)
    if not os.path.lexists(snapshot):
        with tempfile.TemporaryDirectory(dir=snapshot.parent) as temporary:
            # On macOS renaming a read-only directory itself fails. Publish
            # the writable envelope containing the already frozen input.
            staging = Path(temporary) / "input"
            staging.mkdir()
            shutil.copytree(source, staging / "work", symlinks=True)
            (staging / "manifest.json").write_text(_canonical_json(manifest), encoding="utf-8")
            _tree(staging, freeze=True)
            _verify_copy(Path(temporary), digest, layout)
            try:
                Path(temporary).rename(snapshot)
                return
            except OSError:
                if not os.path.lexists(snapshot):
                    raise
    _verify_copy(snapshot, digest, layout)


def _workspace(
    manager: LocalWorkspaceManager, prior: WorkspaceHandle | str,
) -> tuple[WorkspaceHandle, dict[str, Any], str]:
    workspace_id = prior.workspace_id if isinstance(prior, WorkspaceHandle) else prior
    if not re.fullmatch(r"ws-[0-9a-f]{32}", workspace_id):
        raise CandidateError("invalid local workspace")
    folder = _directory(manager.root.resolve() / workspace_id)
    _file(folder / "meta.json")
    _file(folder / "baseline.json")
    handle, meta = manager._load_prior_workspace(prior)
    work = _directory(folder / "work")
    if Path(handle.working_copy).resolve() != work:
        raise CandidateError("workspace path mismatch")
    if meta.get("quarantined") is not False or os.path.lexists(folder / "QUARANTINE.json"):
        raise CandidateError("workspace quarantined")
    if type(meta.get("sealed")) is not bool:
        raise CandidateError("invalid workspace seal")
    if _digest(manager.baseline_snapshot(handle)) != handle.baseline_digest:
        raise CandidateError("workspace baseline changed")
    return handle, meta, _tree(work, sealed=meta["sealed"])


def _sealed_snapshot(manager: LocalWorkspaceManager, handle: WorkspaceHandle) -> dict[str, Any]:
    sealed = manager.root / handle.workspace_id / "sealed.json"
    _file(sealed)
    snapshot = manager.snapshot(handle)
    if (
        not snapshot["sealed"] or snapshot["quarantined"] or snapshot["workspaceRev"] != "W1"
        or snapshot["files"] != manager._read_baseline_manifest(sealed)
    ):
        raise CandidateError("sealed workspace manifest mismatch")
    return snapshot


def _candidate_id(run_id: str, workspace_id: str) -> str:
    # Stable across restarts, distinct for equal content in a new fork or run.
    return "candidate-" + _digest([run_id, workspace_id]).removeprefix("sha256:")


def _local_handle(handle: WorkspaceHandle, layout: str) -> str:
    # Do not persist absolute workspace or source paths in the candidate index.
    return _canonical_json({
        "workspaceId": handle.workspace_id,
        "workspaceRev": "W1",
        "workingCopy": f"{handle.workspace_id}/work",
        "layoutDigest": layout,
        "baselineDigest": handle.baseline_digest,
    })


def _checked_candidate(
    manager: LocalWorkspaceManager,
    row: sqlite3.Row | None,
    run_id: str,
    artifact_ref: str,
    *,
    contract_digest: str,
    baseline_digest: str,
    candidate_digest: str,
    workspace_rev: str,
    generation: int | None,
) -> SealedCandidate:
    for digest in (contract_digest, baseline_digest, candidate_digest):
        _require_digest(digest)
    if (
        row is None or row["run_id"] != run_id or row["candidate_id"] != artifact_ref
        or row["contract_digest"] != contract_digest
        or row["baseline_digest"] != baseline_digest
        or row["candidate_digest"] != candidate_digest
        or workspace_rev != "W1"
        or (generation is not None and (type(generation) is not int or generation != row["generation"]))
    ):
        raise CandidateError("candidate binding mismatch")

    run = _run_directory(manager, run_id)
    _require_id(artifact_ref)
    folder = _directory(run / artifact_ref)
    evidence = _directory(folder / "evidence")
    workspace_id = json.loads(row["handle_json"])["workspaceId"]
    if artifact_ref != _candidate_id(run_id, workspace_id):
        raise CandidateError("candidate workspace mismatch")
    handle, meta, layout = _workspace(manager, workspace_id)
    snapshot = _sealed_snapshot(manager, handle)
    if (
        row["handle_json"] != _local_handle(handle, layout)
        or row["evidence_dir"] != evidence.relative_to(manager.root.resolve()).as_posix()
        or row["sealed_at"] != meta.get("sealedAt")
        or meta.get("sealedRev") != "W1"
        or handle.workspace_rev != "W1" or handle.baseline_digest != baseline_digest
        or snapshot["manifestDigest"] != candidate_digest
    ):
        raise CandidateError("sealed workspace mismatch")

    return SealedCandidate(
        candidate_id=artifact_ref,
        run_id=run_id,
        generation=row["generation"],
        contract_digest=contract_digest,
        candidate_digest=candidate_digest,
        handle=handle,
        baseline_dir=_verify_copy(run / "baseline", baseline_digest, row["baseline_layout"]),
        candidate_dir=_verify_copy(folder / "snapshot", candidate_digest, layout),
        evidence_dir=evidence,
        sealed_at=row["sealed_at"],
    )


class CandidateStore:
    def __init__(self, store: LocalNodeStore, workspace: LocalWorkspaceManager) -> None:
        self.store = store
        self.workspace = workspace

    def _current(self, run_id: str, handle: WorkspaceHandle) -> None:
        _require_id(handle.workspace_id)
        work = self.workspace.root.resolve() / handle.workspace_id / "work"
        if Path(handle.working_copy).resolve() != work:
            raise CandidateError("workspace path mismatch")
        current = self.store.get_workspace(run_id)
        if current is not None and current.workspace_id != handle.workspace_id:
            raise CandidateError("workspace does not belong to the current run")

    @_guard()
    def save_baseline(self, run_id: str, handle: WorkspaceHandle) -> Path:
        """Capture W0 exactly once, before dispatching a writing process."""
        _require_id(run_id)
        self._current(run_id, handle)
        row = self.store.get_baseline(run_id)
        run = _run_directory(self.workspace, run_id, create=row is None)
        target = run / "baseline"
        if row is not None:
            if (row["workspace_id"], row["baseline_digest"]) != (
                handle.workspace_id, handle.baseline_digest,
            ):
                raise CandidateError("baseline binding mismatch")
            return _verify_copy(target, handle.baseline_digest, row["layout_digest"])

        _, meta, layout = _workspace(self.workspace, handle)
        current = self.workspace.snapshot(handle)
        if meta.get("sealed") is not False or current["manifestDigest"] != handle.baseline_digest:
            raise CandidateError("workspace already differs from W0")
        work = self.workspace.root / handle.workspace_id / "work"
        _publish_copy(target, work, current["files"], layout)
        self.store.record_baseline(run_id, handle.workspace_id, handle.baseline_digest, layout)
        return target / "input" / "work"

    @_guard()
    def seal(
        self, run_id: str, handle: WorkspaceHandle, *, contract_digest: str,
    ) -> SealedCandidate:
        """Seal once per workspace. A rework fork gets a new generation."""
        _require_digest(contract_digest)
        run = _run_directory(self.workspace, run_id)
        owner = self.store.get_baseline(run_id)
        if owner is None or owner["baseline_digest"] != handle.baseline_digest:
            raise CandidateError("original baseline missing or mismatched")
        self._current(run_id, handle)
        artifact_ref = _candidate_id(run_id, handle.workspace_id)
        prior = self.store.get_candidate(artifact_ref)
        if prior is None:
            _verify_copy(run / "baseline", handle.baseline_digest, owner["layout_digest"])
            _, meta, layout = _workspace(self.workspace, handle)
            if owner["workspace_id"] != handle.workspace_id:
                parent = self.store.get_candidate(
                    _candidate_id(run_id, meta.get("forkedFromWorkspaceId"))
                )
                if (
                    parent is None or parent["run_id"] != run_id
                    or meta.get("forkedFromRunId") not in (None, run_id)
                ):
                    raise CandidateError("unrelated workspace cannot inherit the run baseline")

            # The workspace manager writes these metadata files by atomic replace.
            # Do not follow pre-existing links through its temporary filenames.
            folder = self.workspace.root / handle.workspace_id
            for name in ("meta.json.tmp", "sealed.json.tmp"):
                if os.path.lexists(folder / name):
                    raise CandidateError("unsafe temporary workspace metadata")
            result = self.workspace.seal(handle)
            snapshot = _sealed_snapshot(self.workspace, handle)
            digest = result["manifestDigest"]
            if snapshot["manifestDigest"] != digest:
                raise CandidateError("workspace changed during seal")
            destination = _directory(run / artifact_ref, create=True)
            _publish_copy(destination / "snapshot", folder / "work", snapshot["files"], layout)
            evidence = _directory(destination / "evidence", create=True)
            self.store.record_candidate(
                candidate_id=artifact_ref,
                run_id=run_id,
                contract_digest=contract_digest,
                baseline_digest=handle.baseline_digest,
                candidate_digest=digest,
                handle_json=_local_handle(handle, layout),
                evidence_dir=evidence.relative_to(self.workspace.root.resolve()).as_posix(),
                sealed_at=result["sealedAt"],
            )
        else:
            digest = prior["candidate_digest"]
        return self.load(
            run_id,
            artifact_ref,
            contract_digest=contract_digest,
            baseline_digest=handle.baseline_digest,
            candidate_digest=digest,
        )

    @_guard()
    def load(
        self, run_id: str, artifact_ref: str, *, contract_digest: str,
        baseline_digest: str, candidate_digest: str, workspace_rev: str = "W1",
        generation: int | None = None,
    ) -> SealedCandidate:
        return _checked_candidate(
            self.workspace, self.store.get_candidate(artifact_ref), run_id, artifact_ref,
            contract_digest=contract_digest, baseline_digest=baseline_digest,
            candidate_digest=candidate_digest, workspace_rev=workspace_rev, generation=generation,
        )

    def _attempt_path(self, item: SealedCandidate, attempt_id: str) -> Path:
        _require_id(attempt_id)
        checked = self.load(
            item.run_id, item.candidate_id, contract_digest=item.contract_digest,
            baseline_digest=item.baseline_digest, candidate_digest=item.candidate_digest,
            generation=item.generation,
        )
        if checked != item:
            raise CandidateError("attempt references a different candidate")
        return checked.evidence_dir / attempt_id

    @_guard()
    def attempt_dir(self, item: SealedCandidate, attempt_id: str) -> Path:
        """Allocate fresh output. Retrying cannot overwrite prior observations."""
        path = self._attempt_path(item, attempt_id)
        path.mkdir(mode=0o700)
        return path

    @_guard()
    def seal_evidence(self, item: SealedCandidate, attempt_id: str) -> Path:
        path = self._attempt_path(item, attempt_id)
        _tree(path, freeze=True)
        return path


@_guard()
def load_for_export(
    store_path: str | Path, workspace_root: str | Path, run_id: str, artifact_ref: str, *,
    contract_digest: str, baseline_digest: str, candidate_digest: str,
    workspace_rev: str = "W1", generation: int | None = None,
) -> SealedCandidate:
    """Read only the accepted binding. Never open a node store in migration mode."""
    uri = Path(store_path).expanduser().resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(CANDIDATE_LOOKUP, (artifact_ref,)).fetchone()
    return _checked_candidate(
        LocalWorkspaceManager(workspace_root), row, run_id, artifact_ref,
        contract_digest=contract_digest, baseline_digest=baseline_digest,
        candidate_digest=candidate_digest, workspace_rev=workspace_rev, generation=generation,
    )
