"""Host-local project discovery, path safety and explicit profile validation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit, urlunsplit

from node.acceptance_mapping import load_mapped_assertions, parent_id
from node.core.application.verifier import load_assertion_pack
from node.delivery_profiles import resolve_project_delivery_profiles
from node.test_runs import TestConfigError, TestSuiteRunner
from node.workspace.project_profile import (
    ProjectProfile,
    ProjectProfileError,
    load_project_profile,
)

from .errors import HostError

PROJECT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,63}$")
NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
HOST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")

PROFILE_CANDIDATES = (
    ".sinan/project.json",
    ".agentconsistency/project.json",
    "project-profile.json",
    "sinan.project.json",
)
MAX_PROFILE_CANDIDATES = 24
MAX_DIRECTORY_ENTRIES = 500


def paths_overlap(first: Path, second: Path) -> bool:
    """Return True when two canonical paths are equal or nested."""
    a = Path(first).resolve()
    b = Path(second).resolve()
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["LC_ALL"] = "C"
    return env


def _git(path: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(path), *args],
            capture_output=True,
            text=True,
            timeout=10,
            env=_git_env(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_top_level(path: Path) -> Path | None:
    result = _git(path, "rev-parse", "--show-toplevel")
    if result is None or result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        return Path(result.stdout.strip()).resolve()
    except OSError:
        return None


def _git_dirty(path: Path) -> bool:
    # Even status can update the index or invoke project-configured helpers.
    # Inspect names only and disable clean/process filters for this one call.
    names = _git(
        path, "config", "--null", "--name-only", "--get-regexp", r"^filter\..*\.(clean|process)$"
    )
    if names is None or names.returncode not in {0, 1}:
        return False
    options = [
        "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}"
    ]
    for name in names.stdout.split("\0"):
        if name:
            options.extend(["-c", f"{name}=", "-c", f"{name.rsplit('.', 1)[0]}.required=false"])
    result = _git(path, *options, "status", "--porcelain", "--ignore-submodules=all", "--no-renames")
    return bool(result is not None and result.returncode == 0 and result.stdout.strip())


def sanitize_remote_identity(raw: str | None) -> str | None:
    """Strip credentials and transport details from a Git remote URL.

    SCP-like remotes (``git@host:team/repo.git``) keep only the normal user
    part; URL remotes drop userinfo, query and fragment. Local path remotes
    are not portable identities and return ``None``.
    """

    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value or _CONTROL_RE.search(value):
        return None
    if value.startswith("/") or _WINDOWS_DRIVE_RE.match(value) or value.startswith("."):
        return None
    if _SCHEME_RE.match(value):
        try:
            parsed = urlsplit(value)
        except ValueError:
            return None
        if parsed.scheme.lower() == "file" or not parsed.hostname:
            return None
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        try:
            port = f":{parsed.port}" if parsed.port is not None else ""
        except ValueError:
            port = ""
        cleaned = urlunsplit(
            (parsed.scheme.lower(), f"{host}{port}", parsed.path, "", "")
        )
        return cleaned[:240] if len(cleaned) <= 240 else None
    # SCP-like remote: strip whitespace/control and bound the value.
    if " " in value or "\t" in value:
        return None
    return value[:240] if len(value) <= 240 else None


def _source_label(path: Path) -> str:
    raw = path.name or "project"
    cleaned = _CONTROL_RE.sub("", raw).strip()
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "project"
    return cleaned[:80]


def source_fingerprint(path: Path, kind: str, git_root: Path | None) -> str:
    material = f"{kind}\0{path}\0{git_root or ''}".encode("utf-8")
    return "sha256:" + hashlib.sha256(material).hexdigest()


def inspect_source(
    raw_path: Any,
    *,
    requested_kind: str | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Validate and describe a local project directory (read-only).

    The returned fingerprint binds the immutable local binding to this exact
    directory; the coordinator never receives the path itself.
    """

    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise HostError("INVALID_PATH", "path must be a non-empty directory path")
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        raise HostError("INVALID_PATH", "path must be absolute")
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as error:
        raise HostError("PATH_NOT_FOUND", "directory does not exist", status=404) from error
    except OSError as error:
        raise HostError("INVALID_PATH", f"cannot resolve path: {error}") from error
    if not resolved.is_dir():
        raise HostError("NOT_A_DIRECTORY", "path is not a directory", status=422)
    home_path = (home or Path.home()).resolve()
    if resolved == Path(resolved.anchor):
        raise HostError(
            "UNSAFE_PATH",
            "filesystem root cannot be registered as a project",
            status=422,
        )
    if resolved == home_path or home_path.is_relative_to(resolved):
        raise HostError(
            "UNSAFE_PATH",
            "home directory or an ancestor of it is too broad to register as a project",
            status=422,
        )
    if requested_kind not in (None, "git", "folder"):
        raise HostError("INVALID_REQUEST", "kind must be git, folder or omitted")

    warnings: list[dict[str, str]] = []
    top = _git_top_level(resolved)
    inside_git = top is not None
    at_git_root = inside_git and top == resolved
    if requested_kind == "git" and not at_git_root:
        raise HostError(
            "GIT_SUBDIRECTORY",
            "selected directory is inside a Git repository but is not its root; "
            "select the repository root or register it as a folder project",
            status=422,
            details={"gitRoot": str(top) if top is not None else None},
        )
    if requested_kind is None:
        kind = "git" if at_git_root else "folder"
    else:
        kind = requested_kind
    if inside_git and not at_git_root:
        warnings.append(
            {
                "code": "GIT_SUBDIRECTORY_FOLDER_MODE",
                "message": (
                    "selected directory is inside a Git repository; it will run "
                    "as a folder project with isolated copies only"
                ),
            }
        )
    elif inside_git and kind == "folder":
        warnings.append(
            {
                "code": "FOLDER_GIT_OVERRIDE",
                "message": "Git root will be treated as a folder project (copy-only workspaces)",
            }
        )
    nested_repos: list[str] = []
    if kind == "folder":
        try:
            children = sorted(resolved.iterdir(), key=lambda item: item.name.lower())
        except OSError as error:
            raise HostError("INVALID_PATH", f"cannot list directory: {error}") from error
        for child in children[:MAX_DIRECTORY_ENTRIES]:
            if child.name == ".git":
                continue
            try:
                if child.is_dir() and (child / ".git").exists():
                    nested_repos.append(child.name)
            except OSError:
                continue
            if len(nested_repos) >= 16:
                break
        if nested_repos and not (inside_git and not at_git_root):
            warnings.append(
                {
                    "code": "FOLDER_CONTAINS_GIT_REPOS",
                    "message": (
                        "folder contains nested Git repositories; only the "
                        "selected directory is the project boundary"
                    ),
                    "repositories": nested_repos,
                }
            )
    remote = None
    dirty = False
    if at_git_root:
        remote_result = _git(resolved, "config", "--get", "remote.origin.url")
        if remote_result is not None and remote_result.returncode == 0:
            remote = sanitize_remote_identity(remote_result.stdout)
        dirty = _git_dirty(resolved)
        if dirty:
            warnings.append(
                {
                    "code": "GIT_DIRTY",
                    "message": "repository has uncommitted changes; new work starts from a clean baseline",
                }
            )
    git_root = top if at_git_root else None
    fingerprint = source_fingerprint(resolved, kind, git_root)
    return {
        "path": resolved,
        "source_label": _source_label(resolved),
        "kind": kind,
        "git_root": top,
        "git_remote_identity": remote,
        "fingerprint": fingerprint,
        "inside_git": inside_git,
        "at_git_root": at_git_root,
        "requires_folder_mode": inside_git and not at_git_root,
        "dirty": dirty,
        "nested_git_repos": nested_repos,
        "warnings": warnings,
    }


