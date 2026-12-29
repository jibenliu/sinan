"""Read-only Git inspection for landing plans.

``_GitReader`` only wraps explicitly read-only Git commands against one
directory; it never mutates the repository.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from node.workspace.landing.common import (
    GIT_TIMEOUT_SECONDS,
    MAX_SUBJECT,
    RESCUE_BRANCH_PREFIXES,
    _clean_text,
    _clip,
    _is_oid,
    _is_safe_branch,
    _is_safe_rev,
    _is_session_id,
)

# -- Read-only Git inspection ---------------------------------------------


class _GitReader:
    """Only wraps explicitly read-only Git commands against one directory."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str] | None:
        command = [
            "git",
            "-C",
            str(self.path),
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ]
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        # Avoid optional index/lock refreshes so inspection stays read-only.
        env["GIT_OPTIONAL_LOCKS"] = "0"
        env["LC_ALL"] = "C"
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=GIT_TIMEOUT_SECONDS,
                env=env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

    def toplevel(self) -> str | None:
        result = self._run(["rev-parse", "--show-toplevel"])
        if result is None or result.returncode != 0:
            return None
        value = result.stdout.strip()
        return value or None

    def common_dir(self) -> Path | None:
        result = self._run(["rev-parse", "--path-format=absolute", "--git-common-dir"])
        if result is not None and result.returncode == 0:
            raw = result.stdout.strip()
            if raw:
                try:
                    return Path(raw).resolve()
                except OSError:
                    return None
        result = self._run(["rev-parse", "--git-common-dir"])
        if result is None or result.returncode != 0:
            return None
        raw = result.stdout.strip()
        if not raw:
            return None
        path = Path(raw)
        try:
            return path.resolve() if path.is_absolute() else (self.path / path).resolve()
        except OSError:
            return None

    def resolve_commit(self, ref: str) -> str | None:
        if not _is_safe_rev(ref):
            return None
        result = self._run(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
        if result is None or result.returncode != 0:
            return None
        value = result.stdout.strip()
        return value if _is_oid(value) else None

    def branch_tip(self, branch: str) -> str | None:
        if not _is_safe_branch(branch):
            return None
        result = self._run(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])
        if result is None or result.returncode != 0:
            return None
        value = result.stdout.strip()
        return value if _is_oid(value) else None

    def head_branch(self) -> str | None:
        result = self._run(["symbolic-ref", "--quiet", "--short", "HEAD"])
        if result is None or result.returncode != 0:
            return None
        value = result.stdout.strip()
        return value if _is_safe_branch(value) else None

    def status_lines(self) -> list[str] | None:
        result = self._run(["status", "--porcelain", "--untracked-files=normal"])
        if result is None or result.returncode != 0:
            return None
        return [line for line in result.stdout.splitlines() if line.strip()]

    def abbrev_branch(self) -> str | None:
        result = self._run(["rev-parse", "--abbrev-ref", "HEAD"])
        if result is None or result.returncode != 0:
            return None
        value = result.stdout.strip()
        return value or None

    def head_commit(self) -> str | None:
        result = self._run(["rev-parse", "--verify", "HEAD"])
        if result is None or result.returncode != 0:
            return None
        value = result.stdout.strip()
        return value if _is_oid(value) else None

    def commits_ahead(
        self, base: str, head: str, limit: int
    ) -> tuple[int, list[dict[str, str]]] | None:
        if not (_is_oid(base) and _is_oid(head)):
            return None
        count = self._run(["rev-list", "--count", f"{base}..{head}"])
        if count is None or count.returncode != 0:
            return None
        try:
            total = int(count.stdout.strip())
        except ValueError:
            return None
        if total <= 0:
            return 0, []
        log = self._run(
            ["log", "-z", "--format=%H%x09%s", f"--max-count={limit}", f"{base}..{head}"]
        )
        if log is None or log.returncode != 0:
            return None
        commits: list[dict[str, str]] = []
        for entry in log.stdout.split("\0"):
            if not entry.strip():
                continue
            parts = entry.split("\t", 1)
            commit_hash = parts[0].strip()
            subject = parts[1] if len(parts) > 1 else ""
            if not _is_oid(commit_hash):
                continue
            commits.append(
                {
                    "hash": commit_hash,
                    "shortHash": commit_hash[:7],
                    "subject": _clip(subject, MAX_SUBJECT),
                }
            )
        return total, commits[:limit]

    def changed_files(
        self, base: str, head: str, limit: int
    ) -> tuple[int, list[dict[str, str]]] | None:
        if not (_is_oid(base) and _is_oid(head)):
            return None
        result = self._run(["diff", "--name-status", "-z", f"{base}..{head}"])
        if result is None or result.returncode != 0:
            return None
        tokens = result.stdout.split("\0")
        files: list[dict[str, str]] = []
        total = 0
        index = 0
        while index < len(tokens):
            status = tokens[index]
            if not status:
                index += 1
                continue
            if status[0] in {"R", "C"}:
                if index + 2 >= len(tokens):
                    break
                previous, path = tokens[index + 1], tokens[index + 2]
                index += 3
                entry = {
                    "status": _clean_text(status, limit=10),
                    "path": path,
                    "previousPath": previous,
                }
            else:
                if index + 1 >= len(tokens):
                    break
                path = tokens[index + 1]
                index += 2
                entry = {"status": _clean_text(status, limit=10), "path": path}
            total += 1
            if len(files) < limit:
                files.append(entry)
        return total, files

    def is_ancestor(self, ancestor: str, descendant: str) -> bool | None:
        if not (_is_oid(ancestor) and _is_oid(descendant)):
            return None
        result = self._run(["merge-base", "--is-ancestor", ancestor, descendant])
        if result is None:
            return None
        if result.returncode == 0:
            return True
        if result.returncode == 1:
            return False
        return None

    def rescue_refs(self, session_id: str) -> list[tuple[str, str]] | None:
        if not _is_session_id(session_id):
            return None
        refs: list[tuple[str, str]] = []
        seen: set[str] = set()
        failed = 0
        for namespace in RESCUE_BRANCH_PREFIXES:
            prefix = f"refs/heads/{namespace}/{session_id}/"
            result = self._run(
                ["for-each-ref", "--format=%(refname:short)%09%(objectname)", prefix]
            )
            if result is None or result.returncode != 0:
                failed += 1
                continue
            for line in result.stdout.splitlines():
                if not line.strip():
                    continue
                parts = line.split("\t")
                if len(parts) != 2:
                    continue
                name, commit = parts[0].strip(), parts[1].strip()
                if name and _is_oid(commit) and name not in seen:
                    seen.add(name)
                    refs.append((name, commit))
        if refs:
            return refs
        return None if failed == len(RESCUE_BRANCH_PREFIXES) else []

    def refs_pointing_at(self, commit: str) -> list[tuple[str, str]] | None:
        """Local branches whose tip is exactly ``commit`` (read-only)."""
        if not _is_oid(commit):
            return None
        result = self._run(
            [
                "for-each-ref",
                f"--points-at={commit}",
                "--format=%(refname:short)%09%(objectname)",
                "refs/heads/",
            ]
        )
        if result is None or result.returncode != 0:
            return None
        refs: list[tuple[str, str]] = []
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) != 2:
                continue
            name, ref_commit = parts[0].strip(), parts[1].strip()
            if name and _is_oid(ref_commit):
                refs.append((name, ref_commit))
        return refs

    def commit_subject(self, commit: str) -> str | None:
        if not _is_oid(commit):
            return None
        result = self._run(["log", "-1", "-z", "--format=%s", commit])
        if result is None or result.returncode != 0:
            return None
        value = result.stdout.strip("\0\n")
        return _clip(value, MAX_SUBJECT) or None

    def remote_names(self) -> list[str]:
        result = self._run(["remote"])
        if result is None or result.returncode != 0:
            return []
        names = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        return [name for name in names if _is_safe_branch(name)][:10]
