from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import asdict, dataclass
from typing import Any, Callable, Sequence

Which = Callable[[str], str | None]
Runner = Callable[..., Any]


@dataclass(frozen=True)
class HarnessCapability:
    harness: str
    available: bool
    executable: str | None
    version: str | None
    app_server: bool | None = None
    managed_session: bool | None = None
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _run(
    command: Sequence[str],
    run: Runner,
) -> tuple[int, str, str]:
    completed = run(
        list(command),
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return (
        int(completed.returncode),
        completed.stdout or "",
        completed.stderr or "",
    )


def probe_codex(
    *,
    which: Which = shutil.which,
    run: Runner = subprocess.run,
) -> HarnessCapability:
    executable = which("codex")
    if not executable:
        return HarnessCapability(
            harness="codex",
            available=False,
            executable=None,
            version=None,
            app_server=False,
            managed_session=False,
            notes="codex executable not found",
        )
    try:
        code, stdout, stderr = _run([executable, "--version"], run)
        lines = (stdout or stderr).strip().splitlines()
        version_text = lines[0].strip() if lines else None
        app_server_code, app_server_stdout, _ = _run(
            [executable, "app-server", "--help"],
            run,
        )
        app_server = app_server_code == 0
        notes = None
        if "experimental" in (app_server_stdout or "").lower():
            notes = "app-server is experimental in this Codex build"
        if code != 0:
            notes = f"version probe exited {code}"
        return HarnessCapability(
            harness="codex",
            available=True,
            executable=executable,
            version=version_text,
            app_server=app_server,
            managed_session=app_server,
            notes=notes,
        )
    except Exception as error:
        return HarnessCapability(
            harness="codex",
            available=True,
            executable=executable,
            version=None,
            app_server=False,
            managed_session=False,
            notes=f"probe failed: {error}",
        )


def probe_claude(
    *,
    which: Which = shutil.which,
    run: Runner = subprocess.run,
) -> HarnessCapability:
    executable = which("claude")
    if not executable:
        return HarnessCapability(
            harness="claude",
            available=False,
            executable=None,
            version=None,
            managed_session=False,
            notes="claude executable not found",
        )
    try:
        code, stdout, stderr = _run([executable, "--version"], run)
        lines = (stdout or stderr).strip().splitlines()
        version_text = lines[0].strip() if lines else None
        return HarnessCapability(
            harness="claude",
            available=code == 0,
            executable=executable,
            version=version_text,
            managed_session=False,
            notes=(
                None
                if code == 0
                else "CLI found; TypeScript Agent SDK lifecycle not probed"
            ),
        )
    except Exception as error:
        return HarnessCapability(
            harness="claude",
            available=True,
            executable=executable,
            version=None,
            managed_session=False,
            notes=f"probe failed: {error}",
        )


def probe_harnesses(
    *,
    which: Which = shutil.which,
    run: Runner = subprocess.run,
) -> list[HarnessCapability]:
    return [
        probe_codex(which=which, run=run),
        probe_claude(which=which, run=run),
    ]


if __name__ == "__main__":
    print(
        json.dumps(
            [capability.to_dict() for capability in probe_harnesses()],
            indent=2,
            sort_keys=True,
        )
    )
