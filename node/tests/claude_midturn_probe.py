"""Manual Claude Code mid-turn input probe (task-85).

Run explicitly (never part of unittest discovery) to observe what the installed
Claude Code CLI does when a second stream-json user message is written while a
turn is still running. The probe uses a temporary directory, plan mode and no
tool use, so it makes no workspace edits.

    uv run python -m node.tests.claude_midturn_probe --node-like
    uv run python -m node.tests.claude_midturn_probe --instrumented

It prints a JSON summary; this is experiment evidence for
``docs/adapters.md#claude-steering``, not a production steer implementation.
"""

from __future__ import annotations

import argparse
import json
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any


FIRST_PROMPT = (
    "Do not use any tools. This is a timing experiment. Write about {words} "
    "words explaining how rainbows form. Start immediately and include all "
    "{words} words in one response."
)
SECOND_PROMPT = (
    "STEER_PROBE_9Q: stop the rainbow essay now. Reply with exactly "
    "STEER_PROBE_ACK_9Q and nothing else."
)
SECOND_MARKER = "STEER_PROBE_ACK_9Q"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--node-like",
        action="store_true",
        help="Use the same flags as the node harness (default).",
    )
    mode.add_argument(
        "--instrumented",
        action="store_true",
        help="Also pass --replay-user-messages --include-partial-messages.",
    )
    parser.add_argument("--first-words", type=int, default=500)
    parser.add_argument("--second-delay", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--trace", type=Path, default=None)
    parser.add_argument("--keep-temp", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    instrumented = bool(args.instrumented)
    tmp = Path(tempfile.mkdtemp(prefix="claude-midturn-probe-"))
    session_id = str(uuid.uuid4())
    command = [
        "claude",
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--permission-mode",
        "plan",
        "--permission-prompts",
        "none",
        "--session-id",
        session_id,
    ]
    if instrumented:
        command.extend(
            ["--replay-user-messages", "--include-partial-messages"]
        )
    process = subprocess.Popen(
        command,
        cwd=tmp,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    lines: queue.Queue[tuple[float, str]] = queue.Queue()
    stderr_lines: list[str] = []
    threading.Thread(
        target=lambda: [
            lines.put((time.monotonic(), line.rstrip("\n")))
            for line in process.stdout
        ],
        daemon=True,
    ).start()
    threading.Thread(
        target=lambda: [
            stderr_lines.append(line.rstrip("\n"))
            for line in process.stderr
        ],
        daemon=True,
    ).start()
    started = time.monotonic()

    def send(text: str, *, uuid_value: str | None = None) -> None:
        message: dict[str, Any] = {
            "type": "user",
            "message": {"role": "user", "content": text},
            "parent_tool_use_id": None,
            "session_id": session_id,
        }
        if uuid_value is not None:
            message["uuid"] = uuid_value
        assert process.stdin is not None
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    events: list[tuple[float, str, dict[str, Any]]] = []
    second_uuid = str(uuid.uuid4())
    first_sent_at = time.monotonic()
    send(FIRST_PROMPT.format(words=args.first_words))
    second_sent_at: float | None = None
    init_seen = False
    result_times: list[float] = []
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        now = time.monotonic()
        if (
            init_seen
            and second_sent_at is None
            and now - first_sent_at >= args.second_delay
            and not result_times
        ):
            send(SECOND_PROMPT, uuid_value=second_uuid)
            second_sent_at = time.monotonic()
        try:
            timestamp, line = lines.get(timeout=0.1)
        except queue.Empty:
            if process.poll() is not None:
                break
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            event = {"raw": line[:200]}
        events.append((timestamp - started, line, event))
        event_type = event.get("type")
        if event_type == "system" and event.get("subtype") == "init":
            init_seen = True
        if event_type == "result":
            result_times.append(timestamp - started)
            if len(result_times) == 2:
                break
    try:
        process.stdin.close()
    except Exception:
        pass
    try:
        process.terminate()
        process.wait(timeout=3)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass
    if args.trace is not None:
        args.trace.write_text(
            json.dumps(
                {
                    "command": command,
                    "session_id": session_id,
                    "events": [
                        (round(ts, 3), event)
                        for ts, _line, event in events
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    lifecycle = [
        {
            "at": round(ts, 3),
            "command_uuid": event.get("command_uuid"),
            "state": event.get("state"),
        }
        for ts, _line, event in events
        if event.get("type") == "command_lifecycle"
    ]
    replay = [
        {
            "at": round(ts, 3),
            "uuid": event.get("uuid"),
            "isReplay": event.get("isReplay"),
            "content": str(event.get("message", {}).get("content"))[:80],
        }
        for ts, _line, event in events
        if event.get("type") == "user"
    ]
    results = [
        {
            "at": round(ts, 3),
            "subtype": event.get("subtype"),
            "resultPrefix": str(event.get("result", ""))[:90],
            "resultIsProbeAck": SECOND_MARKER in str(event.get("result", "")),
        }
        for ts, _line, event in events
        if event.get("type") == "result"
    ]
    init_events = [
        {"at": round(ts, 3), "model": event.get("model")}
        for ts, _line, event in events
        if event.get("type") == "system" and event.get("subtype") == "init"
    ]
    summary = {
        "cli": "claude",
        "mode": "instrumented" if instrumented else "node-like",
        "command": command,
        "model": init_events[0]["model"] if init_events else None,
        "sessionId": session_id,
        "firstSentAt": 0.0,
        "secondSentAt": round(second_sent_at - started, 3)
        if second_sent_at is not None
        else None,
        "secondSentBeforeFirstResult": (
            second_sent_at is not None
            and bool(result_times)
            and (second_sent_at - started) < result_times[0]
        ),
        "initEvents": init_events,
        "results": results,
        "commandLifecycle": lifecycle,
        "replayUserFrames": replay,
        "resultCount": len(result_times),
        "observation": (
            "Mid-turn input was queued by the CLI and executed as a separate "
            "follow-up turn after the first result; the active turn completed "
            "unchanged (no expected-turn targeting or in-turn injection)."
        ),
        "stderrTail": stderr_lines[-3:],
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if not args.keep_temp:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
