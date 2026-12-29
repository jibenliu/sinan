"""Local handoff to the independent verifier. Only opaque ids cross this boundary."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path


def enqueue_attempt(
    root: Path, *, run_id: str, attempt_id: str, artifact_ref: str,
) -> None:
    message = {"runId": run_id, "attemptId": attempt_id, "artifactRef": artifact_ref}
    if not all(
        isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value)
        for value in message.values()
    ):
        raise ValueError("invalid verification queue identifier")
    queue = root / ".acceptance-queue"
    queue.mkdir(mode=0o700, exist_ok=True)
    if queue.is_symlink() or not queue.is_dir():
        raise ValueError("invalid verification queue")
    target = queue / f"{attempt_id}.json"
    # The worker only scans *.json. A crash during write cannot expose a
    # partial message, and a retry publishes the same id at the same path.
    with tempfile.NamedTemporaryFile(dir=queue, mode="w", delete=False) as output:
        staging = Path(output.name)
        try:
            json.dump(message, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
            os.replace(staging, target)
        finally:
            staging.unlink(missing_ok=True)
