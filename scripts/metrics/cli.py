"""Argument parser, mode validation and CLI entry point for metrics_collect.

``build_parser`` defines the historical CLI flags; ``_validate_args`` resolves
the mutually exclusive collection/range/retention modes; ``main`` resolves
``pilot_check`` identity options, dispatches to collection, range report or
retention and returns the historical exit codes.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from scripts import pilot_check
from .common import (
    DEFAULT_BUCKET_SECONDS,
    DEFAULT_INTERVAL_SECONDS,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    MAX_BUCKET_SECONDS,
    MAX_INTERVAL_SECONDS,
    MAX_RANGE_SECONDS,
    MAX_RETENTION_DAYS,
    _emit_error,
    _parse_iso_utc,
    _utc_now,
)
from .range import (
    _human_range,
    _parse_duration,
    build_range_report,
    run_retention,
)
from .store import run_collect


# ---------------------------------------------------------------------------
# CLI


def _positive_float(raw: str, *, label: str, maximum: float) -> float:
    try:
        value = float(raw)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"{label} must be a number"
        ) from error
    if not math.isfinite(value) or value <= 0 or value > maximum:
        raise argparse.ArgumentTypeError(
            f"{label} must be > 0 and <= {maximum:g}"
        )
    return value


def _positive_int(raw: str, *, label: str, maximum: int) -> int:
    try:
        value = int(raw)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"{label} must be an integer"
        ) from error
    if value <= 0 or value > maximum:
        raise argparse.ArgumentTypeError(
            f"{label} must be between 1 and {maximum}"
        )
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="metrics_collect.py",
        description=(
            "Read-only Q8 overview -> operator-side SQLite metrics snapshots; "
            "range reports and sidecar retention. Never writes the coordinator "
            "DB and never prints tokens."
        ),
    )
    parser.add_argument(
        "--coordinator",
        default=None,
        help=(
            "Coordinator base URL (default: AC_PILOT_COORDINATOR or "
            f"{pilot_check.DEFAULT_COORDINATOR}). Direct coordinator URL; "
            "redirects are never followed."
        ),
    )
    parser.add_argument(
        "--project",
        default=None,
        help=f"Project id (default: AC_PILOT_PROJECT or {pilot_check.DEFAULT_PROJECT}).",
    )
    parser.add_argument(
        "--actor", default=None, help="Read-only user subject (AC_PILOT_ACTOR)."
    )
    parser.add_argument(
        "--projects",
        default=None,
        help="Trusted project claims, comma-separated (default AC_PILOT_PROJECTS or --project).",
    )
    parser.add_argument(
        "--roles",
        default=None,
        help="Optional trusted roles, comma-separated (AC_PILOT_ROLES).",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Optional bearer token (AC_PILOT_TOKEN); never printed.",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Dev identity mode: send X-Actor instead of trusted headers.",
    )
    parser.add_argument(
        "--timeout",
        type=lambda raw: _positive_float(
            raw, label="timeout", maximum=pilot_check.MAX_TIMEOUT
        ),
        default=pilot_check.DEFAULT_TIMEOUT,
        help=f"Per-request timeout in seconds (default {pilot_check.DEFAULT_TIMEOUT:g}).",
    )
    parser.add_argument(
        "--out",
        required=True,
        metavar="PATH",
        help="Sidecar SQLite path (mode 0600); never the coordinator DB.",
    )
    parser.add_argument(
        "--bucket-seconds",
        type=lambda raw: _positive_int(
            raw, label="bucket seconds", maximum=MAX_BUCKET_SECONDS
        ),
        default=DEFAULT_BUCKET_SECONDS,
        help=f"UTC bucket size in seconds (default {DEFAULT_BUCKET_SECONDS}).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Collect one snapshot (default when --loop is not given).",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Collect repeatedly; use --interval-seconds and optional --max-cycles.",
    )
    parser.add_argument(
        "--interval-seconds",
        type=lambda raw: _positive_float(
            raw, label="interval seconds", maximum=MAX_INTERVAL_SECONDS
        ),
        default=None,
        help=f"Loop sleep between cycles (default {DEFAULT_INTERVAL_SECONDS:g}).",
    )
    parser.add_argument(
        "--max-cycles",
        type=lambda raw: _positive_int(
            raw, label="max cycles", maximum=100000
        ),
        default=None,
        help="Stop after this many loop cycles (requires --loop).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Collection: validate/fetch and print planned row/digest, no write. "
            "Retention is already dry-run by default; --apply actually deletes."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit bounded machine-readable JSON summary to stdout.",
    )
    parser.add_argument(
        "--range",
        default=None,
        metavar="DURATION",
        help="Range report lookback, e.g. 30m, 24h, 7d (read-only sidecar).",
    )
    parser.add_argument(
        "--since", default=None, help="Range report lower ISO-8601 UTC bound."
    )
    parser.add_argument(
        "--until", default=None, help="Range report upper ISO-8601 UTC bound (default now)."
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Prune sidecar buckets older than N days for --project; dry-run "
            "default; add --apply to delete (optional --vacuum)."
        ),
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete rows in --retention-days mode (default is dry-run).",
    )
    parser.add_argument(
        "--vacuum",
        action="store_true",
        help="VACUUM the sidecar after --retention-days --apply.",
    )
    return parser


def _validate_args(
    args: argparse.Namespace,
    options: "pilot_check.Options",
) -> tuple[str | None, str | None, datetime | None, datetime | None]:
    """Validate mode combinations; return (mode, error, since, until)."""
    report_requested = (
        args.range is not None
        or args.since is not None
        or args.until is not None
    )
    retention = args.retention_days is not None
    if report_requested and retention:
        return None, "--range/--since/--until cannot combine with --retention-days", None, None
    if args.loop and (report_requested or retention):
        return None, "--loop is only valid for collection", None, None
    if args.once and args.loop:
        return None, "--once and --loop are mutually exclusive", None, None
    if args.once and (report_requested or retention):
        return None, "--once is only valid for collection", None, None
    if args.max_cycles is not None and not args.loop:
        return None, "--max-cycles requires --loop", None, None
    if args.interval_seconds is not None and not args.loop:
        return None, "--interval-seconds requires --loop", None, None
    if args.apply and not retention:
        return None, "--apply requires --retention-days", None, None
    if args.vacuum and not retention:
        return None, "--vacuum requires --retention-days", None, None
    if args.vacuum and not args.apply:
        return None, "--vacuum requires --apply", None, None
    if args.dry_run and args.apply:
        return None, "--dry-run and --apply are mutually exclusive", None, None
    if retention:
        if args.retention_days < 0 or args.retention_days > MAX_RETENTION_DAYS:
            return None, f"retention days must be between 0 and {MAX_RETENTION_DAYS}", None, None
        if args.once:
            return None, "--once is only valid for collection", None, None
        return "retention", None, None, None
    if report_requested:
        if args.range is not None and (
            args.since is not None or args.until is not None
        ):
            return None, "--range cannot combine with --since/--until", None, None
        now = _utc_now()
        if args.range is not None:
            try:
                duration = _parse_duration(args.range)
            except ValueError as error:
                return None, str(error), None, None
            until = now
            since = until - duration
        else:
            if args.since is None:
                return None, "--until requires --since (or use --range)", None, None
            try:
                since = _parse_iso_utc(args.since, label="since")
                until = (
                    _parse_iso_utc(args.until, label="until")
                    if args.until is not None
                    else now
                )
            except ValueError:
                return None, "since/until must be valid ISO-8601 date-times", None, None
            if since > until:
                return None, "since must not be after until", None, None
        if (until - since).total_seconds() > MAX_RANGE_SECONDS:
            return None, f"range is too large (max {MAX_RANGE_SECONDS // 86400} days)", None, None
        return "report", None, since, until
    return "collection", None, None, None


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdout: Any = None,
    stderr: Any = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as error:
        return int(error.code) if isinstance(error.code, int) else 2
    # pilot_check.resolve_options expects this attribute; metrics collector
    # performs checks only and has no web reachability check.
    args.web = None
    try:
        options = pilot_check.resolve_options(args, env)
    except pilot_check.ConfigError as error:
        _emit_error(
            str(error),
            code="CONFIGURATION",
            json_output=bool(args.json),
            stdout=out,
            stderr=err,
        )
        return EXIT_USAGE
    mode, validation_error, since, until = _validate_args(args, options)
    if validation_error is not None or mode is None:
        _emit_error(
            validation_error or "invalid arguments",
            code="USAGE",
            json_output=bool(args.json),
            stdout=out,
            stderr=err,
        )
        return EXIT_USAGE
    if mode == "collection":
        return run_collect(args, options, stdout=out, stderr=err)
    if mode == "report":
        assert since is not None and until is not None
        try:
            report = build_range_report(
                out_path=Path(args.out),
                project=options.project,
                bucket_seconds=args.bucket_seconds,
                since=since,
                until=until,
                now=_utc_now(),
            )
        except ValueError as error:
            _emit_error(
                str(error),
                code="RANGE_INVALID",
                json_output=bool(args.json),
                stdout=out,
                stderr=err,
            )
            return EXIT_USAGE
        except RuntimeError as error:
            _emit_error(
                str(error),
                code="RANGE_FAILED",
                json_output=bool(args.json),
                stdout=out,
                stderr=err,
            )
            return EXIT_ERROR
        if args.json:
            out.write(
                json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n"
            )
        else:
            out.write(_human_range(report) + "\n")
        return EXIT_OK
    return run_retention(args, options, stdout=out, stderr=err)
