#!/usr/bin/env python3
"""Minimal fake Docker/compose CLI used by deploy/scripts unit tests.

It emulates only the commands the backup, restore and preflight scripts use:
``docker compose config|ps|stop|start|run`` and ``docker image inspect`` /
``docker inspect``. ``compose run --entrypoint tar|find`` operates on a fake
data root configured by ``FAKE_DOCKER_DATA`` so backup and restore can be
tested without a Docker daemon.

State lives in the JSON file named by ``FAKE_DOCKER_STATE``:
``{"running": ["coordinator", ...], "log": [{"op": "...", "argv": [...]}]}``.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tarfile
from pathlib import Path

STATE_PATH = Path(os.environ["FAKE_DOCKER_STATE"])
DATA_ROOT = Path(os.environ["FAKE_DOCKER_DATA"])
MOUNTS = {
    "/var/lib/agentconsistency/coordinator": DATA_ROOT / "coordinator",
    "/var/lib/agentconsistency/node": DATA_ROOT / "node",
    "/var/lib/agentconsistency/workspaces": DATA_ROOT / "workspaces",
}
CONFIG_JSON = {
    "services": {
        "coordinator": {"image": "fake/coordinator:test"},
        "web": {"image": "fake/web:test"},
        "node-runner": {"image": "fake/node-runner:test"},
    }
}
FLAGS_WITH_VALUE = {
    "--env-file",
    "-f",
    "--file",
    "-p",
    "--project-name",
    "--entrypoint",
    "-v",
    "--volume",
    "-u",
    "--user",
    "--cap-add",
    "--cap-drop",
    "-e",
    "--env",
    "--name",
    "--format",
    "--profile",
}
RUN_FLAGS_WITH_VALUE = {
    "--entrypoint",
    "-v",
    "--volume",
    "-u",
    "--user",
    "--cap-add",
    "--cap-drop",
    "-e",
    "--env",
    "--name",
    "--workdir",
    "-w",
}


def load_state() -> dict:
    if STATE_PATH.exists():
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    else:
        state = {"running": [], "log": []}
    state.setdefault("running", [])
    state.setdefault("log", [])
    return state


def save_state(state: dict) -> None:
    temporary = STATE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, STATE_PATH)


def record(op: str, argv: list[str], *, running: list[str] | None = None) -> dict:
    state = load_state()
    state["log"].append({"op": op, "argv": list(argv)})
    if running is not None:
        state["running"] = sorted(set(running))
    save_state(state)
    return state


def map_path(path: str) -> Path:
    if path in MOUNTS:
        return MOUNTS[path]
    raise SystemExit(f"fake-docker: unmapped container path: {path}")


def parse_global_args(args: list[str]) -> tuple[dict, str, list[str]]:
    options: dict = {"compose_files": [], "env_file": None, "project": None}
    index = 0
    while index < len(args):
        token = args[index]
        if token in {"--env-file", "-f", "--file", "-p", "--project-name"}:
            value = args[index + 1]
            if token == "--env-file":
                options["env_file"] = value
            elif token in {"-f", "--file"}:
                options["compose_files"].append(value)
            else:
                options["project"] = value
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        return options, token, args[index + 1 :]
    return options, "", []


def run_volume_command(entrypoint: str, args: list[str]) -> int:
    if entrypoint == "tar":
        if "-czf" in args and "-" in args:
            root_arg = args[args.index("-C") + 1]
            root = map_path(root_arg)
            if not root.is_dir():
                print(f"fake-docker: missing volume dir {root}", file=sys.stderr)
                return 1
            with tarfile.open(fileobj=sys.stdout.buffer, mode="w:gz") as archive:
                archive.add(str(root), arcname=".")
            sys.stdout.buffer.flush()
            print("fake compose run status (stderr)", file=sys.stderr)
            return 0
        if "-xzf" in args:
            root_arg = args[args.index("-C") + 1]
            root = map_path(root_arg)
            root.mkdir(parents=True, exist_ok=True)
            payload = sys.stdin.buffer.read()
            with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
                try:
                    archive.extractall(root, filter="data")
                except TypeError:  # Python < 3.12
                    archive.extractall(root)
            print("fake compose run status (stderr)", file=sys.stderr)
            return 0
        print(f"fake-docker: unsupported tar arguments: {args}", file=sys.stderr)
        return 1
    if entrypoint == "find":
        if len(args) >= 4 and args[1:] == ["-mindepth", "1", "-delete"]:
            root = map_path(args[0])
            if not root.is_dir():
                print(f"fake-docker: missing volume dir {root}", file=sys.stderr)
                return 1
            for child in root.iterdir():
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            print("fake compose run status (stderr)", file=sys.stderr)
            return 0
        print(f"fake-docker: unsupported find arguments: {args}", file=sys.stderr)
        return 1
    print(f"fake-docker: unsupported entrypoint: {entrypoint}", file=sys.stderr)
    return 1


def handle_compose(args: list[str], argv: list[str]) -> int:
    options, subcommand, rest = parse_global_args(args)
    if subcommand == "config":
        record("compose-config", argv)
        if "--format" in rest and "json" in rest:
            print(json.dumps(CONFIG_JSON))
        return 0
    if subcommand == "ps":
        state = record("compose-ps", argv)
        running = state["running"]
        if "--services" in rest:
            print("\n".join(running))
            return 0
        if "-q" in rest:
            service = rest[-1] if rest else ""
            if service in running:
                print(f"cid-{service}")
            return 0
        return 0
    if subcommand == "stop":
        state = load_state()
        service = rest[-1]
        running = [svc for svc in state["running"] if svc != service]
        record("compose-stop", argv, running=running)
        return 0
    if subcommand == "start":
        state = load_state()
        service = rest[-1]
        running = list(state["running"])
        if service not in running:
            running.append(service)
        record("compose-start", argv, running=running)
        return 0
    if subcommand == "run":
        record("compose-run", argv)
        index = 0
        while index < len(rest):
            token = rest[index]
            if token in RUN_FLAGS_WITH_VALUE:
                index += 2
                continue
            if token.startswith("-"):
                index += 1
                continue
            break
        service = rest[index] if index < len(rest) else ""
        command = rest[index + 1 :]
        entrypoint = "tar" if service in {"coordinator", "node-runner"} else ""
        for position, token in enumerate(rest):
            if token == "--entrypoint" and position + 1 < len(rest):
                entrypoint = rest[position + 1]
        if not entrypoint:
            print("fake-docker: compose run requires --entrypoint", file=sys.stderr)
            return 1
        return run_volume_command(entrypoint, command)
    if subcommand in {"down", "rm", "kill"}:
        record(f"compose-{subcommand}", argv)
        return 0
    record("compose-unknown", argv)
    print(f"fake-docker: unsupported compose subcommand: {subcommand}", file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    if not argv:
        print("fake-docker: missing arguments", file=sys.stderr)
        return 2
    if argv[0] == "image":
        record("image", argv)
        return 0 if len(argv) > 1 and argv[1] in {"inspect", "ls"} else 1
    if argv[0] == "inspect":
        record("inspect", argv)
        print("healthy")
        return 0
    if argv[0] == "compose":
        return handle_compose(argv[1:], argv)
    record("unknown", argv)
    print(f"fake-docker: unsupported command: {argv[0]}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
