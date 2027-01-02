"""Code onboarding requires an explicit local test and a separate, current receipt."""

import json
import sqlite3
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
        self.assertTrue(profile.apply_to_source)
        self.assertTrue(profile.test_runner_config.is_relative_to(self.data))
        suite = json.loads(profile.test_runner_config.read_text())["suites"]["unittest"]
        self.assertEqual(suite["pinnedTestSourceDigest"], "sha256:" + "a" * 64)
        self.assertEqual(suite["testPaths"], ["tests/"])
        pack = json.loads(profile.assertion_packs[0].read_text())
        self.assertEqual(pack["assertions"][1]["expected"], ["test_number.example"])
        self.assertEqual(
            {
                str(item["assertionId"]).split("-", 1)[0]
                for item in pack["assertions"]
            },
            {"CODEUNIT", "AGENTWORK", "ANALYSISDOC"},
        )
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

    def test_reviewed_test_setup_requires_explicit_confirmation_and_roundtrips(self):
        added = self.host.add_project(self.request())["project"]
        project_id = added["projectId"]
        self.assertTrue(added["canConfigureTestSetup"])
        self.assertIsNone(added["testSetup"])
        with self.assertRaises(HostError) as unconfirmed:
            self.host.update_project_test_setup(
                project_id,
                {
                    "enabled": True,
                    "command": ["python", "-c", "pass"],
                    "timeoutSeconds": 240,
                    "confirmSetup": False,
                },
            )
        self.assertEqual(unconfirmed.exception.code, "INVALID_REQUEST")
        updated = self.host.update_project_test_setup(
            project_id,
            {
                "enabled": True,
                "command": "python -c 'pass'",
                "timeoutSeconds": 240,
                "confirmSetup": True,
            },
        )["project"]
        self.assertEqual(updated["testSetup"]["command"], ["python", "-c", "pass"])
        self.assertEqual(updated["testSetup"]["timeoutSeconds"], 240)
        runner = json.loads(
            (Path(updated["profilePath"]).parent / "runner.json").read_text(
                encoding="utf-8"
            )
        )
        for suite in runner["suites"].values():
            self.assertEqual(suite["setupCommand"], ["python", "-c", "pass"])
            self.assertEqual(suite["setupTimeoutSeconds"], 240)
        disabled = self.host.update_project_test_setup(
            project_id,
            {
                "enabled": False,
                "command": None,
                "timeoutSeconds": 300,
                "confirmSetup": False,
            },
        )["project"]
        self.assertIsNone(disabled["testSetup"])
        runner = json.loads(
            (Path(disabled["profilePath"]).parent / "runner.json").read_text(
                encoding="utf-8"
            )
        )
        for suite in runner["suites"].values():
            self.assertNotIn("setupCommand", suite)

    def test_reset_removes_reviewed_tests_setup_and_keeps_output_settings(self):
        added = self.host.add_project(self.request())["project"]
        project_id = added["projectId"]
        self.assertEqual(added["profileResetKind"], "remove-tests")
        self.assertTrue(added["canResetProfile"])
        published = self.data.parent / "published-after-reset"
        updated = self.host.update_project_output(
            project_id,
            {"applyToSource": False, "directory": str(published)},
        )["project"]
        self.assertEqual(updated["outputSettings"]["directory"], str(published.resolve()))
        configured = self.host.update_project_test_setup(
            project_id,
            {
                "enabled": True,
                "command": ["python", "-c", "pass"],
                "timeoutSeconds": 120,
                "confirmSetup": True,
            },
        )["project"]
        old_profile = Path(configured["profilePath"])
        self.assertTrue((old_profile.parent / "runner.json").is_file())
        with self.assertRaises(HostError) as unconfirmed:
            self.host.reset_project_profile(project_id, {"confirmReset": False})
        self.assertEqual(unconfirmed.exception.code, "INVALID_REQUEST")
        record = self.host._record(project_id)
        store = self.host._project_data(record) / "node.sqlite3"
        with sqlite3.connect(store) as conn:
            conn.executescript(
                """
                CREATE TABLE node_meta(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE node_inbox(
                    command_id TEXT PRIMARY KEY, status TEXT
                );
                CREATE TABLE node_code_rechecks(
                    state TEXT
                );
                """
            )
            conn.execute(
                "INSERT INTO node_meta(key, value) VALUES ('current_lease', ?)",
                (json.dumps({"taskId": "task-1", "runId": "run-1"}),),
            )
        with self.assertRaises(HostError) as busy:
            self.host.reset_project_profile(project_id, {"confirmReset": True})
        self.assertEqual(busy.exception.code, "PROJECT_HAS_ACTIVE_TASKS")
        self.assertEqual(self.host.get_project(project_id)["project"]["profilePath"], str(old_profile))
        self.assertEqual(self.host.get_project(project_id)["project"]["testSetup"]["command"], ["python", "-c", "pass"])
        with sqlite3.connect(store) as conn:
            conn.execute("DELETE FROM node_meta WHERE key='current_lease'")
        reset = self.host.reset_project_profile(project_id, {"confirmReset": True})["project"]
        self.assertIsNone(reset["profileResetKind"])
        self.assertFalse(reset["canResetProfile"])
        self.assertFalse(reset["canConfigureTestSetup"])
        self.assertIsNone(reset["testSetup"])
        self.assertTrue(reset["canRefreshCode"])
        self.assertFalse(reset["outputSettings"]["applyToSource"])
        self.assertEqual(
            reset["outputSettings"]["directory"], str(published.resolve())
        )
        self.assertNotEqual(reset["profilePath"], str(old_profile))
        self.assertTrue(old_profile.is_file())
        self.assertTrue((old_profile.parent / "runner.json").is_file())
        self.assertFalse((Path(reset["profilePath"]).parent / "runner.json").exists())
        pack = json.loads(
            (Path(reset["profilePath"]).parent / "checks.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(pack["acceptanceId"], "AGENTWORK")
        self.assertEqual(
            {item["assertionId"] for item in pack["assertions"]},
            {"AGENTWORK", "ANALYSISDOC", "ANALYSISDOC-SCOPE",
             "ANALYSISDOC-CITATIONS", "ANALYSISDOC-SECTIONS"},
        )
        self.assertTrue(any(
            action == "register" and payload.get("requireIdle") is True
            and payload["profileSummary"]["hasTestRunnerConfig"] is False
            for _node, action, payload in self.fake.calls
        ))
        with self.assertRaises(HostError) as repeated:
            self.host.reset_project_profile(project_id, {"confirmReset": True})
        self.assertEqual(repeated.exception.code, "PROFILE_ALREADY_GENERAL")

    def test_refresh_probe_uses_saved_setup_and_keeps_it_after_activation(self):
        added = self.host.add_project(self.request())["project"]
        project_id = added["projectId"]
        self.host.update_project_test_setup(
            project_id,
            {
                "enabled": True,
                "command": ["python", "-c", "pass"],
                "timeoutSeconds": 90,
                "confirmSetup": True,
            },
        )
        configs = []
        original = TestSuiteRunner.from_config

        def capture(cls, document):
            configs.append(document)
            return original(document)

        with patch.object(TestSuiteRunner, "from_config", classmethod(capture)):
            scan = self.host.refresh_project({"projectId": project_id})
            plan = next(
                item for item in scan["codeDrafts"]
                if item["status"] == "ready"
                and item["engine"] == scan["activeEngines"][0]
            )
            checked = self.host.refresh_project(
                {
                    "projectId": project_id,
                    "validateCodeDraft": plan["revision"],
                    "confirmTestRun": True,
                }
            )
            self.assertEqual(checked["validation"]["status"], "passed")
            suite = configs[-1]["suites"][plan["engine"]]
            self.assertEqual(suite["setupCommand"], ["python", "-c", "pass"])
            self.assertEqual(suite["setupTimeoutSeconds"], 90)
            applied = self.host.refresh_project(
                {
                    "projectId": project_id,
                    "codeRevision": plan["revision"],
                    "confirmCodeDraft": True,
                    "validationId": checked["validationId"],
                }
            )
            self.assertTrue(applied["applied"])
        record = self.host.get_project(project_id)["project"]
        self.assertEqual(record["testSetup"]["command"], ["python", "-c", "pass"])
        self.assertEqual(record["testSetup"]["timeoutSeconds"], 90)
        runner = json.loads(
            (Path(record["profilePath"]).parent / "runner.json").read_text(
                encoding="utf-8"
            )
        )
        for suite in runner["suites"].values():
            self.assertEqual(suite["setupCommand"], ["python", "-c", "pass"])
            self.assertEqual(suite["setupTimeoutSeconds"], 90)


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
        self.assertEqual(
            {spec.assertion_id.split("-", 1)[0] for spec in specs},
            {"CODEUNIT", "AGENTWORK", "ANALYSISDOC"},
        )
        code_specs = [
            spec for spec in specs
            if spec.assertion_id == "CODEUNIT"
            or spec.assertion_id.startswith("CODEUNIT-")
        ]
        self.assertEqual(specs[0].expected, ["apps/api/src/"])
        self.assertEqual(specs[1].parameters["scopePaths"], ["apps/api/src/"])
        self.assertEqual(specs[2].expected, ["apps/api/tests/"])
        manager = LocalWorkspaceManager(root / "verification")
        workspace = manager.prepare(str(project))
        verifier = DeterministicVerifier(manager, test_runner=runner)
        work = Path(workspace.working_copy)
        (work / "apps/api/src/fixture.py").write_text("value = 1 + 2")
        good = verifier.verify(workspace, code_specs)
        self.assertTrue(good.all_pass, good.to_dict())
        peer = work / "apps/peer/src/fixture.py"
        peer.write_text("value = 4")
        outside = verifier.verify(workspace, code_specs)
        self.assertEqual(outside.failing_assertion_ids, ["CODEUNIT"])
        self.assertFalse(outside.has_unknown)
        peer.write_text("value = 3")
        (work / "apps/api/tests/test_local.py").write_text("raise AssertionError")
        bad = verifier.verify(workspace, code_specs)
        self.assertEqual(set(bad.failing_assertion_ids), {"CODEUNIT", "CODEUNIT-PROTECTED"})
        self.assertFalse(bad.has_unknown)
