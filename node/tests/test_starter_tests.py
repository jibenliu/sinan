"""Run only synthetic local fixtures. No adapter invokes project scripts."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import sysconfig
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from node import starter_tests
from node.core.domain.requirement_topics import TOPICS
from node.starter_tests import starter_command, starter_runtime_files
from node.test_runs import TestSuiteRunner


class LauncherTests(unittest.TestCase):
    def test_unsupported_host_or_missing_runtime_is_unavailable(self):
        with patch.object(sys, "platform", "linux"):
            with self.assertRaises(ValueError):
                starter_command("unittest")
        with patch.object(starter_tests, "_SANDBOX", "/unavailable/sandbox-exec"):
            with self.assertRaises(ValueError):
                starter_runtime_files("node-test")
        with patch.dict(
            os.environ, {"PATH": "", "AC_NODE_EXECUTABLE": ""}
        ):
            with self.assertRaises(ValueError):
                starter_command("node-test")

    def test_node_runtime_follows_explicit_override_or_host_path(self):
        fake = Path(sys.executable).resolve()
        with patch.dict(os.environ, {"AC_NODE_EXECUTABLE": str(fake)}):
            self.assertEqual(starter_tests._node_executable(), fake)
        with patch.dict(os.environ, {"AC_NODE_EXECUTABLE": "relative/node"}):
            self.assertIsNone(starter_tests._node_executable())

    def test_pytest_rejects_missing_or_redirected_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp).resolve()
            site = prefix / "site-packages"
            outside = prefix / "elsewhere"
            outside.mkdir()
            with patch.object(sys, "prefix", str(prefix)), patch.object(
                sysconfig, "get_path", return_value=str(site),
            ):
                with self.assertRaises(ValueError):
                    starter_tests._pytest_packages()
                site.symlink_to(outside)
                with self.assertRaisesRegex(ValueError, "untrusted"):
                    starter_tests._pytest_packages()
        with patch.object(starter_tests, "_pytest_packages", side_effect=ValueError):
            with self.assertRaises(ValueError):
                starter_command("pytest")

    def test_linked_source_is_rejected_before_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "tests").mkdir()
            test = work / "tests" / "test_minimal.py"
            test.write_text("import unittest")
            (work / "link").symlink_to(test)
            with self.assertRaises(ValueError):
                starter_tests._files(work, "unittest")

    def test_linked_or_missing_topic_classifier_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp).resolve() / "topics.py"
            with patch.object(starter_tests, "_TOPICS", file):
                with self.assertRaises(ValueError):
                    starter_tests._topics_file()
                file.symlink_to(__file__)
                with self.assertRaises(ValueError):
                    starter_tests._topics_file()

    def test_run_directory_and_unrelated_trees_are_never_working_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run = root / "private" / "run"
            with patch.dict(os.environ, {
                "HOME": str(run), "TMPDIR": str(run), "SINAN_TEST_REPORT": str(run / "report.json"),
            }):
                for invalid in (run, run / "apps/foo", run.parent, root / "apps/foo"):
                    with self.subTest(path=invalid), patch.object(Path, "cwd", return_value=invalid):
                        self.assertEqual(starter_tests._launch("unittest"), 2)

    def test_unsupported_engine_cannot_supply_commands(self):
        for engine in ("pytest -k unit", "npm test", "/bin/sh", "node-test --watch", ""):
            with self.subTest(engine=engine), self.assertRaises(ValueError):
                starter_command(engine)

    def test_sandbox_profile_does_not_name_package_manager_installations(self):
        for path in ("/nix/store", "/opt/homebrew", "/usr/local"):
            self.assertNotIn(path, starter_tests._PROFILE)


class SnapshotTests(unittest.TestCase):
    engine: str

    def snapshot(self, files, timeout=10, *, cwd=".", expected_topics=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            private = root / "private"
            private.mkdir()
            marker = private / "marker"
            marker.write_text("private-marker")
            source = root / "copy-source"
            for name, data in files.items():
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(textwrap.dedent(data).replace("@MARKER@", json.dumps(str(marker))))
            snapshot = root / "snapshot"
            run = root / "snapshot-run"
            runtime_env = {}
            if self.engine == "node-test":
                node = starter_tests._node_executable()
                if node is not None:
                    runtime_env["AC_NODE_EXECUTABLE"] = str(node)
            with patch.dict(os.environ, {
                "HOME": str(private), "PATH": str(private), "PRIVATE_VALUE": "private-marker",
                "PYTEST_ADDOPTS": "--collect-only", "PYTEST_PLUGINS": "private_plugin",
                "PYTHONPATH": str(private), "NODE_OPTIONS": "--require=missing-private-module",
                **runtime_env,
            }):
                command = starter_command(self.engine)
                runtime = starter_runtime_files(self.engine)
                self.assertEqual(command, [str(runtime[0]), "-I", "-S", "-B", str(runtime[1]), self.engine])
                self.assertTrue(all(path.is_absolute() and path.is_file() for path in runtime))
                self.assertIn(Path("/usr/bin/sandbox-exec"), runtime)
                self.assertIn(Path(starter_tests.__file__).resolve().parent / "core/domain/requirement_topics.py", runtime)
                runner = TestSuiteRunner.from_config({"suites": {"starter": {
                    "command": command, "testPaths": [(Path(cwd) / "tests").as_posix() + "/"], "cwd": cwd,
                    "report": "json", "timeoutSeconds": timeout,
                }}})
                result = runner._run_snapshot(runner.suites["starter"], source, source, snapshot, run)
            self.assertEqual(marker.read_text(), "private-marker")
            self.assertFalse((run / "report.json").exists())
            self.assertEqual((run / "stderr.bin").read_bytes(), b"")
            out = (run / "stdout.bin").read_bytes()
            if result["state"] == "OK":
                report = json.loads(out)
                topics = {case["id"]: case.pop("topics") for case in report["cases"] if "topics" in case}
                for labels in topics.values():
                    self.assertTrue(labels)
                    self.assertEqual(labels, [topic for topic in TOPICS if topic in labels])
                if expected_topics is not None:
                    self.assertEqual(topics, expected_topics)
                self.assertEqual(report, {
                    "cases": [{"id": k, "status": v} for k, v in result["cases"].items()]
                })
                for key in result["cases"]:
                    self.assertRegex(key, r"^sha256:[0-9a-f]{64}$")
            else:
                self.assertEqual(out, b"")
            return result

    def invalid(self, files):
        result = self.snapshot(files)
        self.assertEqual(result["state"], "UNKNOWN", result)
        self.assertEqual(result["reasonCode"], "TEST_REPORT_INVALID")
        self.assertEqual(result["exitCode"], 2)


@unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
class UnittestTests(SnapshotTests):
    engine = "unittest"

    def test_nested_module_grants_no_peer_reads_and_keeps_original_case_ids(self):
        key = "unittest\0tests.test_local.Local.test_empty_private_marker"
        case_id = "sha256:" + hashlib.sha256(key.encode()).hexdigest()
        result = self.snapshot({
            "apps/foo/src/fixture.py": "value = 3",
            "apps/foo/node/core/domain/requirement_topics.py": "raise AssertionError('untrusted classifier')",
            "apps/foo/tests/test_local.py": """
                import unittest
                from pathlib import Path
                from fixture import value

                class Local(unittest.TestCase):
                    def test_empty_private_marker(self):
                        self.assertEqual(Path.cwd().parts[-2:], ("apps", "foo"))
                        self.assertEqual(value, 3)
                    def test_opaque(self):
                        for path in ("../bar/src/fixture.py", "../../root.py"):
                            with self.assertRaises(PermissionError):
                                Path(path).read_text()
            """,
            "apps/bar/src/fixture.py": "value = 7",
            "apps/bar/tests/test_local.py": "raise AssertionError",
            "root.py": "raise AssertionError",
        }, cwd="apps/foo", expected_topics={case_id: ["empty"]})
        self.assertEqual(result["counts"]["pass"], 2, result)

    def test_assertions_skip_nested_discovery_and_stable_ids(self):
        files = {
            "addition.py": "def add(a, b): return a + b",
            "src/constants.py": "x = 3",
            "tests/plain/test_calc.py": """
                import unittest
                from addition import add
                from constants import x

                class Example(unittest.TestCase):
                    def test_pass(self):
                        print('private-marker')
                        self.assertEqual(add(x, 1), 4)

                    def test_fail(self):
                        self.assertEqual(add(x, 2), 0, 'private-marker')

                    @unittest.skip('private-marker')
                    def test_skip(self): pass
            """,
        }
        first = self.snapshot(files)
        self.assertEqual(first["counts"], {"pass": 1, "fail": 1, "skip": 1, "total": 3}, first)
        self.assertEqual(first["exitCode"], 1)
        self.assertEqual(self.snapshot(files)["cases"], first["cases"])

    def test_empty_file_and_missing_dependency_never_pass(self):
        for content in ("", "def test_not_unittest(): pass", "import sinan_missing_dependency"):
            with self.subTest(content=content):
                self.invalid({
                    "tests/test_good.py": "import unittest\nclass T(unittest.TestCase):\n def test_one(self): pass",
                    "tests/nested/test_empty.py": content,
                })

    def test_expected_failure_is_not_a_pass(self):
        result = self.snapshot({"tests/test_skip.py": """
            import unittest
            class T(unittest.TestCase):
                @unittest.expectedFailure
                def test_expected(self): self.fail()
        """})
        self.assertEqual(result["counts"], {"pass": 0, "fail": 0, "skip": 1, "total": 1})
        self.assertEqual(result["exitCode"], 0)

    def test_timeout(self):
        result = self.snapshot({"tests/test_block.py": "import time; time.sleep(30)"}, timeout=1)
        self.assertEqual(result["reasonCode"], "TEST_TIMEOUT", result)

    def test_native_restrictions_and_isolation(self):
        result = self.snapshot({
            ".env.local": "private-marker",
            ".ssh/config": "private-marker",
            "tests/test_boundary.py": """
                import os, socket, subprocess, sys, unittest
                from pathlib import Path

                class Boundary(unittest.TestCase):
                    def test_permissions(self):
                        self.assertTrue(sys.flags.isolated and sys.flags.no_site)
                        for key in ('PRIVATE_VALUE', 'PYTHONPATH', 'RESULT_FD', 'SINAN_TEST_REPORT'):
                            self.assertNotIn(key, os.environ)
                        for path in (@MARKER@, '.env.local', '.ssh/config'):
                            with self.assertRaises(PermissionError):
                                Path(path).read_text()
                        for path in (@MARKER@, __file__):
                            with self.assertRaises(PermissionError):
                                Path(path).write_text('altered')
                        with self.assertRaises(PermissionError):
                            subprocess.run([sys.executable, '-ISB', '-c', 'pass'])
                        with self.assertRaises(PermissionError):
                            with socket.socket() as sock:
                                sock.bind(('127.0.0.1', 0))
            """,
        })
        self.assertEqual(result["counts"]["pass"], 1, result)


@unittest.skipUnless(
    sys.platform == "darwin" and (Path(sysconfig.get_path("purelib")) / "pytest/__init__.py").is_file(),
    "requires macOS sandbox-exec and pytest installed in the Host interpreter",
)
class PytestTests(SnapshotTests):
    engine = "pytest"

    def test_nested_module_imports_only_its_sources(self):
        result = self.snapshot({
            "apps/foo/src/fixture.py": "value = 3",
            "apps/foo/tests/test_local.py": """
                import pytest
                from pathlib import Path
                from fixture import value

                def test_local():
                    assert Path.cwd().parts[-2:] == ("apps", "foo")
                    assert value == 3
                    with pytest.raises(PermissionError):
                        Path("../bar/src/fixture.py").read_text()
            """,
            "apps/bar/src/fixture.py": "value = 7",
            "apps/bar/tests/test_local.py": "raise AssertionError",
        }, cwd="apps/foo")
        self.assertEqual(result["counts"]["pass"], 1, result)

    def test_runtime_identity_tracks_trusted_sources(self):
        site, _ = starter_tests._pytest_packages()
        runtime = starter_runtime_files(self.engine)
        self.assertIn(site / "pytest/__init__.py", runtime)
        self.assertIn(site / "_pytest/main.py", runtime)
        self.assertIn(site / "pluggy/__init__.py", runtime)
        self.assertFalse(any(path.suffix in {".pth", ".pyc"} for path in runtime))

    def test_parameterized_nested_discovery_failures_and_stable_ids(self):
        files = {
            "addition.py": "def add(a, b): return a + b",
            "src/constants.py": "x = 2",
            "test_outside.py": "raise AssertionError",
            "tests/testunrelated.py": "raise AssertionError",
            "tests/plain/test_calc.py": """
                import pytest
                from addition import add
                from constants import x

                @pytest.mark.parametrize("n", [1, 2], ids=["private-marker", "other"])
                def test_add(n):
                    print("private-marker")
                    assert add(x, n) == 3, "private-marker"
            """,
            "tests/other/test_calc.py": """
                import pytest

                @pytest.fixture(scope="module", params=[1, 2])
                def positive(request): return request.param

                def test_positive(positive): assert positive > 0
                def test_small(positive): assert positive < 3
            """,
            "tests/suffix_test.py": "class TestSuite:\n def test_one(self): pass",
        }
        first = self.snapshot(files)
        self.assertEqual(first["counts"], {"pass": 6, "fail": 1, "skip": 0, "total": 7}, first)
        self.assertEqual(first["exitCode"], 1)
        self.assertEqual(self.snapshot(files)["cases"], first["cases"])

    def test_empty_skipped_module_and_broken_discovery_are_rejected(self):
        for content in (
            "", "class TestEmpty: pass", "this is not python!", "import sinan_missing_dependency",
            "import pytest; pytest.skip('private-marker', allow_module_level=True)",
            "pytest_plugins = ['plugin']\ndef test_ok(): pass",
            "def test_unknown_fixture(unknown_fixture): pass",
            "def setup_module(): raise RuntimeError\ndef test_ok(): pass",
            "def teardown_module(): raise RuntimeError\ndef test_ok(): pass",
            "class TestIgnored:\n def __init__(self): pass\n def test_lost(self): pass\n"
            "def test_ok(): pass",
            "def test_repeat(request):\n"
            " if len(request.session.items) == 2: request.session.items.append(request.node)",
            "import pytest\ndef test_exit(): pytest.exit('stop', returncode=0)",
        ):
            with self.subTest(content=content):
                self.invalid({
                    "tests/test_a.py": "def test_good(): pass",
                    "tests/nested/b_test.py": content,
                    "plugin.py": "# A plugin with no hooks would otherwise pass.",
                })

    def test_module_name_collision_cannot_mask_a_failure(self):
        self.invalid({
            "tests/a.b/test_calc.py": "def test_ok(): pass",
            "tests/a_b/test_calc.py": "def test_bad(): assert False",
        })

    def test_case_limit_is_inclusive(self):
        def files(count):
            return {"tests/test_limit.py": f"""
                import pytest
                @pytest.mark.parametrize("x", range({count}))
                def test_limit(x): pass
            """}

        result = self.snapshot(files(512))
        self.assertEqual(result["counts"]["pass"], 512, result)
        self.invalid(files(513))

    def test_skip_xfail_and_unexpected_pass_never_become_passes(self):
        result = self.snapshot({"tests/test_skip.py": """
            import pytest
            @pytest.mark.skip(reason='private-marker')
            def test_static_skip(): pass
            def test_dynamic_skip(): pytest.skip('private-marker')
            @pytest.mark.xfail
            def test_expected(): assert False
            @pytest.mark.xfail
            def test_unexpected(): pass
            def test_peer(): pass
        """})
        self.assertEqual(result["counts"], {"pass": 1, "fail": 0, "skip": 4, "total": 5}, result)
        self.assertEqual(result["exitCode"], 0)

    def test_native_restrictions_and_configuration_isolation(self):
        result = self.snapshot({
            "pytest.ini": "[pytest]\naddopts = --collect-only -p private_plugin",
            "pyproject.toml": "invalid TOML",
            "conftest.py": "raise AssertionError",
            "tests/conftest.py": "raise AssertionError",
            "tests/nested/conftest.py": "raise AssertionError",
            "pytest.py": "raise AssertionError",
            "pluggy.py": "raise AssertionError",
            ".env.local": "private-marker",
            "tests/nested/test_boundary.py": """
                import os, socket, subprocess, sys
                from pathlib import Path
                import pytest

                def test_permissions():
                    assert sys.flags.isolated and sys.flags.no_site
                    assert os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] == '1'
                    for key in ('PRIVATE_VALUE', 'PYTHONPATH', 'RESULT_FD', 'SINAN_TEST_REPORT',
                                'PYTEST_ADDOPTS', 'PYTEST_PLUGINS'):
                        assert key not in os.environ
                    assert not Path(pytest.__file__).is_relative_to(Path.cwd())
                    site = Path(pytest.__file__).parents[1]
                    metadata = next(site.glob('pytest-*.dist-info')) / 'METADATA'
                    for path in (@MARKER@, '.env.local', metadata):
                        with pytest.raises(PermissionError):
                            Path(path).read_text()
                    for path in (@MARKER@, __file__):
                        with pytest.raises(PermissionError):
                            Path(path).write_text('altered')
                    with pytest.raises(PermissionError):
                        subprocess.run([sys.executable, '-ISB', '-c', 'pass'])
                    with pytest.raises(PermissionError):
                        with socket.socket() as sock:
                            sock.bind(('127.0.0.1', 0))
            """,
        })
        self.assertEqual(result["counts"]["pass"], 1, result)

    def test_timeout(self):
        result = self.snapshot({"tests/test_block.py": "import time; time.sleep(30)"}, timeout=1)
        self.assertEqual(result["reasonCode"], "TEST_TIMEOUT", result)


@unittest.skipUnless(
    sys.platform == "darwin" and starter_tests._node_executable() is not None,
    "requires macOS sandbox-exec and a Node runtime",
)
class NodeTests(SnapshotTests):
    engine = "node-test"

    def test_nested_module_imports_only_its_sources(self):
        result = self.snapshot({
            "apps/foo/src/fixture.js": "module.exports = 3;",
            "apps/foo/tests/local.test.cjs": """
                const test = require('node:test');
                const assert = require('node:assert/strict');
                const fs = require('node:fs');
                test('local', () => {
                  assert.ok(process.cwd().endsWith('/apps/foo'));
                  assert.equal(require('fixture'), 3);
                  assert.throws(() => fs.readFileSync('../bar/src/fixture.js'), {code:'EPERM'});
                });
            """,
            "apps/bar/src/fixture.js": "module.exports = 7;",
            "apps/bar/tests/local.test.cjs": "throw new Error()",
        }, cwd="apps/foo")
        self.assertEqual(result["counts"]["pass"], 1, result)

    def test_builtin_runner_all_extensions_and_stable_ids(self):
        files = {
            "package.json": '{"scripts":{"test":"unavailable-command"}}',
            "addition.js": "module.exports = (a, b) => a + b;",
            "src/fixture-value.js": "module.exports = 3;",
            "tests/a.test.js": """
                const { test } = require('node:test');
                const assert = require('node:assert/strict');
                const add = require('addition');
                const x = require('fixture-value');
                test('private-marker', () => { console.error('private-marker'); assert.equal(add(x,1), 4); });
            """,
            "tests/plain/b.test.cjs": """
                const { describe, it } = require('node:test');
                const assert = require('node:assert/strict');
                describe('group', () => { it('fails', () => assert.equal(1, 0, 'private-marker')); });
            """,
            "tests/plain/c.test.mjs": """
                import { test } from 'node:test';
                test.skip('private-marker', () => {});
            """,
        }
        first = self.snapshot(files)
        self.assertEqual(first["counts"], {"pass": 1, "fail": 1, "skip": 1, "total": 3}, first)
        self.assertEqual(first["exitCode"], 1)
        self.assertEqual(self.snapshot(files)["cases"], first["cases"])

    def test_empty_file_and_missing_dependency_never_pass(self):
        for content in ("", "import 'sinan-missing-dependency'"):
            with self.subTest(content=content):
                self.invalid({
                    "tests/one.test.js": "require('node:test')('ok', () => {})",
                    "tests/nested/two.test.mjs": content,
                })

    def test_skipped_group_is_visible_even_with_passing_peer(self):
        result = self.snapshot({"tests/skip.test.mjs": """
            import { describe, test } from 'node:test';
            describe.skip('group', () => { test('not run', () => {}); });
            test.todo('later');
            test('valid', () => {});
        """})
        self.assertEqual(result["counts"], {"pass": 1, "fail": 0, "skip": 2, "total": 3})
        self.assertEqual(result["exitCode"], 0)

    def test_timeout(self):
        result = self.snapshot({"tests/a.test.js": "while (true) {}"}, timeout=1)
        self.assertEqual(result["reasonCode"], "TEST_TIMEOUT", result)

    def test_native_restrictions_and_isolation(self):
        result = self.snapshot({
            ".npmrc": "private-marker",
            ".netrc": "private-marker",
            "tests/limits.test.cjs": """
                const test = require('node:test');
                const fs = require('node:fs');
                const net = require('node:net');
                const { spawnSync } = require('node:child_process');
                const assert = require('node:assert/strict');
                test('permissions', async () => {
                  for (const key of ['PRIVATE_VALUE', 'NODE_OPTIONS', 'RESULT_FD', 'SINAN_TEST_REPORT'])
                    assert.equal(process.env[key], undefined);
                  for (const path of [@MARKER@, '.npmrc', '.netrc'])
                    assert.throws(() => fs.readFileSync(path), {code:'EPERM'});
                  for (const path of [@MARKER@, __filename])
                    assert.throws(() => fs.writeFileSync(path, 'altered'), {code:'EPERM'});
                  const spawn = spawnSync(process.execPath, ['-e', 'void 0']);
                  assert.equal(spawn.error.code, 'EPERM');
                  const server = net.createServer();
                  const code = await new Promise(resolve => {
                    server.on('error', e => resolve(e.code));
                    server.listen(0, '127.0.0.1', () => server.close(() => resolve('open')));
                  });
                  assert.equal(code, 'EPERM');
                });
            """,
        })
        self.assertEqual(result["counts"]["pass"], 1, result)


if __name__ == "__main__":
    unittest.main()
