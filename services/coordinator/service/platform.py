"""Scenario packs, SOP catalog, goal compilation and node ingest for TaskService.

Covers the read-only scenario pack catalog, the SOP catalog/definitions,
stateless goal compilation, node event ingest, evidence bundle submission and
ContextManifest storage.
"""

from __future__ import annotations

from typing import Any

from ..acceptance.mode import require_legacy
from ..goal_compiler import (
    CompileValidationError,
    compile_goal as compile_goal_candidate,
)
from ..operations import bundles, events as run_events, manifests
from ..queries import sops
from .common import _insert_outbox
from .types import (
    Principal,
    ServiceError,
    ValidationError,
)
from .values import _iso


class PlatformMixin:
    """TaskService mixin: scenario packs, SOPs, goal compile and node ingest."""

    def list_scenario_packs(self) -> list[dict[str, Any]]:
        """Return full scenario packs ordered by id (read-only catalog)."""
        return self.scenario_pack_registry.list_packs()

    def get_scenario_pack(self, pack_id: str) -> dict[str, Any] | None:
        return self.scenario_pack_registry.get(pack_id)

    def scenario_pack_status(self) -> dict[str, Any]:
        return self.scenario_pack_registry.status()

    def list_sops(self) -> dict[str, Any]:
        """Read-only SOP catalog from seeded sop_versions (old-DB safe)."""
        return sops.list_sops(self.store)

    def get_sop_definition(
        self,
        sop_id: str,
        version: str,
    ) -> dict[str, Any] | None:
        """Read-only immutable SOP definition; safe params; old-DB safe."""
        return sops.get_sop_definition(self.store, sop_id=sop_id, version=version)

    def compile_goal(
        self,
        requirement: Any,
        *,
        base_goal: Any = None,
        acceptance_refs: Any = None,
        source_refs: Any = None,
        actor: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Compile a requirement into candidate goal clauses (stateless).

        This method intentionally never opens a database transaction, writes
        rows, stores the requirement text or changes any task/approval state.
        """
        actor, _ = self._resolve_identity(actor, principal)
        if not isinstance(actor, str) or not actor:
            raise ServiceError(
                "UNAUTHENTICATED",
                "goal compilation requires an authenticated subject",
                status=401,
            )
        try:
            return compile_goal_candidate(
                requirement,
                base_goal=base_goal,
                acceptance_refs=acceptance_refs,
                source_refs=source_refs,
                actor=actor,
                generated_at=self.clock.now(),
            )
        except CompileValidationError as error:
            raise ValidationError(str(error)) from error

    def compile_requirement(
        self,
        requirement: Any,
        *,
        base_goal: Any = None,
        acceptance_refs: Any = None,
        source_refs: Any = None,
        actor: str | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        return self.compile_goal(
            requirement,
            base_goal=base_goal,
            acceptance_refs=acceptance_refs,
            source_refs=source_refs,
            actor=actor,
            principal=principal,
        )

    def ingest_events(
        self,
        run_id: str,
        *,
        epoch: str,
        stream_id: str,
        events: list[dict[str, Any]],
        idempotency_key: str,
    ) -> dict[str, Any]:
        operation = run_events.prepare_ingest_events(
            run_id=run_id,
            epoch=epoch,
            stream_id=stream_id,
            events=events,
            idempotency_key=idempotency_key,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            return operation.apply(
                conn,
                write_outbox=_insert_outbox,
                now=now,
                now_text=now_text,
            )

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
    ) -> dict[str, Any]:
        operation = bundles.prepare_submit_bundle(
            run_id=run_id,
            workspace_rev=workspace_rev,
            goal_version=goal_version,
            plan_ref=plan_ref,
            bundle_ref=bundle_ref,
            assertion_results=assertion_results,
            artifact_ref=artifact_ref,
            idempotency_key=idempotency_key,
            workspace_preview=workspace_preview,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            require_legacy(conn, run_id=run_id)
            return operation.apply(
                conn,
                ids=self.ids,
                write_outbox=_insert_outbox,
                now=now,
                now_text=now_text,
            )

    def store_context_manifest(
        self,
        run_id: str,
        *,
        manifest: dict[str, Any],
        idempotency_key: str,
        command_id: str | None = None,
    ) -> dict[str, Any]:
        """Store a node-reported ContextManifest in the central audit registry.

        The manifest must conform to the shared ContextManifest contract shape
        (including a non-empty ``p0Digest`` and at least one included evidence
        entry) and its ``goalVersion`` must match the run. Storage is
        idempotent per ``Idempotency-Key``; ``manifestDigest`` uses the same
        canonical JSON digest as the node policy (excluding ``createdAt``).
        """
        operation = manifests.prepare_store_context_manifest(
            run_id=run_id,
            manifest=manifest,
            idempotency_key=idempotency_key,
            command_id=command_id,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            return operation.apply(conn, ids=self.ids, now_text=now_text)
