"""Code onboarding requires an explicit local test and a separate, current receipt."""

import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from node.adapters.sync.http import CoordinatorHttpError
from node.core.application.verifier import DeterministicVerifier, load_assertion_pack
from node.host.errors import HostError
from node.host.manager import HostManager
from node.test_runs import TestSuiteRunner
from node.tests.test_host import FakeCoordinator, sleep_worker
from node.workspace import LocalWorkspaceManager
from node.workspace.project_profile import load_project_profile


class CodeDraftTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.data = root / "host"
        self.source = root / "project"
        (self.source / "src").mkdir(parents=True)
        (self.source / "tests").mkdir()
        self.module = self.source / "src/number.py"
        self.module.write_text("x = 1")
        self.test_file = self.source / "tests/test_number.py"
        self.test_file.write_text("import unittest")
        (self.source / "pyproject.toml").touch()
        self.body = {"path": str(self.source)}
        self.fake = FakeCoordinator()
        self.host = self.manager()
        # Only exercise the Host protocol here. Real launcher tests have their own fixtures.
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        self.command = mocks.enter_context(patch(
            "node.host.code_draft.starter_command", return_value=[sys.executable, "-I", "-V"],
        ))
        mocks.enter_context(patch("node.host.code_draft.starter_runtime_files", return_value=(Path(sys.executable),)))
        self.probe = mocks.enter_context(patch("node.host.code_draft.TestSuiteRunner.probe", return_value={
            "state": "OK", "counts": {"pass": 1, "fail": 0, "skip": 0},
            "cases": {"test_number.example": "PASS"}, "testSourceDigest": "sha256:" + "a" * 64,
        }))

    def manager(self, **options):
        host = HostManager(
            data_dir=self.data, argv_builder=sleep_worker, coordinator_client_factory=self.fake.client,
            harness="claude", **options,
        )
        self.addCleanup(host.close)
        return host

    def preview(self, **fields):
        return self.host.preview_project({**self.body, **fields})["codeDrafts"]

    def verify(self):
        revision = self.preview()[0]["revision"]
        return self.preview(validateCodeDraft=revision, confirmTestRun=True)[0]

    def request(self):
        result = self.verify()
        return {**self.body, "confirmCodeDraft": True, "codeRevision": result["revision"],
                "validationId": result["validationId"]}

    def no_project(self):
        self.assertEqual(self.host.list_projects()["projects"], [])
        self.assertFalse(list(self.data.glob("profile-*")))
        self.assertFalse(list(self.data.glob("code-check-*")))

    def add_files(self, *names):
        for name in names:
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    def test_only_safe_and_complete_language_pairs_are_discovered_without_root_markers(self):
        self.module.unlink()
        self.test_file.unlink()
        (self.source / "pyproject.toml").unlink()
        (self.source / "src").rmdir()
        (self.source / "tests").rmdir()
        self.add_files(
            "apps/api-v2.0/src/core.py", "apps/api-v2.0/tests/types/test_core.py",
            "libs/js/src/util.mjs", "libs/js/tests/unit/util.test.cjs",
            "apps/alone/src/core.py", "apps/alone/pytest.ini", "apps/other/tests/test_only.py",
            "apps/mixed/src/core.py", "apps/mixed/tests/core.test.js", "apps/mixed/package.json",
        )
        for index, name in enumerate(("src", "tests", "build", "dist", "node_modules", "vendor", "BUILD",
                                      ".hidden", "unsafe path", r"a\b", "a#b", "x" * 114)):
            cwd = f"filter{index}/{name}/fake"
            self.add_files(f"{cwd}/src/core.py", f"{cwd}/tests/test_core.py")
        drafts = self.preview()
        self.assertEqual([(d["cwd"], d["engine"]) for d in drafts], [
            ("apps/api-v2.0", "unittest"), ("apps/api-v2.0", "pytest"), ("libs/js", "node-test"),
        ])
        for item in drafts:
            self.assertEqual(item["status"], "ready")
            self.assertEqual(item["testFileCount"], 1)
            self.assertEqual(item["writePaths"], [item["cwd"] + "/src/"])
            self.assertEqual(item["testPaths"], [item["cwd"] + "/tests/"])
        self.probe.assert_not_called()

    def test_root_and_nested_revisions_bind_each_module_and_its_receipt(self):
        self.add_files("apps/a/src/core.py", "apps/a/tests/test_core.py",
                       "apps/b/src/core.py", "apps/b/tests/test_core.py")
        drafts = self.preview()
        self.assertEqual(len(drafts), 6)
        self.assertEqual(len({item["revision"] for item in drafts}), 6)
        root, first, second = [item for item in drafts if item["engine"] == "unittest"]
        self.assertEqual([item["cwd"] for item in (root, first, second)], [".", "apps/a", "apps/b"])
        self.assertEqual(root["command"], first["command"])
        reviewed = self.preview(validateCodeDraft=first["revision"], confirmTestRun=True)
        [selected] = [item for item in reviewed if "validationId" in item]
        self.assertEqual(selected["revision"], first["revision"])
        with self.assertRaises(HostError):
            self.host.add_project({**self.body, "confirmCodeDraft": True, "codeRevision": second["revision"],
                                   "validationId": selected["validationId"]})
        (self.source / "apps/a/tests/test_core.py").write_text("changed")
        with self.assertRaises(HostError):
            self.preview(validateCodeDraft=first["revision"], confirmTestRun=True)
        self.probe.assert_called_once()
        self.no_project()

    def test_eight_modules_are_allowed_and_overflow_explicitly_blocks_nested_choices(self):
        for index in range(8):
            self.add_files(f"apps/m{index}/src/core.py", f"apps/m{index}/tests/test_core.py")
        plans = self.preview()
        self.assertEqual(len(plans), 2 + 8 * 2)
        self.assertTrue(all(item["status"] == "ready" for item in plans))
        self.assertEqual(self.command.call_count, 2)
        self.add_files("apps/extra/src/core.js", "apps/extra/tests/core.test.js")
        plans = self.preview()
        [blocked] = [item for item in plans if item["cwd"] != "."]
        self.assertEqual((blocked["status"], blocked["reasonCode"], blocked["revision"]),
                         ("blocked", "TOO_LARGE", None))
        self.assertEqual([item["status"] for item in plans if item["cwd"] == "."], ["ready", "ready"])
        self.probe.assert_not_called()

    def test_nested_test_size_and_unsafe_project_limits_are_checked_before_execution(self):
        self.add_files("apps/api/src/core.py", "apps/api/tests/test_core.py")
        (self.source / "apps/api/tests/data.txt").write_text("x" * 32)
        for limit in ("MAX_TEST_FILE_BYTES", "MAX_TEST_SOURCE_BYTES"):
            with self.subTest(limit=limit), patch("node.host.code_draft." + limit, 24):
                plans = self.preview()
                self.assertEqual([d["reasonCode"] for d in plans if d["cwd"] != "."], ["TOO_LARGE"] * 2)
                self.assertEqual([d["status"] for d in plans if d["cwd"] == "."], ["ready", "ready"])
        (self.source / "apps/api/src/link").symlink_to(self.module)
        self.assertTrue(all(item["reasonCode"] == "UNSAFE_TREE" for item in self.preview()))
        self.probe.assert_not_called()

    def test_only_explicit_review_runs_a_fixed_command_then_activation_seals_private_files(self):
        before = {p: p.read_bytes() for p in self.source.rglob("*") if p.is_file()}
        plan = self.preview()[0]
        self.assertEqual((plan["engine"], plan["testFileCount"], plan["status"]), ("unittest", 1, "ready"))
        self.assertNotIn("validationId", plan)
        self.probe.assert_not_called()
        request = self.request()
        self.assertEqual(request, self.request())
        self.probe.assert_called_once()
        self.assertTrue(self.probe.call_args.args[1].is_relative_to(self.data))
        self.no_project()
        self.assertFalse(self.fake.calls)
        registered = self.host.add_project(request)["project"]
        self.assertEqual(registered["worker"]["state"], "running")
        profile = load_project_profile(registered["profilePath"])
        self.assertEqual(profile.allowed_workspace_modes, ("isolated_copy",))
        self.assertTrue(profile.test_runner_config.is_relative_to(self.data))
        suite = json.loads(profile.test_runner_config.read_text())["suites"]["unittest"]
        self.assertEqual(suite["pinnedTestSourceDigest"], "sha256:" + "a" * 64)
        self.assertEqual(suite["testPaths"], ["tests/"])
        pack = json.loads(profile.assertion_packs[0].read_text())
        self.assertEqual(pack["assertions"][1]["expected"], ["test_number.example"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.source.rglob("*") if p.is_file()})
        self.assertNotIn(str(self.data), json.dumps(self.fake.calls))
        self.assertFalse(self.preview())
        self.probe.assert_called_once()

    def test_invalid_or_ambiguous_consent_cannot_execute_or_activate(self):
        revision = self.preview()[0]["revision"]
        for fields in ({}, {"confirmTestRun": 1}, {"confirmTestRun": True, "validateDraft": revision},
                       {"confirmTestRun": True, "command": ["echo"]},
                       {"confirmTestRun": True, "profilePath": "test"}):
            with self.subTest(fields=fields), self.assertRaises(HostError):
                self.preview(validateCodeDraft=revision, **fields)
        for fields in ({}, {"confirmCodeDraft": 1}, {"confirmDraft": True, "confirmCodeDraft": True},
                       {"confirmCodeDraft": True, "validationId": "0" * 64}):
            with self.subTest(fields=fields), self.assertRaises(HostError):
                self.host.add_project({**self.body, "codeRevision": revision, **fields})
        self.probe.assert_not_called()
        self.no_project()

    def test_cannot_switch_languages_with_a_valid_receipt_or_invoke_package_scripts(self):
        (self.source / "package.json").write_text('{"scripts":{"test":"do-not-run"}}')
        (self.source / "src/x.js").touch()
        (self.source / "tests/x.test.cjs").touch()
        plans = {item["engine"]: item for item in self.preview()}
        self.assertEqual(set(plans), {"node-test", "unittest", "pytest"})
        self.assertNotIn("do-not-run", json.dumps(plans))
        reviewed = self.request()
        other = next(item for item in plans.values() if item["revision"] != reviewed["codeRevision"])
        with self.assertRaises(HostError):
            self.host.add_project({**reviewed, "codeRevision": other["revision"]})
        self.no_project()

    def test_detects_edits_before_during_and_after_testing(self):
        revision = self.preview()[0]["revision"]
        self.module.write_text("x = 22")
        with self.assertRaises(HostError):
            self.preview(validateCodeDraft=revision, confirmTestRun=True)
        self.probe.assert_not_called()

        def edit(*args):
            self.module.write_text("x = 333")
            return self.probe.return_value

        self.probe.side_effect = edit
        with self.assertRaises(HostError):
            self.verify()
        self.probe.side_effect = None
        reviewed = self.request()
        self.test_file.write_text("# different tests")
        with self.assertRaises(HostError):
            self.host.add_project(reviewed)
        self.no_project()

    def test_expired_or_busy_cannot_activate(self):
        with self.host._code_probe:
            with self.assertRaises(HostError) as caught:
                self.verify()
            self.assertEqual(caught.exception.code, "TEST_ALREADY_RUNNING")
        self.probe.assert_not_called()
        with patch("node.host.profile_draft.VALID_FOR_SECONDS", -1):
            request = self.request()
        with self.assertRaises(HostError):
            self.host.add_project(request)
        self.no_project()

    def test_incomplete_collection_explains_dependency_or_layout_requirements(self):
        self.probe.return_value = {"state": "UNKNOWN", "reasonCode": "TEST_REPORT_INVALID", "exitCode": 2}
        reviewed = self.verify()
        self.assertEqual(reviewed["validation"]["reasonCode"], "TEST_SETUP_REQUIRED")
        self.assertNotIn("validationId", reviewed)
        self.no_project()

    def test_no_receipt_for_red_empty_unknown_or_skipped_results(self):
        for result in (
            {"state": "UNKNOWN", "reasonCode": "TIMEOUT"},
            *({"state": "OK", "counts": {"pass": 0, "fail": fail, "skip": skip}}
              for fail, skip in ((0, 0), (1, 0), (0, 1))),
        ):
            with self.subTest(result=result):
                self.probe.return_value = result
                reviewed = self.verify()
                self.assertNotIn("validationId", reviewed)
                self.assertNotEqual(reviewed["validation"]["status"], "passed")
        self.no_project()

    def test_unavailable_runtime_unsafe_and_unsupported_projects_are_never_tested(self):
        self.command.side_effect = ValueError("missing")
        self.assertEqual(self.preview()[0]["reasonCode"], "RUNTIME_UNAVAILABLE")
        self.command.side_effect = None
        with patch("node.host.code_draft._MAX_BYTES", 1):
            self.assertEqual(self.preview()[0]["reasonCode"], "TOO_LARGE")
        (self.source / "link").symlink_to(self.test_file)
        self.assertEqual(self.preview()[0]["reasonCode"], "UNSAFE_TREE")
        (self.source / "link").unlink()
        self.test_file.unlink()
        self.assertEqual(self.preview()[0]["reasonCode"], "TESTS_MISSING")
        self.module.unlink()
        self.assertEqual(self.preview()[0]["reasonCode"], "SOURCE_MISSING")
        (self.source / "pyproject.toml").unlink()
        (self.source / "Cargo.toml").touch()
        self.assertEqual(self.preview(), [])
        self.probe.assert_not_called()

    def test_read_only_worker_and_existing_configuration_take_precedence(self):
        self.host.close()
        self.host = self.manager(claude_permission_mode="plan")
        self.assertEqual(self.preview()[0]["reasonCode"], "READ_ONLY")
        (self.source / "project-profile.json").write_text("{}")
        self.assertFalse(self.preview())
        self.probe.assert_not_called()

    def test_registration_failure_removes_files_and_cannot_reuse_receipt(self):
        request = self.request()
        self.fake.register_error = CoordinatorHttpError(409, code="CONFLICT", message="conflict")
        for _ in range(2):
            with self.assertRaises(HostError):
                self.host.add_project(request)
        self.assertEqual(len(self.fake.calls), 1)
        self.no_project()


