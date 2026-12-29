from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping, Protocol, runtime_checkable


TAKEOVER_BUNDLE_MAX_BYTES = 8 * 1024 * 1024
TAKEOVER_BUNDLE_MAX_FILES = 2048
TAKEOVER_BUNDLE_MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
TAKEOVER_BUNDLE_FORMAT = "tar.gz"


@dataclass(frozen=True)
class BaselineRef:
    """The immutable W0 reference a task workspace is measured against.

    ``kind`` names how the baseline was materialized. ``digest`` is the
    deterministic manifest digest; ``base_ref`` records the requested Git ref
    or commit (when any), and ``source_path`` is the materialized baseline
    directory inside the node.
    """

    kind: str
    digest: str
    base_ref: str | None = None
    source_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WorkspaceHandle:
    workspace_id: str
    source_path: str
    working_copy: str
    base_ref: str | None
    workspace_rev: str
    baseline_digest: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def baseline_ref(self) -> BaselineRef:
        return BaselineRef(
            kind="materialized_source",
            digest=self.baseline_digest,
            base_ref=self.base_ref,
            source_path=self.source_path,
        )


class WorkspacePort(Protocol):
    """Strong-isolation workspace operations used by the node."""

    def prepare(
        self,
        repo_ref: str,
        *,
        base_ref: str | None = None,
        policy: dict[str, Any] | None = None,
    ) -> WorkspaceHandle: ...

    def fork_candidate(
        self,
        prior: WorkspaceHandle | str,
        *,
        from_run_id: str | None = None,
    ) -> WorkspaceHandle: ...

    def fork(
        self,
        prior: WorkspaceHandle | str,
        *,
        from_run_id: str | None = None,
    ) -> WorkspaceHandle: ...

    def export_bundle(
        self,
        prior: WorkspaceHandle | str,
        *,
        from_run_id: str | None = None,
        max_bytes: int | None = None,
        max_files: int | None = None,
        max_uncompressed_bytes: int | None = None,
    ) -> dict[str, Any]: ...

    def import_bundle(
        self,
        archive: bytes | str | dict[str, Any] | None = None,
        *,
        archive_base64: str | None = None,
        archive_bytes: bytes | None = None,
        from_run_id: str | None = None,
        takeover_id: str | None = None,
        expected_digest: str | None = None,
        expected_size: int | None = None,
        max_bytes: int | None = None,
        max_files: int | None = None,
        max_uncompressed_bytes: int | None = None,
    ) -> WorkspaceHandle: ...

    def observe_revision(self, handle: WorkspaceHandle) -> str: ...

    def snapshot(self, handle: WorkspaceHandle) -> dict[str, Any]: ...

    def baseline_snapshot(
        self,
        handle: WorkspaceHandle,
    ) -> list[dict[str, Any]]: ...

    def diff(self, handle: WorkspaceHandle) -> dict[str, Any]: ...

    def seal(self, handle: WorkspaceHandle) -> dict[str, Any]: ...

    def quarantine(
        self,
        handle: WorkspaceHandle,
        reason: str,
    ) -> dict[str, Any]: ...


@runtime_checkable
class WorkspaceProvider(Protocol):
    """Task-level workspace provider port used by the node runtime."""

    def prepare_task(
        self,
        *,
        task: Mapping[str, Any],
        task_id: str,
        run_id: str,
        now_text: str,
    ) -> WorkspaceHandle: ...

    def finalize_task(
        self,
        *,
        task: Mapping[str, Any],
        run_id: str,
        phase: str,
        now_text: str,
    ) -> dict[str, Any]: ...
