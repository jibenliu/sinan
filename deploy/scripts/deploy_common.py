"""Shared helpers for the deploy backup, restore and preflight scripts.

The module only uses the Python standard library and shells out to ``docker``
(``docker compose``) for volume access. It deliberately hard-codes the three
application volumes it is allowed to read or restore:

* ``coordinator_data``  -> ``coordinator``  at ``/var/lib/agentconsistency/coordinator``
* ``node_data``         -> ``node-runner``  at ``/var/lib/agentconsistency/node``
* ``node_workspaces``   -> ``node-runner``  at ``/var/lib/agentconsistency/workspaces``

Nothing outside those mounts and the configured backup directory is touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping, Sequence

MANIFEST_SCHEMA = "agentconsistency-backup/v1"
MANIFEST_NAME = "manifest.json"
HEALTH_TIMEOUT_SECONDS = 120.0
COMPOSE_STOP_TIMEOUT_SECONDS = 20


class DeployError(RuntimeError):
    """Expected, user-actionable deployment script failure."""


@dataclass(frozen=True)
class VolumeSpec:
    key: str
    service: str
    container_path: str
    filename: str
    # Ephemeral container paths excluded from the archive (GNU tar --exclude
    # patterns). Codex's CLI home contains temp arg0 symlinks under
    # home/.codex/tmp that point at image paths; they are recreated on demand
    # and must not be backed up (restore rejects escaping symlinks).
    excludes: tuple[str, ...] = ()


VOLUME_SPECS: tuple[VolumeSpec, ...] = (
    VolumeSpec(
        key="coordinator_data",
        service="coordinator",
        container_path="/var/lib/agentconsistency/coordinator",
        filename="coordinator-data.tar.gz",
    ),
    VolumeSpec(
        key="node_data",
        service="node-runner",
        container_path="/var/lib/agentconsistency/node",
        filename="node-data.tar.gz",
        excludes=(
            "./home/.codex/tmp",
            "home/.codex/tmp",
            "./home/.codex/.tmp",
            "home/.codex/.tmp",
        ),
    ),
    VolumeSpec(
        key="node_workspaces",
        service="node-runner",
        container_path="/var/lib/agentconsistency/workspaces",
        filename="node-workspaces.tar.gz",
    ),
)
VOLUME_BY_KEY: dict[str, VolumeSpec] = {spec.key: spec for spec in VOLUME_SPECS}

# Services that hold state or write to the backed-up volumes. They are stopped
# while archives are created and restored.
QUIESCE_SERVICES: tuple[str, ...] = ("coordinator", "node-runner")
# Order in which quiesced services are restarted (coordinator first so the node
# can re-register and the web client recovers immediately).
RESTART_ORDER: tuple[str, ...] = ("coordinator", "node-runner")


# ---------------------------------------------------------------------------
# Paths and time
# ---------------------------------------------------------------------------


def deploy_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def repo_root() -> Path:
    return deploy_dir().parent


def default_compose_files() -> tuple[Path, ...]:
    raw = os.environ.get("COMPOSE_FILE", "").strip()
    if raw:
        parts = [part for part in raw.split(os.pathsep) if part.strip()]
        if parts:
            return tuple(Path(part).expanduser() for part in parts)
    return (deploy_dir() / "compose.yaml",)


def canonical(path: Path | str) -> Path:
    return Path(path).expanduser().resolve()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(moment: datetime | None = None) -> str:
    value = utc_now() if moment is None else moment
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def utc_stamp(moment: datetime | None = None) -> str:
    value = utc_now() if moment is None else moment
    return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def assert_safe_output_dir(path: Path | str, *, label: str) -> Path:
    """Validate a backup/safety directory before anything is written to it.

    Refuses the filesystem root, the home directory, the repository root, any
    ancestor of the repository root, the deploy directory itself, and the
    secrets/certs directories. A dedicated subdirectory such as
    ``deploy/backups`` is allowed.
    """

    resolved = canonical(path)
    deploy = deploy_dir().resolve()
    repo = repo_root().resolve()
    forbidden = {
        Path("/").resolve(),
        Path.home().resolve(),
        repo,
        deploy,
    }
    if resolved in forbidden:
        raise DeployError(
            f"refusing to use {label} {resolved}: choose a dedicated directory"
        )
    if is_within(repo, resolved):
        raise DeployError(
            f"refusing to use {label} {resolved}: it is a parent of the repository"
        )
    for protected in (deploy / "secrets", deploy / "certs"):
        if resolved == protected.resolve() or is_within(resolved, protected):
            raise DeployError(
                f"refusing to use {label} {resolved}: it overlaps {protected.name}/"
            )
    if resolved.exists() and not resolved.is_dir():
        raise DeployError(f"{label} is not a directory: {resolved}")
    return resolved


def unique_directory(parent: Path, name: str) -> Path:
    candidate = parent / name
    counter = 1
    while candidate.exists():
        candidate = parent / f"{name}-{counter}"
        counter += 1
    return candidate


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Compose wrapper
# ---------------------------------------------------------------------------


@dataclass
class ComposeContext:
    compose_files: tuple[Path, ...]
    env_file: Path | None = None
    project_name: str | None = None
    docker_bin: str = "docker"

    @classmethod
    def create(
        cls,
        *,
        compose_files: Sequence[Path | str] | None = None,
        env_file: Path | str | None = None,
        project_name: str | None = None,
        docker_bin: str | None = None,
    ) -> "ComposeContext":
        raw_files = list(compose_files) if compose_files else list(default_compose_files())
        files = tuple(canonical(path) for path in raw_files)
        for path in files:
            if not path.is_file():
                raise DeployError(f"compose file not found: {path}")
        env_path = canonical(env_file) if env_file else None
        if env_path is not None and not env_path.is_file():
            raise DeployError(f"env file not found: {env_path}")
        return cls(
            compose_files=files,
            env_file=env_path,
            project_name=project_name or os.environ.get("COMPOSE_PROJECT_NAME") or None,
            docker_bin=docker_bin or os.environ.get("AC_DOCKER_BIN") or "docker",
        )

    def base_command(self) -> list[str]:
        command = [self.docker_bin, "compose"]
        if self.env_file is not None:
            command += ["--env-file", str(self.env_file)]
        for path in self.compose_files:
            command += ["-f", str(path)]
        if self.project_name:
            command += ["-p", self.project_name]
        return command

    def _run(
        self,
        args: Sequence[str],
        *,
        timeout: float,
        text: bool,
        capture_output: bool,
        input_path: Path | None = None,
        output_path: Path | None = None,
    ) -> subprocess.CompletedProcess:
        command = self.base_command() + list(args)
        stdin_handle = None
        stdout_handle = None
        try:
            if input_path is not None:
                stdin_handle = input_path.open("rb")
            if output_path is not None:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                stdout_handle = output_path.open("wb")
            stdout_target = stdout_handle if stdout_handle is not None else subprocess.PIPE
            return subprocess.run(
                command,
                cwd=str(deploy_dir()),
                stdin=stdin_handle if stdin_handle is not None else subprocess.DEVNULL,
                stdout=stdout_target,
                stderr=subprocess.PIPE,
                text=text,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise DeployError(
                f"required executable not found: {command[0]} (is Docker installed?)"
            ) from error
        except subprocess.TimeoutExpired as error:
            raise DeployError(
                f"command timed out after {timeout:.0f}s: {' '.join(command)}"
            ) from error
        finally:
            if stdin_handle is not None:
                stdin_handle.close()
            if stdout_handle is not None:
                stdout_handle.close()

    def run(
        self,
        args: Sequence[str],
        *,
        timeout: float = 120.0,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        result = self._run(
            args, timeout=timeout, text=True, capture_output=True
        )
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise DeployError(
                f"docker compose {' '.join(args)} failed (exit {result.returncode}): {detail}"
            )
        return result

    def run_bytes(
        self,
        args: Sequence[str],
        *,
        timeout: float = 600.0,
        input_path: Path | None = None,
        output_path: Path | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        result = self._run(
            args,
            timeout=timeout,
            text=False,
            capture_output=True,
            input_path=input_path,
            output_path=output_path,
        )
        if check and result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", "replace").strip()
            raise DeployError(
                f"docker compose {' '.join(args)} failed (exit {result.returncode}): {detail}"
            )
        return result

    def docker_run(
        self, args: Sequence[str], *, timeout: float = 60.0
    ) -> subprocess.CompletedProcess:
        command = [self.docker_bin] + list(args)
        try:
            return subprocess.run(
                command,
                cwd=str(deploy_dir()),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise DeployError(
                f"required executable not found: {self.docker_bin} (is Docker installed?)"
            ) from error
        except subprocess.TimeoutExpired as error:
            raise DeployError(
                f"command timed out after {timeout:.0f}s: {' '.join(command)}"
            ) from error


# ---------------------------------------------------------------------------
# Compose service state and volume archives
# ---------------------------------------------------------------------------


def running_services(ctx: ComposeContext) -> set[str]:
    result = ctx.run(
        ["ps", "--status", "running", "--services"], check=False, timeout=60
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise DeployError(
            f"cannot list running containers for this compose project: {detail}"
        )
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def service_images(ctx: ComposeContext, services: Iterable[str]) -> dict[str, str]:
    result = ctx.run(["config", "--format", "json"], timeout=60)
    try:
        config = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise DeployError(f"cannot parse docker compose config output: {error}") from error
    configured = config.get("services") or {}
    images: dict[str, str] = {}
    for service in services:
        image = (configured.get(service) or {}).get("image")
        if not isinstance(image, str) or not image.strip():
            raise DeployError(
                f"cannot resolve an image for service {service!r} from compose config"
            )
        images[service] = image.strip()
    return images


def assert_images_present(ctx: ComposeContext, services: Iterable[str]) -> None:
    images = service_images(ctx, services)
    for service, image in images.items():
        result = ctx.docker_run(["image", "inspect", image], timeout=30)
        if result.returncode != 0:
            raise DeployError(
                f"image for service {service} is not available locally: {image}. "
                "Run `docker compose build` (and/or pull) before backup/restore."
            )


def stop_services(ctx: ComposeContext, services: Sequence[str]) -> list[str]:
    stopped: list[str] = []
    for service in services:
        ctx.run(
            ["stop", "-t", str(COMPOSE_STOP_TIMEOUT_SECONDS), service],
            timeout=COMPOSE_STOP_TIMEOUT_SECONDS + 60,
        )
        stopped.append(service)
    return stopped


def wait_service_healthy(
    ctx: ComposeContext, service: str, *, timeout: float = HEALTH_TIMEOUT_SECONDS
) -> str:
    deadline = time.monotonic() + timeout
    last_state = "not-running"
    while time.monotonic() < deadline:
        listed = ctx.run(["ps", "-q", service], check=False, timeout=30)
        container_ids = [
            line.strip() for line in listed.stdout.splitlines() if line.strip()
        ]
        if container_ids:
            inspected = ctx.docker_run(
                [
                    "inspect",
                    "--format",
                    "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
                    container_ids[0],
                ],
                timeout=30,
            )
            last_state = inspected.stdout.strip() or inspected.stderr.strip() or "unknown"
            if last_state == "healthy":
                return last_state
            if last_state == "running":
                # Services without a healthcheck are considered ready.
                return last_state
            if last_state in {"unhealthy", "exited", "dead"}:
                raise DeployError(
                    f"service {service} is {last_state} after restart; "
                    "run `docker compose ps` and inspect its logs"
                )
        time.sleep(1.5)
    raise DeployError(
        f"timed out after {timeout:.0f}s waiting for {service} to become healthy "
        f"(last state: {last_state})"
    )


def start_services(
    ctx: ComposeContext, services: Sequence[str], *, wait: bool = True
) -> list[str]:
    started: list[str] = []
    ordered = [service for service in RESTART_ORDER if service in services]
    for service in ordered:
        ctx.run(["start", service], timeout=60)
        started.append(service)
        if wait:
            wait_service_healthy(ctx, service)
    return started


def archive_volume(
    ctx: ComposeContext, spec: VolumeSpec, destination: Path
) -> dict:
    """Archive one configured volume via the service's read-only tar one-off.

    The archive is streamed to ``destination`` on the host; no host path is
    mounted into the container and no temporary file is written inside the
    volume.
    """

    tar_command = [
        "run",
        "--rm",
        "--no-deps",
        "-T",
        "--entrypoint",
        "tar",
        spec.service,
        "-C",
        spec.container_path,
    ]
    for pattern in spec.excludes:
        tar_command.append(f"--exclude={pattern}")
    tar_command.extend(["-czf", "-"])
    tar_command.append(".")
    result = ctx.run_bytes(
        tar_command,
        timeout=600,
        output_path=destination,
    )
    if result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise DeployError(
            f"failed to archive {spec.key} via service {spec.service}: {detail}"
        )
    if not destination.is_file() or destination.stat().st_size == 0:
        raise DeployError(f"archive for {spec.key} is empty: {destination}")
    members = inspect_archive(destination, strict_links=False)
    return {
        "key": spec.key,
        "service": spec.service,
        "containerPath": spec.container_path,
        "file": destination.name,
        "sha256": sha256_file(destination),
        "bytes": destination.stat().st_size,
        "members": len(members),
    }


def inspect_archive(path: Path, *, strict_links: bool) -> list[str]:
    """Validate tar members and return their names.

    Rejects absolute member names, ``..`` traversal components, device/FIFO
    members and unreadable/corrupt archives. With ``strict_links`` (used by
    restore) symlink and hardlink targets that are absolute or escape the
    archive root are rejected as well.
    """

    names: list[str] = []
    try:
        with tarfile.open(path, mode="r:gz") as archive:
            for member in archive.getmembers():
                name = member.name
                if not isinstance(name, str) or not name or "\x00" in name:
                    raise DeployError(f"archive {path.name} has an invalid member name")
                if name.startswith("/") or name.startswith("\\"):
                    raise DeployError(
                        f"archive {path.name} contains an absolute path: {name!r}"
                    )
                parts = Path(name).parts
                if any(part == ".." for part in parts):
                    raise DeployError(
                        f"archive {path.name} contains path traversal: {name!r}"
                    )
                if member.ischr() or member.isblk() or member.isfifo() or member.isdev():
                    raise DeployError(
                        f"archive {path.name} contains a device/FIFO member: {name!r}"
                    )
                if strict_links and (member.issym() or member.islnk()):
                    target = member.linkname
                    if not target or target.startswith("/") or ".." in Path(target).parts:
                        raise DeployError(
                            f"archive {path.name} contains an unsafe link {name!r} -> {target!r}"
                        )
                names.append(name)
    except DeployError:
        raise
    except (tarfile.TarError, OSError, EOFError) as error:
        raise DeployError(f"invalid tar archive {path}: {error}") from error
    if not names:
        raise DeployError(f"archive is empty: {path}")
    return names


def wipe_volume(ctx: ComposeContext, spec: VolumeSpec) -> None:
    """Delete only the contents of a configured volume mount.

    Runs as the service user inside the volume's mount; ``find -delete`` does
    not follow symlinks and never leaves ``spec.container_path``.
    """

    ctx.run(
        [
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "--entrypoint",
            "find",
            spec.service,
            spec.container_path,
            "-mindepth",
            "1",
            "-delete",
        ],
        timeout=300,
    )


def extract_volume(ctx: ComposeContext, spec: VolumeSpec, archive: Path) -> None:
    """Extract a validated archive into a configured volume mount."""

    ctx.run_bytes(
        [
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "--entrypoint",
            "tar",
            spec.service,
            "-xzf",
            "-",
            "-C",
            spec.container_path,
        ],
        timeout=600,
        input_path=archive,
    )


# ---------------------------------------------------------------------------
# Backup sets and manifests
# ---------------------------------------------------------------------------


def write_manifest(directory: Path, manifest: Mapping) -> Path:
    path = directory / MANIFEST_NAME
    path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return path


def read_manifest(directory: Path) -> dict:
    path = directory / MANIFEST_NAME
    if not path.is_file():
        raise DeployError(f"backup manifest not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DeployError(f"cannot read backup manifest {path}: {error}") from error
    if not isinstance(data, dict):
        raise DeployError(f"backup manifest {path} is not a JSON object")
    return data


def validate_manifest(manifest: Mapping, directory: Path, *, strict_links: bool) -> list[Mapping]:
    """Validate a backup manifest and every archive it references.

    Returns the validated volume entries in canonical VOLUME_SPECS order.
    Performs no mutation and needs no Docker daemon.
    """

    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise DeployError(
            f"unsupported backup manifest schema {manifest.get('schema')!r}; "
            f"expected {MANIFEST_SCHEMA!r}"
        )
    volumes = manifest.get("volumes")
    if not isinstance(volumes, list) or not volumes:
        raise DeployError("backup manifest has no volumes")
    by_key: dict[str, Mapping] = {}
    for entry in volumes:
        if not isinstance(entry, dict):
            raise DeployError("backup manifest volume entry is not an object")
        key = entry.get("key")
        if not isinstance(key, str) or key not in VOLUME_BY_KEY:
            raise DeployError(f"backup manifest references unknown volume: {key!r}")
        if key in by_key:
            raise DeployError(f"backup manifest lists volume {key!r} more than once")
        by_key[key] = entry
    expected_keys = {spec.key for spec in VOLUME_SPECS}
    if set(by_key) != expected_keys:
        missing = sorted(expected_keys - set(by_key))
        extra = sorted(set(by_key) - expected_keys)
        raise DeployError(
            f"backup manifest volume set mismatch (missing={missing}, extra={extra})"
        )
    validated: list[Mapping] = []
    for spec in VOLUME_SPECS:
        entry = by_key[spec.key]
        if entry.get("service") != spec.service:
            raise DeployError(
                f"backup manifest entry {spec.key} has unexpected service {entry.get('service')!r}"
            )
        if entry.get("containerPath") != spec.container_path:
            raise DeployError(
                f"backup manifest entry {spec.key} has unexpected containerPath "
                f"{entry.get('containerPath')!r}"
            )
        filename = entry.get("file")
        if filename != spec.filename:
            raise DeployError(
                f"backup manifest entry {spec.key} has unexpected file {filename!r}"
            )
        archive_path = directory / spec.filename
        if not archive_path.is_file() or archive_path.is_symlink():
            raise DeployError(f"backup archive is missing or not a regular file: {archive_path}")
        expected_sha = entry.get("sha256")
        if not isinstance(expected_sha, str) or len(expected_sha) != 64:
            raise DeployError(f"backup manifest entry {spec.key} has an invalid sha256")
        actual_sha = sha256_file(archive_path)
        if actual_sha != expected_sha:
            raise DeployError(
                f"checksum mismatch for {spec.filename}: manifest {expected_sha} != actual {actual_sha}"
            )
        expected_bytes = entry.get("bytes")
        if not isinstance(expected_bytes, int) or archive_path.stat().st_size != expected_bytes:
            raise DeployError(
                f"size mismatch for {spec.filename}: manifest {expected_bytes} != actual "
                f"{archive_path.stat().st_size}"
            )
        inspect_archive(archive_path, strict_links=strict_links)
        validated.append(entry)
    return validated


def create_backup_set(
    ctx: ComposeContext,
    destination: Path,
    *,
    quiesce: bool = True,
    restart: bool = True,
    leave_stopped: bool = False,
    kind: str = "backup",
    note: str | None = None,
) -> dict:
    """Create a verified backup set at ``destination``.

    With ``quiesce`` the writer services (coordinator, node-runner) are stopped
    for the duration of the archive. Services that were running are restarted
    (coordinator first, then node-runner) unless ``leave_stopped`` is set.
    On any failure the partial destination is removed and previously stopped
    services are restarted before the error is raised.
    """

    destination = canonical(destination)
    if destination.exists():
        raise DeployError(f"backup set directory already exists: {destination}")
    if destination.parent.exists() and not destination.parent.is_dir():
        raise DeployError(f"backup parent is not a directory: {destination.parent}")
    destination.parent.mkdir(parents=True, exist_ok=True)

    assert_images_present(ctx, [spec.service for spec in VOLUME_SPECS])

    before_running = running_services(ctx)
    to_quiesce = [
        service
        for service in QUIESCE_SERVICES
        if service in before_running
    ] if quiesce else []
    stopped: list[str] = []
    started: list[str] = []
    temp_dir = destination.parent / f".{destination.name}.tmp-{os.getpid()}"
    if temp_dir.exists():
        shutil.rmtree(temp_dir)
    temp_dir.mkdir(mode=0o700)
    try:
        # Stop node-runner before coordinator so an in-flight turn does not
        # observe a disappearing coordinator while it is being quiesced.
        stop_order = [svc for svc in ("node-runner", "coordinator") if svc in to_quiesce]
        for service in stop_order:
            stop_services(ctx, [service])
            stopped.append(service)
        entries = []
        for spec in VOLUME_SPECS:
            target = temp_dir / spec.filename
            entry = archive_volume(ctx, spec, target)
            inspect_archive(target, strict_links=False)
            entries.append(entry)
        manifest = {
            "schema": MANIFEST_SCHEMA,
            "createdAt": utc_iso(),
            "kind": kind,
            "note": note,
            "composeFiles": [path.name for path in ctx.compose_files],
            "volumes": entries,
            "quiescedServices": stopped,
            "restartedServices": [],
            "leftStopped": bool(leave_stopped),
        }
        write_manifest(temp_dir, manifest)
        os.replace(temp_dir, destination)
        if stopped and restart and not leave_stopped:
            started = start_services(ctx, stopped)
        manifest["restartedServices"] = started
        manifest["leftStopped"] = bool(stopped and (leave_stopped or not restart))
        write_manifest(destination, manifest)
        return manifest
    except Exception:
        # Remove only the partial directory this run created.
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        if stopped and restart and not leave_stopped:
            try:
                start_services(ctx, stopped)
            except DeployError:
                pass
        raise


def format_bytes(size: int) -> str:
    units = ("B", "KiB", "MiB", "GiB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{size} B"
