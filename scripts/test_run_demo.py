"""Tests for the stdlib demo launcher.

These tests never start the real coordinator, web client or node runner and
never invoke a model. They exercise argument/config validation, demo asset
validation, state ownership/reset safety, check-mode side effects, process
command construction, direct helper probes against local stub HTTP servers
(including a bad proxy environment) and a couple of CLI subprocess smoke tests.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import http.server
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.request import build_opener

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import run_demo  # noqa: E402

REAL_REPO_ROOT = REPO_ROOT


def make_fake_repo(
    root: Path,
    *,
    assertion_pack: dict | None = None,
    source_files: dict[str, str] | None = None,
) -> Path:
    repo = root / "fake-repo"
    for relative in (
        "services/coordinator/api/__init__.py",
        "clients/web/server/__init__.py",
        "node/runner/__init__.py",
    ):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# stub for launcher tests\n", encoding="utf-8")
    files = (
        source_files
        if source_files is not None
        else {"web/index.html": "<p>replace me</p>\n"}
    )
    for relative, content in files.items():
        path = repo / "examples/demo/repo" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    pack = (
        assertion_pack
        if assertion_pack is not None
        else {
            "acceptanceId": "AC01",
            "title": "Demo page content",
            "assertions": [
                {
                    "assertionId": "AC01",
                    "kind": "file_contains",
                    "path": "web/index.html",
                    "expected": "Hello from AgentConsistency",
                }
            ],
        }
    )
    pack_path = repo / "examples/demo/ac01.json"
    pack_path.parent.mkdir(parents=True, exist_ok=True)
    pack_path.write_text(json.dumps(pack), encoding="utf-8")
    return repo


def check_ports() -> tuple[int, int]:
    """Use the demo default when free, or pick two distinct loopback ports."""
    with socket.socket() as coordinator, socket.socket() as web:
        try:
            coordinator.bind((run_demo.HOST, run_demo.COORDINATOR_PORT))
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
            coordinator.bind((run_demo.HOST, 0))
        web.bind((run_demo.HOST, 0))
        return coordinator.getsockname()[1], web.getsockname()[1]


def check_host_port() -> int:
    with socket.socket() as host:
        host.bind((run_demo.HOST, 0))
        return host.getsockname()[1]


def command_value(command: tuple[str, ...], flag: str) -> str:
    index = command.index(flag)
    return command[index + 1]


def default_which(name: str) -> str | None:
    return {
        "uv": "/fake/bin/uv",
        "codex": "/fake/bin/codex",
        "claude": "/fake/bin/claude",
    }.get(name)


class FakeRepoTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.tmp = Path(self._temporary.name).resolve()
        self.repo = make_fake_repo(self.tmp)
        self.cwd = self.repo
        self.which_map: dict[str, str | None] = {
            "uv": "/fake/bin/uv",
            "codex": "/fake/bin/codex",
            "claude": "/fake/bin/claude",
        }

    def which(self, name: str) -> str | None:
        return self.which_map.get(name)

    def parse(self, *args: str):
        return run_demo.build_parser().parse_args(list(args))

    def config(
        self,
        *extra: str,
        repo_root: Path | None = None,
        cwd: Path | None = None,
        which=None,
        harness: str | None = "codex",
    ):
        args_list = list(extra)
        if (
            harness is not None
            and "--harness" not in args_list
            and "--no-runner" not in args_list
        ):
            # The launcher has no implicit harness; fixtures pass one
            # explicitly unless a test is exercising the missing-harness path.
            args_list = ["--harness", harness, *args_list]
        parser = run_demo.build_parser()
        args = parser.parse_args(args_list)
        return run_demo.build_config(
            args,
            repo_root=repo_root or self.repo,
            cwd=cwd or self.cwd,
            which=which or self.which,
        )

    def assert_config_error(self, pattern: str, *extra: str, **kwargs):
        with self.assertRaises(run_demo.ConfigError) as caught:
            self.config(*extra, **kwargs)
        self.assertRegex(str(caught.exception), pattern)
        return caught.exception


class RepoLocationTests(unittest.TestCase):
    def test_locate_repo_root_from_nested_script_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            tmp = Path(temporary).resolve()
            repo = make_fake_repo(tmp)
            scripts = repo / "scripts"
            scripts.mkdir()
            self.assertEqual(run_demo.locate_repo_root(scripts), repo)
            script_file = scripts / "run_demo.py"
            script_file.write_text("# stub\n", encoding="utf-8")
            self.assertEqual(run_demo.locate_repo_root(script_file), repo)

    def test_locate_repo_root_rejects_unknown_tree(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(run_demo.ConfigError) as caught:
                run_demo.locate_repo_root(Path(temporary))
            self.assertIn("could not locate", str(caught.exception))

    def test_real_repository_layout_is_detected(self) -> None:
        self.assertEqual(run_demo.locate_repo_root(), REAL_REPO_ROOT)


class AssetValidationTests(FakeRepoTestCase):
    def test_real_demo_assets_are_valid(self) -> None:
        assets = run_demo.validate_demo_assets(REAL_REPO_ROOT)
        self.assertEqual(assets.source, REAL_REPO_ROOT / "examples/demo/repo")
        self.assertEqual(
            assets.assertion_pack,
            REAL_REPO_ROOT / "examples/demo/ac01.json",
        )
        self.assertEqual(
            assets.assertion_ids,
            ("AC01", "AC02", "AC03", "AC04", "AC05", "AC06"),
        )

    def test_missing_source_file_referenced_by_pack_is_rejected(self) -> None:
        repo = make_fake_repo(
            self.tmp / "missing-ref",
            assertion_pack={
                "acceptanceId": "AC01",
                "assertions": [
                    {
                        "assertionId": "AC01",
                        "kind": "file_contains",
                        "path": "web/missing.html",
                        "expected": "x",
                    }
                ],
            },
        )
        with self.assertRaises(run_demo.ConfigError) as caught:
            run_demo.validate_demo_assets(repo)
        self.assertIn("does not exist", str(caught.exception))

    def test_pack_path_escape_is_rejected(self) -> None:
        repo = make_fake_repo(
            self.tmp / "escape",
            assertion_pack={
                "acceptanceId": "AC01",
                "assertions": [
                    {
                        "assertionId": "AC01",
                        "kind": "file_contains",
                        "path": "../../outside.txt",
                        "expected": "x",
                    }
                ],
            },
        )
        with self.assertRaises(run_demo.ConfigError) as caught:
            run_demo.validate_demo_assets(repo)
        self.assertIn("must stay inside", str(caught.exception))

    def test_pack_acceptance_id_mismatch_is_rejected(self) -> None:
        repo = make_fake_repo(
            self.tmp / "wrong-acceptance",
            assertion_pack={
                "acceptanceId": "AC02",
                "assertions": [
                    {
                        "assertionId": "AC01",
                        "kind": "file_contains",
                        "path": "web/index.html",
                        "expected": "x",
                    }
                ],
            },
        )
        with self.assertRaises(run_demo.ConfigError) as caught:
            run_demo.validate_demo_assets(repo)
        self.assertIn("acceptanceId must be 'AC01'", str(caught.exception))

    def test_pack_without_ac01_assertion_is_rejected(self) -> None:
        repo = make_fake_repo(
            self.tmp / "wrong-assertion",
            assertion_pack={
                "acceptanceId": "AC01",
                "assertions": [
                    {
                        "assertionId": "AC02",
                        "kind": "file_contains",
                        "path": "web/index.html",
                        "expected": "x",
                    }
                ],
            },
        )
        with self.assertRaises(run_demo.ConfigError) as caught:
            run_demo.validate_demo_assets(repo)
        self.assertIn("no assertion matches AC01", str(caught.exception))

    def test_invalid_json_pack_is_rejected(self) -> None:
        repo = make_fake_repo(self.tmp / "bad-json")
        (repo / "examples/demo/ac01.json").write_text(
            "{not json",
            encoding="utf-8",
        )
        with self.assertRaises(run_demo.ConfigError) as caught:
            run_demo.validate_demo_assets(repo)
        self.assertIn("invalid demo assertion pack", str(caught.exception))

    def test_empty_assertions_are_rejected(self) -> None:
        repo = make_fake_repo(
            self.tmp / "empty-assertions",
            assertion_pack={"acceptanceId": "AC01", "assertions": []},
        )
        with self.assertRaises(run_demo.ConfigError) as caught:
            run_demo.validate_demo_assets(repo)
        self.assertIn("non-empty array", str(caught.exception))


class ConfigTests(FakeRepoTestCase):
    def test_explicit_harness_config(self) -> None:
        config = self.config("--harness", "codex")
        self.assertEqual(config.harness, "codex")
        self.assertEqual(config.web_port, 8081)
        self.assertEqual(config.project_id, "P9")
        self.assertTrue(config.runner_enabled)
        self.assertFalse(config.reset)
        self.assertFalse(config.check_only)
        self.assertEqual(
            config.state_dir,
            self.repo / ".agentconsistency/demo",
        )
        self.assertTrue(config.state_dir_is_default)
        self.assertEqual(config.coordinator_url, "http://127.0.0.1:8080")
        self.assertEqual(config.web_url, "http://127.0.0.1:8081")
        self.assertEqual(config.uv_path, "/fake/bin/uv")
        self.assertEqual(config.assertion_ids, ("AC01",))
        self.assertEqual(config.output_dir, self.repo / ".artifacts/output")

    def test_output_dir_default_custom_and_relative(self) -> None:
        custom = self.tmp / "accepted-out"
        config = self.config("--output-dir", str(custom))
        self.assertEqual(config.output_dir, custom.resolve())
        relative = self.config("--output-dir", "relative-out", cwd=self.tmp)
        self.assertEqual(relative.output_dir, (self.tmp / "relative-out").resolve())

    def test_output_dir_rejects_overlapping_and_unsafe_paths(self) -> None:
        self.assert_config_error(
            "repository root|parents",
            "--output-dir",
            str(self.repo),
        )
        self.assert_config_error(
            "repository root|parents",
            "--output-dir",
            str(self.tmp),
        )
        self.assert_config_error(
            "baseline source",
            "--output-dir",
            str(self.repo / "examples/demo/repo"),
        )
        self.assert_config_error(
            "baseline source",
            "--output-dir",
            str(self.repo / "examples/demo/repo/out"),
        )
        self.assert_config_error(
            "demo state dir",
            "--output-dir",
            str(self.repo / ".agentconsistency/demo"),
        )
        self.assert_config_error(
            "demo state dir",
            "--output-dir",
            str(self.repo / ".agentconsistency/demo/out"),
        )
        self.assert_config_error(
            "inside .git",
            "--output-dir",
            str(self.repo / ".git/out"),
        )
        self.assert_config_error(
            "home directory",
            "--output-dir",
            str(Path.home()),
        )
        self.assert_config_error(
            "output-dir must not be empty",
            "--output-dir",
            "",
        )

    def test_runner_mode_requires_explicit_harness(self) -> None:
        called: list[str] = []

        def tracking_which(name: str) -> str | None:
            called.append(name)
            return self.which(name)

        with self.assertRaises(run_demo.ConfigError) as caught:
            self.config(
                harness=None,
                which=tracking_which,
            )
        message = str(caught.exception)
        self.assertIn("--harness", message)
        self.assertIn("--harness codex", message)
        self.assertIn("--harness claude", message)
        self.assertIn("--no-runner", message)
        # No CLI probing/inference may happen for a missing harness.
        self.assertNotIn("codex", called)
        self.assertNotIn("claude", called)

    def test_check_mode_requires_explicit_harness(self) -> None:
        self.assert_config_error(
            "--harness codex.*--harness claude",
            "--check",
            harness=None,
        )

    def test_no_runner_allows_missing_harness(self) -> None:
        called: list[str] = []

        def tracking_which(name: str) -> str | None:
            called.append(name)
            return self.which(name)

        config = self.config("--no-runner", harness=None, which=tracking_which)
        self.assertFalse(config.runner_enabled)
        self.assertIsNone(config.harness)
        self.assertNotIn("codex", called)
        self.assertNotIn("claude", called)

    def test_claude_port_no_runner_and_project_options(self) -> None:
        config = self.config(
            "--harness",
            "claude",
            "--port",
            "18081",
            "--no-runner",
            "--project-id",
            " P7 ",
        )
        self.assertEqual(config.harness, "claude")
        self.assertEqual(config.web_port, 18081)
        self.assertFalse(config.runner_enabled)
        self.assertEqual(config.project_id, "P7")
        self.assertEqual(config.web_url, "http://127.0.0.1:18081")

    def test_reset_and_dry_run_flags(self) -> None:
        config = self.config("--reset", "--dry-run", "--no-runner")
        self.assertTrue(config.reset)
        self.assertTrue(config.check_only)
        self.assertTrue(self.parse("--check").check_only)
        self.assertTrue(self.parse("--dry-run").check_only)

    def test_coordinator_port_conflict_is_rejected(self) -> None:
        self.assert_config_error("conflicts with the coordinator", "--port", "8080")

    def test_invalid_ports_and_harness_are_rejected_by_parser(self) -> None:
        for args in (["--port", "0"], ["--port", "70000"], ["--port", "abc"]):
            with self.subTest(args=args):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        self.parse(*args)
                self.assertEqual(caught.exception.code, 2)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                self.parse("--harness", "other")
        self.assertEqual(caught.exception.code, 2)

    def test_empty_project_id_is_rejected(self) -> None:
        self.assert_config_error("project-id", "--project-id", "   ")

    def test_empty_state_dir_is_rejected(self) -> None:
        self.assert_config_error("state-dir must not be empty", "--state-dir", "")

    def test_empty_custom_state_dir_is_adoptable(self) -> None:
        state = self.tmp / "custom-state"
        state.mkdir()
        config = self.config("--state-dir", str(state))
        self.assertEqual(config.state_dir, state.resolve())
        self.assertFalse(config.state_dir_is_default)

    def test_state_dir_rejects_repository_root_and_ancestors(self) -> None:
        self.assert_config_error(
            "repository root",
            "--state-dir",
            str(self.repo),
        )
        self.assert_config_error(
            "repository root",
            "--state-dir",
            str(self.tmp),
        )

    def test_state_dir_rejects_filesystem_root(self) -> None:
        self.assert_config_error("filesystem root", "--state-dir", "/")

    def test_state_dir_rejects_cwd_and_its_ancestors(self) -> None:
        workdir = self.tmp / "work"
        workdir.mkdir()
        self.assert_config_error(
            "current working directory",
            "--state-dir",
            str(workdir),
            cwd=workdir,
        )
        nested = workdir / "nested"
        nested.mkdir()
        self.assert_config_error(
            "current working directory",
            "--state-dir",
            str(workdir),
            cwd=nested,
        )

    def test_state_dir_rejects_home_directory(self) -> None:
        home = self.tmp / "fake-home"
        home.mkdir()
        with mock.patch.object(Path, "home", return_value=home):
            self.assert_config_error("home directory", "--state-dir", str(home))

    def test_state_dir_rejects_symlink(self) -> None:
        target = self.tmp / "real-state"
        target.mkdir()
        link = self.tmp / "linked-state"
        link.symlink_to(target)
        self.assert_config_error("symlink", "--state-dir", str(link))

    def test_state_dir_rejects_existing_file(self) -> None:
        state_file = self.tmp / "state-file"
        state_file.write_text("not a dir", encoding="utf-8")
        self.assert_config_error("not a directory", "--state-dir", str(state_file))

    def test_custom_nonempty_unmarked_state_dir_is_refused(self) -> None:
        state = self.tmp / "unmarked-state"
        state.mkdir()
        keep = state / "keep.txt"
        keep.write_text("user data", encoding="utf-8")
        self.assert_config_error("without a demo marker", "--state-dir", str(state))
        self.assertTrue(keep.exists())

    def test_custom_marked_state_dir_is_reused(self) -> None:
        state = self.tmp / "marked-state"
        config = self.config("--state-dir", str(state))
        run_demo.prepare_state_dir(config)
        marker = json.loads(
            (state / run_demo.STATE_MARKER_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(marker["schema"], run_demo.STATE_MARKER_SCHEMA)
        self.assertEqual(marker["repoRoot"], str(self.repo))
        reused = self.config("--state-dir", str(state))
        self.assertFalse(reused.state_dir_is_default)
        info = run_demo.inspect_state_dir(state, self.repo, False)
        self.assertTrue(info.owned)
        self.assertTrue(info.marker_valid)

    def test_stale_marker_for_other_repo_root_is_refused(self) -> None:
        state = self.tmp / "stale-state"
        state.mkdir()
        (state / run_demo.STATE_MARKER_NAME).write_text(
            json.dumps(
                {
                    "schema": run_demo.STATE_MARKER_SCHEMA,
                    "repoRoot": "/some/other/checkout",
                }
            ),
            encoding="utf-8",
        )
        self.assert_config_error("unrecognized or stale", "--state-dir", str(state))

    def test_default_state_dir_is_owned_by_default_location(self) -> None:
        state = self.repo / ".agentconsistency/demo"
        state.mkdir(parents=True)
        (state / "existing.txt").write_text("leftover", encoding="utf-8")
        config = self.config()
        self.assertTrue(config.state_dir_is_default)
        info = run_demo.inspect_state_dir(state, self.repo, True)
        self.assertTrue(info.owned)
        self.assertTrue(info.exists)


class StateLifecycleTests(FakeRepoTestCase):
    def test_prepare_creates_layout_and_marker(self) -> None:
        config = self.config()
        run_demo.prepare_state_dir(config)
        self.assertTrue(config.logs_dir.is_dir())
        self.assertTrue(config.workspaces_dir.is_dir())
        self.assertTrue(config.output_dir.is_dir())
        marker = json.loads(
            config.marker_path.read_text(encoding="utf-8")
        )
        self.assertEqual(marker["schema"], run_demo.STATE_MARKER_SCHEMA)
        self.assertEqual(marker["repoRoot"], str(self.repo))
        self.assertEqual(marker["stateDir"], str(config.state_dir))
        first = config.marker_path.read_text(encoding="utf-8")
        run_demo.prepare_state_dir(config)
        self.assertEqual(config.marker_path.read_text(encoding="utf-8"), first)

    def test_reset_default_state_only_touches_demo_dir(self) -> None:
        state = self.repo / ".agentconsistency/demo"
        (state / "logs").mkdir(parents=True)
        (state / "workspaces").mkdir(parents=True)
        (state / "coordinator.sqlite3").write_text("db", encoding="utf-8")
        (state / "node.sqlite3").write_text("db", encoding="utf-8")
        (state / "logs/coordinator.log").write_text("log", encoding="utf-8")
        workspace_file = state / "workspaces/w1/file.txt"
        workspace_file.parent.mkdir(parents=True)
        workspace_file.write_text("work", encoding="utf-8")
        # Manual three-terminal state and unrelated siblings must survive.
        parent = self.repo / ".agentconsistency"
        manual_node = parent / "node.sqlite3"
        manual_node.write_text("manual node state", encoding="utf-8")
        manual_workspaces = parent / "workspaces"
        manual_workspaces.mkdir()
        manual_workspace_file = manual_workspaces / "manual.txt"
        manual_workspace_file.write_text("manual", encoding="utf-8")
        sibling = parent / "keep.txt"
        sibling.write_text("keep", encoding="utf-8")
        config = self.config("--reset")
        self.assertTrue(run_demo.reset_state_dir(config))
        self.assertFalse(state.exists())
        self.assertTrue(parent.is_dir())
        self.assertEqual(manual_node.read_text(encoding="utf-8"), "manual node state")
        self.assertTrue(manual_workspace_file.exists())
        self.assertEqual(sibling.read_text(encoding="utf-8"), "keep")
        self.assertEqual(
            (self.repo / "examples/demo/ac01.json").exists(),
            True,
        )

    def test_reset_custom_marked_state_only_touches_state(self) -> None:
        state = self.tmp / "custom-state"
        neighbor = self.tmp / "neighbor.txt"
        neighbor.write_text("neighbor", encoding="utf-8")
        config = self.config("--state-dir", str(state))
        run_demo.prepare_state_dir(config)
        (state / "node.sqlite3").write_text("db", encoding="utf-8")
        self.assertTrue(run_demo.reset_state_dir(config))
        self.assertFalse(state.exists())
        self.assertEqual(neighbor.read_text(encoding="utf-8"), "neighbor")

    def test_reset_missing_state_reports_nothing_to_remove(self) -> None:
        config = self.config("--reset")
        self.assertFalse(run_demo.reset_state_dir(config))

    def test_reset_refuses_unowned_custom_dir(self) -> None:
        state = self.tmp / "unowned-state"
        state.mkdir()
        keep = state / "keep.txt"
        keep.write_text("user data", encoding="utf-8")
        # Build a valid config first, then point a copy at the unowned dir to
        # exercise reset_state_dir's own defense-in-depth check.
        base = self.config()
        forged = dataclasses.replace(
            base,
            state_dir=state.resolve(),
            state_dir_is_default=False,
        )
        with self.assertRaises(run_demo.ConfigError):
            run_demo.reset_state_dir(forged)
        self.assertTrue(keep.exists())


class CheckModeTests(FakeRepoTestCase):
    def run_check_capture(self, config, **kwargs) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = run_demo.run_check(config, **kwargs)
        return code, output.getvalue()

    def test_check_passes_with_injected_prerequisites(self) -> None:
        config = self.config("--check", "--port", "18081")
        code, output = self.run_check_capture(
            config,
            which=self.which,
            port_checker=lambda host, port: True,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("Checks passed", output)
        self.assertIn("http://127.0.0.1:18081", output)
        self.assertIn("[ok] harness CLI (codex): /fake/bin/codex", output)
        self.assertIn("demo project:   P9 worker node N3", output)
        self.assertIn("examples/demo/ac01.json", output)
        self.assertIn("node.host run", output)
        self.assertIn("--harness codex", output)
        self.assertIn("No processes will be started", output)

    def test_check_passes_for_both_explicit_harnesses(self) -> None:
        for harness in ("codex", "claude"):
            with self.subTest(harness=harness):
                config = self.config(
                    "--check",
                    "--harness",
                    harness,
                    "--port",
                    "18081",
                )
                code, output = self.run_check_capture(
                    config,
                    which=self.which,
                    port_checker=lambda host, port: True,
                )
                self.assertEqual(code, 0, output)
                self.assertIn(
                    f"[ok] harness CLI ({harness}): "
                    f"/fake/bin/{harness}",
                    output,
                )
                self.assertIn(f"--harness {harness}", output)

    def test_check_does_not_create_state_dir(self) -> None:
        state = self.tmp / "fresh-state"
        config = self.config("--check", "--state-dir", str(state))
        code, output = self.run_check_capture(
            config,
            which=self.which,
            port_checker=lambda host, port: True,
        )
        self.assertEqual(code, 0, output)
        self.assertFalse(state.exists())

    def test_check_with_reset_does_not_delete_state(self) -> None:
        state = self.tmp / "reset-check-state"
        config = self.config("--state-dir", str(state))
        run_demo.prepare_state_dir(config)
        marker = state / run_demo.STATE_MARKER_NAME
        keep = state / "node.sqlite3"
        keep.write_text("db", encoding="utf-8")
        check_config = self.config(
            "--check",
            "--reset",
            "--state-dir",
            str(state),
        )
        code, output = self.run_check_capture(
            check_config,
            which=self.which,
            port_checker=lambda host, port: True,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("would remove it before launch", output)
        self.assertTrue(marker.exists())
        self.assertTrue(keep.exists())

    def test_check_does_not_create_or_delete_missing_state(self) -> None:
        state = self.tmp / "missing-reset-state"
        config = self.config(
            "--check",
            "--reset",
            "--state-dir",
            str(state),
        )
        code, output = self.run_check_capture(
            config,
            which=self.which,
            port_checker=lambda host, port: True,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("nothing to remove", output)
        self.assertFalse(state.exists())

    def test_check_fails_when_harness_cli_missing(self) -> None:
        config = self.config("--check")
        code, output = self.run_check_capture(
            config,
            which=lambda name: "/fake/bin/uv" if name == "uv" else None,
            port_checker=lambda host, port: True,
        )
        self.assertEqual(code, 1)
        self.assertIn("[fail] harness CLI (codex)", output)
        self.assertIn("Check failed", output)

    def test_check_skips_harness_when_runner_disabled(self) -> None:
        config = self.config(
            "--check",
            "--no-runner",
            harness=None,
            which=lambda name: None,
        )
        code, output = self.run_check_capture(
            config,
            which=lambda name: self.fail(
                f"harness CLI must not be probed with --no-runner: {name}"
            ),
            port_checker=lambda host, port: True,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("[ok] harness CLI: not checked (--no-runner)", output)
        self.assertIn("[warn] uv", output)
        self.assertIn("Checks passed", output)

    def test_check_fails_when_port_busy(self) -> None:
        config = self.config("--check", "--port", "18081")

        def busy(host: str, port: int) -> bool:
            return port != 18081

        code, output = self.run_check_capture(
            config,
            which=self.which,
            port_checker=busy,
        )
        self.assertEqual(code, 1)
        self.assertIn("[fail] web port 18081", output)
        self.assertIn("Check failed", output)

    def test_check_fails_on_busy_coordinator_port(self) -> None:
        config = self.config("--check", "--no-runner")
        code, output = self.run_check_capture(
            config,
            which=self.which,
            port_checker=lambda host, port: port != run_demo.COORDINATOR_PORT,
        )
        self.assertEqual(code, 1)
        self.assertIn("[fail] coordinator port 8080", output)

    def test_check_mode_with_real_repo_assets(self) -> None:
        config = run_demo.build_config(
            self.parse("--check", "--harness", "codex", "--port", "18081"),
            which=self.which,
        )
        self.assertEqual(config.repo_root, REAL_REPO_ROOT)
        code, output = self.run_check_capture(
            config,
            which=self.which,
            port_checker=lambda host, port: True,
        )
        self.assertEqual(code, 0, output)
        self.assertIn("examples/demo/ac01.json", output)


class ProcessSpecTests(FakeRepoTestCase):
    def test_codex_process_specs(self) -> None:
        config = self.config()
        specs = run_demo.build_process_specs(config)
        self.assertEqual(
            [spec.name for spec in specs],
            ["coordinator", "web", "host"],
        )
        coordinator, web, host = specs
        self.assertEqual(
            coordinator.command,
            (
                "/fake/bin/uv",
                "run",
                "python",
                "-u",
                "-m",
                "services.coordinator.api",
            ),
        )
        self.assertEqual(coordinator.env["AC_IDENTITY_MODE"], "dev")
        self.assertEqual(
            coordinator.env["AC_COORDINATOR_DB"],
            str(config.state_dir / "coordinator.sqlite3"),
        )
        self.assertEqual(coordinator.env["AC_ENFORCE_DEVICE_SCOPE"], "0")
        self.assertEqual(
            coordinator.env["AC_ENFORCE_PAIRING_IDENTITY"],
            "0",
        )
        self.assertEqual(
            web.command,
            (
                "/fake/bin/uv",
                "run",
                "python",
                "-u",
                "-m",
                "clients.web.server",
                "--host",
                "127.0.0.1",
                "--port",
                "8081",
                "--coordinator",
                "http://127.0.0.1:8080",
                "--host-bridge",
                "http://127.0.0.1:8787",
                "--host-bridge-token-file",
                str(config.host_token_file),
            ),
        )
        self.assertEqual(host.command[:8], (
            "/fake/bin/uv",
            "run",
            "python",
            "-u",
            "-m",
            "node.host",
            "run",
            "--coordinator",
        ))
        self.assertEqual(
            command_value(host.command, "--data-dir"),
            str(config.host_data_dir),
        )
        self.assertEqual(
            command_value(host.command, "--host-id"),
            run_demo.HOST_ID,
        )
        self.assertEqual(
            command_value(host.command, "--host-label"),
            run_demo.HOST_LABEL,
        )
        self.assertEqual(
            command_value(host.command, "--port"),
            str(run_demo.DEFAULT_HOST_PORT),
        )
        self.assertEqual(
            command_value(host.command, "--capability-ref"),
            "K1",
        )
        self.assertEqual(command_value(host.command, "--harness"), "codex")
        self.assertEqual(
            command_value(host.command, "--codex-approval-policy"),
            "never",
        )
        self.assertEqual(
            command_value(host.command, "--codex-sandbox"),
            "workspace-write",
        )
        self.assertEqual(host.log_path, config.logs_dir / "host.log")
        self.assertNotIn("--source", host.command)
        self.assertNotIn("--assertion-pack", host.command)
        self.assertNotIn(
            "node.runner",
            [part for spec in specs for part in spec.command],
        )

    def test_claude_process_specs(self) -> None:
        config = self.config(
            "--harness",
            "claude",
            "--project-id",
            "P7",
        )
        host = run_demo.build_process_specs(config)[-1]
        self.assertEqual(host.name, "host")
        self.assertEqual(command_value(host.command, "--harness"), "claude")
        self.assertEqual(
            command_value(host.command, "--claude-permission-mode"),
            "acceptEdits",
        )
        self.assertNotIn("--codex-sandbox", host.command)
        self.assertEqual(config.project_id, "P7")
        run_demo.prepare_state_dir(config)
        profile = json.loads(config.host_profile_path.read_text(encoding="utf-8"))
        self.assertEqual(profile["projectId"], "P7")
        self.assertEqual(profile["source"], str(config.source))
        self.assertEqual(profile["outputDir"], str(config.output_dir))
        self.assertEqual(profile["assertionPacks"], [str(config.assertion_pack)])
        self.assertEqual(profile["workspace"]["allowedModes"], ["isolated_copy"])

    def test_add_demo_project_posts_host_registration(self) -> None:
        config = self.config()
        config.host_token_file.parent.mkdir(parents=True, exist_ok=True)
        config.host_token_file.write_text("test-token\n", encoding="utf-8")
        received: dict[str, object] = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {
                        "created": True,
                        "project": {
                            "projectId": config.project_id,
                            "displayName": "Demo page",
                        },
                    }
                ).encode()

        def fake_open(request, timeout=None):
            received["url"] = request.full_url
            received["headers"] = dict(request.header_items())
            received["body"] = json.loads(request.data.decode())
            return Response()

        original = run_demo._DIRECT_OPENER
        run_demo._DIRECT_OPENER = type(
            "Opener",
            (),
            {"open": staticmethod(fake_open)},
        )()
        try:
            result = run_demo.add_demo_project(config)
        finally:
            run_demo._DIRECT_OPENER = original
        self.assertEqual(result["projectId"], "P9")
        self.assertEqual(received["url"], config.host_admin_url + "/v1/projects")
        self.assertEqual(
            received["headers"]["Authorization"],
            "Bearer test-token",
        )
        body = received["body"]
        self.assertEqual(body["path"], str(config.source))
        self.assertEqual(body["profilePath"], str(config.host_profile_path))
        self.assertEqual(body["projectId"], "P9")
        self.assertEqual(body["nodeId"], "N3")
        self.assertEqual(body["displayName"], "Demo page")

    def test_no_runner_builds_only_coordinator_and_web(self) -> None:
        config = self.config("--no-runner")
        specs = run_demo.build_process_specs(config)
        self.assertEqual([spec.name for spec in specs], ["coordinator", "web"])
        self.assertNotIn("--host-bridge", specs[1].command)

    def test_python_fallback_when_uv_missing(self) -> None:
        config = self.config(
            which=lambda name: "/fake/bin/codex" if name == "codex" else None,
        )
        self.assertIsNone(config.uv_path)
        specs = run_demo.build_process_specs(config)
        self.assertEqual(
            specs[0].command,
            (
                sys.executable,
                "-u",
                "-m",
                "services.coordinator.api",
            ),
        )
        self.assertNotIn("uv", specs[0].command)


class PortTests(unittest.TestCase):
    def test_port_is_free_detects_listener(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((run_demo.HOST, 0))
            sock.listen(1)
            port = int(sock.getsockname()[1])
            self.assertFalse(run_demo.port_is_free(run_demo.HOST, port))
        self.assertTrue(run_demo.port_is_free(run_demo.HOST, port))


class CliTests(FakeRepoTestCase):
    def run_cli(
        self,
        *args: str,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        check_port: int | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(SCRIPTS_DIR / "run_demo.py")]
        if check_port is not None and check_port != run_demo.COORDINATOR_PORT:
            # Only the check-mode child sees the alternate port. Keep real
            # argument parsing, PATH lookup, socket binds and exit codes.
            self.assertTrue("--check" in args or "--dry-run" in args)
            command = [
                sys.executable,
                "-c",
                "import sys\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import run_demo\n"
                "run_demo.COORDINATOR_PORT = int(sys.argv[2])\n"
                "sys.exit(run_demo.main(sys.argv[3:]))",
                str(SCRIPTS_DIR),
                str(check_port),
            ]
        return subprocess.run(
            [*command, *args],
            cwd=str(cwd or self.repo),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def run_port_check(
        self, *args: str, state: Path, path: str = ""
    ) -> subprocess.CompletedProcess[str]:
        coordinator, web = check_ports()
        host_port = check_host_port()
        result = self.run_cli(
            *args,
            "--port",
            str(web),
            "--host-port",
            str(host_port),
            "--state-dir",
            str(state),
            env={**os.environ, "PATH": path},
            check_port=coordinator,
        )
        self.assertIn(f"[ok] coordinator port {coordinator}: free", result.stdout)
        self.assertIn(f"[ok] web port {web}: free", result.stdout)
        if "--no-runner" not in args:
            self.assertIn(
                f"[ok] local Host Admin port {host_port}: free",
                result.stdout,
            )
        self.assertIn(f"http://{run_demo.HOST}:{coordinator}", result.stdout)
        self.assertIn(f"http://{run_demo.HOST}:{web}", result.stdout)
        self.assertFalse(state.exists())
        return result

    def test_cli_help(self) -> None:
        result = self.run_cli("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for flag in (
            "--harness",
            "--port",
            "--reset",
            "--project-id",
            "--state-dir",
            "--no-runner",
            "--dry-run, --check",
        ):
            self.assertIn(flag, result.stdout)
        self.assertIn("{codex,claude}", result.stdout)
        self.assertIn("required", result.stdout.lower())
        self.assertNotIn("default: codex", result.stdout.lower())

    def test_cli_missing_harness_fails_before_launch_and_check(self) -> None:
        for extra in ([], ["--check"]):
            with self.subTest(extra=extra):
                result = self.run_cli(*extra)
                self.assertEqual(result.returncode, 1, result.stderr)
                combined = result.stdout + result.stderr
                self.assertIn("--harness codex", combined)
                self.assertIn("--harness claude", combined)
                self.assertIn("--no-runner", combined)
                self.assertNotIn("Sinan demo - check mode", result.stdout)
                self.assertNotIn("Sinan demo is ready", result.stdout)

    def test_cli_check_passes_with_explicit_harness(self) -> None:
        fake_bin = self.tmp / "fake-bin"
        fake_bin.mkdir()
        for name in ("codex", "claude"):
            executable = fake_bin / name
            executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            executable.chmod(0o755)
        for harness in ("codex", "claude"):
            with self.subTest(harness=harness):
                result = self.run_port_check(
                    "--check",
                    "--harness",
                    harness,
                    state=self.tmp / f"cli-check-{harness}-state",
                    path=str(fake_bin),
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    result.stderr + result.stdout,
                )
                self.assertIn(f"[ok] harness CLI ({harness})", result.stdout)
                self.assertIn(f"--harness {harness}", result.stdout)

    def test_cli_missing_harness_does_not_reset_state(self) -> None:
        state = self.tmp / "reset-guard"
        state.mkdir()
        (state / run_demo.STATE_MARKER_NAME).write_text(
            json.dumps(
                {
                    "schema": run_demo.STATE_MARKER_SCHEMA,
                    "repoRoot": str(self.repo),
                    "stateDir": str(state),
                }
            ),
            encoding="utf-8",
        )
        keep = state / "keep.txt"
        keep.write_text("must survive failed validation", encoding="utf-8")
        result = self.run_cli(
            "--reset",
            "--state-dir",
            str(state),
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("--harness codex", result.stderr)
        self.assertIn("--harness claude", result.stderr)
        self.assertTrue(state.is_dir())
        self.assertEqual(
            keep.read_text(encoding="utf-8"),
            "must survive failed validation",
        )

    def test_cli_invalid_harness_exits_2(self) -> None:
        result = self.run_cli("--harness", "other")
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)

    def test_cli_check_refuses_unmarked_state_without_deleting(self) -> None:
        state = self.tmp / "user-state"
        state.mkdir()
        keep = state / "keep.txt"
        keep.write_text("user data", encoding="utf-8")
        result = self.run_cli(
            "--check",
            "--reset",
            "--no-runner",
            "--state-dir",
            str(state),
        )
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("without a demo marker", result.stderr)
        self.assertEqual(keep.read_text(encoding="utf-8"), "user data")
        self.assertNotIn("Sinan demo - check mode", result.stdout)

    def test_cli_dry_run_no_runner_without_uv_or_state(self) -> None:
        result = self.run_port_check(
            "--dry-run", "--no-runner", state=self.tmp / "cli-fresh-state"
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("Checks passed", result.stdout)
        self.assertIn("[warn] uv", result.stdout)

    def test_cli_check_reports_missing_harness(self) -> None:
        result = self.run_port_check(
            "--check", "--harness", "codex", state=self.tmp / "cli-harness-state"
        )
        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        self.assertIn("[fail] harness CLI (codex)", result.stdout)
        self.assertIn("Check failed: 1 required check", result.stdout)

    def test_cli_check_rejects_busy_coordinator_without_creating_state(self) -> None:
        state = self.tmp / "busy-coordinator-state"
        coordinator, web = check_ports()
        with socket.socket() as listener:
            listener.bind((run_demo.HOST, coordinator))
            listener.listen()
            result = self.run_cli(
                "--check",
                "--no-runner",
                "--state-dir",
                str(state),
                "--port",
                str(web),
                check_port=coordinator,
            )
        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        self.assertIn(f"[fail] coordinator port {coordinator}: already in use", result.stdout)
        self.assertIn(f"[ok] web port {web}: free", result.stdout)
        self.assertIn("Check failed: 1 required check", result.stdout)
        self.assertFalse(state.exists())


class _ProbeHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


class _LocalProbeHandler(http.server.BaseHTTPRequestHandler):
    """Local stand-in for coordinator health/nodes and web readiness."""

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        self.server.paths.append(self.path)  # type: ignore[attr-defined]
        if self.path == "/v1/health":
            self._send(200, "application/json", b'{"status": "ok"}')
        elif self.path.startswith("/v1/projects/") and self.path.endswith(
            "/nodes"
        ):
            self._send(
                200,
                "application/json",
                json.dumps(
                    {
                        "nodes": [
                            {
                                "nodeId": "N3",
                                "capabilityRef": "K1",
                            }
                        ]
                    }
                ).encode("utf-8"),
            )
        elif self.path in {"/", "/index.html"}:
            self._send(
                200,
                "text/html; charset=utf-8",
                getattr(self.server, "body_override", None)
                or b"<!doctype html><title>Sinan</title>",
            )
        else:
            self._send(404, "application/json", b'{"code":"NOT_FOUND"}')

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class _BadProxyHandler(http.server.BaseHTTPRequestHandler):
    """Simulates a desktop proxy that answers loopback requests with 502."""

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        self.server.hits.append(self.path)  # type: ignore[attr-defined]
        self._bad_gateway()

    def do_CONNECT(self) -> None:  # noqa: N802 - stdlib handler API
        self.server.hits.append("CONNECT " + self.path)  # type: ignore[attr-defined]
        self._bad_gateway()

    def _bad_gateway(self) -> None:
        body = b"Bad Gateway"
        self.send_response(502)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class ProxyBypassTests(unittest.TestCase):
    """Launcher probes must bypass ambient HTTP_PROXY/system proxy settings."""

    def setUp(self) -> None:
        self.local = _ProbeHTTPServer(("127.0.0.1", 0), _LocalProbeHandler)
        self.local.paths = []  # type: ignore[attr-defined]
        self.addCleanup(self.local.server_close)
        self.addCleanup(self.local.shutdown)
        threading.Thread(
            target=lambda: self.local.serve_forever(poll_interval=0.05),
            daemon=True,
        ).start()
        self.base_url = f"http://127.0.0.1:{self.local.server_address[1]}"

        self.proxy = _ProbeHTTPServer(("127.0.0.1", 0), _BadProxyHandler)
        self.proxy.hits = []  # type: ignore[attr-defined]
        self.addCleanup(self.proxy.server_close)
        self.addCleanup(self.proxy.shutdown)
        threading.Thread(
            target=lambda: self.proxy.serve_forever(poll_interval=0.05),
            daemon=True,
        ).start()
        self.proxy_url = f"http://127.0.0.1:{self.proxy.server_address[1]}"

    @contextlib.contextmanager
    def bad_proxy_env(self, proxy_url: str | None = None):
        url = proxy_url or self.proxy_url
        updates = {
            key: url
            for key in (
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "http_proxy",
                "https_proxy",
                "all_proxy",
            )
        }
        with mock.patch.dict(os.environ, updates, clear=False):
            for key in ("NO_PROXY", "no_proxy"):
                os.environ.pop(key, None)
            yield

    def test_ambient_proxy_would_intercept_default_urllib(self) -> None:
        with self.bad_proxy_env():
            opener = build_opener()
            intercepted = False
            try:
                opener.open(self.base_url + "/v1/health", timeout=2)
            except HTTPError as error:
                error.close()
                intercepted = True
            except URLError:
                intercepted = True
            self.assertTrue(intercepted)
        self.assertGreaterEqual(len(self.proxy.hits), 1)
        self.assertIn("/v1/health", self.proxy.hits[0])

    def test_direct_probes_bypass_ambient_proxy(self) -> None:
        with self.bad_proxy_env():
            self.assertTrue(run_demo.coordinator_healthy(self.base_url))
            self.assertTrue(run_demo.web_ready(self.base_url))
            status, body = run_demo._http_get(
                self.base_url + "/v1/health"
            )
            self.assertEqual(status, 200)
            self.assertIn(b'"ok"', body)
            nodes = run_demo._fetch_project_nodes(
                SimpleNamespace(
                    coordinator_url=self.base_url,
                    project_id="P9",
                )
            )
            self.assertEqual([node["nodeId"] for node in nodes], ["N3"])
        self.assertEqual(self.proxy.hits, [])
        self.assertIn("/v1/health", self.local.paths)
        self.assertIn("/v1/projects/P9/nodes", self.local.paths)
        self.assertIn("/", self.local.paths)

    def test_web_ready_accepts_sinan_and_legacy_agentconsistency_titles(self) -> None:
        for body in (
            b"<!doctype html><title>Sinan</title>",
            b"<!doctype html><title>AgentConsistency</title>",
            b"<h1>Sinan</h1><p>Hello from AgentConsistency</p>",
        ):
            with self.subTest(body=body):
                self.local.body_override = body  # type: ignore[attr-defined]
                self.assertTrue(run_demo.web_ready(self.base_url))
        self.local.body_override = b"<html><title>something else</title></html>"  # type: ignore[attr-defined]
        self.assertFalse(run_demo.web_ready(self.base_url))
        self.local.body_override = None  # type: ignore[attr-defined]

    def test_direct_probes_bypass_dead_proxy_environment(self) -> None:
        with socket.socket() as sock:
            sock.bind((run_demo.HOST, 0))
            dead_port = int(sock.getsockname()[1])
        dead_proxy = f"http://127.0.0.1:{dead_port}"
        with self.bad_proxy_env(dead_proxy):
            self.assertTrue(run_demo.coordinator_healthy(self.base_url))
            self.assertTrue(run_demo.web_ready(self.base_url))
            nodes = run_demo._fetch_project_nodes(
                SimpleNamespace(
                    coordinator_url=self.base_url,
                    project_id="P9",
                )
            )
            self.assertEqual([node["nodeId"] for node in nodes], ["N3"])
        self.assertEqual(self.proxy.hits, [])


if __name__ == "__main__":
    unittest.main()
