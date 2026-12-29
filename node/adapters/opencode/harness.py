"""Single, guarded OpenCode turn. Only return a local evidence reference."""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from node.core.application.guard import WritePolicy
from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.core.ports.workspace import WorkspaceHandle

from .sandbox import SANDBOX, environment, launcher

_VERSION = b"opencode v2.7.0"
_MAX_OUTPUT = 8 * 1024 * 1024


def _result(status: str, reason: str, ref: str | None = None) -> HarnessResult:
    return HarnessResult(
        status=status, native_ref=ref, reason=reason,
        observed_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )


def _permitted_tool(part: dict, work: Path, policy: WritePolicy) -> bool:
    state = part.get("state")
    if not isinstance(state, dict) or state.get("status") != "completed":
        return False
    arguments = state.get("input")
    path = arguments.get("path") if isinstance(arguments, dict) else None
    if not isinstance(path, str) or not path:
        return False
    target = work / path
    if ".." in target.parts or not target.is_relative_to(work) or target.resolve() != target:
        return False
    if part.get("tool") == "read":
        return True
    if part.get("tool") not in ("edit", "write") or target == work:
        return False
    directories = frozenset(rule.path for rule in policy.allowed if (work / rule.path).is_dir())
    return policy.allows_change(target.relative_to(work).as_posix(), directory_rules=directories)


def _answer(output: bytes, work: Path, policy: WritePolicy) -> str | HarnessResult:
    """A zero exit and final text alone can conceal a denied tool."""
    session = step = None
    finished = used_tool = False
    text = []
    if len(output) > _MAX_OUTPUT:
        raise ValueError
    for line in output.splitlines():
        event = json.loads(line.decode("utf-8"))
        if finished or not isinstance(event, dict):
            raise ValueError
        kind = event.get("type")
        if kind == "error":
            return _result("REJECTED", "OpenCode reported an error")
        part = event.get("part")
        session = session or event.get("sessionID")
        if (
            not isinstance(session, str) or not session.strip()
            or event.get("sessionID") != session or not isinstance(part, dict)
            or part.get("sessionID") != session
        ):
            raise ValueError
        message = part.get("messageID")
        if not isinstance(message, str) or not message.strip():
            raise ValueError
        if kind == "step_start" and part.get("type") == "step-start" and step is None:
            step = message
            used_tool = False
            text = []
        elif message != step:
            raise ValueError
        elif kind == "tool_use" and part.get("type") == "tool":
            if not _permitted_tool(part, work, policy):
                return _result("REJECTED", "OpenCode tool failed or was not permitted")
            used_tool = True
        elif kind == "text" and part.get("type") == "text" and isinstance(part.get("text"), str):
            text.append(part["text"])
        elif kind == "step_finish" and part.get("type") == "step-finish":
            if part.get("reason") == "stop" and not used_tool:
                finished = True
            elif part.get("reason") != "tool-calls" or not used_tool:
                raise ValueError
            step = None
        else:
            raise ValueError
    answer = "".join(text)
    if not finished or not answer.strip():
        raise ValueError
    return answer


def _run(argv: list[str], env: dict[str, str], work: Path, prompt: str, timeout: float) -> bytes:
    # The standalone CLI also launches its own server. Scope termination to
    # this invocation's process group and never attach to a shared daemon.
    with tempfile.TemporaryFile(dir=env["HOME"]) as output, subprocess.Popen(
        argv, cwd=work, env=env, stdin=subprocess.PIPE, stdout=output,
        stderr=subprocess.DEVNULL, start_new_session=True,
    ) as process:
        try:
            process.communicate(prompt.encode("utf-8"), timeout=timeout)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, argv)
        output.seek(0)
        return output.read(_MAX_OUTPUT + 1)


