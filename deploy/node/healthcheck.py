#!/usr/bin/env python3
"""Liveness/readiness check for the node-runner container.

Checks that the ``node.runner`` process is alive (PID 1, or a child of
docker-init when compose ``init: true`` is enabled) and that the persistent
node store directory and workspace root are mounted and writable.

The node runner is an internal, outbound-only component: it has no HTTP port,
so this check inspects the process table and the mounted volumes instead of
probing a socket. It never contacts the coordinator or a model provider.
"""

from __future__ import annotations

import os
import sys


def _runner_process_running() -> bool:
    try:
        entries = os.listdir("/proc")
    except OSError as error:
        print(f"healthcheck: cannot read /proc: {error}", file=sys.stderr)
        return False
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as handle:
                cmdline = handle.read()
            with open(f"/proc/{entry}/stat", "rb") as handle:
                stat = handle.read()
        except OSError:
            continue
        if b"node.runner" not in cmdline:
            continue
        # /proc/<pid>/stat: "pid (comm) state ..." -- skip zombies.
        try:
            state = stat[stat.rindex(b")") + 2 : stat.rindex(b")") + 3]
        except ValueError:
            state = b""
        if state == b"Z":
            continue
        return True
    return False


def main() -> int:
    if not _runner_process_running():
        print("healthcheck: node.runner process is not running", file=sys.stderr)
        return 1
    store = os.environ.get(
        "AC_NODE_STORE", "/var/lib/agentconsistency/node/node.sqlite3"
    )
    workspace_root = os.environ.get(
        "AC_NODE_WORKSPACE_ROOT", "/var/lib/agentconsistency/workspaces"
    )
    checks = (
        ("node store directory", os.path.dirname(store)),
        ("workspace root", workspace_root),
    )
    for label, path in checks:
        if not os.path.isdir(path) or not os.access(path, os.W_OK):
            print(
                f"healthcheck: {label} is missing or not writable: {path}",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
