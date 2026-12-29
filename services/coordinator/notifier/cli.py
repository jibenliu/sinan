"""Command-line entry point, parser, logging setup and exit codes.

Extracted from :mod:`services.coordinator.notifier`. Runs as
``python -m services.coordinator.notifier`` through the facade module.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from typing import Any, Mapping, Sequence

from .common import (
    LOGGER_NAME,
    NotificationConfigError,
    NotificationDatabaseError,
)
from .config import load_config
from .store import _connect_run, run_loop, run_once, status_report


def _configure_logging() -> None:
    level_name = (
        os.environ.get("AC_NOTIFY_LOG_LEVEL")
        or os.environ.get("AC_LOG_LEVEL")
        or "INFO"
    ).strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m services.coordinator.notifier",
        description=(
            "Outbound approval notification worker (one-way webhook; "
            "no inbound commands)."
        ),
    )
    parser.add_argument(
        "--db",
        default=None,
        help=(
            "Coordinator SQLite DB path (overrides AC_NOTIFY_DB / "
            "AC_COORDINATOR_DB)."
        ),
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--once",
        action="store_true",
        help="Run one poll+delivery pass and exit (default).",
    )
    modes.add_argument(
        "--loop",
        action="store_true",
        help="Poll/deliver continuously until SIGINT/SIGTERM.",
    )
    modes.add_argument(
        "--status",
        action="store_true",
        help="Print read-only delivery counts JSON and exit.",
    )
    parser.add_argument(
        "--backfill",
        action="store_true",
        help=(
            "On first run, start the cursor at outbox 0 instead of the current "
            "max outbox id (same as AC_NOTIFY_BACKFILL=1)."
        ),
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as error:
        code = error.code
        return int(code) if isinstance(code, int) else 2
    try:
        config = load_config(
            env,
            db=args.db,
            backfill=True if args.backfill else None,
        )
    except NotificationConfigError as error:
        print(f"notifier configuration error: {error}", file=sys.stderr)
        return 2

    if args.status:
        report = status_report(config)
        print(
            json.dumps(
                report,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        if not report["dbReady"]:
            print(
                "notifier status: notification database is not ready",
                file=sys.stderr,
            )
            return 2
        return 0

    _configure_logging()
    log = logging.getLogger(LOGGER_NAME)
    if not config.enabled:
        log.info(
            "notifier disabled: AC_NOTIFY_WEBHOOK_URL is not configured"
        )
        return 0

    if args.loop:
        try:
            ready_conn = _connect_run(config)
            ready_conn.close()
        except NotificationDatabaseError as error:
            log.error("notifier cannot start: %s", error)
            return 2
        stop_event = threading.Event()
        previous_handlers: dict[int, Any] = {}

        def _stop(signum: int, frame: Any) -> None:
            stop_event.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                previous_handlers[sig] = signal.signal(sig, _stop)
            except (ValueError, OSError):
                pass
        try:
            return run_loop(config, stop_event=stop_event, logger=log)
        finally:
            for sig, handler in previous_handlers.items():
                try:
                    signal.signal(sig, handler)
                except (ValueError, OSError):
                    pass

    try:
        summary = run_once(config, logger=log)
        log.info(
            "notifier pass complete enqueued=%d attempted=%d sent=%d "
            "retry=%d failed=%d cursor=%s",
            summary["enqueued"],
            summary["attempted"],
            summary["sent"],
            summary["retry"],
            summary["failed"],
            summary["cursor"],
        )
        return 0
    except NotificationDatabaseError as error:
        log.error("notifier database error: %s", error)
        return 2
    except Exception:
        log.error("notifier run failed")
        return 2
