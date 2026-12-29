"""Split requirement text while preserving quotes and source offsets."""

from __future__ import annotations

import re

from .common import MAX_QUOTE_CHARS, _Segment
from .patterns import _CITATION_QUOTE_RE, _QUESTION_RE


def _split_segments(text: str) -> list[_Segment]:
    segments: list[_Segment] = []
    pattern = re.compile(r"([。；;！!？?\n]+)")
    position = 0
    for match in pattern.finditer(text):
        chunk = text[position : match.start()]
        separator = match.group(1)
        raw_start = position
        raw_end = match.start()
        stripped = chunk.strip()
        if stripped:
            leading = len(chunk) - len(chunk.lstrip())
            start = raw_start + leading
            end = start + len(stripped)
            question = (
                "?" in separator
                or "？" in separator
                or bool(_QUESTION_RE.search(stripped))
            )
            segments.append(
                _Segment(
                    text=stripped,
                    start=start,
                    end=end,
                    question=question,
                )
            )
        position = match.end()
    tail = text[position:]
    if tail.strip():
        stripped = tail.strip()
        leading = len(tail) - len(tail.lstrip())
        start = position + leading
        end = start + len(stripped)
        segments.append(
            _Segment(
                text=stripped,
                start=start,
                end=end,
                question=bool(_QUESTION_RE.search(stripped)),
            )
        )
    return segments


def _citation_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for match in _CITATION_QUOTE_RE.finditer(text):
        spans.append((match.start(), match.end()))
    return spans


def _inside_spans(position: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= position < end for start, end in spans)


def _quote_span(
    requirement: str,
    start: int,
    end: int,
    *,
    limit: int = MAX_QUOTE_CHARS,
) -> tuple[str, int, int]:
    start = max(0, min(start, len(requirement)))
    end = max(start, min(end, len(requirement)))
    if end - start > limit:
        end = start + limit
    return requirement[start:end], start, end


def _clean_label(value: str) -> str:
    cleaned = value.strip().strip("`\"'“”「」『』")
    cleaned = re.sub(r"^(?:the|a|an|to|of|for|in|on|at|under|with)\s+", "", cleaned, flags=re.I)
    cleaned = re.sub(r"^(?:修改|改动|写入|写|删除|创建|开发|编辑|调整|更新)+", "", cleaned)
    cleaned = cleaned.strip("，,、;；。:：()（）[]【】 ")
    return cleaned
