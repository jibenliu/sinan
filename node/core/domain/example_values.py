"""Portable JSON value rules shared by admission and the local verifier."""
from __future__ import annotations

import json
import math
import re
from typing import Any

_MAX_EXAMPLES_BYTES = 32 * 1024
MAX_FILE_BYTES = 64 * 1024
_INVALID_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")


def encode_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def validate_value(value: Any, depth: int = 0) -> int:
    """Bound the expanded size while walking even shared or cyclic containers."""
    kind = type(value)
    if kind in (list, dict):
        if depth >= 4 or len(value) > 32:
            raise ValueError("oversized example container")
        size = 2 + max(0, len(value) - 1)
        for item in value:
            if kind is dict:
                if type(item) is not str:
                    raise ValueError("invalid example key")
                size += validate_value(item, depth + 1) + 1
                item = value[item]
            size += validate_value(item, depth + 1)
            if size > MAX_FILE_BYTES:
                raise ValueError("oversized example value")
        return size
    if (value is None or kind is bool
            or kind is int and abs(value) <= 2**53 - 1
            or kind is float and math.isfinite(value)
            or kind is str and len(value) <= 512 and not _INVALID_TEXT.search(value)):
        return len(encode_json(value))
    raise ValueError("invalid example value")


def same_value(left: Any, right: Any) -> bool:
    # Python's ordinary container equality treats True, 1 and 1.0 as equal.
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(same_value(left[k], right[k]) for k in left)
    if type(left) is list:
        return len(left) == len(right) and all(same_value(a, b) for a, b in zip(left, right))
    return left == right


def validate_examples(examples: Any) -> None:
    if type(examples) is not list or not 1 <= len(examples) <= 16:
        raise ValueError("expected one to sixteen examples")
    seen = []
    for row in examples:
        if type(row) is not dict or row.keys() != {"input", "expected"}:
            raise ValueError("invalid example fields")
        validate_value(row["input"])
        validate_value(row["expected"])
        if any(same_value(previous, row["input"]) for previous in seen):
            raise ValueError("duplicate example input")
        seen.append(row["input"])
    if len(encode_json(examples)) > _MAX_EXAMPLES_BYTES:
        raise ValueError("oversized examples")
