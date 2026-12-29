from __future__ import annotations

from typing import Any, Protocol


class CoordinatorPort(Protocol):
    """Node-side port for the coordinator protocol (D1-D4, A4, E3 audit).

    The implementation may be an HTTP adapter, an in-process test adapter, or
    a future Rust client. The node runtime only depends on these methods.
    """

    def heartbeat(
        self,
        node_id: str,
        *,
        device_version: str,
        capabilities: list[dict[str, Any]],
        current_lease: dict[str, Any],
        last_cursor: str,
        project_id: str | None = None,
        harness: str | None = None,
        capability_ref: str | None = None,
        acceptance_facts: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    def get_task(self, task_id: str) -> dict[str, Any]: ...

    def pull_commands(
        self,
        node_id: str,
        *,
        after_cursor: str = "0",
        wait_seconds: int = 0,
    ) -> dict[str, Any]: ...

    def claim_command(
        self,
        command_id: str,
        *,
        node_id: str,
        capability_ref: str,
        expected_epoch: int | None = None,
    ) -> dict[str, Any]: ...

    def get_command(self, command_id: str) -> dict[str, Any]: ...

    def register_attempt(
        self, run_id: str, *, body: dict[str, Any], idempotency_key: str,
    ) -> dict[str, Any]: ...

    def open_approval(
        self,
        *,
        run_id: str,
        kind: str,
        decision_ref: str,
        expected_task_rev: int,
        bound_facts: dict[str, Any],
        choices: list[str],
        expires_at: str,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def get_approval(self, approval_id: str) -> dict[str, Any]: ...

    def consume_command(
        self,
        command_id: str,
        *,
        run_id: str,
        epoch: int,
        observed_workspace_rev: str,
        bound_digest: str,
        capability_ref: str,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def submit_receipt(
        self,
        command_id: str,
        *,
        run_id: str,
        epoch: int,
        receipt_seq: str,
        status: str,
        native_ref: str | None = None,
        observed_at: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]: ...

    def ingest_events(
        self,
        run_id: str,
        *,
        epoch: str,
        stream_id: str,
        events: list[dict[str, Any]],
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def store_context_manifest(
        self,
        run_id: str,
        *,
        manifest: dict[str, Any],
        command_id: str | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]: ...

    def submit_bundle(
        self,
        run_id: str,
        *,
        workspace_rev: str,
        goal_version: str,
        plan_ref: str,
        bundle_ref: str,
        assertion_results: list[dict[str, Any]],
        artifact_ref: str,
        idempotency_key: str,
        workspace_preview: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    def upload_takeover_bundle(
        self,
        takeover_id: str,
        *,
        format: str,
        digest: str,
        size: int,
        archive_base64: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]: ...

    def download_takeover_bundle(
        self,
        takeover_id: str,
    ) -> dict[str, Any]: ...
