"""Explicit Host-owner registrations. Project files only match names."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
import re
import stat
from typing import Any

from node.core.domain.code_starter import separate_roots, setup_path
from node.core.domain.requirement_plan import valid_function, valid_integer_range

from .errors import HostError


@dataclass(frozen=True)
class CodeAdapter:
    engine: str
    label: str
    marker: str
    write: str
    tests: str
    suffix: str
    report: str
    executable: Path
    registry: Path
    example_function: str | None = None
    integer_range: tuple[int, int] | None = None

    def check_files(self) -> tuple[Path, Path]:
        for path in (self.registry, self.executable):
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022
                    or info.st_uid not in {0, os.getuid()} or info.st_nlink != 1):
                raise ValueError("expected private, trusted adapter files")
        if not os.access(self.executable, os.X_OK):
            raise ValueError("adapter is not executable")
        return self.registry, self.executable


def _object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(items)) != len(items):
        raise ValueError("duplicate adapter field")
    return dict(items)


def load_code_adapters(config: str | os.PathLike[str] | None) -> tuple[CodeAdapter, ...]:
    if config is None:
        return ()
    try:
        registry = Path(config).expanduser()
        if registry.is_symlink():
            raise ValueError("registry cannot be a symlink")
        registry = registry.resolve(strict=True)
        if not registry.is_file() or registry.stat().st_size > 32768:
            raise ValueError("invalid registry file")
        rows = json.loads(registry.read_text(encoding="utf-8"), object_pairs_hook=_object)
        if not isinstance(rows, list) or not 1 <= len(rows) <= 8:
            raise ValueError("expected an array of one to eight adapters")
        result = {}
        for row in rows:
            if not isinstance(row, dict) or set(row) - {"exampleFunction", "exampleIntegerRange"} != {
                "id", "label", "marker", "sourceDir", "testDir", "testSuffix", "report", "executable",
            } or not all(isinstance(v, str) for k, v in row.items() if k != "exampleIntegerRange"):
                raise ValueError("invalid adapter fields")
            if "exampleIntegerRange" in row and not (
                "exampleFunction" in row and valid_integer_range(row["exampleIntegerRange"])
            ):
                raise ValueError("invalid example limits")
            token, label, suffix = row["id"], row["label"], row["testSuffix"]
            executable = Path(row["executable"])
            if (not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", token) or token in result
                    or not 1 <= len(label) <= 64 or not label.isprintable() or label != label.strip()
                    or ("exampleFunction" in row and not valid_function(row["exampleFunction"]))
                    or not setup_path(row["marker"], directory=False)
                    or not separate_roots(row["sourceDir"], row["testDir"])
                    or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,48}", suffix)
                    or row["report"] not in ("junit", "json") or not executable.is_absolute()
                    or executable.is_symlink() or "{report}" in str(executable)):
                raise ValueError("invalid adapter definition")
            adapter = CodeAdapter("local-" + token, label, row["marker"], row["sourceDir"],
                                  row["testDir"], suffix, row["report"], executable.resolve(strict=True), registry,
                                  row.get("exampleFunction"),
                                  tuple(row["exampleIntegerRange"]) if "exampleIntegerRange" in row else None)
            adapter.check_files()
            result[token] = adapter
        return tuple(result.values())
    except (ValueError, TypeError, OSError, RuntimeError, RecursionError) as error:
        raise HostError("INVALID_CODE_ADAPTERS", "Check the local adapter registry, paths and permissions.") from error
