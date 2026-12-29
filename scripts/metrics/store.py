"""Sidecar SQLite storage, upsert and collection loop for metrics_collect.

The sidecar database is operator-side: it is created mode 0600 with the
``metric_samples`` table keyed by ``(project, bucket_start)`` and is never the
coordinator DB. ``run_collect`` fetches/validates the overview, builds the
whitelisted metrics, upserts one row per UTC bucket and emits bounded
JSON/human summaries.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from scripts import pilot_check
from .build import build_metrics, fetch_overview
from .common import (
    COLLECT_SCHEMA,
    DEFAULT_INTERVAL_SECONDS,
    EXIT_ERROR,
    EXIT_OK,
    TABLE,
    _canonical_json,
    _emit_error,
    _iso_utc,
    _utc_now,
    bucket_start_for,
    metrics_digest,
)


# ---------------------------------------------------------------------------
# Sidecar SQLite


def _ensure_private_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(
        str(path),
        os.O_CREAT | os.O_RDWR,
        0o600,
    )
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def _connect_write(path: Path) -> sqlite3.Connection:
    _ensure_private_file(path)
    connection = sqlite3.connect(str(path), timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            project TEXT NOT NULL,
            bucket_start TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            generated_at TEXT NOT NULL,
            metrics_json TEXT NOT NULL,
            digest TEXT NOT NULL,
            PRIMARY KEY (project, bucket_start)
        )
        """
    )
    connection.commit()
    os.chmod(path, 0o600)
    return connection


def _connect_read(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection
    except (OSError, sqlite3.Error) as error:
        raise RuntimeError("sidecar database is unreadable") from error


def _has_samples_table(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (TABLE,),
    ).fetchone()
    return row is not None


def upsert_sample(
    connection: sqlite3.Connection,
    *,
    project: str,
    bucket_start: str,
    captured_at: str,
    generated_at: str,
    metrics: Mapping[str, Any],
    digest: str,
) -> None:
    """Idempotent one-row-per-(project,bucket) upsert; overwrite same bucket."""
    connection.execute(
        f"""
        INSERT INTO {TABLE}
            (project, bucket_start, captured_at, generated_at,
             metrics_json, digest)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(project, bucket_start) DO UPDATE SET
            captured_at = excluded.captured_at,
            generated_at = excluded.generated_at,
            metrics_json = excluded.metrics_json,
            digest = excluded.digest
        """,
        (
            project,
            bucket_start,
            captured_at,
            generated_at,
            _canonical_json(metrics),
            digest,
        ),
    )
    connection.commit()


# ---------------------------------------------------------------------------
# Collection


def _collect_one(
    args: argparse.Namespace,
    options: "pilot_check.Options",
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    moment = now or _utc_now()
    captured_at = _iso_utc(moment)
    bucket_start, _epoch = bucket_start_for(
        moment, args.bucket_seconds
    )
    data, error = fetch_overview(options)
    if error is not None or data is None:
        return None, error or "overview fetch failed"
    metrics = build_metrics(data)
    digest = metrics_digest(metrics)
    generated_at = data["generatedAt"]
    summary: dict[str, Any] = {
        "schema": COLLECT_SCHEMA,
        "project": options.project,
        "bucketSeconds": args.bucket_seconds,
        "bucketStart": bucket_start,
        "capturedAt": captured_at,
        "generatedAt": generated_at,
        "digest": digest,
        "dryRun": bool(args.dry_run),
        "written": False,
        "metrics": metrics,
    }
    if args.dry_run:
        return summary, None
    out = Path(args.out)
    try:
        connection = _connect_write(out)
        try:
            upsert_sample(
                connection,
                project=options.project,
                bucket_start=bucket_start,
                captured_at=captured_at,
                generated_at=generated_at,
                metrics=metrics,
                digest=digest,
            )
        finally:
            connection.close()
        os.chmod(out, 0o600)
    except (OSError, sqlite3.Error):
        return None, "sidecar database could not be written"
    summary["written"] = True
    return summary, None


def _human_collect(summary: Mapping[str, Any]) -> str:
    metrics = summary.get("metrics") or {}
    tasks = metrics.get("tasks") or {}
    approvals = metrics.get("approvals") or {}
    queue = metrics.get("queue") or {}
    nodes = metrics.get("nodes") or {}
    return (
        f"metrics snapshot: project={summary['project']} "
        f"bucket={summary['bucketStart']} "
        f"capturedAt={summary['capturedAt']} "
        f"generatedAt={summary['generatedAt']} "
        f"digest={summary['digest']} "
        f"dryRun={'yes' if summary.get('dryRun') else 'no'} "
        f"written={'yes' if summary.get('written') else 'no'} "
        f"tasksTotal={tasks.get('total')} "
        f"approvalsPending={approvals.get('pending')} "
        f"queue={queue.get('length')}/{queue.get('limit')} "
        f"nodes={nodes.get('online')}/{nodes.get('total')}"
    )


def _emit_collect(
    summary: Mapping[str, Any], *, json_output: bool, out: Any
) -> None:
    if json_output:
        out.write(
            json.dumps(summary, ensure_ascii=False, sort_keys=True) + "\n"
        )
    else:
        out.write(_human_collect(summary) + "\n")


def run_collect(
    args: argparse.Namespace,
    options: "pilot_check.Options",
    *,
    stdout: Any,
    stderr: Any,
) -> int:
    cycles = 1
    if args.loop:
        if args.max_cycles is not None:
            cycles = args.max_cycles
        else:
            cycles = 0  # unbounded
    cycle = 0
    try:
        while True:
            summary, error = _collect_one(args, options)
            if error is not None or summary is None:
                _emit_error(
                    error or "collection failed",
                    code="COLLECT_FAILED",
                    json_output=args.json,
                    stdout=stdout,
                    stderr=stderr,
                )
                return EXIT_ERROR
            _emit_collect(
                summary, json_output=args.json, out=stdout
            )
            cycle += 1
            if not args.loop or (cycles and cycle >= cycles):
                return EXIT_OK
            time.sleep(
                args.interval_seconds
                if args.interval_seconds is not None
                else DEFAULT_INTERVAL_SECONDS
            )
    except KeyboardInterrupt:
        _emit_error(
            "interrupted",
            code="INTERRUPTED",
            json_output=args.json,
            stdout=stdout,
            stderr=stderr,
        )
        return 130
