#!/usr/bin/env python3
"""Create a consistent backup of the AgentConsistency pilot volumes.

What is backed up (and nothing else):

* ``coordinator_data``  (coordinator SQLite database)
* ``node_data``         (node SQLite store and persisted CLI home; ephemeral
  Codex temp symlinks under ``home/.codex/tmp`` are excluded because they
  point at container image paths and are recreated on demand)
* ``node_workspaces``   (isolated working copies)

The coordinator and node-runner containers are briefly stopped (quiesced) so
the SQLite files and workspace trees are archived consistently. Services that
were running are restarted afterwards unless ``--leave-stopped`` is given.
Archives and ``manifest.json`` (with SHA-256 checksums) are written under the
configured backup directory.

Examples:

    python3 deploy/scripts/backup.py
    python3 deploy/scripts/backup.py --backup-dir /srv/backups/sinan
    python3 deploy/scripts/backup.py --compose-file compose.yaml \\
        --compose-file tests/smoke/compose.smoke.yaml --project-name sinan-smoke

Docker Compose global options (``--compose-file``, ``--env-file``,
``--project-name``) are accepted and forwarded to ``docker compose``.
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deploy_common import (  # noqa: E402
    ComposeContext,
    DeployError,
    QUIESCE_SERVICES,
    VOLUME_SPECS,
    assert_safe_output_dir,
    create_backup_set,
    deploy_dir,
    format_bytes,
    running_services,
    unique_directory,
    utc_stamp,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Back up the AgentConsistency coordinator and node volumes.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--backup-dir",
        default=None,
        help="Directory that receives one timestamped backup set (default: deploy/backups).",
    )
    parser.add_argument(
        "--compose-file",
        action="append",
        default=None,
        help="Compose file to use; repeat for overrides (default: deploy/compose.yaml or COMPOSE_FILE).",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Optional compose env file, e.g. deploy/.env.",
    )
    parser.add_argument(
        "--project-name",
        default=None,
        help="Compose project name (default: COMPOSE_PROJECT_NAME or the compose file name).",
    )
    parser.add_argument(
        "--leave-stopped",
        action="store_true",
        help="Do not restart services that were stopped for the backup.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the backup plan and exit without stopping services or writing files.",
    )
    parser.add_argument(
        "--note",
        default=None,
        help="Optional free-text note stored in manifest.json.",
    )
    return parser


def _ensure_backup_root(raw: str | None, *, create: bool) -> Path:
    candidate = Path(raw).expanduser() if raw else deploy_dir() / "backups"
    root = assert_safe_output_dir(candidate, label="backup directory")
    if root.exists():
        mode = stat.S_IMODE(root.stat().st_mode)
        if mode & 0o077:
            print(
                f"warning: backup directory {root} is accessible by group/other "
                f"(mode {mode:o}); consider chmod 700",
                file=sys.stderr,
            )
    elif create:
        root.mkdir(parents=True, mode=0o700)
        try:
            os.chmod(root, 0o700)
        except OSError:
            pass
    return root


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        ctx = ComposeContext.create(
            compose_files=args.compose_file,
            env_file=args.env_file,
            project_name=args.project_name,
        )
        root = _ensure_backup_root(args.backup_dir, create=not args.dry_run)
        destination = unique_directory(root, f"backup-{utc_stamp()}")
        if args.dry_run:
            running = running_services(ctx)
            quiesce = [svc for svc in QUIESCE_SERVICES if svc in running]
            print("backup dry-run (no files written, no services stopped)")
            print(f"  compose files : {', '.join(str(path) for path in ctx.compose_files)}")
            print(f"  backup set    : {destination}")
            print("  volumes       :")
            for spec in VOLUME_SPECS:
                print(f"    - {spec.key}: service={spec.service} path={spec.container_path}")
            print(
                "  would stop    : "
                + (", ".join(quiesce) if quiesce else "(none running)")
            )
            print(
                "  would restart : "
                + (", ".join(quiesce) if quiesce and not args.leave_stopped else "(none)")
            )
            return 0

        manifest = create_backup_set(
            ctx,
            destination,
            quiesce=True,
            restart=True,
            leave_stopped=args.leave_stopped,
            kind="backup",
            note=args.note,
        )
        print(f"backup created: {destination}")
        for entry in manifest["volumes"]:
            print(
                f"  {entry['file']}: {format_bytes(int(entry['bytes']))} "
                f"sha256={entry['sha256']}"
            )
        stopped = manifest.get("quiescedServices") or []
        started = manifest.get("restartedServices") or []
        print(f"  quiesced services: {', '.join(stopped) if stopped else '(none running)'}")
        if manifest.get("leftStopped"):
            print("  left stopped by request (--leave-stopped)")
        else:
            print(f"  restarted services: {', '.join(started) if started else '(none)'}")
        print(f"  manifest: {destination / 'manifest.json'}")
        return 0
    except DeployError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
