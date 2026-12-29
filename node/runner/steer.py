"""Turn cancellation watching and STEER_RUN delivery for the node runner."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from node.core.application.runtime import (
    NATIVE_CANCEL_REQUESTED_KEY,
    NATIVE_STEER_UNSUPPORTED_REASON,
    STEER_INVALID_INSTRUCTION_REASON,
    STEER_RUN_KIND,
    steer_created_at_from_command,
    steer_created_at_is_stale,
    steer_instruction_from_command,
    steer_state_key,
)
from node.core.ports.harness import (
    STEER_APPLIED,
    STEER_STALE,
    STEER_UNSUPPORTED,
    harness_active_turn_info,
    harness_has_active_turn,
    harness_supports_native_cancel,
    harness_supports_native_steer,
    interrupt_harness_turn,
    steer_harness_turn,
)
from node.runner.common import (
    CANCEL_CONTROL_KINDS,
    STEER_STATE_DELIVERED,
    STEER_STATE_ERROR,
    STEER_STATE_STALE,
    STEER_STATE_UNSUPPORTED,
    _iso,
    logger,
)


class RunnerSteerMixin:
    """Cancel/steer polling and delivery methods shared by ``NodeRunner``."""

    def _start_cancel_watcher(
        self,
    ) -> tuple[threading.Event, threading.Thread] | None:
        if not (
            harness_supports_native_cancel(self.harness)
            or harness_supports_native_steer(self.harness)
        ):
            return None
        stop = threading.Event()
        thread = threading.Thread(
            target=self._watch_cancellation,
            args=(stop,),
            name=f"cancel-watcher-{self.node_id}",
            daemon=True,
        )
        thread.start()
        return stop, thread

    def _stop_cancel_watcher(
        self,
        watcher: tuple[threading.Event, threading.Thread] | None,
    ) -> None:
        if watcher is None:
            return
        stop, thread = watcher
        stop.set()
        thread.join(timeout=1.0)
        if thread.is_alive():
            logger.debug("cancel watcher did not stop within 1s")

    def _watch_cancellation(self, stop: threading.Event) -> None:
        """Poll for unclaimed P4 stop/cancel/steer for the active run.

        Reads the local pending inbox and D2 pull_commands without claiming,
        persisting or advancing the local cursor. Stop/cancel signals the
        active harness interrupt and exits (unchanged). STEER_RUN is delivered
        only to the matching currently active turn; the delivery/stale/
        unsupported/error state is persisted per command and later turned into
        a record-only D4 receipt by the runtime tick.
        """

        remote_commands: list[dict[str, Any]] = []
        last_remote_pull: float | None = None
        while not stop.is_set():
            try:
                lease = self.store.get_current_lease()
                run_id = lease.get("runId") if isinstance(lease, dict) else None
                if run_id:
                    now = time.monotonic()
                    if (
                        last_remote_pull is None
                        or now - last_remote_pull >= self.cancel_remote_poll_seconds
                    ):
                        last_remote_pull = now
                        # One remote page per interval feeds both the cancel and
                        # steer checks (previously each helper pulled separately
                        # on every 50ms local tick, spamming D2).
                        try:
                            page = self.coordinator.pull_commands(
                                self.node_id,
                                after_cursor=self.store.get_last_cursor(),
                                wait_seconds=0,
                            )
                        except Exception:
                            page = {}
                        remote_commands = [
                            item
                            for item in (page.get("commands") or [])
                            if isinstance(item, dict)
                        ]
                    command = self._find_pending_cancel(
                        str(run_id), remote_commands=remote_commands
                    )
                    if command is not None and not stop.is_set():
                        active = harness_has_active_turn(self.harness)
                        if active is not False and not stop.is_set():
                            self.store.set_meta(
                                NATIVE_CANCEL_REQUESTED_KEY,
                                str(run_id),
                            )
                            if interrupt_harness_turn(self.harness):
                                self._record_native_interrupt(lease, command)
                                return
                            self.store.set_meta(
                                NATIVE_CANCEL_REQUESTED_KEY,
                                "",
                            )
                    for command in self._find_pending_steers(
                        str(run_id), remote_commands=remote_commands
                    ):
                        if stop.is_set():
                            return
                        self._deliver_watched_steer(command, lease, stop)
                else:
                    # No active run: the next run must pull immediately rather
                    # than reusing a page fetched for a previous run.
                    last_remote_pull = None
                    remote_commands = []
            except Exception:
                logger.debug("cancel watcher poll failed", exc_info=True)
            stop.wait(self.cancel_poll_seconds)

    def _mark_pending_steers_stale(self) -> None:
        """Mark old pending STEER_RUN commands before a new turn can start.

        F10: a steer that is already pending before the runner begins a turn
        (for example an old-turn steer that was never delivered) must never be
        auto-injected into the new turn, even if the clocks make it look close
        to the new turn start. Pre-existing commands are recorded stale (or
        unsupported) before the watcher/runtime starts the turn.
        """

        try:
            lease = self.store.get_current_lease()
            run_id = lease.get("runId") if isinstance(lease, dict) else None
            if not run_id:
                return
            commands = self._find_pending_steers(str(run_id))
            if not commands:
                return
            supports_steer = harness_supports_native_steer(self.harness)
            if supports_steer and harness_active_turn_info(self.harness):
                return
            for command in commands:
                payload = (
                    command.get("payload")
                    if isinstance(command.get("payload"), dict)
                    else command
                )
                command_id = command.get("commandId") or payload.get(
                    "commandId"
                )
                if not command_id:
                    continue
                if not supports_steer:
                    self._record_steer_state(
                        str(command_id),
                        run_id=str(run_id),
                        status=STEER_STATE_UNSUPPORTED,
                        reason=NATIVE_STEER_UNSUPPORTED_REASON,
                        created_at=steer_created_at_from_command(command),
                        source="presweep",
                    )
                else:
                    self._record_steer_state(
                        str(command_id),
                        run_id=str(run_id),
                        status=STEER_STATE_STALE,
                        reason=(
                            "stale: steer was pending before an active turn "
                            "started"
                        ),
                        created_at=steer_created_at_from_command(command),
                        source="presweep",
                    )
        except Exception:
            logger.debug("steer pre-sweep failed", exc_info=True)

    def _find_pending_steers(
        self,
        run_id: str,
        *,
        remote_commands: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        order: list[str] = []

        def remember(command: dict[str, Any]) -> None:
            payload = (
                command.get("payload")
                if isinstance(command.get("payload"), dict)
                else command
            )
            kind = payload.get("kind") or command.get("kind")
            command_run = payload.get("runId") or command.get("runId")
            command_id = command.get("commandId") or payload.get("commandId")
            if (
                kind != STEER_RUN_KIND
                or command_run != run_id
                or not isinstance(command_id, str)
                or not command_id
                or command_id in found
            ):
                return
            found[command_id] = command
            order.append(command_id)

        for command in self.store.pending_commands():
            remember(command)
        if remote_commands is None:
            try:
                page = self.coordinator.pull_commands(
                    self.node_id,
                    after_cursor=self.store.get_last_cursor(),
                    wait_seconds=0,
                )
            except Exception:
                page = {}
            remote_commands = [
                item
                for item in (page.get("commands") or [])
                if isinstance(item, dict)
            ]
        for command in remote_commands:
            if command.get("kind") != STEER_RUN_KIND:
                continue
            if command.get("status", "PENDING") not in {
                "PENDING",
                "DELIVERED",
            }:
                continue
            remember(command)
        return [found[command_id] for command_id in order]

    def _deliver_watched_steer(
        self,
        command: dict[str, Any],
        lease: dict[str, Any],
        stop: threading.Event,
    ) -> None:
        payload = (
            command.get("payload")
            if isinstance(command.get("payload"), dict)
            else command
        )
        command_id = str(
            command.get("commandId") or payload.get("commandId") or ""
        )
        run_id = str(
            lease.get("runId")
            or payload.get("runId")
            or command.get("runId")
            or ""
        )
        if not command_id or not run_id:
            return
        if self._read_steer_state(command_id) is not None:
            return
        created_at = steer_created_at_from_command(command)
        if not harness_supports_native_steer(self.harness):
            self._record_steer_state(
                command_id,
                run_id=run_id,
                status=STEER_STATE_UNSUPPORTED,
                reason=NATIVE_STEER_UNSUPPORTED_REASON,
                created_at=created_at,
                source="watcher",
            )
            return
        instruction = steer_instruction_from_command(command)
        if instruction is None:
            self._record_steer_state(
                command_id,
                run_id=run_id,
                status=STEER_STATE_STALE,
                reason=STEER_INVALID_INSTRUCTION_REASON,
                created_at=created_at,
                source="watcher",
            )
            return
        active = harness_active_turn_info(self.harness)
        if active is None:
            self._record_steer_state(
                command_id,
                run_id=run_id,
                status=STEER_STATE_STALE,
                reason="stale: no active turn to steer",
                created_at=created_at,
                source="watcher",
            )
            return
        stale, stale_reason = steer_created_at_is_stale(
            created_at,
            active.started_at,
            tolerance_seconds=self.steer_clock_tolerance_seconds,
        )
        if stale:
            self._record_steer_state(
                command_id,
                run_id=run_id,
                status=STEER_STATE_STALE,
                turn_id=active.turn_id,
                turn_started_at=active.started_at,
                reason=stale_reason,
                created_at=created_at,
                source="watcher",
            )
            return
        if stop.is_set():
            self._record_steer_state(
                command_id,
                run_id=run_id,
                status=STEER_STATE_STALE,
                turn_id=active.turn_id,
                turn_started_at=active.started_at,
                reason="stale: turn ended before steer delivery",
                created_at=created_at,
                source="watcher",
            )
            return
        result = steer_harness_turn(self.harness, instruction)
        turn_id = result.turn_id or active.turn_id
        if result.status == STEER_APPLIED:
            self._record_steer_state(
                command_id,
                run_id=run_id,
                status=STEER_STATE_DELIVERED,
                turn_id=turn_id,
                turn_started_at=active.started_at,
                reason=result.reason or "steer delivered to active turn",
                created_at=created_at,
                source="watcher",
            )
        elif result.status == STEER_STALE:
            self._record_steer_state(
                command_id,
                run_id=run_id,
                status=STEER_STATE_STALE,
                turn_id=turn_id,
                turn_started_at=active.started_at,
                reason=(
                    f"stale: {result.reason}"
                    if result.reason
                    else "stale: active turn changed during steer"
                ),
                created_at=created_at,
                source="watcher",
            )
        elif result.status == STEER_UNSUPPORTED:
            self._record_steer_state(
                command_id,
                run_id=run_id,
                status=STEER_STATE_UNSUPPORTED,
                turn_id=turn_id,
                turn_started_at=active.started_at,
                reason=result.reason or NATIVE_STEER_UNSUPPORTED_REASON,
                created_at=created_at,
                source="watcher",
            )
        else:
            self._record_steer_state(
                command_id,
                run_id=run_id,
                status=STEER_STATE_ERROR,
                turn_id=turn_id,
                turn_started_at=active.started_at,
                reason=result.reason or "steer outcome is uncertain",
                created_at=created_at,
                source="watcher",
            )

    def _read_steer_state(self, command_id: str) -> dict[str, Any] | None:
        raw = self.store.get_meta(steer_state_key(command_id), "")
        if not raw:
            return None
        try:
            state = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return state if isinstance(state, dict) else None

    def _record_steer_state(
        self,
        command_id: str,
        *,
        run_id: str,
        status: str,
        reason: str | None,
        created_at: str | None,
        turn_id: str | None = None,
        turn_started_at: str | None = None,
        source: str,
    ) -> None:
        if self._read_steer_state(command_id) is not None:
            return
        now_text = _iso(self.clock())
        state = {
            "commandId": command_id,
            "runId": run_id,
            "status": status,
            "turnId": turn_id,
            "turnStartedAt": turn_started_at,
            "createdAt": created_at,
            "reason": reason,
            "recordedAt": now_text,
            "source": source,
        }
        try:
            self.store.set_meta(
                steer_state_key(command_id),
                json.dumps(state, sort_keys=True, separators=(",", ":")),
            )
        except Exception:
            logger.debug("failed to persist steer state", exc_info=True)
            return
        event_type = {
            STEER_STATE_DELIVERED: "SteerDelivered",
            STEER_STATE_STALE: "SteerStale",
            STEER_STATE_UNSUPPORTED: "SteerUnsupported",
            STEER_STATE_ERROR: "SteerError",
        }.get(status, "SteerError")
        try:
            self.store.record_event(
                event_type,
                {
                    "commandId": command_id,
                    "runId": run_id,
                    "status": status,
                    "turnId": turn_id,
                    "turnStartedAt": turn_started_at,
                    "createdAt": created_at,
                    "reason": reason,
                    "source": source,
                },
                now=now_text,
            )
        except Exception:
            logger.debug("failed to record steer event", exc_info=True)
        logger.info(
            "steer %s for command %s (run %s, turn %s): %s",
            status.lower(),
            command_id,
            run_id,
            turn_id,
            reason,
        )

    def _find_pending_cancel(
        self,
        run_id: str,
        *,
        remote_commands: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        for command in self.store.pending_commands():
            payload = command.get("payload") or {}
            kind = payload.get("kind") or command.get("kind")
            command_run = payload.get("runId") or command.get("runId")
            if kind in CANCEL_CONTROL_KINDS and command_run == run_id:
                return command
        if remote_commands is None:
            page = self.coordinator.pull_commands(
                self.node_id,
                after_cursor=self.store.get_last_cursor(),
                wait_seconds=0,
            )
            remote_commands = [
                item
                for item in (page.get("commands") or [])
                if isinstance(item, dict)
            ]
        for command in remote_commands:
            if (
                command.get("kind") in CANCEL_CONTROL_KINDS
                and command.get("runId") == run_id
                and command.get("status", "PENDING")
                in {"PENDING", "DELIVERED"}
            ):
                return command
        return None

    def _record_native_interrupt(
        self,
        lease: dict[str, Any],
        command: dict[str, Any],
    ) -> None:
        payload = command.get("payload") or {}
        command_id = command.get("commandId") or payload.get("commandId")
        kind = payload.get("kind") or command.get("kind")
        try:
            self.store.record_event(
                "NativeTurnInterruptSignalled",
                {
                    "taskId": lease.get("taskId"),
                    "runId": lease.get("runId"),
                    "epoch": lease.get("epoch"),
                    "commandId": command_id,
                    "kind": kind,
                },
                now=_iso(self.clock()),
            )
        except Exception:
            logger.debug("failed to record native interrupt event", exc_info=True)
        logger.info(
            "signalled native turn interrupt for run %s (control %s %s)",
            lease.get("runId"),
            kind,
            command_id,
        )
