"""Explicit local-agent execution without a shell.

Nothing here calls a model by default.  A command is run only when the caller
passes it explicitly; it receives the rendered prompt on stdin.  stdout and
stderr are bounded independently, and timeout/output violations terminate the
whole process group.
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import DeliveryError
from .store import (
    AGENT_DEFAULT_MAX_OUTPUT_BYTES,
    AGENT_DEFAULT_TIMEOUT,
    now_iso,
    validate_output_limit,
    validate_positive_timeout,
)

MAX_AGENT_PROMPT_BYTES = 8_000_000


@dataclass
class AgentResult:
    ok: bool
    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool
    output_exceeded: bool
    error: str | None
    started_at: str
    finished_at: str
    duration_seconds: float
    stdout_truncated: bool = False
    stderr_truncated: bool = False

    def log_record(self, *, role: str) -> dict[str, Any]:
        """Metadata safe to persist: no command, environment or prompt."""

        return {
            "role": role,
            "ok": self.ok,
            "returnCode": self.returncode,
            "timedOut": self.timed_out,
            "outputLimitExceeded": self.output_exceeded,
            "stdoutBytes": len(self.stdout),
            "stderrBytes": len(self.stderr),
            "stdoutTruncated": self.stdout_truncated,
            "stderrTruncated": self.stderr_truncated,
            "error": self.error,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "durationSeconds": round(self.duration_seconds, 3),
        }


def parse_agent_command(
    template: str,
    project_root: str | os.PathLike[str],
    *,
    field: str = "--agent-cmd",
) -> list[str]:
    """shlex-split a template and substitute the ``{project}`` placeholder."""

    if not isinstance(template, str) or not template.strip():
        raise DeliveryError(f"{field} 不能为空")
    if "\x00" in template:
        raise DeliveryError(f"{field} 不能包含 NUL")
    try:
        parts = shlex.split(template, posix=True)
    except ValueError as exc:
        raise DeliveryError(f"{field} 无法解析（检查引号）: {exc}") from exc
    if not parts:
        raise DeliveryError(f"{field} 不能为空")
    root = str(Path(project_root).resolve())
    argv = [part.replace("{project}", root) for part in parts]
    if not argv[0]:
        raise DeliveryError(f"{field} 缺少可执行文件")
    return argv


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:  # pragma: no cover - exercised on Windows
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


class _BoundedReader(threading.Thread):
    def __init__(self, stream: Any, limit: int, on_overflow: Any) -> None:
        super().__init__(daemon=True)
        self.stream = stream
        self.limit = limit
        self.on_overflow = on_overflow
        self.chunks: list[bytes] = []
        self.total = 0
        self.truncated = False

    def run(self) -> None:  # pragma: no cover - concurrency-heavy
        try:
            while True:
                chunk = self.stream.read(65_536)
                if not chunk:
                    break
                self.total += len(chunk)
                if self.total > self.limit:
                    self.truncated = True
                    self.on_overflow()
                    # Keep draining without storing so the child cannot block;
                    # the process group has been killed on overflow.
                    continue
                self.chunks.append(chunk)
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.stream.close()
            except OSError:
                pass

    def data(self) -> bytes:
        return b"".join(self.chunks)


def run_agent_command(
    argv: list[str],
    *,
    prompt: str,
    project_root: str | os.PathLike[str],
    timeout: float | None = None,
    max_output_bytes: int | None = None,
) -> AgentResult:
    """Run an already-parsed argv (never through a shell), bounded by time/size."""

    timeout_value = validate_positive_timeout(
        AGENT_DEFAULT_TIMEOUT if timeout is None else timeout,
        field="--timeout",
        maximum=86_400.0,
    )
    output_limit = validate_output_limit(
        AGENT_DEFAULT_MAX_OUTPUT_BYTES if max_output_bytes is None else max_output_bytes
    )
    if not argv:
        raise DeliveryError("agent 命令为空")
    root = Path(project_root).resolve()
    if not root.is_dir():
        raise DeliveryError(f"项目根目录不存在: {root}")
    prompt_bytes = prompt.encode("utf-8")
    if len(prompt_bytes) > MAX_AGENT_PROMPT_BYTES:
        raise DeliveryError("提示词过大，无法交给 agent 命令")

    started_at = now_iso()
    start = time.monotonic()
    timed_out = False
    output_exceeded = False
    error: str | None = None
    overflow_lock = threading.Lock()

    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(root),
            shell=False,
            start_new_session=(os.name == "posix"),
        )
    except (FileNotFoundError, PermissionError, OSError):
        finished_at = now_iso()
        return AgentResult(
            ok=False,
            returncode=None,
            stdout=b"",
            stderr=b"",
            timed_out=False,
            output_exceeded=False,
            error="无法启动 agent 命令（可执行文件不存在或无权限）",
            started_at=started_at,
            finished_at=finished_at,
            duration_seconds=time.monotonic() - start,
        )

    def overflow() -> None:
        nonlocal output_exceeded
        with overflow_lock:
            output_exceeded = True
        _kill_process_tree(proc)

    assert proc.stdout is not None and proc.stderr is not None and proc.stdin is not None
    stdout_reader = _BoundedReader(proc.stdout, output_limit, overflow)
    stderr_reader = _BoundedReader(proc.stderr, output_limit, overflow)

    def feed_stdin() -> None:
        try:
            proc.stdin.write(prompt_bytes)
            proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass

    stdout_reader.start()
    stderr_reader.start()
    feeder = threading.Thread(target=feed_stdin, daemon=True)
    feeder.start()

    try:
        proc.wait(timeout=timeout_value)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_tree(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover - SIGKILL should win
            pass
    finally:
        # Readers normally finish immediately after the process exits.  A
        # descendant that inherited an output pipe must not hang the CLI.
        stdout_reader.join(timeout=5)
        stderr_reader.join(timeout=5)
        feeder.join(timeout=5)
        pipes_open = stdout_reader.is_alive() or stderr_reader.is_alive()
        if pipes_open:
            _kill_process_tree(proc)
            stdout_reader.join(timeout=1)
            stderr_reader.join(timeout=1)

    finished_at = now_iso()
    duration = time.monotonic() - start
    returncode = proc.poll()
    if output_exceeded:
        error = f"agent 输出超过上限（{output_limit} 字节），已终止命令"
    elif timed_out:
        error = f"agent 命令超时（{timeout_value:g} 秒），已终止命令"
    elif pipes_open:
        error = "agent 子进程未关闭输出管道，已终止命令"
    elif returncode != 0:
        error = f"agent 命令失败（退出码 {returncode}）"
    ok = error is None and returncode == 0
    return AgentResult(
        ok=ok,
        returncode=returncode,
        stdout=stdout_reader.data(),
        stderr=stderr_reader.data(),
        timed_out=timed_out,
        output_exceeded=output_exceeded,
        error=error,
        started_at=started_at,
        finished_at=finished_at,
        duration_seconds=duration,
        stdout_truncated=stdout_reader.truncated,
        stderr_truncated=stderr_reader.truncated,
    )