class OpenCodeHarnessAdapter:
    def __init__(
        self, *, workspace_root: str | Path | None, args: Any = None,
        model: str | None = None, dry_run: bool = False,
    ) -> None:
        self.root: Path | None = None
        if dry_run:
            return
        if sys.platform != "darwin" or not os.access(SANDBOX, os.X_OK):
            raise ValueError("OpenCode requires macOS with sandbox-exec")
        if not workspace_root:
            raise ValueError("OpenCode requires a workspace root")
        self.root = Path(workspace_root).expanduser().resolve()
        cli = Path(os.environ.get("AC_OPENCODE_EXECUTABLE", ""))
        if (
            not cli.is_absolute() or not cli.is_file() or not os.access(cli, os.X_OK)
            or cli.resolve().is_relative_to(self.root)
        ):
            raise ValueError("set AC_OPENCODE_EXECUTABLE to a trusted absolute path outside workspaces")
        self.cli = cli.resolve()
        self.timeout = float(getattr(args, "turn_timeout", 300))
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("OpenCode requires a finite positive --turn-timeout")
        self.url = os.environ.get("AC_OPENCODE_BASE_URL", "")
        match = re.fullmatch(r"http://127[.]0[.]0[.]1:([1-9][0-9]{0,4})/v1", self.url)
        if not match or int(match[1]) > 65535:
            raise ValueError("set AC_OPENCODE_BASE_URL to http://127.0.0.1:<port>/v1")
        if not model or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", model):
            raise ValueError("supply a local --model name without a provider prefix")
        self.model = model

    def guard_profile(self) -> HarnessGuardProfile:
        return HarnessGuardProfile(
            harness="opencode", write_mode="workspace-write", write_capable=True,
            native_policy="node guard plus macOS sandbox-exec with per-goal paths and loopback only",
        )

    def execute(
        self, *, command: dict[str, Any], claim: dict[str, Any],
        workspace: WorkspaceHandle | None, prompt: str | None = None,
        write_policy: WritePolicy | None = None,
    ) -> HarnessResult:
        if command.get("kind") not in ("START_RUN", "CORRECT", "RETURN_FOR_REVISION"):
            return _result("UNKNOWN", "unsupported OpenCode command")
        if not claim.get("runId") or not isinstance(prompt, str) or not prompt.strip():
            return _result("REJECTED", "OpenCode requires a run and bounded prompt")
        if self.root is None or workspace is None:
            return _result("REJECTED", "OpenCode requires a managed workspace")
        key = workspace.workspace_id
        if not isinstance(key, str) or key in ("", ".", "..") or Path(key).name != key:
            return _result("REJECTED", "invalid OpenCode workspace ID")
        try:
            work = self.root / key / "work"
            evidence = work.parent / "evidence"
            if (
                work.resolve() != work or not work.is_dir()
                or Path(workspace.working_copy).resolve() != work
                or evidence.resolve() != evidence
            ):
                return _result("REJECTED", "unsafe OpenCode workspace or evidence path")
            answer = self._turn(work, write_policy or WritePolicy(), prompt)
            if isinstance(answer, HarnessResult):
                return answer
            evidence.mkdir(mode=0o700, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=evidence, prefix="opencode-", suffix=".txt", delete=False,
            ) as target:
                target.write(answer.encode("utf-8"))
            return _result("APPLIED", "OpenCode completed", f"evidence/{Path(target.name).name}")
        except subprocess.TimeoutExpired:
            return _result("UNKNOWN", "OpenCode turn timed out")
        except (ValueError, RecursionError):
            return _result("UNKNOWN", "invalid OpenCode input or incomplete event stream")
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return _result("UNKNOWN", "OpenCode process, workspace or evidence unavailable")

    def _turn(self, work: Path, policy: WritePolicy, prompt: str) -> str | HarnessResult:
        with tempfile.TemporaryDirectory(prefix="sinan-opencode-") as tmp:
            home = Path(tmp).resolve()
            if home.is_relative_to(work):
                return _result("REJECTED", "OpenCode requires a separate temporary directory")
            env = environment(home, self.url, self.model, policy)
            argv = launcher(self.cli, home, work, policy)
            probe = launcher(self.cli, home, home, WritePolicy())
            version = _run([*probe, "--version"], env, home, "", min(5.0, self.timeout))
            if version.strip() != _VERSION:
                return _result("REJECTED", "expected OpenCode 2.7.0")
            output = _run(
                [*argv, "run", "--standalone", "--format", "json", "--model",
                 f"sinan/{self.model}", "--title", "Sinan"],
                env, work, prompt, self.timeout,
            )
            return _answer(output, work, policy)
