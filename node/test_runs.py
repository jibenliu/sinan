"""Run operator-registered local test suites on W0 and W1 copies.

The node owner registers trusted runner commands in a local JSON file.  A test
assertion only names one of those suites; it cannot supply executables,
arguments, URLs or report parsers.  Before execution the verifier copies the
baseline source and the candidate workspace to isolated temporary directories,
then overlays the test paths from the baseline (or an operator-provided local
test directory) on both copies.  Candidate edits to test files therefore never
change what is executed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from node.behavior_examples import prepare_examples, read_observations
from node.core.domain.code_starter import separate_roots, setup_path
from node.core.domain.module_impact import MAX_JOINT_MODULES, valid_graph
from node.core.domain.requirement_plan import RequirementRun, valid_function, valid_integer_range
from node.core.domain.requirement_topics import TOPICS, case_topics
from node.core.ports.workspace import WorkspaceHandle

TEST_KINDS = frozenset({"tests_pass", "tests_fixed", "tests_preserve"})
REPORT_FORMATS = frozenset({"json", "junit"})
CASE_STATUSES = frozenset({"PASS", "FAIL", "SKIP"})
MAX_SUITES = 32
MAX_CASES = 512
MAX_EXPECTED_CASES = 512
MAX_REPORT_BYTES = 2 * 1024 * 1024
MAX_TEST_SOURCE_BYTES = 32 * 1024 * 1024
MAX_TEST_FILE_BYTES = 8 * 1024 * 1024
MAX_COMMAND_ITEMS = 64
MAX_COMMAND_CHARS = 1024
MAX_TIMEOUT_SECONDS = 600
DEFAULT_TIMEOUT_SECONDS = 120
MAX_PATH_CHARS = 1024
MAX_CASE_ID_CHARS = 512

# Copy only source, never VCS or large local dependency caches. Projects with
# external dependencies should point the command at an absolute interpreter or
# environment outside the snapshot.
_COPY_IGNORE = (
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".agentconsistency",
    ".venv",
    "node_modules",
)
_SUITE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$")
_IGNORE_NAMES = frozenset(_COPY_IGNORE)
_XML_DECL = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class TestConfigError(ValueError):
    """The trusted node-local test runner configuration is invalid."""


def _safe_path(value: Any, *, allow_trailing_slash: bool = False) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if len(value) > MAX_PATH_CHARS or value != value.strip():
        return None
    if "\x00" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None
    if value.startswith("/") or "\\" in value or re.match(r"^[A-Za-z]:", value):
        return None
    checked = value[:-1] if allow_trailing_slash and value.endswith("/") else value
    parts = checked.split("/")
    if not checked or any(part in {"", ".", ".."} for part in parts):
        return None
    return value


def _safe_case_id(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if len(value) > MAX_CASE_ID_CHARS or value != value.strip():
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _read_limited(path: Path, limit: int) -> bytes | None:
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        return path.read_bytes()
    except OSError:
        return None


def adapter_digest(path: Path) -> str:
    info = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o022 or info.st_uid not in {0, os.getuid()}
            or info.st_nlink != 1 or not os.access(path, os.X_OK)):
        raise ValueError("invalid local executable")
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
        return "sha256:" + digest.hexdigest()


@dataclass(frozen=True)
class JointSuite:
    suite: str
    source: str
    cases: tuple[str, ...]


@dataclass(frozen=True)
class Suite:
    name: str
    command: tuple[str, ...]
    cwd: str
    timeout_seconds: int
    report: str
    test_paths: tuple[str, ...]
    test_source_dir: str | None
    pinned_test_source_digest: str | None = None
    pinned_adapter_digest: str | None = None
    example_function: str | None = None
    integer_range: tuple[int, int] | None = None
    case_topics: dict[str, list[str]] = field(default_factory=dict)
    joint_suites: tuple[JointSuite, ...] = ()
    read_sources: tuple[str, ...] = ()
    module_dependencies: tuple[tuple[int, ...], ...] = ()
    setup_command: tuple[str, ...] | None = None
    setup_timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS


def _valid_topics(value: Any) -> bool:
    return (isinstance(value, list) and len(value) <= len(TOPICS)
            and all(item in TOPICS for item in value) and len(value) == len(set(value)))


def _parse_suite(name: Any, raw: Any) -> Suite:
    if not isinstance(name, str) or not _SUITE_RE.fullmatch(name):
        raise TestConfigError("suite names must be short identifiers")
    if not isinstance(raw, Mapping):
        raise TestConfigError(f"suite {name!r} must be an object")
    allowed = {"command", "cwd", "timeoutSeconds", "report", "testPaths", "testSourceDir",
               "pinnedTestSourceDigest", "pinnedAdapterDigest", "caseTopics", "exampleFunction",
               "exampleIntegerRange", "jointSuites", "moduleDependencies", "readSources",
               "setupCommand", "setupTimeoutSeconds"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise TestConfigError(f"suite {name!r} has unknown field(s): {', '.join(unknown)}")
    setup_command = raw.get("setupCommand")
    if "setupCommand" in raw and (
        not isinstance(setup_command, list)
        or not 1 <= len(setup_command) <= MAX_COMMAND_ITEMS
        or any(
            not isinstance(item, str)
            or not item
            or len(item) > MAX_COMMAND_CHARS
            or "\x00" in item
            for item in setup_command
        )
    ):
        raise TestConfigError("suite setupCommand must be a non-empty string array")
    setup_timeout = raw.get("setupTimeoutSeconds", DEFAULT_TIMEOUT_SECONDS)
    if "setupTimeoutSeconds" in raw and (
        not isinstance(setup_command, list)
        or type(setup_timeout) is not int
        or not 1 <= setup_timeout <= MAX_TIMEOUT_SECONDS
    ):
        raise TestConfigError(
            f"suite setupTimeoutSeconds requires setupCommand and must be an integer in 1..{MAX_TIMEOUT_SECONDS}"
        )
    command = raw.get("command")
    if (
        not isinstance(command, list)
        or not 1 <= len(command) <= MAX_COMMAND_ITEMS
        or any(
            not isinstance(item, str)
            or not item
            or len(item) > MAX_COMMAND_CHARS
            or "\x00" in item
            for item in command
        )
    ):
        raise TestConfigError(f"suite {name!r} command must be a non-empty string array")
    cwd = raw.get("cwd", ".")
    if cwd != "." and _safe_path(cwd) is None:
        raise TestConfigError(f"suite {name!r} cwd must be a repo-relative directory")
    timeout = raw.get("timeoutSeconds", DEFAULT_TIMEOUT_SECONDS)
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise TestConfigError(
            f"suite {name!r} timeoutSeconds must be an integer in 1..{MAX_TIMEOUT_SECONDS}"
        )
    report = raw.get("report", "json")
    if report not in REPORT_FORMATS:
        raise TestConfigError(f"suite {name!r} report must be one of {sorted(REPORT_FORMATS)}")
    paths = raw.get("testPaths")
    if (
        not isinstance(paths, list)
        or not 1 <= len(paths) <= 128
        or any(_safe_path(item, allow_trailing_slash=True) is None for item in paths)
        or len(set(paths)) != len(paths)
    ):
        raise TestConfigError(
            f"suite {name!r} testPaths must be a non-empty unique list of repo-relative paths"
        )
    source_dir = raw.get("testSourceDir")
    if source_dir is not None:
        if (
            not isinstance(source_dir, str)
            or not source_dir
            or len(source_dir) > MAX_PATH_CHARS
            or "\x00" in source_dir
            or not Path(source_dir).is_absolute()
        ):
            raise TestConfigError(
                f"suite {name!r} testSourceDir must be an absolute local directory"
            )
    pinned = raw.get("pinnedTestSourceDigest")
    if "pinnedTestSourceDigest" in raw and (
        not isinstance(pinned, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", pinned)
    ):
        raise TestConfigError("pinnedTestSourceDigest requires a SHA-256 fingerprint")
    adapter = raw.get("pinnedAdapterDigest")
    if "pinnedAdapterDigest" in raw and (
        not isinstance(adapter, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", adapter)
        or len(command) != 1 or not Path(command[0]).is_absolute() or "{report}" in command[0]
    ):
        raise TestConfigError("pinnedAdapterDigest requires a fixed local executable")
    labels = raw.get("caseTopics", {})
    if ("caseTopics" in raw and (not pinned or not isinstance(labels, dict) or len(labels) > MAX_CASES
            or any(not _safe_case_id(k) or not _valid_topics(v) for k, v in labels.items()))):
        raise TestConfigError("caseTopics requires pinned tests and known categories")
    function = raw.get("exampleFunction")
    if "exampleFunction" in raw and not (pinned and adapter and valid_function(function)):
        raise TestConfigError("exampleFunction requires pinned tests and adapter")
    limits = raw.get("exampleIntegerRange")
    if "exampleIntegerRange" in raw and not (function and valid_integer_range(limits)):
        raise TestConfigError("exampleIntegerRange requires an example function and two safe integer bounds")
    reads = raw.get("readSources", [])
    if "readSources" in raw and (
        not isinstance(reads, list) or not 1 <= len(reads) < MAX_JOINT_MODULES or adapter
        or not all(setup_path(p, directory=True) for p in reads) or len(set(reads)) != len(reads)
    ):
        raise TestConfigError("readSources must be distinct module directories")
    joint = raw.get("jointSuites", [])
    graph = raw.get("moduleDependencies", [])
    if "jointSuites" in raw or "moduleDependencies" in raw:
        if (not pinned or not isinstance(joint, list) or not 1 <= len(joint) < MAX_JOINT_MODULES
                or not valid_graph(graph, 1 + len(joint))):
            raise TestConfigError("invalid joint suite graph")
        for row in joint:
            if (not isinstance(row, dict) or set(row) != {"suite", "cases", "source"}
                    or not isinstance(row["suite"], str) or not setup_path(row["source"], directory=True)
                    or not isinstance(row["cases"], list) or not 1 <= len(row["cases"]) <= MAX_CASES
                    or not all(_safe_case_id(c) for c in row["cases"])
                    or len(set(row["cases"])) != len(row["cases"])):
                raise TestConfigError("invalid joint suite")
    return Suite(
        joint_suites=tuple(JointSuite(r["suite"], r["source"], tuple(r["cases"])) for r in joint),
        read_sources=tuple(reads),
        module_dependencies=tuple(map(tuple, graph)),
        name=name,
        command=tuple(command),
        cwd=cwd,
        timeout_seconds=timeout,
        report=report,
        test_paths=tuple(paths),
        test_source_dir=source_dir,
        pinned_test_source_digest=pinned,
        pinned_adapter_digest=adapter,
        case_topics=labels,
        example_function=function,
        integer_range=tuple(limits) if limits else None,
        setup_command=tuple(setup_command) if setup_command is not None else None,
        setup_timeout_seconds=setup_timeout,
    )


def parse_test_runner_config(document: Any) -> dict[str, Suite]:
    """Validate a trusted runner configuration. No command is executed here."""
    if not isinstance(document, Mapping):
        raise TestConfigError("test runner config must be a JSON object")
    unknown = sorted(set(document) - {"suites"})
    if unknown:
        raise TestConfigError(f"unknown top-level field(s): {', '.join(unknown)}")
    suites = document.get("suites")
    if not isinstance(suites, Mapping) or not 1 <= len(suites) <= MAX_SUITES:
        raise TestConfigError(f"suites must be an object with 1..{MAX_SUITES} entries")
    parsed = {name: _parse_suite(name, raw) for name, raw in suites.items()}
    for main in parsed.values():
        if not main.joint_suites:
            continue
        used = {main.name}
        paths = list(main.test_paths)
        for item in main.joint_suites:
            peer = parsed.get(item.suite)
            if (not peer or peer.name in used or peer.joint_suites or not peer.pinned_test_source_digest
                    or peer.pinned_adapter_digest or peer.test_source_dir or len(peer.test_paths) != 1
                    or item.source != (Path(peer.cwd) / "src").as_posix() + "/"
                    or peer.test_paths != ((Path(peer.cwd) / "tests").as_posix() + "/",)):
                raise TestConfigError("joint suites require distinct pinned module tests")
            used.add(peer.name)
            for path in (item.source, *peer.test_paths):
                if any(not separate_roots(path, p) for p in paths):
                    raise TestConfigError("joint roots overlap")
                paths.append(path)
    return parsed


def _empty_snapshot() -> dict[str, Any]:
    return {
        "state": "UNKNOWN",
        "reasonCode": "NOT_RUN",
        "cases": {},
        "counts": {"pass": 0, "fail": 0, "skip": 0, "total": 0},
        "exitCode": None,
        "reportDigest": None,
        "testSourceDigest": None,
    }


def _copy_tree(source: Path, target: Path) -> None:
    def ignore(directory: str, names: list[str]) -> set[str]:
        return {name for name in names if name in _IGNORE_NAMES}

    shutil.copytree(source, target, symlinks=True, ignore=ignore)


def _make_tree_writable(root: Path) -> None:
    """The isolated copy may be edited/replaced even when W0 files are read-only."""
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            continue
        try:
            mode = path.stat().st_mode
            path.chmod(mode | (0o700 if path.is_dir() else 0o600))
        except OSError:
            continue


def _linked_parent(root: Path, relative: str) -> bool:
    path = root
    for part in Path(relative).parts[:-1]:
        path = path / part
        if path.is_symlink():
            return True
    return False


def _tree_files(root: Path, relative: str) -> list[tuple[str, Path]]:
    path = root / relative.rstrip("/")
    if path.is_symlink():
        raise ValueError("TEST_SOURCE_SYMLINK")
    if path.is_file():
        return [(relative.rstrip("/"), path)]
    if not path.is_dir():
        raise ValueError("TEST_SOURCE_MISSING")
    files: list[tuple[str, Path]] = []
    for item in sorted(path.rglob("*")):
        if item.is_symlink():
            raise ValueError("TEST_SOURCE_SYMLINK")
        if item.is_file():
            files.append((item.relative_to(root).as_posix(), item))
    return files


def _overlay_tests(source_root: Path, target_root: Path | None, paths: Sequence[str]) -> str:
    """Fingerprint trusted tests. Optionally replace the private snapshot's copies."""
    digest = hashlib.sha256()
    total = 0
    for relative in paths:
        clean = relative.rstrip("/")
        if _linked_parent(source_root, clean) or (target_root and _linked_parent(target_root, clean)):
            raise ValueError("TEST_SOURCE_SYMLINK")
        if target_root is not None:
            dest = target_root / clean
            if dest.is_symlink() or dest.is_file():
                dest.unlink()
            elif dest.is_dir():
                shutil.rmtree(dest)
        files = _tree_files(source_root, relative)
        if not files:
            raise ValueError("TEST_SOURCE_EMPTY")
        for rel, src in files:
            size = src.stat().st_size
            total += size
            if size > MAX_TEST_FILE_BYTES or total > MAX_TEST_SOURCE_BYTES:
                raise ValueError("TEST_SOURCE_TOO_LARGE")
            out = src
            if target_root is not None:
                out = target_root / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, out)
            digest.update(rel.encode("utf-8") + b"\0" + _sha256_file(out).encode("utf-8") + b"\n")
    return "sha256:" + digest.hexdigest()


