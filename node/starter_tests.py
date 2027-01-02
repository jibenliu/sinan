"""Fixed, opt-in test adapters for TestSuiteRunner's temporary snapshots.

This file is itself a launcher. Keep its imports in the standard library so
it works with isolated Python, no site initialization and no project on PATH.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

_SANDBOX = "/usr/bin/sandbox-exec"
_NODE_ENV = "AC_NODE_EXECUTABLE"
_LAUNCHER = Path(__file__).resolve()
_NODE_ADAPTER = _LAUNCHER.with_suffix(".mjs")
_TOPICS = _LAUNCHER.parent / "core" / "domain" / "requirement_topics.py"
_LIMIT = 2 * 1024 * 1024
_MAX_CASES = 512
_ISOLATED = ("-I", "-S", "-B")


def _executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _node_executable() -> Path | None:
    raw = os.environ.get(_NODE_ENV, "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute() or not _executable(candidate):
            return None
        return candidate.resolve()
    found = shutil.which("node")
    if not found:
        return None
    candidate = Path(found)
    return candidate.resolve() if _executable(candidate) else None


def _runtime(engine: str) -> Path:
    if sys.platform != "darwin" or not _executable(Path(_SANDBOX)):
        raise ValueError("starter tests require macOS sandbox-exec")
    if engine in {"unittest", "pytest"}:
        # Framework Python's bin/python is a trampoline which needs posix_spawn.
        app = Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
        return (app if _executable(app) else Path(sys.executable)).resolve()
    if engine == "node-test" and _NODE_ADAPTER.is_file():
        node = _node_executable()
        if node is not None:
            return node
    raise ValueError("unsupported or unavailable starter test engine")


def _pytest_packages() -> tuple[Path, list[Path]]:
    """Use only the Host interpreter's installation. Never search sys.path or process .pth."""
    import sysconfig

    prefix = Path(sys.prefix).resolve()
    if sys.flags.no_site and sys.version_info < (3, 14):
        # Before Python 3.14, -S skips venv prefix detection.
        candidate = Path(sys.executable).parent.parent
        if (candidate / "pyvenv.cfg").is_file():
            prefix = candidate.resolve()
    site = Path(sysconfig.get_path("purelib", vars={"base": str(prefix)}))
    if site.name != "site-packages" or not site.is_relative_to(prefix) or site.resolve() != site:
        raise ValueError("untrusted pytest installation")
    names = ["pytest", "_pytest", "py.py", "pluggy", "packaging", "iniconfig", "pygments"]
    if sys.version_info < (3, 11):
        names.extend(["tomli", "exceptiongroup", "typing_extensions.py"])
    roots = [site / name for name in names]
    for path in roots:
        entry = path if path.suffix == ".py" else path / "__init__.py"
        if not entry.is_file() or entry.resolve() != entry:
            raise ValueError("missing or linked pytest package")
    return site, roots


def _topics_file() -> Path:
    if not _TOPICS.is_file() or _TOPICS.resolve(strict=True) != _TOPICS:
        raise ValueError("missing or linked topic classifier")
    return _TOPICS


def starter_runtime_files(engine: str) -> tuple[Path, ...]:
    """Local-only identity inputs for rechecking an approved launcher."""
    files = [
        Path(sys.executable).resolve(), _LAUNCHER, Path(_SANDBOX),
        _runtime("unittest"), _runtime(engine), _topics_file(),
    ]
    if engine == "node-test":
        files.append(_NODE_ADAPTER)
    elif engine == "pytest":
        # Preserve the venv entry point for -S and bind the installed sources
        # to the same review revision as the launcher and interpreter.
        files[0] = Path(sys.executable).absolute()
        cfg = Path(sys.prefix) / "pyvenv.cfg"
        if cfg.is_file():
            files.append(cfg)
        _, packages = _pytest_packages()
        for package in packages:
            sources = sorted(package.rglob("*.py")) if package.is_dir() else [package]
            for source in sources:
                if source.is_symlink() or not source.is_file():
                    raise ValueError("untrusted pytest source")
                files.append(source)
    return tuple(dict.fromkeys(files))


def starter_command(engine: str) -> list[str]:
    """Return the complete trusted argv. Do not accept runtime, script or test paths."""
    python, launcher, *_ = starter_runtime_files(engine)
    return [str(python), *_ISOLATED, str(launcher), engine]


