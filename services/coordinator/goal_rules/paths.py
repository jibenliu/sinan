"""Extract bounded paths, categories and list items."""

from __future__ import annotations

import re

from .common import MAX_PATH_CHARS
from .patterns import (
    _BROAD_ITEM_CUES,
    _BROAD_OBJECT_RE,
    _CATEGORY_PATTERNS,
    _PATH_BROAD_RE,
    _PATH_TOKEN_RE,
    _QUOTED_PATH_RE,
)
from .state import Compilation
from .text import _clean_label


def extract_paths(
    state: Compilation,
    text: str,
    offset: int,
) -> list[tuple[str, int, int, str]]:
    """Return (normalized_path, start, end, raw) for path-like tokens."""
    found: list[tuple[str, int, int, str]] = []
    covered: list[tuple[int, int]] = []
    for match in _QUOTED_PATH_RE.finditer(text):
        content = next(
            group for group in match.groups() if group is not None
        )
        inner_start = match.start()
        for group_index, group in enumerate(match.groups(), start=1):
            if group is not None:
                inner_start = match.start(group_index)
                break
        raw = content.strip()
        candidate = raw
        if candidate.lower().startswith("path:"):
            candidate = candidate[5:]
        candidate = candidate.strip()
        if not candidate:
            continue
        if looks_like_path(candidate) or _BROAD_OBJECT_RE.match(candidate):
            normalized = normalize_path(candidate)
            if normalized is None:
                continue
            found.append(
                (
                    normalized,
                    offset + inner_start,
                    offset + inner_start + len(content),
                    raw,
                )
            )
            covered.append(
                (match.start(), match.end())
            )
    for match in _PATH_TOKEN_RE.finditer(text):
        if any(
            start <= match.start() < end
            for start, end in covered
        ):
            continue
        raw = match.group(0)
        normalized = normalize_path(raw)
        if normalized is None:
            continue
        candidate = raw.strip()
        if not looks_like_path(candidate) and not _PATH_BROAD_RE.match(candidate):
            continue
        found.append(
            (
                normalized,
                offset + match.start(),
                offset + match.end(),
                raw,
            )
        )
        covered.append((match.start(), match.end()))
    # Deduplicate by normalized path, preserving first span.
    unique: dict[str, tuple[str, int, int, str]] = {}
    for item in found:
        unique.setdefault(item[0], item)
    return list(unique.values())


def looks_like_path(token: str) -> bool:
    candidate = token.strip().strip("`\"'“”「」『』")
    if not candidate:
        return False
    if _PATH_BROAD_RE.match(candidate):
        return True
    if candidate.lower().startswith("path:"):
        candidate = candidate[5:]
    if _PATH_BROAD_RE.match(candidate):
        return True
    if "/" in candidate or "\\" in candidate:
        return True
    if re.search(r"\.[A-Za-z0-9]{1,8}$", candidate):
        return True
    return candidate in {
        "README",
        "README.md",
        "Makefile",
        "Dockerfile",
        "LICENSE",
    }


def normalize_path(token: str) -> str | None:
    candidate = token.strip().strip("`\"'“”「」『』")
    if candidate.lower().startswith("path:"):
        candidate = candidate[5:].strip()
    candidate = candidate.replace("\\", "/")
    candidate = candidate.rstrip(".,;:")
    while candidate.startswith("./"):
        candidate = candidate[2:]
    candidate = candidate.strip()
    if not candidate:
        return None
    if len(candidate) > MAX_PATH_CHARS:
        return None
    return candidate


def is_broad_path(path: str) -> bool:
    if _PATH_BROAD_RE.match(path):
        return True
    segments = [part for part in path.split("/") if part]
    if not segments:
        return True
    if all(re.fullmatch(r"\*+", part) for part in segments):
        return True
    return False


def is_unsafe_path(path: str) -> bool:
    if path.startswith("/") or path.startswith("~"):
        return True
    if re.match(r"^[A-Za-z]:/", path):
        return True
    parts = path.split("/")
    return any(part == ".." for part in parts)


def is_broad_object(label: str) -> bool:
    cleaned = _clean_label(label)
    if not cleaned:
        return False
    if _BROAD_OBJECT_RE.match(cleaned):
        return True
    lowered = cleaned.lower()
    return any(cue in lowered for cue in _BROAD_ITEM_CUES)


def extract_categories(
    state: Compilation,
    text: str,
    offset: int,
    path_spans: list[tuple[int, int]],
) -> list[tuple[str, int, int, str]]:
    found: list[tuple[str, int, int, str]] = []
    for name, pattern, object_ref in _CATEGORY_PATTERNS:
        for match in pattern.finditer(text):
            if any(
                start <= match.start() < end or match.start() <= start < match.end()
                for start, end in path_spans
            ):
                continue
            matched = match.group(0)
            if "查询回填" in matched or "writeback" in matched.lower():
                continue
            found.append(
                (
                    object_ref,
                    offset + match.start(),
                    offset + match.end(),
                    matched,
                )
            )
    found.sort(key=lambda item: (item[1], item[0]))
    unique: dict[str, tuple[str, int, int, str]] = {}
    for item in found:
        unique.setdefault(item[0], item)
    return list(unique.values())


def split_items(
    state: Compilation,
    text: str,
    offset: int,
) -> list[tuple[str, int, int]]:
    items: list[tuple[str, int, int]] = []
    regex = re.compile(
        r"[、,，;；]|以及|和|与|及|\band\b|\bor\b",
        re.IGNORECASE,
    )
    position = 0
    for match in regex.finditer(text):
        chunk = text[position : match.start()]
        raw_start = position
        raw_end = match.start()
        cleaned = chunk.strip()
        if cleaned:
            leading = len(chunk) - len(chunk.lstrip())
            start = offset + raw_start + leading
            items.append((cleaned, start, start + len(cleaned)))
        position = match.end()
    tail = text[position:]
    cleaned = tail.strip()
    if cleaned:
        leading = len(tail) - len(tail.lstrip())
        start = offset + position + leading
        items.append((cleaned, start, start + len(cleaned)))
    return items