def fingerprint_tests(root: Path, tests: str) -> str:
    return _overlay_tests(root, None, [tests])


def _verify_baseline_source(root: Path, baseline_manifest: Sequence[Mapping[str, Any]]) -> bool:
    for entry in baseline_manifest:
        relative = entry.get("path")
        if not isinstance(relative, str):
            return False
        path = root / relative
        try:
            if _linked_parent(root, relative) or path.is_symlink() or not path.is_file():
                return False
            if path.stat().st_size != entry.get("size"):
                return False
            if _sha256_file(path) != entry.get("sha256"):
                return False
        except OSError:
            return False
    return True


def _normalize_cases(raw_cases: Any) -> dict[str, str] | None:
    if not isinstance(raw_cases, list) or not 1 <= len(raw_cases) <= MAX_CASES:
        return None
    cases: dict[str, str] = {}
    for raw in raw_cases:
        if not isinstance(raw, Mapping):
            return None
        case_id = _safe_case_id(raw.get("id"))
        status = raw.get("status")
        if not isinstance(status, str) or status.upper() not in CASE_STATUSES:
            return None
        if case_id is None or case_id in cases:
            return None
        cases[case_id] = status.upper()
    return cases


def _parse_json_report(raw: bytes, labels: dict | None = None) -> dict[str, str] | None:
    def unique_fields(items):
        if len(dict(items)) != len(items):
            raise ValueError("ambiguous report")
        return dict(items)

    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(document, Mapping):
        return None
    cases = _normalize_cases(document.get("cases"))
    if cases and labels is not None:
        for row in document["cases"]:
            topics = row.get("topics")
            if topics and _valid_topics(topics):
                labels[row["id"]] = topics
    return cases