# The child gets a read-only snapshot, its adapter and its runtime. No network,
# fork, process signals, writes or general access to the host. Runtime
# libraries are discovered from the actual interpreter binaries so custom
# installations work without naming their package-manager layout here.
_PROFILE = r"""
(version 1)
(deny default)
(allow file-read-data (literal "/"))
(allow process-exec (literal (param "EXE")))
(allow file-read* (subpath (param "WORK")) (literal (param "ADAPTER"))
    (literal "/dev/random") (literal "/dev/urandom"))
(deny file-read* (require-all (subpath (param "WORK"))
    (regex #"/([.]env[^/]*|[.]npmrc|[.]netrc|[.]pypirc|[.]ssh|[.]aws|[.]git|[.]hg|[.]svn)(/|$)")))
(allow file-read* file-write* (literal "/dev/null"))
(allow file-read* file-map-executable
    (literal (param "EXE")) (subpath "/System/Library") (subpath "/usr/lib")
    (subpath "/usr/share/icu"))
(allow sysctl-read (sysctl-name-regex #"^(hw[.]|kern[.](hostname|ostype|osrelease|version|osversion|osproductversion)$)"))
"""
_PYTHON_LIBS = """
(allow file-read* file-map-executable (subpath (param "LIB")) (literal (param "FRAMEWORK")))
(deny file-read* file-map-executable (subpath (param "SITE")))
"""