def _relative_label(path: Path, root: Path) -> str | None:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return None


def discover_profile_candidates(source: Path) -> list[Path]:
    """Return known/explicit candidate profile files inside a project.

    Detection is *not* trust: candidates are returned for operator selection
    and are only loaded during preview/validation. Nothing is auto-selected
    or started without an explicit profile path in the add request.
    """

    root = Path(source).resolve()
    seen: set[Path] = set()
    candidates: list[Path] = []
    for relative in PROFILE_CANDIDATES:
        candidate = (root / relative).resolve()
        if candidate in seen or not candidate.is_file():
            continue
        if not candidate.is_relative_to(root):
            continue
        seen.add(candidate)
        candidates.append(candidate)
    sinan_dir = root / ".sinan"
    if sinan_dir.is_dir():
        try:
            for candidate in sorted(sinan_dir.glob("*.json")):
                resolved = candidate.resolve()
                if resolved in seen or not resolved.is_file():
                    continue
                if not resolved.is_relative_to(root):
                    continue
                seen.add(resolved)
                candidates.append(resolved)
                if len(candidates) >= MAX_PROFILE_CANDIDATES:
                    break
        except OSError:
            pass
    return candidates[:MAX_PROFILE_CANDIDATES]


def _load_profile_specs(profile: ProjectProfile) -> list[Any]:
    if not profile.assertion_packs:
        raise HostError(
            "PROFILE_INVALID",
            "project profile must define at least one assertion pack; "
            "unverifiable projects are not started",
            status=422,
        )
    paths = [str(path) for path in profile.assertion_packs]
    try:
        if profile.assertion_mapping is not None:
            specs = load_mapped_assertions(paths, str(profile.assertion_mapping))
        else:
            specs = []
            for pack in profile.assertion_packs:
                specs.extend(load_assertion_pack(pack))
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise HostError(
            "PROFILE_INVALID",
            f"assertion pack validation failed: {error}",
            status=422,
        ) from error
    if not specs:
        raise HostError(
            "PROFILE_INVALID",
            "project profile produced no assertions for the selected source",
            status=422,
        )
    return specs


