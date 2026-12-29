"""Command, receipt and approval lifecycle methods for TaskService.

Covers the P4 control/steer command queue, claim and receipt handling,
approval opening/decision/consumption and the command/approval read
projections.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..acceptance.mode import require_legacy
from ..operations import consumption, control, decisions, leases, opening, receipts
from ..queries import approvals, commands
from .common import _insert_outbox
from .rules import RECEIPT_STATUSES
from .types import (
    ClaimResult,
    Principal,
    ReceiptResult,
    Unsupported,
    ValidationError,
)
from .values import _iso


class CommandMixin:
    """TaskService mixin: commands, receipts and approval decisions."""

    def get_command(self, command_id: str) -> dict[str, Any]:
        return commands.get_command(self.store, command_id=command_id)

    def pull_commands(
        self,
        node_id: str,
        *,
        after_cursor: str = "0",
        wait_seconds: int = 0,
    ) -> dict[str, Any]:
        return commands.pull_commands(
            self.store,
            node_id=node_id,
            after_cursor=after_cursor,
            wait_seconds=wait_seconds,
        )

    def request_command(
        self,
        task_id: str,
        *,
        expected_task_rev: int,
        run_id: str,
        epoch: int,
        kind: str,
        reason: str,
        idempotency_key: str,
        actor: str | None = None,
        node_id: str | None = None,
        principal: Principal | None = None,
        instruction: str | None = None,
    ) -> dict[str, Any]:
        """Queue a P4 task-level control command.

        P4 accepts REQUEST_STOP, CANCEL_RUN, REQUEST_REPLAN and the soft
        active-turn STEER_RUN. Hard controls queue for the node that owns the
        current run; HTTP 202 means queued, not applied. Only a later D4
        APPLIED receipt from the node confirms a stop and moves STOPPING to
        CANCELLED. Nodes without a native turn-cancel capability report
        UNKNOWN/UNSUPPORTED (or REJECTED), which leaves the task in STOPPING
        and is exposed through Q3's command status and nativeReceipt instead
        of claiming success.

        STEER_RUN is allowed only while an active turn phase is in progress
        (PREPARING, CORRECTING, RUNNING). It carries a trimmed 1..4000
        character ``instruction``, queues a single in-flight steer for the
        run, and deliberately changes no task phase/rev, run state, lease or
        approval. It is advisory guidance only and never expands permissions.
        """
        actor, project_claims = self._resolve_identity(actor, principal)
        operation = control.prepare_request_command(
            task_id=task_id,
            expected_task_rev=expected_task_rev,
            run_id=run_id,
            epoch=epoch,
            kind=kind,
            reason=reason,
            idempotency_key=idempotency_key,
            actor=actor,
            node_id=node_id,
            instruction=instruction,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            return operation.apply(
                conn,
                access=self,
                ids=self.ids,
                write_outbox=_insert_outbox,
                project_claims=project_claims,
                now=now,
                now_text=now_text,
            )

    def claim_command(
        self,
        command_id: str,
        *,
        node_id: str,
        capability_ref: str,
        expected_epoch: int | None = None,
    ) -> ClaimResult:
        for name, value in {
            "commandId": command_id,
            "nodeId": node_id,
            "capabilityRef": capability_ref,
        }.items():
            if not isinstance(value, str) or not value:
                raise ValidationError(f"{name} is required")

        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            command = conn.execute("SELECT * FROM commands WHERE command_id=?", (command_id,)).fetchone()
            if command and command["kind"] in {"REWORK_CANDIDATE", "REVERIFY_CANDIDATE"}:
                from ..acceptance.automation import check_policy_action
                check_policy_action(self.acceptance, conn, command, now)
            result = leases.claim_command(
                conn,
                clock=self.clock,
                ids=self.ids,
                write_outbox=_insert_outbox,
                command_id=command_id,
                node_id=node_id,
                capability_ref=capability_ref,
                expected_epoch=expected_epoch,
                now=now,
                now_text=now_text,
            )
            if result.project_id is None:
                task_project = conn.execute(
                    "SELECT project_id FROM tasks WHERE task_id = ?",
                    (result.task_id,),
                ).fetchone()
                if task_project is not None:
                    result = replace(
                        result,
                        project_id=task_project["project_id"],
                    )
            return self.acceptance.bind_claim(conn, result, now)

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
    ) -> ReceiptResult:
        if status not in RECEIPT_STATUSES:
            raise Unsupported(
                "receipt status must be APPLIED, REJECTED, UNKNOWN or UNSUPPORTED"
            )
        if not receipt_seq:
            raise ValidationError("receiptSeq is required")
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            return receipts.submit_receipt(
                conn,
                write_outbox=_insert_outbox,
                command_id=command_id,
                run_id=run_id,
                epoch=epoch,
                receipt_seq=receipt_seq,
                status=status,
                native_ref=native_ref,
                observed_at=observed_at,
                reason=reason,
                now=now,
                now_text=now_text,
            )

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
    ) -> dict[str, Any]:
        operation = opening.prepare_open_approval(
            run_id=run_id,
            kind=kind,
            decision_ref=decision_ref,
            expected_task_rev=expected_task_rev,
            bound_facts=bound_facts,
            choices=choices,
            expires_at=expires_at,
            idempotency_key=idempotency_key,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            if kind == "FINAL":
                require_legacy(conn, run_id=run_id)
            return operation.apply(
                conn,
                ids=self.ids,
                write_outbox=_insert_outbox,
                now=now,
                now_text=now_text,
            )

    def get_approval(self, approval_id: str) -> dict[str, Any]:
        return approvals.get_approval(
            self.store,
            approval_id=approval_id,
            clock=self.clock,
        )

    def decide_approval(
        self,
        *,
        approval_id: str,
        choice: str,
        expected_task_rev: int,
        expected_approval_rev: int,
        bound_digest: str,
        actor: str | None = None,
        reason: str | None = None,
        annotations: Any = None,
        idempotency_key: str,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        actor, project_claims = self._resolve_identity(actor, principal)
        operation = decisions.prepare_decide_approval(
            approval_id=approval_id,
            choice=choice,
            expected_task_rev=expected_task_rev,
            expected_approval_rev=expected_approval_rev,
            bound_digest=bound_digest,
            actor=actor,
            reason=reason,
            annotations=annotations,
            idempotency_key=idempotency_key,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            require_legacy(conn, approval_id=approval_id)
            return operation.apply(
                conn,
                access=self,
                ids=self.ids,
                write_outbox=_insert_outbox,
                project_claims=project_claims,
                principal=principal,
                now=now,
                now_text=now_text,
            )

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
    ) -> dict[str, Any]:
        operation = consumption.prepare_consume_command(
            command_id=command_id,
            run_id=run_id,
            epoch=epoch,
            observed_workspace_rev=observed_workspace_rev,
            bound_digest=bound_digest,
            capability_ref=capability_ref,
            idempotency_key=idempotency_key,
        )
        now = self.clock.now()
        now_text = _iso(now)
        with self.store.transaction() as conn:
            return operation.apply(
                conn,
                ids=self.ids,
                write_outbox=_insert_outbox,
                now=now,
                now_text=now_text,
                acceptance=self.acceptance,
            )
