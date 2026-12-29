from __future__ import annotations

import json
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence


class CodexRpcError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        data: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


class CodexTimeout(CodexRpcError):
    pass


class CodexProcessError(CodexRpcError):
    pass


@dataclass
class _Pending:
    event: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: dict[str, Any] | None = None


class CodexAppServerClient:
    """Line-delimited JSON-RPC client for ``codex app-server`` stdio.

    The client only manages transport and framing. It does not decide sandbox
    policy, approve native requests, or execute a model turn by itself.
    """

    def __init__(
        self,
        command: Sequence[str] | None = None,
        *,
        cwd: str | None = None,
        server_request_handler: Callable[[str, dict[str, Any]], Any] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.command = list(command or ["codex", "app-server"])
        self.cwd = cwd
        self.server_request_handler = server_request_handler
        self.timeout = timeout
        self._process: subprocess.Popen[str] | None = None
        self._pending: dict[int, _Pending] = {}
        self._next_id = 0
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._notifications: list[dict[str, Any]] = []
        self._notification_condition = threading.Condition()
        self._stderr: deque[str] = deque(maxlen=500)
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._exited = threading.Event()
        self._initialized = False
        self.server_info: dict[str, Any] | None = None

    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        if self.is_running():
            return
        self._exited.clear()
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
            name="codex-app-server-stdout",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr,
            name="codex-app-server-stderr",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

    def initialize(
        self,
        *,
        client_name: str = "agentconsistency",
        client_version: str = "0.1",
    ) -> dict[str, Any]:
        if self._initialized:
            return self.server_info or {}
        self.start()
        response = self.request(
            "initialize",
            {
                "clientInfo": {
                    "name": client_name,
                    "version": client_version,
                }
            },
        )
        self.server_info = response
        self.notify("initialized")
        self._initialized = True
        return response

    def start_thread(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self._initialized:
            self.initialize()
        return self.request("thread/start", params or {})

    def start_turn(
        self,
        thread_id: str,
        text: str,
        *,
        cwd: str | None = None,
        model: str | None = None,
        approval_policy: str | None = None,
    ) -> dict[str, Any]:
        if not self._initialized:
            self.initialize()
        params: dict[str, Any] = {
            "threadId": thread_id,
            "input": [{"type": "text", "text": text}],
        }
        if cwd is not None:
            params["cwd"] = cwd
        if model is not None:
            params["model"] = model
        if approval_policy is not None:
            params["approvalPolicy"] = approval_policy
        return self.request("turn/start", params)

    def interrupt_turn(
        self,
        thread_id: str,
        turn_id: str,
        *,
        timeout: float | None = None,
    ) -> Any:
        """Request native cancellation of an active turn via turn/interrupt."""

        if not isinstance(thread_id, str) or not thread_id:
            raise ValueError("thread_id is required")
        if not isinstance(turn_id, str) or not turn_id:
            raise ValueError("turn_id is required")
        return self.request(
            "turn/interrupt",
            {
                "threadId": thread_id,
                "turnId": turn_id,
            },
            timeout=timeout,
        )

    def steer_turn(
        self,
        thread_id: str,
        turn_id: str,
        text: str,
        *,
        timeout: float | None = None,
    ) -> Any:
        """Deliver a soft steer to the active turn via turn/steer.

        ``expectedTurnId`` is a hard precondition on the Codex side: a stale
        or mismatched turn id fails instead of steering a later turn.
        """

        if not isinstance(thread_id, str) or not thread_id:
            raise ValueError("thread_id is required")
        if not isinstance(turn_id, str) or not turn_id:
            raise ValueError("turn_id is required")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("steer text must be non-empty")
        return self.request(
            "turn/steer",
            {
                "threadId": thread_id,
                "expectedTurnId": turn_id,
                "input": [{"type": "text", "text": text}],
            },
            timeout=timeout,
        )

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        self.start()
        with self._pending_lock:
            request_id = self._next_id
            self._next_id += 1
            pending = _Pending()
            self._pending[request_id] = pending
        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or {},
            }
        )
        if not pending.event.wait(timeout or self.timeout):
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise CodexTimeout(f"Codex RPC timed out: {method}")
        with self._pending_lock:
            self._pending.pop(request_id, None)
        if pending.error is not None:
            error = pending.error
            raise CodexRpcError(
                str(error.get("message", "Codex RPC error")),
                code=error.get("code"),
                data=error.get("data"),
            )
        return pending.result

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            message["params"] = params
        self._send(message)

    def wait_for_notification(
        self,
        method: str,
        *,
        timeout: float | None = None,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        with self._notification_condition:
            while True:
                for index, notification in enumerate(self._notifications):
                    if notification.get("method") == method and (
                        predicate is None or predicate(notification)
                    ):
                        return self._notifications.pop(index)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CodexTimeout(f"no notification: {method}")
                self._notification_condition.wait(remaining)

    def notifications(self) -> list[dict[str, Any]]:
        with self._notification_condition:
            values = list(self._notifications)
            self._notifications.clear()
            return values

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

    def __enter__(self) -> "CodexAppServerClient":
        self.start()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def _send(self, message: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise CodexProcessError("Codex app-server is not running")
        try:
            with self._write_lock:
                process.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
                process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise CodexProcessError("Codex app-server stdin is closed") from error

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
                self._stderr.append(f"invalid JSON-RPC line: {line.strip()}")
                continue
            if "id" in message and "method" in message:
                self._handle_server_request(message)
            elif "id" in message:
                self._handle_response(message)
            elif "method" in message:
                with self._notification_condition:
                    self._notifications.append(message)
                    self._notification_condition.notify_all()
        self._exited.set()
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for item in pending:
            item.error = {"code": -32000, "message": "Codex app-server exited"}
            item.event.set()

    def _read_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        for line in process.stderr:
            self._stderr.append(line.rstrip())

    def _handle_response(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if not isinstance(request_id, int):
            return
        with self._pending_lock:
            pending = self._pending.get(request_id)
        if pending is None:
            return
        if "error" in message:
            pending.error = message["error"]
        else:
            pending.result = message.get("result")
        pending.event.set()

    def _handle_server_request(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        method = str(message.get("method", ""))
        params = message.get("params") or {}
        try:
            if self.server_request_handler is None:
                raise CodexRpcError(
                    f"unsupported server request: {method}",
                    code=-32601,
                )
            result = self.server_request_handler(method, params)
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": result if result is not None else {},
                }
            )
        except Exception as error:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {
                        "code": getattr(error, "code", -32601),
                        "message": str(error),
                    },
                }
            )
