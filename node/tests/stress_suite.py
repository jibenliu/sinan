#!/usr/bin/env python3
"""Repeatable stress runner for the sinan unittest suite.

Runs the full suite (or explicit test modules) several times in fresh
subprocesses with ResourceWarning promoted to an error, mirroring the CI
stability command. It never retries or masks a failure: the first failing run
exits nonzero and its full log is kept for inspection.

Examples (run from the repository root):
    uv run python node/tests/stress_suite.py --runs 3
    uv run python node/tests/stress_suite.py --runs 25 \
        --target node.tests.test_native_cancellation \
        --target node.tests.test_store_concurrency
    uv run python node/tests/stress_suite.py --runs 5 \
        --target services.coordinator.tests.test_api \
        --target services.coordinator.tests.test_service
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _command(targets: list[str], warnings: str) -> list[str]:
    command = [sys.executable, "-W", warnings, "-m", "unittest"]
    if targets:
        command.extend(targets)
    else:
        command.append("discover")
    return command


def _summary(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    picked = [
        line
        for line in lines
        if line.startswith(("Ran ", "OK", "FAILED", "ERROR", "FAIL:"))
    ]
    return " | ".join(picked[-2:]) if picked else "no unittest summary found"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run the full unittest suite or targeted modules repeatedly in "
            "fresh subprocesses with ResourceWarning as an error."
        )
    )
    parser.add_argument("--runs", type=int, default=3, help="runs (default 3)")
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        help=(
            "test module to run instead of full discover; repeat for "
            "multiple modules"
        ),
    )
    parser.add_argument(
        "--warnings",
        default="error::ResourceWarning",
        help="value for python -W (default: error::ResourceWarning)",
    )
    parser.add_argument(
        "--log-dir",
        default=None,
        help="directory for run logs (default: fresh /tmp/ac-stress-* dir)",
    )
    parser.add_argument(
        "--keep-logs",
        action="store_true",
        help="keep the log directory even when all runs pass",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=600.0,
        help="per-run timeout in seconds (default 600)",
    )
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be >= 1")
    log_dir = (
        Path(args.log_dir)
        if args.log_dir is not None
        else Path(tempfile.mkdtemp(prefix="ac-stress-", dir="/tmp"))
    )
    log_dir.mkdir(parents=True, exist_ok=True)
    command = _command(args.target, args.warnings)
    label = "full discover" if not args.target else f"targets={args.target}"
    print(f"stress: {args.runs} run(s), {label}")
    print(f"stress: log dir {log_dir}")
    print(f"stress: command {' '.join(command)}")
    failed: tuple[int, Path] | None = None
    for index in range(1, args.runs + 1):
        log_path = log_dir / f"run-{index:02d}.log"
        try:
            completed = subprocess.run(
                command,
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=args.timeout,
            )
            output = completed.stdout + completed.stderr
            returncode = completed.returncode
        except subprocess.TimeoutExpired as error:
            output = (error.stdout or "") + (error.stderr or "")
            output += f"\nstress: timed out after {args.timeout}s\n"
            returncode = -1
        log_path.write_text(output, encoding="utf-8")
        print(f"stress: run {index}/{args.runs} exit={returncode} {_summary(output)}")
        if returncode != 0:
            print(output[-4000:])
            print(f"stress: FAILED run {index}; full log kept at {log_path}")
            failed = (returncode, log_path)
            break
    if failed is not None:
        return failed[0] if failed[0] > 0 else 1
    if not args.keep_logs and args.log_dir is None:
        shutil.rmtree(log_dir, ignore_errors=True)
        print("stress: all runs passed; logs removed (use --keep-logs to keep)")
    else:
        print(f"stress: all {args.runs} run(s) passed; logs kept at {log_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