def _tag(element: ET.Element) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _parse_junit_report(raw: bytes) -> dict[str, str] | None:
    try:
        text = raw.decode("utf-8").lstrip("\ufeff")
    except UnicodeDecodeError:
        return None
    if _XML_DECL.search(text):
        return None
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        return None
    cases: dict[str, str] = {}

    def collect(suite: ET.Element, depth: int) -> dict[str, int]:
        if depth > 32 or _tag(suite) not in {"testsuites", "testsuite"}:
            raise ValueError("invalid test suite")
        counts = dict(tests=0, errors=0, failures=0, skipped=0)
        for child in suite:
            tag = _tag(child)
            if tag in {"testsuites", "testsuite"}:
                for key, value in collect(child, depth + 1).items():
                    counts[key] += value
                continue
            if tag in {"properties", "system-out", "system-err"}:
                continue
            if tag != "testcase" or _tag(suite) != "testsuite":
                raise ValueError("unexpected suite entry")
            name = (child.get("name") or "").strip()
            classname = (child.get("classname") or "").strip()
            case_id = f"{classname}.{name}" if classname else name
            if not name or not _safe_case_id(case_id) or case_id in cases or len(cases) >= MAX_CASES:
                raise ValueError("invalid test case")
            tags = {_tag(item) for item in child} - {"properties", "system-out", "system-err"}
            if tags - {"skipped", "failure", "error"} or len(tags) > 1:
                raise ValueError("ambiguous test outcome")
            declared = child.get("status", "").lower()
            if declared in {"notrun", "skipped", "disabled", "ignored"}:
                if tags - {"skipped"}:
                    raise ValueError("conflicting test outcome")
                tags.add("skipped")
            elif declared not in {"", "run", "passed", "completed", "success"}:
                raise ValueError("invalid test status")
            status = "PASS"
            counts["tests"] += 1
            if tags:
                outcome = tags.pop()
                counts[{"error": "errors", "failure": "failures", "skipped": "skipped"}[outcome]] += 1
                status = "SKIP" if outcome == "skipped" else "FAIL"
            cases[case_id] = status
        for key, value in counts.items():
            if key in suite.attrib and str(value) != suite.get(key):
                raise ValueError("incomplete suite")
        if suite.get("disabled", "0") != "0":
            raise ValueError("disabled tests")
        return counts

    try:
        collect(root, 0)
    except ValueError:
        return None
    return cases or None


