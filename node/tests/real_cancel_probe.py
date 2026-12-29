"""Manual, opt-in real in-flight cancel probe (task-185, Stage 9C).

NOT discovered by ``unittest`` (the filename is not ``test_*``) and NOT part
of the default suite. It starts a real host-local Codex or Claude turn with a
long no-tools/no-file prompt, waits until the turn is demonstrably still
active, sends the adapter's native cancel signal (``turn/interrupt`` for Codex,
SIGINT for Claude), and records the protocol result. It never touches the
repository, runs in a temporary cwd, uses read-only/plan permissions, and does
not print credentials.

Usage::

    uv run python -m node.tests.real_cancel_probe --harness codex
    uv run python -m node.tests.real_cancel_probe --harness claude
    uv run python -m node.tests.real_cancel_probe --harness both \
        --out /tmp/real-cancel-probe.json

Exit codes: 0 = in-flight cancel evidence observed (at least one harness);
2 = no in-flight cancel observed (early completion/timeout); 1 = usage/config.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from node.adapters.claude import (
    ClaudeCliHarnessAdapter,
    ClaudeCliClient,
    ClaudeInterrupted,
    ClaudeTimeout,
)
from node.adapters.codex import (
    CodexAppServerClient,
    CodexHarnessAdapter,
    CodexTimeout,
)

PROMPT_TEMPLATE = (
    "Do not use any tools. Do not create or modify any files. This is a "
    "timing/cancellation experiment. Write a detailed essay of about {words} "
    "words explaining how ocean tides work, their astronomical causes and "
    "their daily patterns. Start writing immediately and include the full "
    "essay in one response."
)


def _error_text(error: BaseException, limit: int = 400) -> str:
    text = f"{type(error).__name__}: {error}"
    return text[:limit]


def _time_ms(start: float) -> int:
    return int(round((time.monotonic() - start) * 1000))


def _stderr_tail(lines: list[str], limit: int = 500) -> list[str]:
    return [line[:300] for line in lines[-3:]][-limit:] if limit else []


def _wait_for(predicate: Callable[[], bool], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


def codex_attempt(words: int, wait_seconds: float, timeout: float) -> dict[str, Any]:
    prompt = PROMPT_TEMPLATE.format(words=words)
    record: dict[str, Any] = {
        "harness": "codex",
        "promptWords": words,
        "waitSeconds": wait_seconds,
        "timeoutSeconds": timeout,
    }
    with tempfile.TemporaryDirectory(prefix="sinan-real-cancel-codex-") as cwd:
        client = CodexAppServerClient(cwd=cwd, timeout=20)
        started = time.monotonic()
        try:
            client.initialize()
            thread = client.start_thread(
                {
                    "cwd": cwd,
                    "approvalPolicy": "never",
                    "sandbox": "read-only",
                    "ephemeral": True,
                }
            )
            thread_id = str(thread["thread"]["id"])
            turn = client.start_turn(
                thread_id,
                prompt,
                cwd=cwd,
                approval_policy="never",
            )
            turn_id = str(turn["turn"]["id"])
            record.update(
                {
                    "threadId": thread_id,
                    "turnId": turn_id,
                    "turnStartMs": _time_ms(started),
                    "sandbox": "read-only",
                    "approvalPolicy": "never",
                }
            )
            time.sleep(max(0.0, wait_seconds))
            # Drain notifications before interrupting. If turn/completed is
            # already pending, the turn ended before our cancel -> not
            # in-flight evidence; report honestly and let the caller retry.
            pending = client.notifications()
            completed_before = [
                item
                for item in pending
                if item.get("method") == "turn/completed"
                and (item.get("params") or {}).get("turn", {}).get("id")
                == turn_id
            ]
            record["notificationsBeforeInterrupt"] = [
                str(item.get("method")) for item in pending
            ]
            if completed_before:
                turn_data = (completed_before[0].get("params") or {}).get(
                    "turn", {}
                )
                record.update(
                    {
                        "inFlightAtInterrupt": False,
                        "interruptSent": False,
                        "outcome": "completed_before_interrupt",
                        "turnStatus": turn_data.get("status"),
                        "interruptAtMs": None,
                        "completedAtMs": _time_ms(started),
                    }
                )
                return record

            record["inFlightAtInterrupt"] = True
            record["interruptSent"] = True
            interrupt_started = time.monotonic()
            try:
                interrupt_response = client.interrupt_turn(
                    thread_id, turn_id, timeout=15
                )
                record["interruptResponse"] = interrupt_response
                record["interruptRpcOk"] = True
            except Exception as error:
                record["interruptRpcOk"] = False
                record["interruptError"] = _error_text(error)
            record["interruptAtMs"] = _time_ms(started)
            record["interruptRpcMs"] = _time_ms(interrupt_started)
            final = client.wait_for_notification(
                "turn/completed",
                timeout=timeout,
                predicate=lambda item: (
                    (item.get("params") or {}).get("threadId") == thread_id
                    and (item.get("params") or {}).get("turn", {}).get("id")
                    == turn_id
                ),
            )
            turn_data = (final.get("params") or {}).get("turn", {})
            record.update(
                {
                    "completedAtMs": _time_ms(started),
                    "turnStatus": turn_data.get("status"),
                    "turnError": (
                        turn_data.get("error")
                        if isinstance(turn_data.get("error"), dict)
                        else None
                    ),
                    "outcome": (
                        "interrupted_after_interrupt"
                        if turn_data.get("status") == "interrupted"
                        else f"turn_{turn_data.get('status')}"
                    ),
                    "completedAfterInterrupt": True,
                }
            )
            return record
        except Exception as error:
            record["outcome"] = "probe_error"
            record["error"] = _error_text(error)
            return record
        finally:
            try:
                client.close()
            except Exception:
                pass


def claude_attempt(
    words: int, wait_seconds: float, timeout: float
) -> dict[str, Any]:
    prompt = PROMPT_TEMPLATE.format(words=words)
    record: dict[str, Any] = {
        "harness": "claude",
        "promptWords": words,
        "waitSeconds": wait_seconds,
        "timeoutSeconds": timeout,
    }
    with tempfile.TemporaryDirectory(prefix="sinan-real-cancel-claude-") as cwd:
        client = ClaudeCliClient(
            cwd=cwd,
            permission_mode="plan",
            timeout=20,
        )
        started = time.monotonic()
        try:
            client.start()
            client.send_user_message(prompt)
            record.update(
                {
                    "sessionId": client.session_id,
                    "permissionMode": "plan",
                    "promptSentMs": _time_ms(started),
                }
            )
            time.sleep(max(0.0, wait_seconds))
            # No terminal result at the interrupt instant is the in-flight
            # observation. Wait 50ms for a result that is already queued.
            early: dict[str, Any] | None = None
            try:
                early = client.wait_for_result(timeout=0.05)
            except ClaudeTimeout:
                early = None
            except ClaudeInterrupted:
                record["alreadyInterruptedBeforeSignal"] = True
            except Exception as error:
                record["earlyWaitError"] = _error_text(error)
            if early is not None:
                record.update(
                    {
                        "inFlightAtInterrupt": False,
                        "interruptSent": False,
                        "outcome": "completed_before_interrupt",
                        "resultSubtype": early.get("subtype"),
                        "isError": early.get("is_error"),
                        "completedAtMs": _time_ms(started),
                    }
                )
                return record

            record["inFlightAtInterrupt"] = True
            record["interruptSent"] = True
            interrupt_started = time.monotonic()
            try:
                record["interruptReturned"] = bool(client.interrupt())
                record["interruptRpcOk"] = True
            except Exception as error:
                record["interruptRpcOk"] = False
                record["interruptError"] = _error_text(error)
            record["interruptAtMs"] = _time_ms(started)
            record["interruptSignalMs"] = _time_ms(interrupt_started)
            try:
                result = client.wait_for_result(timeout=timeout)
                record["resultSubtype"] = result.get("subtype")
                record["isError"] = result.get("is_error")
                record["outcome"] = "result_after_interrupt"
            except ClaudeInterrupted:
                # wait_for_result checks the interrupt flag before popping a
                # queued result. If a terminal result was already queued, do
                # not count this as clean in-flight cancel evidence.
                queued = list(getattr(client, "_results", []))
                record["resultQueuedAroundInterrupt"] = bool(queued)
                record["outcome"] = (
                    "ClaudeInterrupted_after_interrupt"
                    if not queued
                    else "result_arrived_around_interrupt"
                )
            except Exception as error:
                record["outcome"] = "wait_error"
                record["waitError"] = _error_text(error)
            record["completedAtMs"] = _time_ms(started)
            try:
                record["messagesAfterInterrupt"] = [
                    str(item.get("type"))
                    for item in client.messages()
                    if isinstance(item, dict)
                ]
            except Exception:
                record["messagesAfterInterrupt"] = []
            record["stderrTail"] = _stderr_tail(client.stderr_lines())
            record["processAliveAfterInterrupt"] = bool(client.is_running())
            return record
        except Exception as error:
            record["outcome"] = "probe_error"
            record["error"] = _error_text(error)
            return record
        finally:
            try:
                client.ensure_stopped(grace=1.0)
            except Exception:
                pass
            try:
                client.close()
            except Exception:
                pass


def _adapter_thread_probe(
    harness: str,
    adapter: Any,
    run_id: str,
    prompt: str,
    *,
    words: int,
    wait_seconds: float,
    timeout: float,
    started: float,
) -> dict[str, Any]:
    """Run one adapter-level execute, interrupt its active turn, record result."""

    state: dict[str, Any] = {}

    def run() -> None:
        state["result"] = adapter.execute(
            command={"kind": "START_RUN"},
            claim={"runId": run_id},
            workspace=None,
            prompt=prompt,
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    record: dict[str, Any] = {
        "harness": harness,
        "promptWords": words,
        "waitSeconds": wait_seconds,
        "timeoutSeconds": timeout,
        "threadId": None,
        "turnId": None,
        "inFlightAtInterrupt": False,
        "interruptSent": False,
    }
    try:
        _wait_for(lambda: adapter.has_active_turn() or not thread.is_alive(), 20.0)
        if not adapter.has_active_turn():
            thread.join(2.0)
            result = state.get("result")
            record.update(
                {
                    "outcome": "completed_before_interrupt",
                    "resultStatus": getattr(result, "status", None),
                    "resultReason": getattr(result, "reason", None),
                    "completedAtMs": _time_ms(started),
                }
            )
            return record
        # Claude has has_active_turn()/interrupt_current_turn() but no steer and
        # therefore no active_turn_info(); Codex exposes the richer info.
        info_fn = getattr(adapter, "active_turn_info", None)
        info = info_fn() if callable(info_fn) else None
        record["activeTurnSeen"] = bool(adapter.has_active_turn())
        record["turnId"] = getattr(info, "turn_id", None)
        record["activeTurnInfoAvailable"] = info is not None
        record["activeAtMs"] = _time_ms(started)
        time.sleep(max(0.0, wait_seconds))
        if not thread.is_alive():
            result = state.get("result")
            record.update(
                {
                    "outcome": "completed_before_interrupt",
                    "resultStatus": getattr(result, "status", None),
                    "resultReason": getattr(result, "reason", None),
                    "completedAtMs": _time_ms(started),
                }
            )
            return record
        record["inFlightAtInterrupt"] = True
        record["interruptSent"] = True
        interrupt_started = time.monotonic()
        record["interruptReturned"] = bool(adapter.interrupt_current_turn())
        record["interruptAtMs"] = _time_ms(started)
        record["interruptSignalMs"] = _time_ms(interrupt_started)
        thread.join(timeout=timeout + 5.0)
        result = state.get("result")
        record["threadFinished"] = not thread.is_alive()
        record["completedAtMs"] = _time_ms(started)
        record["resultStatus"] = getattr(result, "status", None)
        record["resultNativeRef"] = getattr(result, "native_ref", None)
        record["resultReason"] = getattr(result, "reason", None)
        record["resultObservedAt"] = getattr(result, "observed_at", None)
        record["outcome"] = (
            "adapter_REJECTED_after_interrupt"
            if getattr(result, "status", None) == "REJECTED"
            and "interrupt" in str(getattr(result, "reason", "")).lower()
            else f"adapter_{getattr(result, 'status', None)}"
        )
        return record
    finally:
        if thread.is_alive():
            try:
                adapter.interrupt_current_turn()
            except Exception:
                pass
            thread.join(3.0)


def codex_adapter_attempt(
    words: int, wait_seconds: float, timeout: float
) -> dict[str, Any]:
    prompt = PROMPT_TEMPLATE.format(words=words)
    with tempfile.TemporaryDirectory(
        prefix="sinan-real-cancel-codex-adapter-"
    ) as cwd:
        client = CodexAppServerClient(cwd=cwd, timeout=20)
        adapter = CodexHarnessAdapter(
            client,
            approval_policy="never",
            sandbox="read-only",
            turn_timeout=timeout,
        )
        started = time.monotonic()
        try:
            return _adapter_thread_probe(
                "codex",
                adapter,
                "real-cancel-codex-adapter",
                prompt,
                words=words,
                wait_seconds=wait_seconds,
                timeout=timeout,
                started=started,
            )
        except Exception as error:
            return {
                "harness": "codex",
                "outcome": "probe_error",
                "error": _error_text(error),
            }
        finally:
            try:
                adapter.close()
            except Exception:
                pass


def claude_adapter_attempt(
    words: int, wait_seconds: float, timeout: float
) -> dict[str, Any]:
    prompt = PROMPT_TEMPLATE.format(words=words)
    with tempfile.TemporaryDirectory(
        prefix="sinan-real-cancel-claude-adapter-"
    ) as cwd:
        adapter = ClaudeCliHarnessAdapter(
            client_factory=lambda _cwd: ClaudeCliClient(
                cwd=cwd, permission_mode="plan", timeout=20
            ),
            permission_mode="plan",
            turn_timeout=timeout,
        )
        started = time.monotonic()
        try:
            return _adapter_thread_probe(
                "claude",
                adapter,
                "real-cancel-claude-adapter",
                prompt,
                words=words,
                wait_seconds=wait_seconds,
                timeout=timeout,
                started=started,
            )
        except Exception as error:
            return {
                "harness": "claude",
                "outcome": "probe_error",
                "error": _error_text(error),
            }
        finally:
            try:
                adapter.close()
            except Exception:
                pass


def run_harness(
    name: str,
    *,
    words: int,
    wait_seconds: float,
    timeout: float,
    attempts: int,
    mode: str = "both",
) -> dict[str, Any]:
    runner: Callable[..., dict[str, Any]] = (
        codex_attempt if name == "codex" else claude_attempt
    )
    records: list[dict[str, Any]] = []
    if mode in {"raw", "both"}:
        for attempt in range(1, attempts + 1):
            trial_words = words * (2 ** (attempt - 1))
            record = runner(trial_words, wait_seconds, timeout)
            record["attempt"] = attempt
            records.append(record)
            if record.get("inFlightAtInterrupt") is True and record.get(
                "outcome"
            ) in {
                "interrupted_after_interrupt",
                "ClaudeInterrupted_after_interrupt",
            }:
                break
    raw_success = any(
        record.get("inFlightAtInterrupt") is True
        and record.get("outcome")
        in {
            "interrupted_after_interrupt",
            "ClaudeInterrupted_after_interrupt",
        }
        for record in records
    )
    out: dict[str, Any] = {
        "harness": name,
        "success": raw_success,
        "attempts": records,
    }
    if mode in {"adapter", "both"}:
        adapter_runner = (
            codex_adapter_attempt
            if name == "codex"
            else claude_adapter_attempt
        )
        adapter_records: list[dict[str, Any]] = []
        for attempt in range(1, attempts + 1):
            trial_words = words * (2 ** (attempt - 1))
            record = adapter_runner(trial_words, wait_seconds, timeout)
            record["attempt"] = attempt
            adapter_records.append(record)
            if record.get("outcome") == "adapter_REJECTED_after_interrupt":
                break
        adapter_success = any(
            record.get("outcome") == "adapter_REJECTED_after_interrupt"
            for record in adapter_records
        )
        out["adapter"] = {
            "success": adapter_success,
            "attempts": adapter_records,
        }
        out["success"] = raw_success or adapter_success
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Bounded real host-local in-flight cancel probe (task-185). "
            "Makes real model calls; never part of unittest discovery."
        )
    )
    parser.add_argument(
        "--harness",
        choices=["codex", "claude", "both"],
        default="both",
    )
    parser.add_argument("--words", type=int, default=1800)
    parser.add_argument("--wait-seconds", type=float, default=1.8)
    parser.add_argument("--timeout", type=float, default=45.0)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument(
        "--mode",
        choices=["raw", "adapter", "both"],
        default="both",
        help=(
            "raw = direct client protocol; adapter = HarnessPort execute + "
            "interrupt_current_turn -> HarnessResult; both (default)."
        ),
    )
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    names = ["codex", "claude"] if args.harness == "both" else [args.harness]
    report = {
        "kind": "sinan-real-cancel-probe/v1",
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": "host-local, read-only/plan, no tools, temporary cwd",
        "harnesses": {},
    }
    for name in names:
        print(f"running real in-flight cancel probe: {name}", flush=True)
        report["harnesses"][name] = run_harness(
            name,
            words=args.words,
            wait_seconds=args.wait_seconds,
            timeout=args.timeout,
            attempts=args.attempts,
            mode=args.mode,
        )
        print(
            f"{name}: success={report['harnesses'][name]['success']}",
            flush=True,
        )
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"wrote {args.out}", flush=True)
    print(text, flush=True)
    any_success = any(
        item["success"] for item in report["harnesses"].values()
    )
    return 0 if any_success else 2


if __name__ == "__main__":
    sys.exit(main())