def validate_profile_for_source(
    profile_path: Path,
    *,
    source: dict[str, Any],
    explicit: bool = False,
) -> dict[str, Any]:
    """Validate an operator-selected profile against the selected source."""

    resolved = Path(profile_path).expanduser().resolve()
    if not resolved.is_file():
        raise HostError(
            "PROFILE_NOT_FOUND",
            "project profile does not exist",
            status=404,
        )
    source_path = source["path"]
    try:
        profile = load_project_profile(resolved)
    except ProjectProfileError as error:
        raise HostError(
            "PROFILE_INVALID",
            f"invalid project profile: {error}",
            status=422,
        ) from error
    if profile.source is not None:
        profile_source = profile.source.resolve()
        if profile_source != source_path:
            raise HostError(
                "PROFILE_SOURCE_MISMATCH",
                "project profile source does not match the selected directory",
                status=422,
                details={"expected": "selected directory"},
            )
    specs = _load_profile_specs(profile)
    try:
        resolve_project_delivery_profiles(profile)
    except Exception as error:
        raise HostError(
            "PROFILE_INVALID",
            f"invalid deliveryProfiles: {error}",
            status=422,
        ) from error
    if profile.test_runner_config is not None:
        try:
            TestSuiteRunner.from_path(profile.test_runner_config)
        except (TestConfigError, OSError, ValueError) as error:
            raise HostError(
                "PROFILE_INVALID",
                f"invalid testRunnerConfig: {error}",
                status=422,
            ) from error
    for label, path in (
        ("outputDir", profile.output_dir),
        ("workspace.worktreeRoot", profile.worktree_root),
    ):
        if path is not None and paths_overlap(path, source_path):
            raise HostError(
                "PROFILE_PATH_OVERLAP",
                f"profile {label} must stay outside the project source directory",
                status=422,
            )
    grouped: dict[str, int] = {}
    for spec in specs:
        acceptance_id = parent_id(spec) or str(spec.assertion_id).split("-", 1)[0].upper()
        grouped[acceptance_id] = grouped.get(acceptance_id, 0) + 1
    acceptance_catalog = [
        {"acceptanceId": key, "assertionCount": count}
        for key, count in sorted(grouped.items())
    ][:32]
    relative = _relative_label(resolved, source_path)
    return {
        "path": str(resolved),
        "relativePath": relative,
        "explicit": explicit,
        "projectId": profile.project_id,
        "assertionPackCount": len(profile.assertion_packs),
        "assertionCount": len(specs),
        "acceptanceCatalog": acceptance_catalog,
        "deliveryProfiles": list(profile.delivery_profiles),
        "allowedModes": list(profile.allowed_workspace_modes),
        "defaultMode": profile.default_workspace_mode or "auto",
        "outputDir": str(profile.output_dir) if profile.output_dir is not None else None,
        "worktreeRoot": (
            str(profile.worktree_root) if profile.worktree_root is not None else None
        ),
        "hasTestRunner": profile.test_runner_config is not None,
        "summary": profile.summary(),
        "warnings": [],
    }