def _counts(cases: Mapping[str, str]) -> dict[str, int]:
    return {
        "pass": sum(status == "PASS" for status in cases.values()),
        "fail": sum(status == "FAIL" for status in cases.values()),
        "skip": sum(status == "SKIP" for status in cases.values()),
        "total": len(cases),
    }


def _module_result(source, expected, status, report, changed):
    def verdict(stage):
        cases = report.get(stage, {}).get("cases", {})
        if "FAIL" in cases.values():
            return "FAIL"
        if not cases or not set(expected) <= cases.keys() or set(cases.values()) != {"PASS"}:
            return "UNKNOWN"
        return "PASS"
    return {"source": source, "caseCount": len(expected), "status": status,
            "baseline": verdict("baseline"), "candidate": verdict("candidate"),
            "changed": sum(p.startswith(source) for p in changed)}


class TestSuiteRunner:
    """Execute one configured suite against isolated W0/W1 copies."""

    def __init__(self, suites: Mapping[str, Suite]):
        self.suites = dict(suites)

    @classmethod
    def from_config(cls, document: Any) -> "TestSuiteRunner":
        return cls(parse_test_runner_config(document))

    @classmethod
    def from_path(cls, path: str | os.PathLike[str]) -> "TestSuiteRunner":
        try:
            raw = Path(path).read_text(encoding="utf-8")
            document = json.loads(raw)
        except (OSError, UnicodeDecodeError, ValueError) as error:
            raise TestConfigError(f"cannot read test runner config: {error}") from error
        return cls.from_config(document)

    def probe(self, name: str, source: Path) -> dict[str, Any]:
        """Run a reviewed suite once in the same disposable snapshot as verification."""
        suite = self.suites[name]
        tests = Path(suite.test_source_dir) if suite.test_source_dir else source
        with tempfile.TemporaryDirectory(prefix="sinan-probe-") as temporary:
            root = Path(temporary)
            return self._run_snapshot(suite, source, tests, root / "baseline", root / "run")

    def evaluate(
        self, kind: str, expected: Any, parameters: Mapping[str, Any],
        workspace: WorkspaceHandle, baseline_manifest: Sequence[Mapping[str, Any]],
        *, requirement: RequirementRun | None = None, changed: frozenset[str] = frozenset(),
    ) -> tuple[str, Any, Any]:
        name = parameters.get("suite") if isinstance(parameters, Mapping) else None
        main = self.suites.get(name) if isinstance(name, str) else None
        if not main or not main.joint_suites:
            return self._evaluate_single(kind, expected, parameters, workspace, baseline_manifest,
                                         requirement=requirement)
        # A joint profile is never an implicit upgrade for an existing task.
        if (not requirement or requirement.suite != name or kind != "tests_preserve"
                or len(requirement.sources) != len(main.joint_suites) + 1
                or requirement.sources[1:] != tuple(p.source for p in main.joint_suites)
                or self._expected_ids(expected) is None):
            return "UNKNOWN", expected, {"reasonCode": "REQUIREMENT_PLAN_CHANGED"}
        status, ids, actual = self._evaluate_single(
            kind, expected, parameters, workspace, baseline_manifest, requirement=requirement)
        proof = actual.setdefault("requirementReview", {
            "digest": requirement.digest,
            "baseline": ["UNKNOWN"] * len(requirement.examples),
            "candidate": ["UNKNOWN"] * len(requirement.examples),
        })
        proof["modules"] = [_module_result(requirement.sources[0], expected, status, actual, changed)]
        # Run all reviewed consumers, even for a failed or inconclusive main
        # check. No examples or expected outputs are forwarded to a peer.
        evidence = []
        priority = {"FAIL": 2, "UNKNOWN": 1, "PASS": 0}
        for peer in main.joint_suites:
            verdict, _, report = self._evaluate_single(
                kind, list(peer.cases), {"suite": peer.suite}, workspace, baseline_manifest)
            proof["modules"].append(_module_result(peer.source, peer.cases, verdict, report, changed))
            reason = (report.get("reasonCode") or next(
                (r for stage in ("candidate", "baseline")
                 if (r := report.get(stage, {}).get("reasonCode")) and r != "MATCH"), "TEST_REPORT_INVALID"))
            evidence.append({
                "source": peer.source, "reasonCode": reason,
                **{stage: {k: report[stage].get(k) for k in (
                    "testSourceDigest", "reportDigest", "counts", "durationMs", "reasonCode"
                )} for stage in ("baseline", "candidate") if stage in report},
            })
            if priority[verdict] > priority[status]:
                status, actual["reasonCode"] = verdict, reason
        actual.setdefault("evidence", {})["relatedModules"] = evidence
        return status, ids, actual

    def _evaluate_single(
        self,
        kind: str,
        expected: Any,
        parameters: Mapping[str, Any],
        workspace: WorkspaceHandle,
        baseline_manifest: Sequence[Mapping[str, Any]],
        *,
        requirement: RequirementRun | None = None,
    ) -> tuple[str, Any, Any]:
        if kind not in TEST_KINDS:
            return "UNKNOWN", expected, {"reasonCode": "UNKNOWN_TEST_KIND"}
        include_all_baseline_passing = (
            parameters.get("includeAllBaselinePassing", False)
            if isinstance(parameters, Mapping)
            else False
        )
        if not isinstance(include_all_baseline_passing, bool):
            return "UNKNOWN", expected, {
                "reasonCode": "INVALID_EXPECTED_CASES",
            }
        if include_all_baseline_passing and kind != "tests_preserve":
            return "UNKNOWN", expected, {
                "reasonCode": "INVALID_TEST_PARAMETERS",
            }
        expected_ids = self._expected_ids(
            expected,
            allow_empty=include_all_baseline_passing,
        )
        if expected_ids is None:
            return "UNKNOWN", expected, {"reasonCode": "INVALID_EXPECTED_CASES"}
        suite_name = parameters.get("suite") if isinstance(parameters, Mapping) else None
        suite = self.suites.get(suite_name) if isinstance(suite_name, str) else None
        if suite is None:
            return (
                "UNKNOWN",
                expected_ids,
                {"suite": suite_name, "reasonCode": "TEST_SUITE_NOT_CONFIGURED"},
            )
        if suite.pinned_test_source_digest and (kind != "tests_preserve" or include_all_baseline_passing):
            return "UNKNOWN", expected_ids, {"reasonCode": "PINNED_CASES_REQUIRED"}
        examples = requirement.examples if requirement else []
        if requirement and (not suite.pinned_test_source_digest or requirement.suite != suite.name
                            or (examples and not suite.example_function)):
            return "UNKNOWN", expected_ids, {"reasonCode": "REQUIREMENT_PLAN_CHANGED"}
        source_root = Path(workspace.source_path)
        candidate_root = Path(workspace.working_copy)
        if not source_root.is_dir():
            return "UNKNOWN", expected_ids, {"suite": suite.name, "reasonCode": "BASELINE_UNAVAILABLE"}
        if not _verify_baseline_source(source_root, baseline_manifest):
            return (
                "UNKNOWN",
                expected_ids,
                {"suite": suite.name, "reasonCode": "BASELINE_SOURCE_CHANGED"},
            )
        needs_baseline = kind in {"tests_fixed", "tests_preserve"}
        trusted_test_source = (
            Path(suite.test_source_dir) if suite.test_source_dir else source_root
        )
        baseline = None
        with tempfile.TemporaryDirectory(prefix="sinan-tests-") as temporary:
            root = Path(temporary)
            if needs_baseline:
                baseline = self._run_snapshot(
                    suite,
                    source_root,
                    trusted_test_source,
                    root / "baseline",
                    root / "baseline-run", examples,
                )
            candidate = self._run_snapshot(
                suite,
                candidate_root,
                trusted_test_source,
                root / "candidate",
                root / "candidate-run", examples,
            )
        if (
            include_all_baseline_passing
            and baseline is not None
            and baseline["state"] == "OK"
        ):
            baseline_passing = sorted(
                case_id
                for case_id, case_status in (baseline.get("cases") or {}).items()
                if case_status == "PASS"
            )
            merged = list(dict.fromkeys([*expected_ids, *baseline_passing]))
            if len(merged) > MAX_EXPECTED_CASES:
                return "UNKNOWN", expected_ids, {
                    "reasonCode": "TOO_MANY_EXPECTED_CASES",
                    "count": len(merged),
                }
            expected_ids = merged
            if not expected_ids:
                actual = self._actual(suite, expected_ids, baseline, candidate)
                actual["reasonCode"] = "NO_BASELINE_PASSING_CASES"
                return "UNKNOWN", expected_ids, actual
        if candidate["state"] != "OK":
            return (
                "UNKNOWN",
                expected_ids,
                self._actual(suite, expected_ids, baseline, candidate),
            )
        if needs_baseline and baseline["state"] != "OK":
            return (
                "UNKNOWN",
                expected_ids,
                self._actual(suite, expected_ids, baseline, candidate),
            )
        # Grow a confirmed set only when both snapshots independently
        # enumerate the same superset with unchanged trusted test sources.
        added = []
        if suite.pinned_test_source_digest and baseline is not None:
            confirmed = set(expected_ids)
            observed = set(baseline["cases"])
            if confirmed < observed and observed == set(candidate["cases"]):
                added = sorted(observed - confirmed)
                expected_ids = [*expected_ids, *added]
        candidate_missing = [case_id for case_id in expected_ids if case_id not in candidate["cases"]]
        candidate_pass = not candidate_missing and all(
            candidate["cases"][case_id] == "PASS" for case_id in expected_ids
        )
        baseline_missing: list[str] = []
        baseline_pass = baseline_fail = False
        if baseline is not None:
            baseline_missing = [
                case_id for case_id in expected_ids if case_id not in baseline["cases"]
            ]
            baseline_pass = not baseline_missing and all(
                baseline["cases"][case_id] == "PASS" for case_id in expected_ids
            )
            baseline_fail = not baseline_missing and all(
                baseline["cases"][case_id] == "FAIL" for case_id in expected_ids
            )
        reason = "MATCH"
        if kind == "tests_pass":
            ok = candidate_pass
            reason = "MATCH" if ok else "TESTS_FAILED"
            status = "PASS" if ok else "FAIL"
        elif kind == "tests_preserve":
            ok = baseline_pass and candidate_pass
            if ok:
                status, reason = "PASS", "MATCH"
            elif candidate_pass:
                status, reason = "UNKNOWN", "BASELINE_NOT_ESTABLISHED"
            else:
                status, reason = "FAIL", "REGRESSION" if baseline_pass else "TESTS_FAILED"
            if suite.pinned_test_source_digest and (
                "SKIP" in candidate["cases"].values() or "SKIP" in baseline["cases"].values()
            ) and "FAIL" not in candidate["cases"].values():
                status, reason = "UNKNOWN", "TESTS_SKIPPED"
            if suite.pinned_test_source_digest and (
                set(baseline["cases"]) != set(expected_ids)
                or set(candidate["cases"]) != set(expected_ids)
            ):
                if any(candidate["cases"].get(case_id) == "FAIL" for case_id in expected_ids):
                    status, reason = "FAIL", "REGRESSION" if baseline_pass else "TESTS_FAILED"
                else:
                    status, reason = "UNKNOWN", "TEST_CASE_SET_CHANGED"
        else:  # tests_fixed
            ok = baseline_fail and candidate_pass
            if ok:
                status, reason = "PASS", "MATCH"
            elif candidate_pass:
                status, reason = "UNKNOWN", "BASELINE_NOT_ESTABLISHED"
            else:
                status, reason = "FAIL", "FIX_NOT_VERIFIED" if baseline_fail else "TESTS_FAILED"
        actual = self._actual(suite, expected_ids, baseline, candidate)
        if added:
            actual["evidence"]["additionalBaselineCases"] = added
        actual.update({
            "missing": {"baseline": baseline_missing, "candidate": candidate_missing},
            "baselineEstablished": (
                None if baseline is None
                else baseline_fail if kind == "tests_fixed" else baseline_pass
            ),
            "reasonCode": reason,
        })
        if requirement:
            missing = ["UNKNOWN"] * len(examples)
            before = baseline.get("observations", missing)
            after = candidate.get("observations", missing)
            actual["requirementReview"] = {
                "digest": requirement.digest, "baseline": before, "candidate": after,
                "relatedPass": {
                    topic: sum(topic in labels and candidate["cases"].get(key) == "PASS"
                               for key, labels in suite.case_topics.items())
                    for topic in TOPICS
                },
            }
            if "FAIL" in after and status != "FAIL":
                status, actual["reasonCode"] = "FAIL", "REQUIREMENT_MISMATCH"
            elif status == "PASS" and ("UNKNOWN" in before or "UNKNOWN" in after):
                status, actual["reasonCode"] = "UNKNOWN", "EXAMPLE_REPORT_INVALID"
        return status, expected_ids, actual

    @staticmethod
    def _expected_ids(
        expected: Any,
        *,
        allow_empty: bool = False,
    ) -> list[str] | None:
        if not isinstance(expected, list):
            return None
        if len(expected) > MAX_EXPECTED_CASES:
            return None
        if not expected and not allow_empty:
            return None
        result: list[str] = []
        for item in expected:
            case_id = _safe_case_id(item)
            if case_id is None or case_id in result:
                return None
            result.append(case_id)
        return result

    @staticmethod
    def _actual(
        suite: Suite,
        expected_ids: Sequence[str],
        baseline: Mapping[str, Any] | None,
        candidate: Mapping[str, Any],
    ) -> dict[str, Any]:
        def project(snapshot: Mapping[str, Any]) -> dict[str, Any]:
            cases = snapshot.get("cases") or {}
            return {
                "cases": {
                    case_id: cases.get(case_id, "MISSING") for case_id in expected_ids
                },
                **({"retriedAfter": snapshot["retriedAfter"]} if "retriedAfter" in snapshot else {}),
                "counts": snapshot.get("counts") or _counts({}),
                "exitCode": snapshot.get("exitCode"),
                "durationMs": snapshot.get("durationMs"),
                "reportDigest": snapshot.get("reportDigest"),
                "testSourceDigest": snapshot.get("testSourceDigest"),
                "reasonCode": snapshot.get("reasonCode"),
            }

        actual: dict[str, Any] = {
            "suite": suite.name,
            "testSource": "local" if suite.test_source_dir else "baseline",
            "candidate": project(candidate),
        }
        # Detailed per-case/runner evidence is kept separate from the short
        # baseline/candidate summary so bounded projections still show which
        # side passed or failed. The full payload remains in the raw verifier
        # result and the evidence bundle record.
        evidence: dict[str, Any] = {
            "reportFormat": suite.report,
            "cwd": suite.cwd,
            "timeoutSeconds": suite.timeout_seconds,
            "testPaths": list(suite.test_paths),
            "observedCases": {
                "candidate": dict(sorted((candidate.get("cases") or {}).items())),
            },
        }
        if suite.pinned_test_source_digest:
            # The reviewed launcher contains private Host installation paths.
            evidence["pinnedTestSourceDigest"] = suite.pinned_test_source_digest
        else:
            evidence["command"] = list(suite.command)
        if suite.setup_command is not None:
            evidence["setupConfigured"] = True
            evidence["setupTimeoutSeconds"] = suite.setup_timeout_seconds
        if baseline is not None:
            actual["baseline"] = project(baseline)
            evidence["observedCases"]["baseline"] = dict(
                sorted((baseline.get("cases") or {}).items())
            )
        actual["evidence"] = evidence
        return actual

    def _run_snapshot(self, suite: Suite, source_root: Path, test_source: Path,
                      snapshot: Path, run_root: Path, examples: list | None = None) -> dict[str, Any]:
        first = self._execute_snapshot(suite, source_root, test_source, snapshot, run_root, examples)
        if first["reasonCode"] != "SNAPSHOT_COPY_FAILED":
            return first
        # Only preparation failures reach this branch. Never replay a
        # command after launch, including timeouts and unusable reports.
        retry = self._execute_snapshot(suite, source_root, test_source,
                                       snapshot.with_name(snapshot.name + "-retry"),
                                       run_root.with_name(run_root.name + "-retry"), examples)
        retry["retriedAfter"] = first["reasonCode"]
        return retry

    def _execute_snapshot(
        self,
        suite: Suite,
        source_root: Path,
        test_source: Path,
        snapshot: Path,
        run_root: Path,
        examples: list | None = None,
    ) -> dict[str, Any]:
        result = _empty_snapshot()
        try:
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            _copy_tree(source_root, snapshot)
            _make_tree_writable(snapshot)
            run_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not test_source.is_dir():
                result["reasonCode"] = "TEST_SOURCE_MISSING"
                return result
            result["testSourceDigest"] = _overlay_tests(
                test_source, snapshot, suite.test_paths
            )
            if (suite.pinned_test_source_digest
                    and result["testSourceDigest"] != suite.pinned_test_source_digest):
                result["reasonCode"] = "TEST_SOURCE_CHANGED"
                return result
        except ValueError as error:
            result["reasonCode"] = str(error)
            return result
        except OSError:
            result["reasonCode"] = "SNAPSHOT_COPY_FAILED"
            return result
        if suite.pinned_adapter_digest:
            try:
                actual_digest = adapter_digest(Path(suite.command[0]))
            except (OSError, ValueError, RuntimeError):
                actual_digest = None
            if actual_digest != suite.pinned_adapter_digest:
                result["reasonCode"] = "ADAPTER_CHANGED"
                return result
        if _linked_parent(snapshot, suite.cwd + "/.probe"):
            result["reasonCode"] = "TEST_CWD_MISSING"
            return result
        cwd = (snapshot / suite.cwd).resolve()
        if not cwd.is_relative_to(snapshot.resolve()) or not cwd.is_dir():
            result["reasonCode"] = "TEST_CWD_MISSING"
            return result
        report_suffix = ".json" if suite.report == "json" else ".xml"
        report_path = run_root / ("report" + report_suffix)
        stdout_path = run_root / "stdout.bin"
        stderr_path = run_root / "stderr.bin"
        command = [
            item.replace("{report}", str(report_path)) for item in suite.command
        ]
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(run_root),
            "TMPDIR": str(run_root),
            "TMP": str(run_root),
            "TEMP": str(run_root),
            "SINAN_TEST_REPORT": str(report_path),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
            "PYTHONIOENCODING": "utf-8",
        }
        node_executable = os.environ.get("AC_NODE_EXECUTABLE", "").strip()
        if node_executable:
            env["AC_NODE_EXECUTABLE"] = node_executable
        if suite.read_sources:
            # Send only private snapshot roots, never host project paths.
            if any(_linked_parent(snapshot, p + ".probe") or not (snapshot / p).is_dir()
                   for p in suite.read_sources):
                result["reasonCode"] = "MODULE_SOURCE_MISSING"
                return result
            env["SINAN_READ_SOURCES"] = json.dumps([str(snapshot / p) for p in suite.read_sources])
        if examples:
            try:
                env.update(prepare_examples(run_root, examples))
            except ValueError:
                result["reasonCode"] = "EXAMPLE_INPUT_INVALID"
                return result
        if suite.setup_command is not None:
            setup_stdout = run_root / "setup-stdout.bin"
            setup_stderr = run_root / "setup-stderr.bin"
            setup_command = [
                item.replace("{report}", str(report_path)) for item in suite.setup_command
            ]
            try:
                with setup_stdout.open("wb") as out, setup_stderr.open("wb") as err:
                    setup = subprocess.Popen(
                        setup_command,
                        cwd=str(cwd),
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=out,
                        stderr=err,
                        start_new_session=True,
                    )
                    try:
                        setup_exit = setup.wait(timeout=suite.setup_timeout_seconds)
                    except subprocess.TimeoutExpired:
                        self._kill(setup)
                        setup.wait(timeout=5)
                        result["reasonCode"] = "TEST_SETUP_TIMEOUT"
                        return result
            except FileNotFoundError:
                result["reasonCode"] = "TEST_SETUP_COMMAND_MISSING"
                return result
            except OSError:
                result["reasonCode"] = "TEST_SETUP_COMMAND_FAILED"
                return result
            if setup_exit != 0:
                result["exitCode"] = setup_exit
                result["reasonCode"] = "TEST_SETUP_FAILED"
                return result
            # A dependency/build step may create files in the disposable
            # snapshot; the candidate digest was already captured from the
            # frozen workspace, so this cannot alter the accepted candidate
            # manifest. Restore trusted test paths after setup so a setup
            # command cannot change the tests used for the verdict.
            try:
                result["testSourceDigest"] = _overlay_tests(
                    test_source, snapshot, suite.test_paths
                )
            except ValueError as error:
                result["reasonCode"] = str(error)
                return result
            except OSError:
                result["reasonCode"] = "SNAPSHOT_COPY_FAILED"
                return result
            if (suite.pinned_test_source_digest
                    and result["testSourceDigest"] != suite.pinned_test_source_digest):
                result["reasonCode"] = "TEST_SOURCE_CHANGED"
                return result
        started = time.monotonic()
        try:
            with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
                process = subprocess.Popen(
                    command,
                    cwd=str(cwd),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
                try:
                    exit_code = process.wait(timeout=suite.timeout_seconds)
                except subprocess.TimeoutExpired:
                    self._kill(process)
                    process.wait(timeout=5)
                    result["reasonCode"] = "TEST_TIMEOUT"
                    return result
        except FileNotFoundError:
            result["reasonCode"] = "TEST_COMMAND_MISSING"
            return result
        except OSError:
            result["reasonCode"] = "TEST_COMMAND_FAILED"
            return result
        duration_ms = int((time.monotonic() - started) * 1000)
        result["exitCode"] = exit_code
        raw: bytes | None = None
        if report_path.is_file():
            raw = _read_limited(report_path, MAX_REPORT_BYTES)
            if raw is None:
                result["reasonCode"] = "TEST_REPORT_TOO_LARGE"
                return result
        elif suite.report == "json":
            raw = _read_limited(stdout_path, MAX_REPORT_BYTES)
            if raw is None:
                result["reasonCode"] = "TEST_REPORT_MISSING"
                return result
        else:
            result["reasonCode"] = "TEST_REPORT_MISSING"
            return result
        labels = {}
        cases = (
            _parse_json_report(raw, labels)
            if suite.report == "json"
            else _parse_junit_report(raw)
        )
        if cases is None:
            result["reasonCode"] = "TEST_REPORT_INVALID"
            return result
        if not suite.pinned_test_source_digest:
            for name in cases:
                if name not in labels and not name.startswith("sha256:"):
                    topics = case_topics(name)
                    if topics:
                        labels[name] = topics
            if labels:
                result["caseTopics"] = labels
        if examples:
            try:
                matches = read_observations(run_root, examples)
                result["observations"] = ["PASS" if matched else "FAIL" for matched in matches]
            except ValueError:
                result["observations"] = ["UNKNOWN"] * len(examples)
        any_fail = "FAIL" in cases.values()
        if (exit_code == 0 and any_fail) or (exit_code != 0 and not any_fail):
            result["reasonCode"] = "TEST_EXIT_CONFLICT"
            return result
        result.update({
            "state": "OK",
            "reasonCode": "MATCH",
            "cases": cases,
            "counts": _counts(cases),
            "reportDigest": "sha256:" + hashlib.sha256(raw).hexdigest(),
            "durationMs": duration_ms,
        })
        return result

    @staticmethod
    def _kill(process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            try:
                process.kill()
            except OSError:
                pass
