from __future__ import annotations

import json
import signal
import subprocess
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Sequence


class ClaudeCliError(Exception):
    pass


class ClaudeTimeout(ClaudeCliError):
    pass


class ClaudeProcessError(ClaudeCliError):
    pass


class ClaudeInterrupted(ClaudeCliError):
    pass


class ClaudeCliClient:
    """NDJSON stdio client for ``claude -p --input-format stream-json``.

    The process stays alive between turns while stdin is open. This client
    only frames input/output; permission policy and workspace isolation remain
    explicit adapter configuration.
    """

    def __init__(
        self,
        command: Sequence[str] | None = None,
        *,
        cwd: str | None = None,
        session_id: str | None = None,
        timeout: float = 10.0,
        permission_mode: str = "plan",
        model: str | None = None,
        resume_session_id: str | None = None,
        no_session_persistence: bool = False,
        extra_args: Sequence[str] | None = None,
    ) -> None:
        self.cwd = cwd
        self.timeout = timeout
        self.session_id = resume_session_id or session_id or str(uuid.uuid4())
        if command is not None:
            self.command = list(command)
        else:
            self.command = [
                "claude",
                "-p",
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--verbose",
                "--permission-mode",
                permission_mode,
                "--permission-prompts",
                "none",
            ]
            if resume_session_id:
                self.command.extend(["--resume", resume_session_id])
            else:
                self.command.extend(["--session-id", self.session_id])
            if model is not None:
                self.command.extend(["--model", model])
            if no_session_persistence:
                self.command.append("--no-session-persistence")
            if extra_args:
                self.command.extend(extra_args)
        self._process: subprocess.Popen[str] | None = None
        self._messages: list[dict[str, Any]] = []
        self._results: list[dict[str, Any]] = []
        self._stderr: deque[str] = deque(maxlen=500)
        self._condition = threading.Condition()
        self._write_lock = threading.Lock()
        self._interrupt_lock = threading.Lock()
        self._interrupted = threading.Event()
        self._interrupt_sent = False
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._exited = threading.Event()
        self._exit_code: int | None = None

    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        if self.is_running():
            return
        self._exited.clear()
        with self._interrupt_lock:
            self._interrupt_sent = False
            self._interrupted.clear()
        self._process = subprocess.Popen(
            self.command,
            cwd=self.cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._stdout_thread = threading.Thread(
            target=self._read_stdout,
            name="claude-cli-stdout",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr,
            name="claude-cli-stderr",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

    def interrupt(self) -> bool:
        """Send SIGINT to the current CLI process, safely and idempotently.

        Returns True when cancellation was signalled (including a repeated
        call while the same interrupted process is still unwinding). Waiters
        wake and raise ``ClaudeInterrupted`` so a turn cannot be reported as
        successfully completed after cancellation was requested.
        """

        with self._interrupt_lock:
            if self._interrupt_sent:
                self._interrupted.set()
                with self._condition:
                    self._condition.notify_all()
                return True
            process = self._process
            if process is None or process.poll() is not None:
                return False
            try:
                process.send_signal(signal.SIGINT)
            except (ProcessLookupError, OSError, ValueError):
                return False
            self._interrupt_sent = True
            self._interrupted.set()
            with self._condition:
                self._condition.notify_all()
            return True

    def interrupt_current_turn(self) -> bool:
        return self.interrupt()

    def ensure_stopped(self, *, grace: float = 0.5) -> None:
        """Wait for a SIGINT'd CLI to exit, then terminate/kill if needed."""

        process = self._process
        if process is None:
            return
        try:
            if process.poll() is not None:
                return
            process.wait(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            process.terminate()
        except OSError:
            pass
        try:
            process.wait(timeout=1.0)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass

    def send_user_message(self, text: str) -> None:
        self.start()
        self._send(
            {
                "type": "user",
                "message": {"role": "user", "content": text},
                "parent_tool_use_id": None,
                "session_id": self.session_id,
            }
        )

    def wait_for_result(self, *, timeout: float | None = None) -> dict[str, Any]:
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        with self._condition:
            while True:
                if self._interrupted.is_set():
                    raise ClaudeInterrupted("Claude CLI turn interrupted")
                if self._results:
                    return self._results.pop(0)
                if self._exited.is_set():
                    detail = f"exit code {self._exit_code}"
                    raise ClaudeProcessError(
                        f"Claude CLI exited without a result ({detail})"
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ClaudeTimeout("Claude CLI result timed out")
                self._condition.wait(remaining)

    def messages(self) -> list[dict[str, Any]]:
        with self._condition:
            values = list(self._messages)
            self._messages.clear()
            return values

    def wait_for_message(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        with self._condition:
            while True:
                if self._interrupted.is_set():
                    raise ClaudeInterrupted("Claude CLI turn interrupted")
                for index, message in enumerate(self._messages):
                    if predicate(message):
                        return self._messages.pop(index)
                if self._exited.is_set():
                    raise ClaudeProcessError(
                        f"Claude CLI exited before a matching message "
                        f"(exit code {self._exit_code})"
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ClaudeTimeout("Claude CLI message timed out")
                self._condition.wait(remaining)

    def stderr_lines(self) -> list[str]:
        return list(self._stderr)

    def close(self) -> None:
        process = self._process
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            process.terminate()
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)
        with self._condition:
            self._condition.notify_all()
        for thread in (self._stdout_thread, self._stderr_thread):
            if thread is not None:
                thread.join(timeout=2)
        for stream in (process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except (OSError, ValueError):
                pass
        self._process = None

    def __enter__(self) -> "ClaudeCliClient":
        self.start()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def _send(self, message: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise ClaudeProcessError("Claude CLI is not running")
        try:
            with self._write_lock:
                process.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
                process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise ClaudeProcessError("Claude CLI stdin is closed") from error

    def _read_stdout(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        for line in process.stdout:
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                self._stderr.append(f"invalid JSON line: {line.strip()}")
                continue
            if not isinstance(message, dict):
                continue
            with self._condition:
                if message.get("type") == "result":
                    self._results.append(message)
                else:
                    self._messages.append(message)
                self._condition.notify_all()
        self._exit_code = process.poll()
        self._exited.set()
        with self._condition:
            self._condition.notify_all()

    def _read_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        for line in process.stderr:
            self._stderr.append(line.rstrip())