def suggested_checks(root: Path) -> list[dict[str, str]]:
    """Offer fixed hints from top-level filenames, never commands or grants."""
    hints = []
    for marker, kind in (
        ("pyproject.toml", "Python"), ("package.json", "JavaScript"),
        ("Cargo.toml", "Rust"), ("go.mod", "Go"), ("pom.xml", "Java"),
        ("build.gradle", "Java"), ("build.gradle.kts", "Java"),
        ("setup.py", "Python"), ("setup.cfg", "Python"), ("requirements.txt", "Python"),
        ("README.md", "Markdown"),
    ):
        candidate = root / marker
        try:
            if not candidate.is_symlink() and candidate.is_file():
                hints.append({"marker": marker, "kind": kind})
        except OSError:
            continue
    return hints


def preview_profile_candidates(source: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for candidate in discover_profile_candidates(source["path"]):
        try:
            info = validate_profile_for_source(candidate, source=source)
            candidates.append({"valid": True, "error": None, **info})
        except HostError as error:
            candidates.append(
                {
                    "valid": False,
                    "error": {"code": error.code, "message": error.message},
                    "path": str(candidate),
                    "relativePath": _relative_label(candidate, source["path"]),
                    "projectId": None,
                    "assertionPackCount": 0,
                    "assertionCount": 0,
                    "acceptanceCatalog": [],
                }
            )
    return candidates


def list_directories(path: str | None, *, home: Path | None = None) -> dict[str, Any]:
    """Bounded directory-only listing for the Host-local directory chooser."""

    home_path = (home or Path.home()).resolve()
    if path is None or path == "":
        target = home_path
    else:
        if not isinstance(path, str) or "\x00" in path:
            raise HostError("INVALID_PATH", "path must be a directory path")
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            raise HostError("INVALID_PATH", "path must be absolute")
        try:
            target = candidate.resolve(strict=True)
        except FileNotFoundError as error:
            raise HostError("PATH_NOT_FOUND", "directory does not exist", status=404) from error
        except OSError as error:
            raise HostError("INVALID_PATH", f"cannot resolve path: {error}") from error
        if not target.is_dir():
            raise HostError("NOT_A_DIRECTORY", "path is not a directory", status=422)
    entries: list[dict[str, Any]] = []
    truncated = False
    try:
        children = sorted(
            (child for child in target.iterdir() if child.name != ".git"),
            key=lambda item: (item.name.startswith("."), item.name.lower()),
        )
    except OSError as error:
        raise HostError("DIRECTORY_UNREADABLE", f"cannot list directory: {error}", status=403) from error
    for child in children:
        try:
            if not child.is_dir() or child.name.startswith("."):
                continue
            resolved = child.resolve()
        except OSError:
            continue
        if len(entries) >= MAX_DIRECTORY_ENTRIES:
            truncated = True
            break
        entries.append(
            {
                "name": child.name,
                "path": str(resolved),
                "hidden": child.name.startswith("."),
                "isGitRoot": (resolved / ".git").exists(),
            }
        )
    parent = target.parent if target != target.parent else None
    return {
        "path": str(target),
        "parent": str(parent) if parent is not None else None,
        "home": str(home_path),
        "entries": entries,
        "truncated": truncated,
    }
