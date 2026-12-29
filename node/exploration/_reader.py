"""Bounded, descriptor-relative reads of the node's explicitly shared paths."""

from __future__ import annotations

import os
import re
import stat
import time
from dataclasses import dataclass
from typing import Callable, Sequence

BUDGET_GAP = "已达到探索预算，部分项目线索尚未核对。"
READ_GAP = "部分授权资料不可读、类型不受支持或在索引时发生变化。"
_MAX_DEPTH = 8
_MAX_FILE = 128 * 1024
_BLOCKED = re.compile(
    r"secret|token|password|passwd|credential|cookie|private|api[-_]?key|"
    r"\.pem|\.p12|\.key\b|id_(?:rsa|ed25519)|密钥|密码|凭据|"
    r"^(?:env|node_modules|vendor|__pycache__|build|dist|logs?|coverage)$|"
    r"[0-9]{8}|[A-Za-z0-9]{32}",
    re.IGNORECASE,
)
_SUPPORTED = re.compile(
    r"\.(?:md|rst|txt|py|go|[jt]sx?|java|kt|rb|php)$|"
    r"^(?:(?:openapi|swagger)\.(?:ya?ml|json)|"
    r"(?:package|failures|failure-history|test-results|history)\.json)$",
    re.IGNORECASE,
)


def safe_name(part: str) -> bool:
    return bool(re.fullmatch(r"[\w][\w. -]{0,79}", part) and not _BLOCKED.search(part))


@dataclass(frozen=True)
class ExplorationLimits:
    max_entries: int = 512
    max_files: int = 64
    max_bytes: int = 1024 * 1024
    max_seconds: float = 2.0
    max_facts: int = 32

    def __post_init__(self) -> None:
        for value, ceiling in (
            (self.max_entries, 2048), (self.max_files, 256),
            (self.max_bytes, 4 * 1024 * 1024), (self.max_facts, 64),
        ):
            if type(value) is not int or not 1 <= value <= ceiling:
                raise ValueError("invalid exploration budget")
        if (type(self.max_seconds) not in (int, float)
                or not 0 < self.max_seconds <= 10):
            raise ValueError("invalid exploration deadline")


class _Exhausted(Exception):
    pass


class Reader:
    def __init__(self, limits: ExplorationLimits, gaps: set[str],
                 collect: Callable[[str, bytes | None], None]) -> None:
        self.gaps = gaps
        self.collect = collect
        self.entries = limits.max_entries
        self.files = limits.max_files
        self.remaining = limits.max_bytes
        self.deadline = time.monotonic() + limits.max_seconds

    def scan(self, root: str | os.PathLike[str], paths: Sequence[str]) -> None:
        if not isinstance(paths, (list, tuple)) or len(paths) > 128:
            raise ValueError("invalid exploration paths")
        scopes = set()
        for path in paths:
            if (not isinstance(path, str) or len(path) > 160 or path.count("/") >= _MAX_DEPTH
                    or not all(map(safe_name, path.split("/")))):
                raise ValueError("invalid exploration path")
            scopes.add(path)
        if not scopes:
            self.gaps.add("项目未配置可供探索的只读路径。")
            return
        if not os.fspath(root):
            raise ValueError("missing exploration root")
        if (os.open not in os.supports_dir_fd or os.scandir not in os.supports_fd
                or os.stat not in os.supports_dir_fd or os.stat not in os.supports_follow_symlinks
                or not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY")):
            self.gaps.add("当前节点不支持安全的只读路径检查。")
            return
        try:
            fd = os.open(os.path.abspath(root), os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
            try:
                for path in sorted(scopes):
                    parts = path.split("/")
                    if not any("/".join(parts[:i]) in scopes for i in range(1, len(parts))):
                        self._visit(fd, "", parts)
                        if time.monotonic() >= self.deadline:
                            raise _Exhausted
            finally:
                os.close(fd)
        except _Exhausted:
            self.gaps.add(BUDGET_GAP)
        except OSError:
            self.gaps.add(READ_GAP)

    def _visit(self, parent: int, prefix: str, parts: list[str]) -> None:
        if not self.entries or time.monotonic() >= self.deadline:
            raise _Exhausted
        self.entries -= 1
        name = parts[0]
        path = prefix + name
        if not safe_name(name):
            return
        if path.count("/") >= _MAX_DEPTH or len(path) > 160:
            self.gaps.add(BUDGET_GAP)
            return
        try:
            before = os.stat(name, dir_fd=parent, follow_symlinks=False)
            directory = stat.S_ISDIR(before.st_mode)
            if not directory:
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or len(parts) > 1:
                    self.gaps.add(READ_GAP)
                    return
                if not _SUPPORTED.search(name):
                    return
                if not self.files:
                    raise _Exhausted
                if before.st_size > min(_MAX_FILE, self.remaining):
                    self.gaps.add(BUDGET_GAP)
                    return
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
            try:
                # Check the opened inode even if an entry changed between stat and open.
                if not os.path.samestat(before, os.fstat(fd)):
                    self.gaps.add(READ_GAP)
                elif len(parts) > 1:
                    self._visit(fd, path + "/", parts[1:])
                elif directory:
                    self.collect(path, None)
                    with os.scandir(fd) as entries:
                        names = []
                        for entry in entries:
                            if len(names) >= self.entries:
                                self.gaps.add(BUDGET_GAP)
                                break
                            names.append(entry.name)
                    for child in sorted(names):
                        self._visit(fd, path + "/", [child])
                else:
                    self.files -= 1
                    data = os.read(fd, before.st_size)
                    self.remaining -= len(data)
                    after = os.fstat(fd)
                    if (len(data) == before.st_size and before.st_ctime_ns == after.st_ctime_ns
                            and after.st_nlink == 1):
                        self.collect(path, data)
                    else:
                        self.gaps.add(READ_GAP)
            finally:
                os.close(fd)
        except OSError:
            self.gaps.add(READ_GAP)
