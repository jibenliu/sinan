"""One read-only DeepSeek Harness invocation per managed prompt."""

from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from node.core.ports.harness import HarnessGuardProfile, HarnessResult
from node.core.ports.workspace import WorkspaceHandle

_PATCH = Path(__file__).with_name("context-only.yml")
_MAX_EVENTS_BYTES = 8 * 1024 * 1024


def _result(status: str, reason: str, ref: str | None = None) -> HarnessResult:
    return HarnessResult(
        status=status,
        reason=reason,
        native_ref=ref,
        observed_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )


def _answer(events: BinaryIO, work: Path) -> str | HarnessResult:
    """Validate the headless session and its one terminal event without logging payloads."""
    session_id = None
    final = None
    if os.fstat(events.fileno()).st_size > _MAX_EVENTS_BYTES:
        return _result("UNKNOWN", "dsh event stream exceeds the size limit")
    events.seek(0)
    for line in events:
        event = json.loads(line.decode("utf-8"))
        if not isinstance(event, dict) or final is not None:
            return _result("UNKNOWN", "invalid event or data after dsh final")
        kind = event.get("type")
        if kind == "error":
            return _result("REJECTED", "dsh reported an error")
        if session_id is None:
            session_id = event.get("sessionId")
            if (
                kind != "session"
                or not isinstance(session_id, str)
                or not session_id.strip()
                or event.get("cwd") != str(work)
            ):
                return _result("UNKNOWN", "missing or mismatched dsh session")
        elif kind == "final":
            if event.get("sessionId") != session_id:
                return _result("UNKNOWN", "dsh final belongs to a different session")
            final = event
        elif kind in ("tool_call", "tool_result"):
            return _result("REJECTED", "unexpected tool activity in context-only dsh")
        elif kind not in ("status", "thinking", "text"):
            return _result("UNKNOWN", "unexpected dsh event")
    if not final or not isinstance(final.get("reason"), dict):
        return _result("UNKNOWN", "dsh final or completion reason missing")
    if final["reason"].get("kind") != "completed":
        return _result("REJECTED", "dsh turn did not complete")
    text = final.get("text")
    if not isinstance(text, str) or not text.strip():
        return _result("UNKNOWN", "dsh returned no answer")
    return text


class DshHarnessAdapter:
    """Opt-in, context-only adapter. No task field can supply executable options."""

    def __init__(
        self,
        *,
        workspace_root: str | Path | None,
        args: Any = None,
        model: str | None = None,
        dry_run: bool = False,
    ) -> None:
        self.root: Path | None = None
        if dry_run:
            return
        if os.name != "posix":
            raise ValueError("dsh requires a POSIX worker")
        if not workspace_root:
            raise ValueError("dsh requires a managed workspace root")
        if model:
            raise ValueError("dsh headless does not support --model")
        if not _PATCH.is_file():
            raise ValueError("dsh context-only overlay is missing")
        self.timeout = float(getattr(args, "turn_timeout", 300.0))
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("dsh requires a finite positive --turn-timeout")
        self.root = Path(workspace_root).expanduser().resolve()
        executable = Path(os.environ.get("AC_DSH_EXECUTABLE", ""))
        if not (
            executable.is_absolute()
            and executable.is_file()
            and os.access(executable, os.X_OK)
            and not executable.resolve().is_relative_to(self.root)
        ):
            raise ValueError(
                "set AC_DSH_EXECUTABLE to a trusted absolute executable path "
                "outside the workspace root"
            )
        self.executable = executable.resolve()
        # An env-based shebang may need the operator's Node installation.
        # Drop relative PATH entries before changing to the task directory.
        paths = (Path(p).resolve() for p in os.get_exec_path() if os.path.isabs(p))
        self.search_path = os.pathsep.join(
            str(p) for p in paths if not p.is_relative_to(self.root)
        ) or os.defpath

    def guard_profile(self) -> HarnessGuardProfile:
        return HarnessGuardProfile(
            harness="dsh",
            write_mode="read-only",
            write_capable=False,
            native_policy="headless read-only preset, approval never, context-only overlay",
        )

    def execute(
        self,
        *,
        command: dict[str, Any],
        claim: dict[str, Any],
        workspace: WorkspaceHandle | None,
        prompt: str | None = None,
    ) -> HarnessResult:
        if command.get("kind") not in ("START_RUN", "CORRECT", "RETURN_FOR_REVISION"):
            return _result("UNKNOWN", "unsupported dsh command")
        if not claim.get("runId") or not isinstance(prompt, str) or not prompt.strip():
            return _result("REJECTED", "dsh requires a run and a bounded prompt")
        if self.root is None or workspace is None:
            return _result("REJECTED", "dsh requires an isolated workspace")
        workspace_id = workspace.workspace_id
        if (
            not isinstance(workspace_id, str)
            or workspace_id in ("", ".", "..")
            or Path(workspace_id).name != workspace_id
        ):
            return _result("REJECTED", "invalid dsh workspace ID")
        try:
            work = self.root / workspace_id / "work"
            if (
                work.resolve() != work
                or not work.is_dir()
                or Path(workspace.working_copy).resolve() != work
            ):
                return _result("REJECTED", "dsh workspace mismatch")
            # dsh loads launch settings from the invocation directory's .env.
            if os.path.lexists(work / ".env"):
                return _result("REJECTED", "dsh refuses workspace .env settings")
            return self._run(work, prompt)
        except subprocess.TimeoutExpired:
            return _result("UNKNOWN", "dsh turn timed out")
        except (ValueError, RecursionError):
            return _result("UNKNOWN", "malformed dsh data")
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return _result("UNKNOWN", "dsh workspace, process or evidence unavailable")

    def _run(self, work: Path, prompt: str) -> HarnessResult:
        argv = [
            str(self.executable), "--profile", "headless", "--patch", str(_PATCH),
            "--permission-mode", "read-only", "--approval-policy", "never", "--json", "-",
        ]
        with (
            tempfile.TemporaryDirectory(prefix="sinan-dsh-") as home,
            tempfile.TemporaryFile(dir=home) as events,
        ):
            env = {
                "HOME": home,
                "DSH_HOME": str(Path(home) / ".dsh"),
                "TMPDIR": home,
                "DSH_PERMISSION_MODE": "read-only",
                "PATH": self.search_path,
            }
            key = os.environ.get("DEEPSEEK_API_KEY")
            if key:
                env["DEEPSEEK_API_KEY"] = key
            process = subprocess.run(
                argv, cwd=work, env=env, input=prompt.encode("utf-8"),
                stdout=events, stderr=subprocess.DEVNULL, timeout=self.timeout,
            )
            if process.returncode < 0:
                return _result("UNKNOWN", "dsh was terminated by a signal")
            if process.returncode:
                return _result("REJECTED", f"dsh failed with exit code {process.returncode}")
            answer = _answer(events, work)
        if isinstance(answer, HarnessResult):
            return answer
        # The receipt is shared. Keep the final text local and outside the candidate.
        if key and key in answer:
            return _result("REJECTED", "dsh answer contained a credential")
        evidence = work.parent / "evidence"
        if evidence.resolve() != evidence:
            return _result("REJECTED", "unsafe dsh evidence path")
        evidence.mkdir(mode=0o700, exist_ok=True)
        content = answer.encode("utf-8")
        with tempfile.NamedTemporaryFile(
            dir=evidence, prefix="dsh-", suffix=".txt", delete=False,
        ) as output:
            output.write(content)
        ref = f"evidence/{Path(output.name).name}"
        return _result("APPLIED", "dsh context analysis completed", ref)
