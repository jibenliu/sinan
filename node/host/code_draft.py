"""Offer fixed code checks and probe only explicitly selected modules."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from dataclasses import dataclass, replace
from itertools import combinations
from pathlib import Path
from typing import Any

from node.assertion_pack import validate_pack
from node.core.domain.code_starter import separate_roots, setup_path
from node.core.domain.module_impact import MAX_JOINT_MODULES, scan_dependencies
from node.starter_tests import starter_command, starter_runtime_files
from node.test_runs import MAX_CASES, MAX_TEST_FILE_BYTES, MAX_TEST_SOURCE_BYTES, TestSuiteRunner, adapter_digest
from node.workspace import LocalWorkspaceManager, WorkspaceError

from .code_adapters import CodeAdapter
from .discovery import validate_profile_for_source
from .profile_draft import ProfileDraft, stale_draft, workspace_extra_assertions

# Labels describe built-in discovery. Registered adapters supply one fixed
# path. Nothing from a repository is interpolated into launcher argv.
_COMMANDS = {
    "unittest": "python -m unittest discover -s tests",
    "node-test": "node --test tests/*.test.{js,cjs,mjs}",
    "pytest": "python -m pytest tests",
}
_MARKERS = {
    "unittest": {"pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"},
    "node-test": {"package.json"},
    "pytest": {"pytest.ini", ".pytest.ini"},
}
_SUFFIXES = {"unittest": (".py",), "node-test": (".js", ".mjs", ".cjs"), "pytest": (".py",)}
_MAX_MODULES = 8
_MODULE_BOUNDARIES = {
    "src", "tests", "build", "dist", "target", "out", "vendor", "node_modules", "venv", "__pycache__", "coverage",
}
_MAX_ENTRIES = 4096
_MAX_BYTES = 64 * 1024 * 1024
_TIMEOUT = 30


@dataclass(frozen=True)
class CodeDraft:
    engine: str
    revision: str | None
    command: tuple[str, ...]
    file_count: int
    blocked: str | None
    adapter: CodeAdapter | None = None
    executable_digest: str | None = None
    cwd: str = "."
    related: tuple[CodeDraft, ...] = ()

    @property
    def modules(self) -> tuple[CodeDraft, ...]:
        return (self, *self.related)

    @property
    def validation_revision(self) -> str | None:
        if not self.related:
            return self.revision
        # The first entry owns the write scope. Peer order determines suite IDs.
        inputs = ["joint-v1", *(module.revision for module in self.modules)]
        return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()

    @property
    def write(self) -> str:
        return self.adapter.write if self.adapter else (Path(self.cwd) / "src").as_posix() + "/"

    @property
    def tests(self) -> str:
        return self.adapter.tests if self.adapter else (Path(self.cwd) / "tests").as_posix() + "/"

    def preview(self) -> dict[str, Any]:
        extra = {}
        if self.adapter:
            extra = {"label": self.adapter.label, "marker": self.adapter.marker,
                     "isolation": "operator", "report": self.adapter.report}
            if self.adapter.example_function:
                extra["exampleFunction"] = self.adapter.example_function
                if self.adapter.integer_range:
                    extra["exampleIntegerRange"] = list(self.adapter.integer_range)
        return {
            **extra, "engine": self.engine, "revision": self.revision,
            "command": "Host adapter" if self.adapter else _COMMANDS[self.engine],
            "cwd": self.cwd, "testPaths": [self.tests], "writePaths": [self.write],
            "timeoutSeconds": _TIMEOUT, "testFileCount": self.file_count,
            "status": "blocked" if self.blocked else "ready", "reasonCode": self.blocked,
        }

    def config(self, digest: str | None = None, *, sources: list[str] | None = None) -> dict[str, Any]:
        """Additional source roots grant read access only to sandboxed built-ins."""
        suite = {
            "command": list(self.command), "cwd": self.cwd, "testPaths": [self.tests],
            "report": self.adapter.report if self.adapter else "json", "timeoutSeconds": _TIMEOUT,
        }
        if sources and len(sources) > 1 and not self.adapter:
            suite["readSources"] = [root for root in sources if root != self.write]
        if self.executable_digest:
            suite["pinnedAdapterDigest"] = self.executable_digest
        if digest:
            suite["pinnedTestSourceDigest"] = digest
            if self.adapter and self.adapter.example_function:
                suite["exampleFunction"] = self.adapter.example_function
                if self.adapter.integer_range:
                    suite["exampleIntegerRange"] = list(self.adapter.integer_range)
        return {"suites": {self.engine: suite}}


def _tree(root: Path) -> tuple[dict[str, int], str, str | None]:
    """Read bounded names and metadata only. Bind edits even below the root."""
    files: dict[str, int] = {}
    metadata = []
    total = tests = 0
    pending = [root]
    while pending:
        path = pending.pop()
        info = path.lstat()
        rel = path.relative_to(root).as_posix()
        metadata.append((rel, info.st_dev, info.st_ino, info.st_mode, info.st_size,
                         info.st_mtime_ns, info.st_ctime_ns))
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(path) as entries:
                for entry in entries:
                    if entry.name == ".git":
                        continue
                    if len(metadata) + len(pending) >= _MAX_ENTRIES:
                        return files, "", "TOO_LARGE"
                    pending.append(Path(entry.path))
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return files, "", "UNSAFE_TREE"
        else:
            files[rel] = info.st_size
            total += info.st_size
            if rel.startswith("tests/"):
                tests += info.st_size
                if info.st_size > MAX_TEST_FILE_BYTES or tests > MAX_TEST_SOURCE_BYTES:
                    return files, "", "TOO_LARGE"
            if total > _MAX_BYTES:
                return files, "", "TOO_LARGE"
    digest = hashlib.sha256(json.dumps(sorted(metadata)).encode()).hexdigest()
    return files, digest, None


def _matches(engine: str, path: str) -> bool:
    if not path.startswith("tests/"):
        return False
    name = path.rsplit("/", 1)[-1]
    if engine == "unittest":
        return name.startswith("test") and name.endswith(".py")
    if engine == "pytest":
        return (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py")
    return name.endswith((".test.js", ".test.cjs", ".test.mjs"))


def _nested_modules(files: dict[str, int]) -> dict[str, dict[str, int]]:
    """Group files under the first src or tests directory, never inside another such root."""
    modules: dict[str, dict[str, int]] = {}
    for path, size in files.items():
        parts = path.split("/")
        for index, part in enumerate(parts[:-1]):
            if part.casefold() not in _MODULE_BOUNDARIES:
                continue
            if index and part in {"src", "tests"}:
                cwd = "/".join(parts[:index])
                if setup_path(f"{cwd}/tests/", directory=True):
                    modules.setdefault(cwd, {})["/".join(parts[index:])] = size
            break
    return modules


def _choices(cwd: str, files: dict[str, int], engines: set[str], adapters: tuple[CodeAdapter, ...],
             error: str | None) -> list[CodeDraft]:
    registered = {item.engine: item for item in adapters}
    choices = []
    if cwd != "." and not error:
        sizes = [size for path, size in files.items() if path.startswith("tests/")]
        if max(sizes, default=0) > MAX_TEST_FILE_BYTES or sum(sizes) > MAX_TEST_SOURCE_BYTES:
            error = "TOO_LARGE"
    for engine in (*_SUFFIXES, *registered):
        adapter = registered.get(engine)
        if adapter:
            if adapter.marker not in files:
                continue
            implementation = any(path.startswith(adapter.write) for path in files)
            count = sum(path.startswith(adapter.tests) and path.endswith(adapter.suffix) for path in files)
        else:
            implementation = any(path.startswith("src/") and path.endswith(_SUFFIXES[engine]) for path in files)
            count = sum(_matches(engine, path) for path in files)
            if cwd != "." and not (implementation and count):
                continue
            if engine not in engines and not count and (engine == "pytest" or not implementation):
                continue
        reason = error
        if not reason and not implementation:
            reason = "SOURCE_MISSING"
        elif not reason and not count:
            reason = "TESTS_MISSING"
        elif not reason and count > MAX_CASES:
            reason = "TOO_LARGE"
        choices.append(CodeDraft(engine, None, (), count, reason, adapter, cwd=cwd))
    return choices


def _tool(root: Path, draft: CodeDraft) -> tuple[tuple[str, ...], str | None, list[tuple]]:
    if draft.adapter:
        dependencies = draft.adapter.check_files()
        command = (str(draft.adapter.executable),)
        executable_digest = adapter_digest(draft.adapter.executable)
    else:
        command = tuple(starter_command(draft.engine))
        dependencies = starter_runtime_files(draft.engine)
        executable_digest = None
    # Replacing a runtime or launcher between review and activation
    # invalidates the selection as well as changing the project.
    runtime = []
    for dependency in dependencies:
        path = dependency.resolve(strict=True)
        info = path.stat()
        if path.is_relative_to(root) or not stat.S_ISREG(info.st_mode):
            raise ValueError("invalid tool location")
        runtime.append((str(path), info.st_ino, info.st_ctime_ns, info.st_size))
    return command, executable_digest, runtime


def code_drafts(source: dict[str, Any], writable: bool, adapters: tuple[CodeAdapter, ...] = ()) -> list[CodeDraft]:
    root = source["path"]
    engines = {key for key, markers in _MARKERS.items()
               if any(os.path.lexists(root / name) for name in markers)}
    try:
        files, tree, error = _tree(root)
    except OSError:
        files, tree, error = {}, "", "UNSAFE_TREE"
    reason = error if writable else "READ_ONLY"
    choices = _choices(".", files, engines, adapters, reason)
    nested = []
    count = 0
    for cwd, paths in sorted(_nested_modules(files).items()):
        matched = _choices(cwd, paths, set(), (), reason)
        if not matched:
            continue
        count += 1
        if count > _MAX_MODULES:
            # Do not silently make the first eight look like the whole project.
            nested = [replace(nested[0], blocked=reason or "TOO_LARGE")]
            break
        nested.extend(matched)
    proposals = []
    tools = {}
    for draft in choices + nested:
        if draft.blocked:
            proposals.append(draft)
            continue
        engine = draft.engine
        if engine not in tools:
            try:
                tools[engine] = _tool(root, draft)
            except (OSError, ValueError):
                tools[engine] = None
        if tools[engine] is None:
            if engine == "pytest":
                marked = engine in engines if draft.cwd == "." else any(
                    f"{draft.cwd}/{marker}" in files for marker in _MARKERS[engine]
                )
                if not marked:
                    continue
            proposals.append(replace(draft, blocked="RUNTIME_UNAVAILABLE"))
            continue
        command, executable_digest, runtime = tools[engine]
        inputs = [
            "code-v2", repr(draft.adapter), executable_digest, source["fingerprint"], source["git_remote_identity"],
            source["dirty"], source["warnings"], tree, engine, command, runtime,
        ]
        if draft.cwd != ".":
            inputs.append(draft.cwd)
        revision = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
        proposals.append(replace(draft, revision=revision, command=command, executable_digest=executable_digest))
    return proposals


def _single_draft(drafts: list[CodeDraft], revision: Any) -> CodeDraft:
    if isinstance(revision, str) and len(revision) == 64:
        for draft in drafts:
            if not draft.blocked and draft.revision == revision:
                return draft
    raise stale_draft()


def select_draft(drafts: list[CodeDraft], revision: Any, related: Any = None) -> CodeDraft:
    primary = _single_draft(drafts, revision)
    if related is None:
        return primary
    if not isinstance(related, list) or not 1 <= len(related) < MAX_JOINT_MODULES:
        raise stale_draft()
    peers = tuple(_single_draft(drafts, item) for item in related)
    if any(item.adapter or item.engine not in _COMMANDS for item in peers):
        raise stale_draft()
    # Also reject duplicates and alternative engines for the same module.
    roots = [path for item in (primary, *peers) for path in (item.write, item.tests)]
    if any(not separate_roots(a, b) for a, b in combinations(roots, 2)):
        raise stale_draft()
    return replace(primary, related=peers)


def _profile(draft: CodeDraft, source: dict[str, Any], results: list[dict],
             dependencies: list[list[int]],
             setup_command: tuple[str, ...] | None = None,
             setup_timeout_seconds: int | None = None) -> ProfileDraft:
    result, *peer_results = results
    profile = {
        "schemaVersion": "1", "source": str(source["path"]),
        "workspace": {"defaultMode": "isolated_copy", "allowedModes": ["isolated_copy"]},
        "outputPolicy": {"applyToSource": True},
        "assertionPacks": ["checks.json"], "testRunnerConfig": "runner.json",
    }
    pack = {
        "acceptanceId": "CODEUNIT",
        "assertions": [
            {"assertionId": "CODEUNIT", "kind": "path_scope", "expected": [draft.write],
             "parameters": {"requireChange": True}},
            {"assertionId": "CODEUNIT-TESTS", "kind": "tests_preserve",
             "expected": sorted(result["cases"]),
             "parameters": {"suite": draft.engine, "scopePaths": [draft.write]}},
            {"assertionId": "CODEUNIT-PROTECTED", "kind": "no_path_changes", "expected": [draft.tests]},
            *workspace_extra_assertions(),
        ],
    }
    sources = [module.write for module in draft.modules]
    config = draft.config(result["testSourceDigest"], sources=sources)
    primary = config["suites"][draft.engine]
    if result.get("caseTopics"):
        primary["caseTopics"] = result["caseTopics"]
    if draft.related:
        primary["moduleDependencies"] = dependencies
        primary["jointSuites"] = []
        for index, (peer, probe) in enumerate(zip(draft.related, peer_results, strict=True), 1):
            name = f"peer-{index}"
            primary["jointSuites"].append({"suite": name, "source": peer.write, "cases": sorted(probe["cases"])})
            config["suites"][name] = peer.config(probe["testSourceDigest"], sources=sources)["suites"][peer.engine]
    if setup_command is not None:
        for suite in config["suites"].values():
            suite["setupCommand"] = list(setup_command)
            if setup_timeout_seconds is not None:
                suite["setupTimeoutSeconds"] = setup_timeout_seconds
    return ProfileDraft(draft.validation_revision, profile, pack, config)


def _probe_summary(result: dict[str, Any]) -> dict[str, Any]:
    summary = {"status": "unknown", "passed": 0, "failed": 0, "skipped": 0, "reasonCode": result.get("reasonCode")}
    if result["state"] != "OK":
        if summary["reasonCode"] in {"TEST_REPORT_INVALID", "TEST_REPORT_MISSING"} and result.get("exitCode") == 2:
            summary["reasonCode"] = "TEST_SETUP_REQUIRED"
        return summary
    counts = result["counts"]
    summary.update(passed=counts["pass"], failed=counts["fail"], skipped=counts["skip"])
    if counts["fail"]:
        summary.update(status="failed", reasonCode="TESTS_FAILED")
    elif counts["skip"]:
        summary.update(reasonCode="TESTS_SKIPPED")
    elif counts["pass"] and result.get("testSourceDigest") and result.get("cases"):
        summary.update(status="passed", reasonCode="MATCH")
    else:
        summary.update(reasonCode="TEST_REPORT_INVALID")
    return summary


def _summary(sources: list[str], results: list[dict]) -> dict[str, Any]:
    if len(results) == 1:
        return _probe_summary(results[0])
    modules = [{"source": root, **_probe_summary(result)} for root, result in zip(sources, results, strict=True)]
    priority = {"failed": 2, "unknown": 1, "passed": 0}
    worst = max(modules, key=lambda row: priority[row["status"]])
    totals = {key: sum(row[key] for row in modules) for key in ("passed", "failed", "skipped")}
    return {**totals, "status": worst["status"], "reasonCode": worst["reasonCode"], "modules": modules}


def probe_code(
    draft: CodeDraft,
    source: dict[str, Any],
    data_dir: Path,
    *,
    setup_command: tuple[str, ...] | None = None,
    setup_timeout_seconds: int | None = None,
) -> tuple[dict, ProfileDraft | None]:
    """Probe one sealed input. Only return counts and bounded reasons to the caller."""
    if not draft.revision or not draft.command:
        raise stale_draft()
    summary = {"status": "unknown", "passed": 0, "failed": 0, "skipped": 0, "reasonCode": "RUNNER_UNAVAILABLE"}
    try:
        with tempfile.TemporaryDirectory(prefix="code-check-", dir=data_dir) as tmp:
            directory = Path(tmp)
            # Seal a private input before each test runner takes its own snapshot.
            # Verify every reviewed module again before allowing any execution.
            workspace = LocalWorkspaceManager(directory / "workspaces").prepare(str(source["path"]))
            working = Path(workspace.working_copy)
            adapters = (draft.adapter,) if draft.adapter else ()
            related = [peer.revision for peer in draft.related] or None
            draft = select_draft(code_drafts(source, True, adapters), draft.revision, related)
            sources = [module.write for module in draft.modules]
            dependencies = scan_dependencies(working, sources) if draft.related else []
            results = []
            for module in draft.modules:
                module_config = module.config(sources=sources)
                if setup_command is not None:
                    suite = module_config["suites"][module.engine]
                    suite["setupCommand"] = list(setup_command)
                    if setup_timeout_seconds is not None:
                        suite["setupTimeoutSeconds"] = setup_timeout_seconds
                runner = TestSuiteRunner.from_config(module_config)
                results.append(runner.probe(module.engine, working))
            summary = _summary(sources, results)
            if summary["status"] != "passed":
                return summary, None
            profile = _profile(
                draft, source, results, dependencies,
                setup_command, setup_timeout_seconds,
            )
            path = profile.write(directory)
            if not validate_pack(directory / "checks.json").ok:
                raise ValueError("invalid checks")
            validate_profile_for_source(path, source=source)
            return summary, profile
    except (OSError, ValueError, WorkspaceError):
        summary.update(status="unknown", reasonCode="RUNNER_UNAVAILABLE")
        return summary, None
