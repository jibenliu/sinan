"""Bounded dependency hints between explicitly selected repository roots.

Only module indexes leave the scanner. A missing edge never removes a check.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

from .code_starter import separate_roots, setup_path

MAX_JOINT_MODULES = 4
_EXTENSIONS = {".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".py", ".go", ".java",
               ".kt", ".rs", ".rb", ".cs", ".php", ".swift", ".scala", ".dart"}
_REFERENCE = re.compile(r"""(?:\b(?:import|from|use|require|require_relative|using|include|export)\b|^\s*["'`])[^;\n]{0,384}""", re.M)
_MAX_BYTES = 256 * 1024


def _name(source: str) -> str:
    return source.rstrip("/").rsplit("/", 1)[0]


def _mentions(text: str, name: str) -> bool:
    # Match whole module segments, including dotted package paths.
    pattern = re.escape(name).replace("/", r"[/.]")
    return bool(re.search(r"(?<![a-z0-9_-])" + pattern + r"(?![a-z0-9_-])", text, re.I))


def _aliases(sources: list[str]) -> list[set[str]]:
    names = [_name(s).lower() for s in sources]
    short = [n.rsplit("/", 1)[-1] for n in names]
    return [{n, alias} if short.count(alias) == 1 and alias not in {"src", "lib", "app", "main"}
            else {n} if "/" in n else set() for n, alias in zip(names, short)]


def _signals(base: Path) -> str:
    snippets = []
    remaining = _MAX_BYTES
    for directory, folders, files in os.walk(base, followlinks=False):
        folders.sort()
        for filename in sorted(files):
            path = Path(directory, filename)
            if path.suffix.lower() not in _EXTENSIONS or path.is_symlink():
                continue
            try:
                if not path.is_file():
                    continue
                with path.open("rb") as stream:
                    chunk = stream.read(min(remaining, 32768))
            except OSError:
                continue
            snippets.extend(_REFERENCE.findall(chunk.decode("utf-8", "ignore")))
            remaining -= len(chunk)
            if not remaining:
                return "\n".join(snippets)
    return "\n".join(snippets)


def scan_dependencies(root: Path, sources: list[str]) -> list[list[int]]:
    """Scan a sealed snapshot, never import project code or execute a manifest."""
    aliases = _aliases(sources)
    graph = []
    for index, source in enumerate(sources):
        base = root / source
        if (not setup_path(source, directory=True) or base.is_symlink()
                or not base.resolve().is_relative_to(root.resolve())):
            raise ValueError("unsafe module directory")
        text = _signals(base)
        manifest = base.parent / "package.json"
        try:
            if not manifest.is_symlink() and manifest.is_file() and manifest.stat().st_size <= 65536:
                data = json.loads(manifest.read_bytes())
                if isinstance(data, dict):
                    for key in ("dependencies", "devDependencies", "peerDependencies"):
                        if isinstance(data.get(key), dict):
                            text += "\n" + "\n".join(data[key])
        except (OSError, ValueError, RecursionError):
            pass
        graph.append([i for i, names in enumerate(aliases)
                      if i != index and any(_mentions(text, n) for n in names)])
    return graph


def valid_graph(graph: Any, size: int) -> bool:
    return (isinstance(graph, list) and len(graph) == size
            and all(isinstance(edges, list) and len(edges) < size
                    and all(type(i) is int and 0 <= i < size and i != j for i in edges)
                    and len(set(edges)) == len(edges) for j, edges in enumerate(graph)))


def valid_modules(rows: Any) -> bool:
    if not isinstance(rows, list) or not 2 <= len(rows) <= MAX_JOINT_MODULES:
        return False
    paths = []
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"source", "tests", "caseCount", "dependsOn"}
                or type(row["caseCount"]) is not int or not 1 <= row["caseCount"] <= 512):
            return False
        for path in (row["source"], row["tests"]):
            if not setup_path(path, directory=True) or any(not separate_roots(path, p) for p in paths):
                return False
            paths.append(path)
    return valid_graph([row["dependsOn"] for row in rows], len(rows))


def impact_reasons(rows: list[dict], instruction: str) -> list[str]:
    """Reverse closure identifies consumers, including transitive dependencies."""
    aliases = _aliases([r["source"] for r in rows])
    affected = {0}
    while True:
        consumers = {i for i, row in enumerate(rows) if affected.intersection(row["dependsOn"])}
        if consumers <= affected:
            break
        affected |= consumers
    return ["primary" if i == 0 else
            "requested" if any(_mentions(instruction, n) for n in names) else
            "consumer" if i in affected else
            "dependency" if i in rows[0]["dependsOn"] else "precaution"
            for i, names in enumerate(aliases)]
