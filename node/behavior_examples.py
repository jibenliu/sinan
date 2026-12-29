"""Bounded file exchange for explicit, single-argument behavior examples."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat

from node.core.domain.example_values import (
    MAX_FILE_BYTES, encode_json, same_value, validate_examples, validate_value,
)


_INPUT = "example-input.json"
_OUTPUT = "example-output.json"


def _inputs(examples: list[dict]) -> bytes:
    validate_examples(examples)
    return encode_json({"examples": [
        {"id": i, "input": row["input"]} for i, row in enumerate(examples, 1)
    ]})


@contextmanager
def _directory(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("unsafe example directory")
        yield fd
    finally:
        os.close(fd)


def prepare_examples(run_root: Path, examples: list[dict]) -> dict[str, str]:
    """Exclusively create the input in this run's private temporary directory."""
    data = _inputs(examples)
    try:
        run_root = run_root.absolute()
        run_root.mkdir(mode=0o700, exist_ok=True)
        with _directory(run_root) as parent:
            try:
                os.stat(_OUTPUT, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ValueError("stale example output")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            with os.fdopen(os.open(_INPUT, flags, 0o600, dir_fd=parent), "wb") as stream:
                stream.write(data)
    except (OSError, ValueError):
        raise ValueError("cannot prepare example exchange") from None
    return {"SINAN_EXAMPLE_INPUT": str(run_root / _INPUT), "SINAN_EXAMPLE_OUTPUT": str(run_root / _OUTPUT)}


def _read(parent: int, name: str) -> bytes:
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_FILE_BYTES:
        raise ValueError("invalid example file")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=parent), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(info, opened) or opened.st_nlink != 1:
            raise ValueError("replaced example file")
        data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) != info.st_size or os.fstat(stream.fileno()).st_mtime_ns != info.st_mtime_ns:
            raise ValueError("changed example file")
        return data


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def read_observations(run_root: Path, examples: list[dict]) -> list[bool]:
    """Only return matches for a complete, ordered report bound to our inputs."""
    data = _inputs(examples)
    try:
        with _directory(run_root) as parent:
            if _read(parent, _INPUT) != data:
                raise ValueError("changed example inputs")
            raw = _read(parent, _OUTPUT)
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (OSError, ValueError, RecursionError):
        raise ValueError("invalid or missing example observations") from None
    if type(document) is not dict or document.keys() != {"observations"}:
        raise ValueError("invalid observation fields")
    rows = document["observations"]
    if type(rows) is not list or len(rows) != len(examples):
        raise ValueError("incomplete example observations")
    result = []
    for i, row in enumerate(rows, 1):
        if (type(row) is not dict or row.keys() != {"id", "actual"}
                or type(row["id"]) is not int or row["id"] != i):
            raise ValueError("invalid example observation")
        validate_value(row["actual"])
        result.append(same_value(row["actual"], examples[i - 1]["expected"]))
    return result
