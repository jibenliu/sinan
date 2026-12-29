#!/usr/bin/env python3
"""Seed an isolated SQLite datastore for running the T42 target UI locally.

Usage::

    uv run python examples/t42-target/tools/seed_demo.py --db /tmp/t42-target.sqlite3
    uv run python examples/t42-target/platform_app.py --db /tmp/t42-target.sqlite3 --port 8082
    # open http://127.0.0.1:8082/?task=F7

Scenarios:
    golden    F7/F8 from the trusted quality/fixtures/t42/goldens/timeline-f7-f8.json
    old-data  target-side legacy scenario F9 (empty) and F10 (old data)
    pagination golden plus a new F7 event n=15 (to try page size 2 in the UI)

Only the database path you pass is written; existing files are preserved unless
``--force`` is given.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from ac import engine  # noqa: E402
from tools import scenario  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Seed a T42 target demo datastore.",
    )
    parser.add_argument("--db", required=True, help="SQLite datastore path to create.")
    parser.add_argument(
        "--scenario",
        choices=("golden", "old-data", "pagination"),
        default="golden",
    )
    parser.add_argument("--fixture", default=None, help="Trusted fixture path override.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing datastore at --db (only that file is touched).",
    )
    args = parser.parse_args(argv)

    db_path = Path(args.db).expanduser().resolve()
    if db_path.exists():
        if not args.force:
            parser.error(
                f"datastore already exists: {db_path} (pass --force to replace it)"
            )
        if db_path.is_dir():
            parser.error(f"--db must be a file path, not a directory: {db_path}")
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    fixture_path = (
        Path(args.fixture).expanduser().resolve()
        if args.fixture
        else scenario.trusted_fixture_path(SCRIPT_ROOT)
    )
    fixture = scenario.load_trusted_fixture(fixture_path)

    if args.scenario == "old-data":
        info = scenario.seed_old_data_fixture(db_path)
        print(f"Seeded old-data scenario: {info['taskIds']} -> {db_path}")
        print(
            "Try: http://127.0.0.1:8082/?task=F10 (old data), "
            "?task=F9 (empty state), ?task=F11 (pending/orphan calls)"
        )
    else:
        info = scenario.seed_golden_fixture(db_path, fixture)
        if args.scenario == "pagination":
            engine.append_event(
                db_path,
                "F7",
                15,
                "assistant",
                "后续补充事件",
                stream_id=scenario.DEFAULT_STREAM_ID,
            )
            print("Appended F7 n=15 for the pagination snapshot scenario.")
        print(f"Seeded {args.scenario} scenario from {fixture_path} -> {db_path}")
        print(f"Task owners: {info['owners']}")
        print("Try: http://127.0.0.1:8082/?task=F7&limit=2")
    return 0


if __name__ == "__main__":
    sys.exit(main())
