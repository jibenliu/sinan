"""Workspace export/import bundle tests for cross-node takeover (task-78)."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path

from node.workspace import (
    LocalWorkspaceManager,
    WorkspaceError,
    WorkspaceModifiedAfterSeal,
    WorkspaceNotFound,
    WorkspaceQuarantined,
)
from node.workspace.local import (
    WorkspaceBundleError,
    _safe_bundle_member_path,
)


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _digest(value) -> str:
    canonical = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _tar_entry(
    name: str,
    *,
    kind: str = "file",
    data: bytes | None = None,
    linkname: str = "",
) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    if kind == "dir":
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
        info.size = 0
    elif kind == "symlink":
        info.type = tarfile.SYMTYPE
        info.linkname = linkname
        info.mode = 0o777
        info.size = 0
    elif kind == "hardlink":
        info.type = tarfile.LNKTYPE
        info.linkname = linkname
        info.mode = 0o644
        info.size = 0
    elif kind == "fifo":
        info.type = tarfile.FIFOTYPE
        info.mode = 0o644
        info.size = 0
    elif kind == "chr":
        info.type = tarfile.CHRTYPE
        info.devmajor = 1
        info.devminor = 3
        info.mode = 0o600
        info.size = 0
    else:
        info.type = tarfile.REGTYPE
        info.mode = 0o644
        info.size = len(data or b"")
    return info


def _build_archive(entries: list[tuple[tarfile.TarInfo, bytes | None]]) -> bytes:
    buffer = io.BytesIO()
    with gzip.GzipFile(
        filename="",
        mode="wb",
        fileobj=buffer,
        mtime=0,
    ) as gz:
        with tarfile.open(
            fileobj=gz,
            mode="w",
            format=tarfile.PAX_FORMAT,
        ) as archive:
            for info, data in entries:
                archive.addfile(
                    info,
                    io.BytesIO(data) if data is not None else None,
                )
    return buffer.getvalue()


def _load_entries(archive: bytes) -> list[tuple[tarfile.TarInfo, bytes | None]]:
    entries: list[tuple[tarfile.TarInfo, bytes | None]] = []
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar.getmembers():
            data = None
            if member.isreg():
                extracted = tar.extractfile(member)
                data = extracted.read() if extracted is not None else b""
            clone = _tar_entry(
                member.name,
                kind=(
                    "dir"
                    if member.isdir()
                    else "symlink"
                    if member.issym()
                    else "hardlink"
                    if member.islnk()
                    else "fifo"
                    if member.isfifo()
                    else "chr"
                    if member.ischr()
                    else "file"
                ),
                data=data,
                linkname=member.linkname,
            )
            entries.append((clone, data))
    return entries


def _replace_entry(
    entries: list[tuple[tarfile.TarInfo, bytes | None]],
    name: str,
    data: bytes,
) -> list[tuple[tarfile.TarInfo, bytes | None]]:
    result = []
    for info, entry_data in entries:
        if info.name == name:
            result.append((_tar_entry(name, data=data), data))
        else:
            result.append((info, entry_data))
    return result


def _remove_entry(
    entries: list[tuple[tarfile.TarInfo, bytes | None]],
    name: str,
) -> list[tuple[tarfile.TarInfo, bytes | None]]:
    return [
        (info, data) for info, data in entries if info.name != name
    ]


class WorkspaceBundleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.boundary = Path(self.temporary.name)
        self.repo = self.boundary / "repo"
        (self.repo / "sub").mkdir(parents=True)
        (self.repo / ".git").mkdir()
        (self.repo / "a.txt").write_text("one\n", encoding="utf-8")
        (self.repo / "sub" / "b.txt").write_text("two\n", encoding="utf-8")
        (self.repo / "sub" / "keep.txt").write_text("keep\n", encoding="utf-8")
        (self.repo / ".git" / "config").write_text(
            "source-only\n",
            encoding="utf-8",
        )
        self.root = self.boundary / "workspaces"
        self.manager = LocalWorkspaceManager(self.root)

    def _modified_prior(self):
        handle = self.manager.prepare(str(self.repo), base_ref="main")
        work = Path(handle.working_copy)
        (work / "a.txt").write_text("one-candidate\n", encoding="utf-8")
        (work / "c.txt").write_text("added\n", encoding="utf-8")
        (work / "binary.bin").write_bytes(b"\x00\x01\x02payload\x00")
        (work / "sub" / "b.txt").unlink()
        (work / "empty-dir").mkdir()
        (work / "caf\u00e9.txt").write_text("unicode\n", encoding="utf-8")
        return handle

    def _workspace_dirs(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted(path.name for path in self.root.iterdir())

    def test_export_import_roundtrip_preserves_edits_baseline_and_provenance(
        self,
    ) -> None:
        prior = self._modified_prior()
        prior_work = Path(prior.working_copy)
        prior_snapshot = self.manager.snapshot(prior)
        prior_diff = self.manager.diff(prior)
        prior_baseline = self.manager.baseline_snapshot(prior)
        prior_content = {
            "a": file_digest(prior_work / "a.txt"),
            "c": file_digest(prior_work / "c.txt"),
            "binary": file_digest(prior_work / "binary.bin"),
        }
        source_before = {
            "a": file_digest(self.repo / "a.txt"),
            "b": file_digest(self.repo / "sub" / "b.txt"),
            "config": file_digest(self.repo / ".git" / "config"),
        }

        export = self.manager.export_bundle(prior, from_run_id="run-1")
        self.assertEqual(export["format"], "tar.gz")
        archive_bytes = base64.b64decode(export["archiveBase64"])
        self.assertEqual(len(archive_bytes), export["size"])
        self.assertEqual(_sha(archive_bytes), export["digest"])
        raw_archive = export["archiveBase64"]
        self.assertNotIn(str(self.repo.resolve()), raw_archive)
        self.assertNotIn(str(self.repo.resolve()), json.dumps(export["metadata"]))
        self.assertNotIn("sourcePath", export["metadata"])
        self.assertNotIn("sourcePath", raw_archive)
        self.assertEqual(
            export["metadata"]["workspaceRev"],
            "W1",
        )
        self.assertEqual(
            export["metadata"]["baselineDigest"],
            prior.baseline_digest,
        )
        self.assertEqual(export["fileCount"], len(prior_snapshot["files"]))
        self.assertEqual(export["baselineFileCount"], len(prior_baseline))
        entries = _load_entries(archive_bytes)
        names = [info.name for info, _data in entries]
        self.assertEqual(
            names[:2],
            ["bundle.json", "baseline.json"],
        )
        self.assertIn("work/a.txt", names)
        self.assertIn("work/c.txt", names)
        self.assertIn("work/binary.bin", names)
        self.assertIn("work/empty-dir", names)
        self.assertIn("baseline-work/a.txt", names)
        self.assertIn("baseline-work/sub/b.txt", names)
        self.assertNotIn("work/sub/b.txt", names)
        self.assertNotIn("meta.json", names)
        self.assertFalse(any("evidence" in name for name in names))
        bundle_json = json.loads(
            next(data for info, data in entries if info.name == "bundle.json")
        )
        self.assertEqual(bundle_json, export["metadata"])

        imported = self.manager.import_bundle(
            export["archiveBase64"],
            from_run_id="run-1",
            takeover_id="takeover-1",
            expected_digest=export["digest"],
            expected_size=export["size"],
        )
        imported_work = Path(imported.working_copy)
        self.assertNotEqual(imported.workspace_id, prior.workspace_id)
        self.assertNotEqual(imported_work.resolve(), prior_work.resolve())
        self.assertEqual(imported.workspace_rev, "W1")
        self.assertEqual(imported.baseline_digest, prior.baseline_digest)
        self.assertEqual(imported.base_ref, "main")
        self.assertEqual(
            Path(imported.source_path).resolve(),
            (self.root / imported.workspace_id / "baseline-source").resolve(),
        )
        self.assertNotIn(str(self.repo.resolve()), imported.source_path)
        self.assertEqual(
            (Path(imported.source_path) / "a.txt").read_text(
                encoding="utf-8"
            ),
            "one\n",
        )
        self.assertEqual(
            self.manager.baseline_snapshot(imported),
            prior_baseline,
        )
        imported_diff = self.manager.diff(imported)
        self.assertEqual(
            imported_diff,
            {**prior_diff, "workspaceId": imported.workspace_id},
        )
        self.assertEqual(
            (imported_work / "a.txt").read_text(encoding="utf-8"),
            "one-candidate\n",
        )
        self.assertEqual(
            (imported_work / "c.txt").read_text(encoding="utf-8"),
            "added\n",
        )
        self.assertEqual(
            (imported_work / "binary.bin").read_bytes(),
            b"\x00\x01\x02payload\x00",
        )
        self.assertEqual(
            (imported_work / "caf\u00e9.txt").read_text(encoding="utf-8"),
            "unicode\n",
        )
        self.assertFalse((imported_work / "sub" / "b.txt").exists())
        self.assertTrue((imported_work / "empty-dir").is_dir())
        self.assertFalse((imported_work / ".git").exists())
        meta = json.loads(
            (self.root / imported.workspace_id / "meta.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(meta["takeoverId"], "takeover-1")
        self.assertEqual(meta["importedFromRunId"], "run-1")
        self.assertEqual(meta["bundleDigest"], export["digest"])
        self.assertEqual(meta["bundleSize"], export["size"])
        self.assertEqual(meta["sourcePath"], imported.source_path)
        self.assertFalse(meta["sealed"])
        self.assertFalse(meta["quarantined"])

        # Import via mapping and via raw bytes also works.
        via_mapping = self.manager.import_bundle(export)
        via_bytes = self.manager.import_bundle(archive_bytes)
        via_keyword = self.manager.import_bundle(archive_bytes=archive_bytes)
        for handle in (via_mapping, via_bytes, via_keyword):
            self.assertEqual(handle.workspace_rev, "W1")
            self.assertEqual(
                self.manager.snapshot(handle)["manifestDigest"],
                prior_snapshot["manifestDigest"],
            )

        # Imported copy is writable and edits never mutate the prior.
        (imported_work / "a.txt").write_text("run2\n", encoding="utf-8")
        self.assertEqual(
            (prior_work / "a.txt").read_text(encoding="utf-8"),
            "one-candidate\n",
        )
        self.assertEqual(
            self.manager.snapshot(prior)["manifestDigest"],
            prior_snapshot["manifestDigest"],
        )
        self.assertEqual(self.manager.diff(prior), prior_diff)
        self.assertEqual(
            file_digest(prior_work / "a.txt"),
            prior_content["a"],
        )
        self.assertEqual(
            {
                "a": file_digest(self.repo / "a.txt"),
                "b": file_digest(self.repo / "sub" / "b.txt"),
                "config": file_digest(self.repo / ".git" / "config"),
            },
            source_before,
        )

    def test_bundle_export_import_keeps_workspace_exclusions(self) -> None:
        manager = LocalWorkspaceManager(
            self.boundary / "excluded-workspaces",
            default_exclude=(".git", "node_modules", "build"),
        )
        prior = manager.prepare(str(self.repo), base_ref="main")
        work = Path(prior.working_copy)
        (work / "a.txt").write_text("changed\n", encoding="utf-8")
        (work / "node_modules" / "dep").mkdir(parents=True)
        (work / "node_modules" / "dep" / "index.js").write_text("generated", encoding="utf-8")
        (work / "build").mkdir()
        (work / "build" / "compiled.bin").write_bytes(b"binary")
        export = manager.export_bundle(prior, from_run_id="run-1")
        self.assertIn("node_modules", export["metadata"]["exclude"])
        self.assertIn("build", export["metadata"]["exclude"])
        entries = _load_entries(base64.b64decode(export["archiveBase64"]))
        names = [info.name for info, _data in entries]
        self.assertFalse(any("node_modules" in name for name in names))
        self.assertFalse(any(name.startswith("work/build") for name in names))
        imported = manager.import_bundle(
            export["archiveBase64"],
            expected_digest=export["digest"],
            expected_size=export["size"],
        )
        imported_work = Path(imported.working_copy)
        self.assertFalse((imported_work / "node_modules").exists())
        self.assertFalse((imported_work / "build").exists())
        self.assertEqual(
            [entry["path"] for entry in manager.snapshot(imported)["files"]],
            ["a.txt", "sub/b.txt", "sub/keep.txt"],
        )
        meta = json.loads(
            (manager.root / imported.workspace_id / "meta.json").read_text(encoding="utf-8")
        )
        self.assertEqual(meta["exclude"], [".git", "build", "node_modules"])

    def test_export_is_deterministic_and_w0_roundtrips(self) -> None:
        prior = self._modified_prior()
        first = self.manager.export_bundle(prior, from_run_id="run-1")
        second = self.manager.export_bundle(prior, from_run_id="run-1")
        self.assertEqual(first["digest"], second["digest"])
        self.assertEqual(first["size"], second["size"])
        self.assertEqual(first["archiveBase64"], second["archiveBase64"])
        self.assertEqual(first["metadata"], second["metadata"])

        clean = self.manager.prepare(str(self.repo), base_ref="main")
        clean_export = self.manager.export_bundle(clean)
        self.assertEqual(clean_export["workspaceRev"], "W0")
        imported = self.manager.import_bundle(
            clean_export["archiveBase64"],
            expected_digest=clean_export["digest"],
            expected_size=clean_export["size"],
        )
        self.assertEqual(imported.workspace_rev, "W0")
        self.assertEqual(self.manager.diff(imported)["changes"], [])
        self.assertEqual(
            self.manager.snapshot(imported)["manifestDigest"],
            clean.baseline_digest,
        )

    def test_export_refuses_unsafe_and_oversized_prior_workspace(self) -> None:
        with self.assertRaises(WorkspaceNotFound):
            self.manager.export_bundle("ws-missing")

        quarantined = self.manager.prepare(str(self.repo))
        self.manager.quarantine(quarantined, "earlier violation")
        with self.assertRaises(WorkspaceQuarantined):
            self.manager.export_bundle(quarantined)

        symlinked = self.manager.prepare(str(self.repo))
        os.symlink(
            Path(symlinked.working_copy) / "a.txt",
            Path(symlinked.working_copy) / "link.txt",
        )
        with self.assertRaises(WorkspaceError):
            self.manager.export_bundle(symlinked)

        tampered = self.manager.prepare(str(self.repo))
        work = Path(tampered.working_copy)
        (work / "a.txt").write_text("candidate\n", encoding="utf-8")
        self.manager.seal(tampered)
        os.chmod(work / "a.txt", 0o644)
        (work / "a.txt").write_text("tampered\n", encoding="utf-8")
        with self.assertRaises(WorkspaceModifiedAfterSeal):
            self.manager.export_bundle(tampered)

        prior = self._modified_prior()
        with self.assertRaises(WorkspaceBundleError):
            self.manager.export_bundle(prior, max_bytes=10)
        with self.assertRaises(WorkspaceBundleError):
            self.manager.export_bundle(prior, max_files=2)
        with self.assertRaises(WorkspaceBundleError):
            self.manager.export_bundle(prior, max_uncompressed_bytes=5)
        self.assertEqual(
            self.manager.snapshot(prior)["workspaceRev"],
            "W1",
        )

    def _assert_import_rejected(
        self,
        archive: bytes | str | dict,
        *,
        expected_error: type[BaseException] = WorkspaceError,
        max_bytes: int | None = None,
        max_files: int | None = None,
        max_uncompressed_bytes: int | None = None,
        expected_digest: str | None = None,
        expected_size: int | None = None,
    ) -> None:
        before = self._workspace_dirs()
        with self.assertRaises(expected_error):
            self.manager.import_bundle(
                archive,
                max_bytes=max_bytes,
                max_files=max_files,
                max_uncompressed_bytes=max_uncompressed_bytes,
                expected_digest=expected_digest,
                expected_size=expected_size,
            )
        self.assertEqual(self._workspace_dirs(), before)

    def test_import_rejects_unsafe_archives_and_tampering(self) -> None:
        prior = self._modified_prior()
        export = self.manager.export_bundle(prior)
        raw = base64.b64decode(export["archiveBase64"])
        entries = _load_entries(raw)

        # Archive-level digest/size/base64/format failures.
        self._assert_import_rejected(
            export["archiveBase64"],
            expected_digest="sha256:" + "0" * 64,
        )
        self._assert_import_rejected(
            export["archiveBase64"],
            expected_size=export["size"] + 1,
        )
        self._assert_import_rejected("not-base64!!!")
        self._assert_import_rejected(b"not a gzip archive")
        self._assert_import_rejected(
            export["archiveBase64"],
            max_bytes=10,
        )

        # Path traversal / absolute paths / unknown top-level entries.
        for unsafe_name in (
            "/etc/passwd",
            "../escape.txt",
            "work/../../escape.txt",
            "work/../escape.txt",
            "other/evil.txt",
        ):
            with self.subTest(unsafe_name=unsafe_name):
                archive = _build_archive(
                    [
                        (
                            _tar_entry("bundle.json", data=b"{}"),
                            b"{}",
                        ),
                        (
                            _tar_entry("baseline.json", data=b"[]"),
                            b"[]",
                        ),
                        (
                            _tar_entry(unsafe_name, data=b"evil"),
                            b"evil",
                        ),
                    ]
                )
                self._assert_import_rejected(archive)

        # Symlink / hardlink / FIFO / device entries.
        for special in (
            ("symlink", "work/link", "../outside"),
            ("hardlink", "work/hard", "work/a.txt"),
            ("fifo", "work/fifo", ""),
            ("chr", "work/dev", ""),
        ):
            with self.subTest(special=special):
                kind, name, linkname = special
                archive = _build_archive(
                    [
                        (
                            _tar_entry("bundle.json", data=b"{}"),
                            b"{}",
                        ),
                        (
                            _tar_entry("baseline.json", data=b"[]"),
                            b"[]",
                        ),
                        (
                            _tar_entry("work/a.txt", data=b"a"),
                            b"a",
                        ),
                        (
                            _tar_entry(
                                name,
                                kind=kind,
                                linkname=linkname,
                            ),
                            None,
                        ),
                    ]
                )
                self._assert_import_rejected(archive)

        # Missing baseline / missing work / duplicate / conflict.
        self._assert_import_rejected(
            _build_archive(
                [
                    (_tar_entry("bundle.json", data=b"{}"), b"{}"),
                    (_tar_entry("work/a.txt", data=b"a"), b"a"),
                ]
            )
        )
        self._assert_import_rejected(
            _build_archive(
                [
                    (_tar_entry("bundle.json", data=b"{}"), b"{}"),
                    (_tar_entry("baseline.json", data=b"[]"), b"[]"),
                ]
            )
        )
        self._assert_import_rejected(
            _build_archive(
                [
                    (_tar_entry("bundle.json", data=b"{}"), b"{}"),
                    (_tar_entry("baseline.json", data=b"[]"), b"[]"),
                    (_tar_entry("work/a.txt", data=b"a"), b"a"),
                    (_tar_entry("work/a.txt", data=b"b"), b"b"),
                ]
            )
        )
        self._assert_import_rejected(
            _build_archive(
                [
                    (_tar_entry("bundle.json", data=b"{}"), b"{}"),
                    (_tar_entry("baseline.json", data=b"[]"), b"[]"),
                    (_tar_entry("work/a", data=b"a"), b"a"),
                    (_tar_entry("work/a/b", data=b"b"), b"b"),
                ]
            )
        )

        # Tampered metadata (baseline digest, counts, candidate, revision).
        tampered_metadata = json.loads(
            next(
                data
                for info, data in entries
                if info.name == "bundle.json"
            )
        )
        for key, value in (
            ("baselineDigest", "sha256:" + "1" * 64),
            ("fileCount", 999),
            ("candidateDigest", "sha256:" + "2" * 64),
            (
                "workspaceRev",
                "W0" if tampered_metadata["workspaceRev"] == "W1" else "W1",
            ),
            ("format", "zip"),
        ):
            with self.subTest(metadata_key=key):
                metadata = dict(tampered_metadata)
                metadata[key] = value
                mutated = _replace_entry(
                    entries,
                    "bundle.json",
                    json.dumps(metadata).encode("utf-8"),
                )
                self._assert_import_rejected(_build_archive(mutated))

        # Tampered work content / baseline content with metadata unchanged.
        mutated_work = _replace_entry(entries, "work/a.txt", b"tampered\n")
        self._assert_import_rejected(_build_archive(mutated_work))
        mutated_baseline = _replace_entry(
            entries,
            "baseline.json",
            json.dumps(
                [
                    {
                        "path": "a.txt",
                        "size": 4,
                        "sha256": "sha256:" + "0" * 64,
                    }
                ]
            ).encode("utf-8"),
        )
        self._assert_import_rejected(_build_archive(mutated_baseline))
        mutated_baseline_work = _replace_entry(
            entries,
            "baseline-work/a.txt",
            b"tampered-baseline\n",
        )
        self._assert_import_rejected(_build_archive(mutated_baseline_work))
        incomplete_metadata = dict(tampered_metadata)
        incomplete_metadata.pop("baselineDigest")
        self._assert_import_rejected(
            _build_archive(
                _replace_entry(
                    entries,
                    "bundle.json",
                    json.dumps(incomplete_metadata).encode("utf-8"),
                )
            )
        )

        # Profile limits: file count and uncompressed bytes.
        self._assert_import_rejected(
            raw,
            max_files=1,
        )
        self._assert_import_rejected(
            raw,
            max_uncompressed_bytes=5,
        )

        # NUL/control characters are rejected before extraction.
        with self.assertRaises(WorkspaceBundleError):
            _safe_bundle_member_path("work/a\x00b")
        with self.assertRaises(WorkspaceBundleError):
            _safe_bundle_member_path("work/a\nb")
        with self.assertRaises(WorkspaceBundleError):
            _safe_bundle_member_path("work/./a")

        # No escape files or partial workspaces were created.
        self.assertEqual(self._workspace_dirs(), [prior.workspace_id])
        self.assertFalse((self.boundary / "escape.txt").exists())
        self.assertFalse((self.root.parent / "escape.txt").exists())

    def test_import_accepts_minimal_safe_archive_without_metadata(self) -> None:
        baseline = [
            {
                "path": "a.txt",
                "size": 2,
                "sha256": _sha(b"a\n"),
            }
        ]
        archive = _build_archive(
            [
                (
                    _tar_entry(
                        "baseline.json",
                        data=json.dumps(baseline).encode("utf-8"),
                    ),
                    json.dumps(baseline).encode("utf-8"),
                ),
                (_tar_entry("work", kind="dir"), None),
                (_tar_entry("work/a.txt", data=b"changed\n"), b"changed\n"),
            ]
        )
        handle = self.manager.import_bundle(archive)
        self.assertEqual(handle.workspace_rev, "W1")
        self.assertEqual(
            self.manager.baseline_snapshot(handle),
            baseline,
        )
        self.assertEqual(
            (Path(handle.working_copy) / "a.txt").read_text(encoding="utf-8"),
            "changed\n",
        )

    def test_import_rejects_excluded_paths_without_bundle_metadata(self) -> None:
        baseline = [
            {"path": "a.txt", "size": 2, "sha256": _sha(b"a\n")},
        ]
        archive = _build_archive(
            [
                (
                    _tar_entry(
                        "baseline.json",
                        data=json.dumps(baseline).encode("utf-8"),
                    ),
                    json.dumps(baseline).encode("utf-8"),
                ),
                (_tar_entry("work", kind="dir"), None),
                (_tar_entry("work/a.txt", data=b"a\n"), b"a\n"),
                (
                    _tar_entry("work/node_modules/dep/index.js", data=b"x"),
                    b"x",
                ),
            ]
        )
        strict = LocalWorkspaceManager(
            self.boundary / "strict-workspaces",
            default_exclude=(".git", "node_modules"),
        )
        with self.assertRaises(WorkspaceBundleError):
            strict.import_bundle(archive)
        self.assertFalse(list((self.boundary / "strict-workspaces").glob("ws-*")))


if __name__ == "__main__":
    unittest.main()