@lru_cache(maxsize=16)
def _runtime_libraries(
    executable: Path, library_root: Path | None,
) -> tuple[Path, ...]:
    """Read the Mach-O load commands of the runtime and its extensions.

    This avoids naming package managers or installation prefixes in the
    sandbox: only the actual shared libraries needed by the runtime are added
    as literal exceptions.
    """
    system_otool = Path("/usr/bin/otool")
    otool = (
        str(system_otool) if system_otool.is_file()
        else shutil.which("otool")
    )
    if otool is None:
        return ()
    binaries: list[Path] = [executable]
    if library_root is not None and library_root.is_dir():
        site = (library_root / "site-packages").resolve()
        for path in sorted(library_root.rglob("*.so")):
            if path.is_symlink() or not path.is_file():
                continue
            if path.resolve().is_relative_to(site):
                continue
            binaries.append(path)
    libraries: set[Path] = set()
    seen: set[Path] = set()
    rpaths: dict[Path, tuple[Path, ...]] = {}
    system_roots = (
        Path("/System/Library"),
        Path("/usr/lib"),
        Path("/usr/share/icu"),
    )

    def expand_loader(value: str, binary: Path) -> Path:
        if value == "@loader_path":
            return binary.parent
        if value == "@executable_path":
            return executable.parent
        if value.startswith("@loader_path/"):
            return binary.parent / value.removeprefix("@loader_path/")
        if value.startswith("@executable_path/"):
            return executable.parent / value.removeprefix("@executable_path/")
        return Path(value)

    def binary_rpaths(binary: Path) -> tuple[Path, ...]:
        if binary in rpaths:
            return rpaths[binary]
        found: list[Path] = []
        try:
            result = subprocess.run(
                [otool, "-l", str(binary)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            result = None
        if result is not None and result.returncode == 0:
            inside = False
            for line in result.stdout.splitlines():
                stripped = line.strip()
                if stripped == "cmd LC_RPATH":
                    inside = True
                    continue
                if inside and stripped.startswith("path "):
                    raw = stripped[5:].rsplit(" (offset", 1)[0]
                    found.append(expand_loader(raw, binary))
                    inside = False
        rpaths[binary] = tuple(found)
        return rpaths[binary]

    def path_variants(raw_path: Path) -> tuple[Path, Path | None]:
        """Every symlink spelling the loader may resolve, plus the final file."""
        variants: set[Path] = {raw_path}
        current = raw_path
        resolved: Path | None = None
        for _ in range(16):
            try:
                current = current.parent.resolve(strict=True) / current.name
            except OSError:
                break
            variants.add(current)
            if not current.is_symlink():
                break
            try:
                target = os.readlink(current)
            except OSError:
                break
            current = Path(target) if Path(target).is_absolute() else current.parent / target
        try:
            resolved = current.resolve(strict=True)
        except OSError:
            resolved = None
        if resolved is not None:
            variants.add(resolved)
        return tuple(sorted(variants)), resolved

    pending = list(binaries)
    while pending:
        binary = pending.pop()
        if binary in seen:
            continue
        seen.add(binary)
        try:
            result = subprocess.run(
                [otool, "-L", str(binary)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode != 0:
            continue
        for line in result.stdout.splitlines()[1:]:
            raw = line.strip().split(" (", 1)[0]
            if raw.startswith("@rpath/"):
                rest = raw.removeprefix("@rpath/")
                candidates = [
                    base / rest for base in binary_rpaths(binary)
                ]
            elif raw.startswith("@loader_path") or raw.startswith("@executable_path"):
                candidates = [expand_loader(raw, binary)]
            elif raw.startswith("@"):
                continue
            else:
                candidates = [Path(raw)]
            for raw_path in candidates:
                if not raw_path.is_absolute():
                    continue
                variants, resolved = path_variants(raw_path)
                if resolved is None:
                    continue
                if not resolved.is_file():
                    continue
                libraries.update(variants)
                if not any(resolved.is_relative_to(root) for root in system_roots):
                    pending.append(resolved)
    return tuple(sorted(libraries))


def _sandbox(engine: str, work: Path) -> list[str]:
    exe = _runtime(engine)
    adapter = _NODE_ADAPTER if engine == "node-test" else _LAUNCHER
    params = {"WORK": work, "EXE": exe, "ADAPTER": adapter}
    profile = _PROFILE
    library_root: Path | None = None
    site_root: Path | None = None
    if engine in {"unittest", "pytest"}:
        lib = Path(os.__file__).resolve().parent
        site_root = lib / "site-packages"
        library_root = lib
        params.update(
            LIB=lib, SITE=site_root,
            FRAMEWORK=Path(sys.base_prefix).resolve() / "Python",
        )
        profile += _PYTHON_LIBS
        if engine == "pytest":
            site, packages = _pytest_packages()
            params["PYTEST_SITE"] = site
            profile += '(allow file-read* (literal (param "PYTEST_SITE")))\n'
            for i, package in enumerate(packages):
                params[f"PKG{i}"] = package
                profile += f'(allow file-read* (subpath (param "PKG{i}")))\n'
            # Only .py sources are included in the reviewed runtime identity.
            profile += (
                '(deny file-read* (require-all (subpath (param "PYTEST_SITE")) '
                '(regex #"[.]pyc$")))\n'
            )
        # Import only this file by absolute path before exposing the snapshot.
        args = [*_ISOLATED, "-c", f"import runpy,sys;runpy.run_path(sys.argv[1])['_{engine}']()"]
    else:
        args = ["--no-warnings", "--no-addons"]
    runtime_parents: set[Path] = set()
    for path in _runtime_libraries(exe, library_root):
        if site_root is not None and path.is_relative_to(site_root):
            continue
        escaped = str(path).replace("\\", "\\\\").replace('"', '\\"')
        profile += f'(allow file-read* file-map-executable (literal "{escaped}"))\n'
        runtime_parents.update(path.parents)
    for path in sorted(runtime_parents):
        escaped = str(path).replace("\\", "\\\\").replace('"', '\\"')
        profile += f'(allow file-read-metadata (literal "{escaped}"))\n'
    # The outer runner seals this allowlist. Never expose adjacent projects,
    # other modules' tests or secrets via a parent directory grant.
    reads = json.loads(os.environ.get("SINAN_READ_SOURCES", "[]"))
    if reads:
        # WORK may itself contain an unselected module (including cwd=".").
        # Expose only the module's own code, tests and package metadata.
        params.update(SRC=work / "src", TESTS=work / "tests", PACKAGE=work / "package.json")
        profile = profile.replace(
            '(allow file-read* (subpath (param "WORK"))',
            '(allow file-read* (subpath (param "SRC")) (subpath (param "TESTS")) (literal (param "PACKAGE")) (literal (param "WORK"))',
        )
    for i, raw in enumerate(reads):
        key = f"READ{i}"
        path = Path(raw).resolve(strict=True)
        container = Path(os.environ["HOME"]).resolve().parent
        snapshot = container / work.relative_to(container).parts[0]
        if path == snapshot or not path.is_relative_to(snapshot) or not path.is_dir():
            raise ValueError("invalid module read root")
        params[key] = path
        profile += f'(allow file-read* (subpath (param "{key}")))\n'
        profile += (f'(deny file-read* (require-all (subpath (param "{key}")) '
                    '(regex #"/([.]env[^/]*|[.]npmrc|[.]netrc|[.]pypirc|[.]ssh|[.]aws|[.]git|[.]hg|[.]svn)(/|$)")))\n')
    # realpath() needs lstat on each ancestor, never a recursive read grant.
    for i, path in enumerate(sorted({parent for p in params.values() for parent in p.parents})):
        key = f"P{i}"
        params[key] = path
        profile += f'(allow file-read-metadata (literal (param "{key}")))\n'
    argv = [_SANDBOX, "-p", profile]
    for key, path in params.items():
        argv.extend(["-D", f"{key}={path}"])
    command = [*argv, str(exe), *args, str(adapter)]
    if engine == "pytest":
        command.append(str(params["PYTEST_SITE"]))
    return command


def _files(work: Path, engine: str) -> list[str]:
    def fail(error: OSError) -> None:
        raise error

    files = []
    for directory, dirs, names in os.walk(work, onerror=fail):
        for name in dirs + names:
            path = Path(directory) / name
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("unexpected snapshot link or file type")
            if not path.is_relative_to(work / "tests"):
                continue
            if engine == "unittest":
                match = name.startswith("test") and name.endswith(".py")
            elif engine == "pytest":
                match = (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py")
            else:
                match = name.endswith((".test.js", ".test.cjs", ".test.mjs"))
            if match:
                files.append(path.relative_to(work).as_posix())
    if not 1 <= len(files) <= _MAX_CASES:
        raise ValueError("missing or excessive test files")
    return sorted(files)


def _unittest() -> None:
    """Runs only inside the sandbox. Load each file, including non-package subdirectories."""
    import importlib
    import unittest

    class Results(unittest.TestResult):
        def startTest(self, test):
            super().startTest(test)
            ids.append(test.id())

        def addSuccess(self, test):
            passed.add(test.id())

        def addSubTest(self, test, subtest, err):
            if err is not None:
                if issubclass(err[0], test.failureException):
                    self.addFailure(test, err)
                else:
                    self.addError(test, err)

    files = json.load(sys.stdin)
    fd = int(os.environ.pop("RESULT_FD"))
    ids = []
    passed = set()
    sys.path.extend([os.getcwd(), str(Path.cwd() / "src"), str(Path.cwd() / "tests")])
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for file in files:
        path = Path(file)
        module = importlib.import_module(".".join(path.with_suffix("").parts))
        tests = loader.loadTestsFromModule(module)
        if Path(module.__file__).resolve() != path.resolve() or not tests.countTestCases():
            raise ValueError("missing test cases")
        suite.addTests(tests)
    count = suite.countTestCases()
    if loader.errors or count > _MAX_CASES:
        raise ValueError("invalid test discovery")
    result = Results()
    suite.run(result)
    if result.errors or len(ids) != count:
        raise ValueError("incomplete test run")
    failed = {test.id() for test, _ in result.failures}
    failed.update(test.id() for test in result.unexpectedSuccesses)
    skipped = {test.id() for test, _ in result.skipped + result.expectedFailures}
    if (failed | skipped | passed) != set(ids):
        raise ValueError("unmatched test results")
    cases = [
        [key, "FAIL" if key in failed else "SKIP" if key in skipped else "PASS"]
        for key in ids
    ]
    with os.fdopen(fd, "w") as stream:
        json.dump(cases, stream)


def _pytest() -> None:
    """Run the installed pytest with explicit files and no repository configuration."""
    files = json.load(sys.stdin)
    fd = int(os.environ.pop("RESULT_FD"))
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    sys.path.append(sys.argv.pop())
    import pytest

    root = Path.cwd()
    expected = set(files)
    seen = set()
    phases = {}

    class Results:
        def pytest_configure(self, config):
            # A test module's pytest_plugins also imports plugins, independently
            # of entry-point autoloading and --noconftest.
            def forbid_plugins(module):
                if getattr(module, "pytest_plugins", None):
                    raise ValueError("project plugins are unsupported")

            config.pluginmanager.consider_module = forbid_plugins
            sys.path.extend([str(root), str(root / "src"), str(root / "tests")])

        def pytest_collectreport(self, report):
            if not report.passed:
                raise ValueError("incomplete pytest collection")

        def pytest_itemcollected(self, item):
            file = item.path.relative_to(root).as_posix()
            # importlib mode can map different paths (e.g. a.b and a_b) to
            # the same module name. Never credit another file for its cases.
            if (
                file not in expected or not item.nodeid.startswith(file + "::")
                or Path(item.module.__file__).resolve() != item.path
                or item.nodeid in phases or len(phases) >= _MAX_CASES
            ):
                raise ValueError("invalid pytest item")
            seen.add(file)
            phases[item.nodeid] = []

        def pytest_collection_finish(self, session):
            # Scoped parametrized fixtures may legitimately reorder execution.
            if (
                seen != expected or len(phases) != len(session.items)
                or phases.keys() != {item.nodeid for item in session.items}
            ):
                raise ValueError("incomplete pytest collection")

        def pytest_runtest_logreport(self, report):
            outcome = "skipped" if hasattr(report, "wasxfail") else report.outcome
            phases[report.nodeid].append((report.when, outcome))

    code = pytest.main([
        "-c", os.devnull, "--rootdir=.", "--confcutdir=.", "--noconftest", "--import-mode=importlib",
        "--assert=plain", "--capture=no", "-p", "no:cacheprovider", "-p", "no:terminal",
        "-W", "error::pytest.PytestCollectionWarning", "-o", "collect_imported_tests=false",
        "--", *files,
    ], plugins=[Results()])
    cases = []
    for key, reports in phases.items():
        match reports:
            case [("setup", "passed"), ("call", outcome), ("teardown", "passed")]:
                status = {"passed": "PASS", "failed": "FAIL", "skipped": "SKIP"}[outcome]
            case [("setup", "skipped"), ("teardown", "passed")]:
                status = "SKIP"
            case _:
                raise ValueError("incomplete or erroneous pytest execution")
        cases.append([key, status])
    if seen != expected or code != int(any(status == "FAIL" for _, status in cases)):
        raise ValueError("inconsistent pytest results")
    with os.fdopen(fd, "w") as stream:
        json.dump(cases, stream)


def _launch(engine: str) -> int:
    import resource
    import runpy

    work = Path.cwd()
    run = Path(os.environ["HOME"]).resolve()
    # Each snapshot is a sibling of the private run directory. A selected
    # module can be deeper, but only its own directory becomes sandbox WORK.
    if (
        run.parent not in work.parents or work.is_relative_to(run)
        or Path(os.environ["TMPDIR"]).resolve() != run
        or Path(os.environ["SINAN_TEST_REPORT"]).resolve() != run / "report.json"
    ):
        return 2
    case_topics = runpy.run_path(str(_topics_file()))["case_topics"]
    files = _files(work, engine)
    argv = _sandbox(engine, work)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (_LIMIT, _LIMIT))
    # Pass only an unlinked report descriptor. The test process has no log
    # channel to the host, and never sees SINAN_TEST_REPORT or the user's env.
    with tempfile.TemporaryFile(dir=run) as report:
        env = {
            "HOME": str(run), "TMPDIR": str(run), "LANG": "C.UTF-8",
            "OPENSSL_CONF": "/dev/null", "RESULT_FD": str(report.fileno()),
        }
        if engine == "node-test":
            env["NODE_PATH"] = os.pathsep.join([str(work), str(work / "src")])
        child = subprocess.run(
            argv, env=env, pass_fds=(report.fileno(),), input=json.dumps(files).encode(),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if child.returncode != 0:
            return 2
        report.seek(0)
        rows = json.load(report)
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_CASES:
        return 2
    cases = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            return 2
        key, status = row
        if not isinstance(key, str) or not key or status not in ("PASS", "FAIL", "SKIP"):
            return 2
        case_id = "sha256:" + hashlib.sha256((engine + "\0" + key).encode()).hexdigest()
        if case_id in cases:
            return 2
        item = {"id": case_id, "status": status}
        if topics := case_topics(key):
            item["topics"] = topics
        cases[case_id] = item
    print(json.dumps({"cases": [cases[k] for k in sorted(cases)]}))
    return int(any(item["status"] == "FAIL" for item in cases.values()))


if __name__ == "__main__":
    try:
        sys.exit(_launch(sys.argv[1]) if len(sys.argv) == 2 else 2)
    except (OSError, KeyError, ValueError, RecursionError):
        sys.exit(2)
