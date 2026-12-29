"""Read-only range/gap reports and sidecar retention for metrics_collect.

``build_range_report`` reads the sidecar through SQLite's read-only URI mode
and computes first/last snapshots, count deltas, missing UTC buckets and a
bounded wait-seconds trend. ``run_retention`` prunes old buckets only with
``--apply`` (dry-run by default) and never touches the coordinator DB.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from scripts import pilot_check
from .common import (
    EXIT_ERROR,
    EXIT_OK,
    MAX_EXPECTED_BUCKETS,
    MAX_MISSING_BUCKETS_LISTED,
    MAX_RANGE_SECONDS,
    MAX_WAIT_TREND_ROWS,
    RANGE_SCHEMA,
    RETENTION_SCHEMA,
    TABLE,
    _COUNT_FIXED_PATHS,
    _COUNT_MAP_PATHS,
    _emit_error,
    _iso_utc,
    _utc_now,
    _wait_stat,
)
from .store import (
    _connect_read,
    _connect_write,
    _has_samples_table,
)


# ---------------------------------------------------------------------------
# Range report


def _parse_duration(raw: str) -> timedelta:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd])\s*", raw or "")
    if match is None:
        raise ValueError(
            "range must look like 30m, 24h or 7d (s/m/h/d suffix)"
        )
    amount = float(match.group(1))
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("range must be positive")
    factor = {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
    return timedelta(seconds=amount * factor)


def _count_entries(metrics: Mapping[str, Any]) -> dict[str, int]:
    result: dict[str, int] = {}
    for path in _COUNT_FIXED_PATHS:
        value: Any = metrics
        for part in path:
            if not isinstance(value, Mapping) or part not in value:
                value = None
                break
            value = value[part]
        if isinstance(value, int) and not isinstance(value, bool):
            result[".".join(path)] = value
    for path in _COUNT_MAP_PATHS:
        value = metrics
        for part in path:
            if not isinstance(value, Mapping) or part not in value:
                value = None
                break
            value = value[part]
        if isinstance(value, Mapping):
            for key, item in value.items():
                if (
                    isinstance(key, str)
                    and isinstance(item, int)
                    and not isinstance(item, bool)
                ):
                    result[".".join((*path, key))] = item
    return result


def _row_view(row: sqlite3.Row) -> dict[str, Any]:
    try:
        metrics = json.loads(row["metrics_json"])
    except (TypeError, ValueError):
        raise RuntimeError("sidecar metrics_json is corrupt") from None
    if not isinstance(metrics, dict):
        raise RuntimeError("sidecar metrics_json is corrupt")
    return {
        "bucketStart": row["bucket_start"],
        "capturedAt": row["captured_at"],
        "generatedAt": row["generated_at"],
        "digest": row["digest"],
        "metrics": metrics,
    }


def build_range_report(
    *,
    out_path: Path,
    project: str,
    bucket_seconds: int,
    since: datetime,
    until: datetime,
    now: datetime | None = None,
) -> dict[str, Any]:
    if since > until:
        raise ValueError("since must not be after until")
    duration = (until - since).total_seconds()
    if duration > MAX_RANGE_SECONDS:
        raise ValueError(
            f"range is too large (max {MAX_RANGE_SECONDS // 86400} days)"
        )
    first_epoch = int(since.timestamp()) // bucket_seconds * bucket_seconds
    last_epoch = int(until.timestamp()) // bucket_seconds * bucket_seconds
    if last_epoch < first_epoch:
        last_epoch = first_epoch
    expected_count = (last_epoch - first_epoch) // bucket_seconds + 1
    if expected_count > MAX_EXPECTED_BUCKETS:
        raise ValueError(
            f"range produces too many expected buckets (max {MAX_EXPECTED_BUCKETS})"
        )
    expected_epochs = list(
        range(first_epoch, last_epoch + 1, bucket_seconds)
    )
    expected = [
        datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        for epoch in expected_epochs
    ]
    report: dict[str, Any] = {
        "schema": RANGE_SCHEMA,
        "project": project,
        "bucketSeconds": bucket_seconds,
        "since": _iso_utc(since),
        "until": _iso_utc(until),
        "databasePresent": out_path.exists(),
        "samples": 0,
        "expectedBucketCount": len(expected),
        "presentBucketCount": 0,
        "missingBucketCount": len(expected),
        "missingBuckets": expected[:MAX_MISSING_BUCKETS_LISTED],
        "missingBucketsTruncated": len(expected) > MAX_MISSING_BUCKETS_LISTED,
        "first": None,
        "last": None,
        "countsDelta": {},
        "waitSeconds": {
            "first": None,
            "last": None,
            "sampleCountDelta": None,
            "trend": [],
            "trendTruncated": False,
        },
    }
    if not out_path.exists():
        return report
    try:
        connection = _connect_read(out_path)
    except RuntimeError:
        raise
    if connection is None:
        return report
    try:
        if not _has_samples_table(connection):
            raise RuntimeError(
                "sidecar database has no metric_samples table"
            )
        rows = connection.execute(
            f"""
            SELECT bucket_start, captured_at, generated_at,
                   metrics_json, digest
            FROM {TABLE}
            WHERE project = ? AND bucket_start >= ? AND bucket_start <= ?
            ORDER BY bucket_start ASC
            """,
            (
                project,
                expected[0] if expected else _iso_utc(since),
                expected[-1] if expected else _iso_utc(until),
            ),
        ).fetchall()
    except sqlite3.Error as error:
        raise RuntimeError("sidecar database could not be read") from error
    finally:
        connection.close()
    views = [_row_view(row) for row in rows]
    present = {view["bucketStart"] for view in views}
    present_expected = [bucket for bucket in expected if bucket in present]
    missing = [bucket for bucket in expected if bucket not in present]
    report["samples"] = len(views)
    report["presentBucketCount"] = len(present_expected)
    report["missingBucketCount"] = len(missing)
    report["missingBuckets"] = missing[:MAX_MISSING_BUCKETS_LISTED]
    report["missingBucketsTruncated"] = (
        len(missing) > MAX_MISSING_BUCKETS_LISTED
    )
    if views:
        first = views[0]
        last = views[-1]
        report["first"] = first
        report["last"] = last
        first_counts = _count_entries(first["metrics"])
        last_counts = _count_entries(last["metrics"])
        counts_delta: dict[str, dict[str, int]] = {}
        for key in sorted(set(first_counts) | set(last_counts)):
            before = first_counts.get(key)
            after = last_counts.get(key)
            if before is None or after is None:
                continue
            counts_delta[key] = {
                "first": before,
                "last": after,
                "delta": after - before,
            }
        report["countsDelta"] = counts_delta
        first_wait = _wait_stat(
            ((first["metrics"].get("approvals") or {}).get("waitSeconds"))
        )
        last_wait = _wait_stat(
            ((last["metrics"].get("approvals") or {}).get("waitSeconds"))
        )
        trend = []
        for view in views:
            wait = _wait_stat(
                ((view["metrics"].get("approvals") or {}).get("waitSeconds"))
            )
            trend.append(
                {"bucketStart": view["bucketStart"], **wait}
            )
        report["waitSeconds"] = {
            "first": first_wait,
            "last": last_wait,
            "sampleCountDelta": (
                last_wait["sampleCount"] - first_wait["sampleCount"]
            ),
            "trend": trend[:MAX_WAIT_TREND_ROWS],
            "trendTruncated": len(trend) > MAX_WAIT_TREND_ROWS,
        }
    return report


def _human_range(report: Mapping[str, Any]) -> str:
    lines = [
        f"metrics range: project={report['project']} "
        f"since={report['since']} until={report['until']} "
        f"bucketSeconds={report['bucketSeconds']}",
        f"  samples={report['samples']} "
        f"expectedBuckets={report['expectedBucketCount']} "
        f"presentBuckets={report['presentBucketCount']} "
        f"missingBuckets={report['missingBucketCount']}",
    ]
    if report.get("missingBuckets"):
        shown = ", ".join(report["missingBuckets"])
        lines.append(f"  missing: {shown}")
    first = report.get("first")
    last = report.get("last")
    if first is None or last is None:
        lines.append("  first/last: none (no samples in range)")
        return "\n".join(lines)
    lines.append(
        f"  first: bucket={first['bucketStart']} "
        f"capturedAt={first['capturedAt']} digest={first['digest']}"
    )
    lines.append(
        f"  last: bucket={last['bucketStart']} "
        f"capturedAt={last['capturedAt']} digest={last['digest']}"
    )
    counts = report.get("countsDelta") or {}
    if counts:
        parts = []
        for key in (
            "tasks.total",
            "approvals.total",
            "approvals.decisions.total",
            "audit.outboxEvents",
        ):
            item = counts.get(key)
            if item:
                parts.append(
                    f"{key}={item['first']}->{item['last']} "
                    f"(delta {item['delta']:+d})"
                )
        if parts:
            lines.append("  countsDelta: " + "; ".join(parts))
    waits = report.get("waitSeconds") or {}
    if waits.get("first") and waits.get("last"):
        lines.append(
            "  waitSeconds: "
            f"first={waits['first']} last={waits['last']} "
            f"sampleCountDelta={waits.get('sampleCountDelta')}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Retention


def run_retention(
    args: argparse.Namespace,
    options: "pilot_check.Options",
    *,
    stdout: Any,
    stderr: Any,
) -> int:
    out = Path(args.out)
    now = _utc_now()
    cutoff = now - timedelta(days=args.retention_days)
    cutoff_iso = _iso_utc(cutoff)
    apply = bool(args.apply)
    summary: dict[str, Any] = {
        "schema": RETENTION_SCHEMA,
        "project": options.project,
        "retentionDays": args.retention_days,
        "cutoff": cutoff_iso,
        "dryRun": not apply,
        "databasePresent": out.exists(),
        "candidateCount": 0,
        "deletedCount": 0,
        "vacuumed": False,
        "oldestCandidateBucket": None,
        "newestCandidateBucket": None,
    }
    if out.exists():
        try:
            if not apply:
                connection = _connect_read(out)
                if connection is None:  # pragma: no cover - exists checked
                    raise RuntimeError("sidecar database is unreadable")
                try:
                    if not _has_samples_table(connection):
                        raise RuntimeError(
                            "sidecar database has no metric_samples table"
                        )
                    rows = connection.execute(
                        f"""
                        SELECT bucket_start FROM {TABLE}
                        WHERE project = ? AND bucket_start < ?
                        ORDER BY bucket_start ASC
                        """,
                        (options.project, cutoff_iso),
                    ).fetchall()
                finally:
                    connection.close()
                buckets = [row["bucket_start"] for row in rows]
                summary["candidateCount"] = len(buckets)
                if buckets:
                    summary["oldestCandidateBucket"] = buckets[0]
                    summary["newestCandidateBucket"] = buckets[-1]
            else:
                connection = _connect_write(out)
                try:
                    if not _has_samples_table(connection):
                        raise RuntimeError(
                            "sidecar database has no metric_samples table"
                        )
                    rows = connection.execute(
                        f"""
                        SELECT bucket_start FROM {TABLE}
                        WHERE project = ? AND bucket_start < ?
                        ORDER BY bucket_start ASC
                        """,
                        (options.project, cutoff_iso),
                    ).fetchall()
                    buckets = [row["bucket_start"] for row in rows]
                    summary["candidateCount"] = len(buckets)
                    if buckets:
                        summary["oldestCandidateBucket"] = buckets[0]
                        summary["newestCandidateBucket"] = buckets[-1]
                    cursor = connection.execute(
                        f"DELETE FROM {TABLE} "
                        "WHERE project = ? AND bucket_start < ?",
                        (options.project, cutoff_iso),
                    )
                    summary["deletedCount"] = int(cursor.rowcount or 0)
                    connection.commit()
                    if args.vacuum:
                        connection.execute("VACUUM")
                        summary["vacuumed"] = True
                finally:
                    connection.close()
                os.chmod(out, 0o600)
        except (OSError, sqlite3.Error):
            _emit_error(
                "sidecar database could not be processed",
                code="RETENTION_FAILED",
                json_output=args.json,
                stdout=stdout,
                stderr=stderr,
            )
            return EXIT_ERROR
        except RuntimeError as error:
            _emit_error(
                str(error),
                code="RETENTION_FAILED",
                json_output=args.json,
                stdout=stdout,
                stderr=stderr,
            )
            return EXIT_ERROR
    if args.json:
        stdout.write(
            json.dumps(summary, ensure_ascii=False, sort_keys=True) + "\n"
        )
    else:
        stdout.write(
            f"metrics retention: project={summary['project']} "
            f"retentionDays={summary['retentionDays']} "
            f"cutoff={summary['cutoff']} "
            f"dryRun={'yes' if summary['dryRun'] else 'no'} "
            f"candidates={summary['candidateCount']} "
            f"deleted={summary['deletedCount']} "
            f"vacuumed={'yes' if summary['vacuumed'] else 'no'}\n"
        )
    return EXIT_OK
