"""Read-only project exploration for acceptance preview.

Instantiate once per locally authorized project snapshot. Rebuild on a version,
capability or access change. No request can choose a root, path or tool.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock
from typing import Any, Mapping, Sequence

from ._facts import Fact, extract
from ._reader import BUDGET_GAP, READ_GAP, ExplorationLimits, Reader

__all__ = ["ExplorationLimits", "ProjectExplorer"]

_PURPOSE = {
    "directory": "定位项目结构",
    "document": "核对项目约定",
    "test": "查找可复用测试",
    "interface": "核对接口入口",
    "failure": "定位既有失败",
}
_ALIASES = {
    "export": ("导出", "下载", "download"),
    "page": ("分页", "翻页", "本页", "当前页", "每页", "pagination"),
    "order": ("订单", "orders"),
    "filter": ("过滤", "筛选", "filtered"),
}
_MAX_REPORT = 60 * 1024


def _terms(value: str) -> set[str]:
    value = value.lower()
    terms = set(re.findall(r"[a-z]{3,}", value))
    terms.update(re.findall(r"(?=([\u4e00-\u9fff]{2}))", value))
    terms.update(key for key, aliases in _ALIASES.items() if any(a in value for a in aliases))
    return terms


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class _Entry:
    fact: Fact
    source: dict[str, Any]
    terms: set[str]


class ProjectExplorer:
    """Build a small local index and answer D1 intents only from that index."""

    def __init__(
        self, *, root: str | os.PathLike[str], project_id: str, version: str,
        allowed_paths: Sequence[str] = (), capabilities: Sequence[str] = (),
        limits: ExplorationLimits = ExplorationLimits(),
    ) -> None:
        if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,63}", project_id):
            raise ValueError("invalid exploration project")
        if not isinstance(version, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:@-]{0,127}", version):
            raise ValueError("invalid exploration version")
        if (not isinstance(capabilities, (list, tuple)) or len(capabilities) > 64
                or not all(isinstance(c, str) and len(c) <= 128
                           and re.fullmatch(r"[A-Za-z][A-Za-z0-9._:-]*@[1-9][0-9]*", c)
                           for c in capabilities)):
            raise ValueError("invalid exploration capabilities")
        self._project = project_id
        self._version = version
        self._capabilities = sorted(set(capabilities))
        self._limit = limits.max_facts
        self._entries: list[_Entry] = []
        self._gaps: set[str] = set()
        self._cache: OrderedDict[str, tuple[str, dict]] = OrderedDict()
        self._lock = Lock()
        Reader(limits, self._gaps, self._collect).scan(root, allowed_paths)
        self._available = any(e.fact.kind != "directory" for e in self._entries)
        if not self._available:
            self._gaps.add("授权范围内缺少可核对的项目事实。")
        if not self._capabilities:
            self._gaps.add("节点未声明可用的验证能力。")
        self._digest = "sha256:" + _digest([
            project_id, version, self._capabilities, sorted(self._gaps),
            [entry.source["ref"] for entry in self._entries],
        ])

    def _collect(self, path: str, data: bytes | None) -> None:
        digest = "sha256:" + hashlib.sha256(data).hexdigest() if data is not None else None
        seen = set()
        try:
            for fact in extract(path, data, self._project, self._version):
                if fact.text in seen:
                    continue
                if len(seen) >= 16 or len(self._entries) >= 512:
                    self._gaps.add(BUDGET_GAP)
                    break
                seen.add(fact.text)
                source: dict[str, Any] = {
                    "path": path, "kind": fact.kind, "version": self._version,
                    "purpose": _PURPOSE[fact.kind],
                }
                if digest:
                    source["digest"] = digest
                if fact.line is not None:
                    source["line"] = fact.line
                key = _digest([self._project, source, fact.text])
                source["ref"] = f"fact.{key}@1"
                self._entries.append(_Entry(fact, source, _terms(path + " " + fact.text)))
        except (ValueError, RecursionError):
            self._gaps.add(READ_GAP)

    def summary(self) -> dict[str, Any]:
        """The periodic heartbeat has no file names, snippets or requirements."""
        return {
            "projectId": self._project, "version": self._version,
            "available": self._available, "capabilities": list(self._capabilities),
            "digest": self._digest,
        }

    def explore(self, intent: Mapping[str, str]) -> dict[str, Any]:
        if (not isinstance(intent, Mapping)
                or set(intent) != {"projectId", "version", "contextRef", "requirement"}
                or intent["projectId"] != self._project or intent["version"] != self._version):
            raise ValueError("invalid project exploration intent")
        ref, requirement = intent["contextRef"], intent["requirement"]
        if (not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9][\w.:@-]{0,255}", ref, re.ASCII)
                or not isinstance(requirement, str) or len(requirement) > 2048 or not requirement.strip()):
            raise ValueError("invalid project exploration context")
        fingerprint = _digest(requirement)
        with self._lock:
            if ref in self._cache:
                if self._cache[ref][0] != fingerprint:
                    raise ValueError("exploration context reused for a different requirement")
                self._cache.move_to_end(ref)
            else:
                self._cache[ref] = (fingerprint, self._report(ref, _terms(requirement)))
                if len(self._cache) > 64:
                    self._cache.popitem(last=False)
            return deepcopy(self._cache[ref][1])

    def _report(self, ref: str, terms: set[str]) -> dict[str, Any]:
        gaps = set(self._gaps)
        ranked = sorted(self._entries, key=lambda e: len(e.terms & terms), reverse=True)
        matched = [e for e in ranked if e.fact.kind != "directory" and e.terms & terms]
        if not matched:
            gaps.add("尚未定位到直接对应需求的项目事实。")

        # Keep conflicts atomic. A truncated response must not make one value
        # look like the project's only convention.
        topics: dict[str, dict[str, _Entry]] = {}
        for entry in matched:
            if entry.fact.topic:
                topics.setdefault(entry.fact.topic, {}).setdefault(entry.fact.text, entry)
        groups = {k: list(v.values()) for k, v in topics.items() if len(v) > 1}
        candidates = [e for e in ranked if e.fact.topic not in groups and (
            e.terms & terms or e.fact.kind in {"test", "directory"}
        )]
        # Keep each group together when applying either limit.
        batches = list(groups.values()) + [[e] for e in candidates]
        if len(batches) > self._limit:
            gaps.add(BUDGET_GAP)
            del batches[self._limit:]
        summary = self.summary()
        while True:
            selected = [entry for batch in batches for entry in batch]
            result = {
                "projectId": self._project, "contextRef": ref, "version": self._version,
                "projectFacts": [
                    {"ref": e.source["ref"], "fact": e.fact.text} for e in selected
                ],
                "sources": [e.source for e in selected],
                "capabilities": list(self._capabilities),
                "conflicts": [
                    {"topic": batch[0].fact.topic, "refs": [e.source["ref"] for e in batch]}
                    for batch in batches if len(batch) > 1
                ],
                "gaps": sorted(gaps),
            }
            if len(selected) <= self._limit and len(json.dumps([summary, result])) <= _MAX_REPORT:
                return result
            gaps.add(BUDGET_GAP)
            if len(batches.pop()) > 1:
                gaps.add("预算不足，无法完整展示冲突依据。")
