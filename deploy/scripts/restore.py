#!/usr/bin/env python3
"""Restore a backup set created by deploy/scripts/backup.py.

Safety properties:

* The backup manifest, every SHA-256 checksum, archive sizes and tar members
  (no absolute paths, no ``..`` traversal, no device/FIFO members, no escaping
  symlinks) are validated on the host *before* any Docker command runs.
* The coordinator and node-runner containers are stopped while volumes are
  replaced.
* Unless ``--no-safety-backup`` is given, the current volume contents are first
  archived into a ``pre-restore-<timestamp>`` set under ``--safety-backup-dir``.
* Only the three configured volume mounts are wiped and restored; nothing else
  on the host or in Docker is removed.
* ``--yes`` is required to replace data. Without it the script validates the
  backup, prints the plan and exits with status 2.

Examples:

    python3 deploy/scripts/restore.py --from deploy/backups/backup-20261223T040000Z
    python3 deploy/scripts/restore.py --from /srv/backups/sinan/backup-... --yes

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
    VOLUME_SPECS,
    assert_images_present,
    assert_safe_output_dir,
    canonical,
    create_backup_set,
    deploy_dir,
    extract_volume,
    format_bytes,
    read_manifest,
    running_services,
    start_services,
    stop_services,
    unique_directory,
    utc_stamp,
    validate_manifest,
    wipe_volume,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Restore AgentConsistency coordinator and node volumes from a backup set.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--from",
        dest="from_dir",
        required=True,
        metavar="DIR",
        help="Backup set directory containing manifest.json and the volume archives.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm replacing the configured volumes with the backup contents.",
    )
    parser.add_argument(
        "--no-safety-backup",
        action="store_true",
        help="Skip the automatic pre-restore snapshot (not recommended).",
    )
    parser.add_argument(
        "--safety-backup-dir",
        default=None,
        help="Directory for the pre-restore snapshot (default: deploy/backups).",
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
        help="Do not restart services after the restore.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the backup and print the restore plan without changing anything.",
    )
    return parser


def _ensure_safety_root(raw: str | None, *, create: bool) -> Path:
    candidate = Path(raw).expanduser() if raw else deploy_dir() / "backups"
    root = assert_safe_output_dir(candidate, label="safety backup directory")
    if root.exists():
        mode = stat.S_IMODE(root.stat().st_mode)
        if mode & 0o077:
            print(
                f"warning: safety backup directory {root} is accessible by "
                f"group/other (mode {mode:o}); consider chmod 700",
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
        source = canonical(args.from_dir)
        if not source.is_dir():
            raise DeployError(f"backup set directory not found: {source}")
        manifest = read_manifest(source)
        entries = validate_manifest(manifest, source, strict_links=True)

        ctx = ComposeContext.create(
            compose_files=args.compose_file,
            env_file=args.env_file,
            project_name=args.project_name,
        )
        safety_root = (
            None
            if args.no_safety_backup
            else _ensure_safety_root(args.safety_backup_dir, create=False)
        )

        print("restore plan")
        print(f"  source backup : {source}")
        print(f"  createdAt     : {manifest.get('createdAt')}")
        print("  volumes       :")
        for entry in entries:
            print(
                f"    - {entry['key']}: {entry['file']} "
                f"({format_bytes(int(entry['bytes']))})"
            )
        if safety_root is not None:
            print(
                "  safety backup : "
                f"a pre-restore-<timestamp> set under {safety_root}"
            )
        else:
            print("  safety backup : DISABLED (--no-safety-backup)")
        print(
            "  services      : coordinator and node-runner are stopped while "
            "volumes are replaced, then restarted unless --leave-stopped"
        )

        if args.dry_run:
            print("dry-run: validation passed; nothing was changed")
            return 0
        if not args.yes:
            print(
                "refusing to restore without --yes; re-run with --yes to replace "
                "the configured volumes",
                file=sys.stderr,
            )
            return 2

        if safety_root is not None:
            safety_root = _ensure_safety_root(args.safety_backup_dir, create=True)
        assert_images_present(ctx, [spec.service for spec in VOLUME_SPECS])
        before_running = running_services(ctx)
        stop_order = [
            service for service in ("node-runner", "coordinator")
            if service in before_running
        ]
        stopped: list[str] = []
        safety_dir: Path | None = None
        mutated = False
        try:
            for service in stop_order:
                stop_services(ctx, [service])
                stopped.append(service)

            if safety_root is not None:
                safety_dir = unique_directory(
                    safety_root, f"pre-restore-{utc_stamp()}"
                )
                create_backup_set(
                    ctx,
                    safety_dir,
                    quiesce=False,
                    restart=False,
                    kind="pre-restore",
                    note=f"automatic pre-restore snapshot before restoring {source.name}",
                )
                print(f"pre-restore safety backup created: {safety_dir}")

            for spec in VOLUME_SPECS:
                archive = source / spec.filename
                wipe_volume(ctx, spec)
                mutated = True
                extract_volume(ctx, spec, archive)
                print(f"restored {spec.key} from {spec.filename}")

            started: list[str] = []
            if stopped and not args.leave_stopped:
                started = start_services(ctx, stopped)
                print(f"restarted services: {', '.join(started)}")
            elif stopped:
                print("left stopped by request (--leave-stopped)")
            else:
                print("no services were running before restore; leaving them stopped")

            print(f"restore complete: {source}")
            if safety_dir is not None:
                print(f"pre-restore safety backup: {safety_dir}")
            return 0
        except DeployError as error:
            if stopped and not mutated and not args.leave_stopped:
                try:
                    start_services(ctx, stopped)
                except DeployError:
                    pass
            if mutated:
                raise DeployError(
                    f"{error}\nrestore stopped after volume replacement began; "
                    "services were left stopped. Inspect `docker compose ps` and "
                    "restore the pre-restore safety backup if needed."
                ) from error
            raise
    except DeployError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