@unittest.skipUnless(sys.platform == "darwin", "requires macOS sandbox-exec")
class ModuleActivationTests(unittest.TestCase):
    def test_real_probe_activation_and_verification_keep_one_source_and_test_root(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        project = root / "project"
        for name in ("apps/api", "apps/peer"):
            (project / name / "src").mkdir(parents=True)
            (project / name / "tests").mkdir()
            (project / name / "src/fixture.py").write_text("value = 3")
        (project / "apps/peer/tests/test_local.py").write_text("raise AssertionError")
        (project / "apps/api/tests/test_local.py").write_text(
            "import unittest\nfrom fixture import value\n"
            "class Check(unittest.TestCase):\n def test_normal(self): self.assertEqual(value, 3)\n"
        )
        host = HostManager(data_dir=root / "data", argv_builder=sleep_worker, harness="claude",
                           coordinator_client_factory=FakeCoordinator().client)
        self.addCleanup(host.close)
        args = {"path": str(project)}
        plans = host.preview_project(args)["codeDrafts"]
        [selected] = [d for d in plans if (d["cwd"], d["engine"]) == ("apps/api", "unittest")]
        revision = selected["revision"]
        checked = host.preview_project(dict(args, validateCodeDraft=revision, confirmTestRun=True))["codeDrafts"]
        [reviewed] = [item for item in checked if item["revision"] == revision]
        self.assertEqual(reviewed["validation"]["passed"], 1, reviewed)
        added = host.add_project(dict(args, confirmCodeDraft=True, codeRevision=revision,
                                      validationId=reviewed["validationId"]))["project"]
        profile = load_project_profile(added["profilePath"])
        runner = TestSuiteRunner.from_path(profile.test_runner_config)
        [suite] = runner.suites.values()
        self.assertEqual((suite.cwd, suite.test_paths), ("apps/api", ("apps/api/tests/",)))
        self.assertTrue(suite.pinned_test_source_digest)
        specs = load_assertion_pack(profile.assertion_packs[0])
        self.assertEqual(specs[0].expected, ["apps/api/src/"])
        self.assertEqual(specs[1].parameters["scopePaths"], ["apps/api/src/"])
        self.assertEqual(specs[2].expected, ["apps/api/tests/"])
        manager = LocalWorkspaceManager(root / "verification")
        workspace = manager.prepare(str(project))
        verifier = DeterministicVerifier(manager, test_runner=runner)
        work = Path(workspace.working_copy)
        (work / "apps/api/src/fixture.py").write_text("value = 1 + 2")
        good = verifier.verify(workspace, specs)
        self.assertTrue(good.all_pass, good.to_dict())
        peer = work / "apps/peer/src/fixture.py"
        peer.write_text("value = 4")
        outside = verifier.verify(workspace, specs)
        self.assertEqual(outside.failing_assertion_ids, ["CODEUNIT"])
        self.assertFalse(outside.has_unknown)
        peer.write_text("value = 3")
        (work / "apps/api/tests/test_local.py").write_text("raise AssertionError")
        bad = verifier.verify(workspace, specs)
        self.assertEqual(set(bad.failing_assertion_ids), {"CODEUNIT", "CODEUNIT-PROTECTED"})
        self.assertFalse(bad.has_unknown)
