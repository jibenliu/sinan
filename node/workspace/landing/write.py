"""Explicit, guarded writing of landing-plan artifacts."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.workspace.landing.common import LandingError, _is_session_id, _overlaps
from node.workspace.landing.render import render_landing_markdown

# -- Explicit plan writing -------------------------------------------------


def _report_for_session(
    report: Mapping[str, Any], session: Mapping[str, Any]
) -> dict[str, Any]:
    single = {
        key: value
        for key, value in report.items()
        if key not in {"sessions", "sessionsTotal", "sessionsTruncated"}
    }
    single["sessionsTotal"] = 1
    single["sessionsTruncated"] = False
    single["sessions"] = [session]
    return single


def _json_text(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _protected_paths(
    report: Mapping[str, Any], extra_paths: Sequence[str | Path]
) -> list[Path]:
    candidates: list[Any] = []
    for item in report.get("sessions") or []:
        candidates.append(item.get("repoRoot"))
        candidates.append(item.get("reviewWorktree"))
        for task in item.get("tasks") or []:
            candidates.append(task.get("taskWorktree"))
    candidates.extend(extra_paths)
    protected: list[Path] = []
    for value in candidates:
        text = os.fspath(value) if isinstance(value, Path) else value
        if not isinstance(text, str) or not text.strip():
            continue
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        try:
            resolved = path.resolve(strict=False)
        except OSError:
            continue
        if resolved not in protected:
            protected.append(resolved)
    return protected


def write_landing_plans(
    report: Mapping[str, Any],
    write_dir: str | Path,
    *,
    overwrite: bool = False,
    protected_paths: Sequence[str | Path] = (),
) -> dict[str, list[str]]:
    """Write landing-plan.md / landing.json for the selected sessions.

    Never writes inside the project repository, a session worktree or the node
    store. Existing files with identical content are left untouched; existing
    files with different content are refused unless ``overwrite=True``. All
    targets are validated before anything is written.
    """

    raw_value = os.fspath(write_dir) if isinstance(write_dir, Path) else write_dir
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise LandingError("--write-dir must not be empty")
    raw = Path(raw_value).expanduser()
    if not raw.is_absolute():
        raw = Path.cwd() / raw
    if raw.is_symlink():
        raise LandingError(f"write directory must not be a symlink: {raw}")
    try:
        out_root = raw.resolve(strict=False)
    except OSError as error:
        raise LandingError(f"cannot resolve write directory: {error}") from error
    if out_root == Path(out_root.anchor):
        raise LandingError("write directory must not be the filesystem root")
    home = Path.home().resolve()
    if out_root == home or out_root in home.parents:
        raise LandingError(
            "write directory must not be the home directory or one of its parents"
        )
    if ".git" in out_root.parts:
        raise LandingError("write directory must not contain a .git component")
    if out_root.exists() and not out_root.is_dir():
        raise LandingError(f"write directory is not a directory: {out_root}")
    protected = _protected_paths(report, protected_paths)
    for path in protected:
        if _overlaps(out_root, path):
            raise LandingError(
                "write directory must not overlap a project repository, session "
                f"worktree or the node store: {path}"
            )

    sessions = list(report.get("sessions") or [])
    if not sessions:
        return {"written": [], "unchanged": [], "files": []}

    multi = len(sessions) > 1
    targets: list[tuple[Path, bytes]] = []
    seen: set[Path] = set()
    protected_files = {path for path in protected}
    for session in sessions:
        root = out_root
        if multi:
            session_id = str(session.get("sessionId") or "")
            if not _is_session_id(session_id):
                raise LandingError(
                    f"session id is unsafe for --write-dir layout: {session_id!r}"
                )
            root = out_root / session_id
            if root.is_symlink():
                raise LandingError(f"write target directory is a symlink: {root}")
            if root.exists() and not root.is_dir():
                raise LandingError(f"write target is not a directory: {root}")
        single = _report_for_session(report, session)
        markdown = render_landing_markdown(single).encode("utf-8")
        payload = _json_text(single).encode("utf-8")
        for name, content in (("landing-plan.md", markdown), ("landing.json", payload)):
            target = root / name
            if target.is_symlink():
                raise LandingError(f"refusing to write through a symlink: {target}")
            try:
                resolved_target = target.resolve(strict=False)
            except OSError as error:
                raise LandingError(f"cannot resolve write target: {error}") from error
            if not resolved_target.is_relative_to(out_root):
                raise LandingError(
                    f"write target escapes the write directory: {resolved_target}"
                )
            if resolved_target in protected_files:
                raise LandingError(
                    f"write target would overwrite a protected file: {resolved_target}"
                )
            if resolved_target in seen:
                raise LandingError(f"duplicate write target: {resolved_target}")
            seen.add(resolved_target)
            if target.exists():
                if not target.is_file():
                    raise LandingError(
                        f"refusing to replace a non-regular file: {target}"
                    )
                try:
                    existing = target.read_bytes()
                except OSError as error:
                    raise LandingError(
                        f"cannot read existing landing plan: {error}"
                    ) from error
                if existing == content:
                    continue
                if not overwrite:
                    raise LandingError(
                        "refusing to overwrite existing landing plan with different "
                        f"content: {target} (pass --overwrite to replace it)"
                    )
            targets.append((target, content))

    written: list[str] = []
    unchanged: list[str] = []
    planned = [
        out_root / (str(session.get("sessionId")) if multi else "") / name
        for session in sessions
        for name in ("landing-plan.md", "landing.json")
    ]
    normalized_planned = [str(path) for path in planned]
    for target, content in targets:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix=".landing-", suffix=".tmp", dir=str(target.parent)
            )
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, target)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
        except OSError as error:
            raise LandingError(f"cannot write landing plan: {error}") from error
        written.append(str(target))
    written_set = set(written)
    unchanged = [path for path in normalized_planned if path not in written_set]
    return {
        "written": written,
        "unchanged": unchanged,
        "files": normalized_planned,
    }
