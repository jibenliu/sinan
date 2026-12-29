"""Starter profiles are Host-owned, sample-validated, and explicitly activated."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from node.adapters.sync.http import CoordinatorHttpError
from node.core.application.verifier import DeterministicVerifier, load_assertion_pack
from node.host.errors import HostError
from node.host.manager import HostManager
from node.runner.acceptance import acceptance_catalog_for_specs
from node.tests.test_host import FakeCoordinator, sleep_worker
from node.workspace import LocalWorkspaceManager
from node.workspace.project_profile import load_project_profile


class HostDraftTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="sinan-host-draft-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "project"
        self.source.mkdir()
        self.body = {"path": str(self.source)}
        self.data = self.root / "host-data"
        self.fake = FakeCoordinator()
        self.manager = self.host()

    def host(self, **overrides):
        manager = HostManager(
            data_dir=self.data, argv_builder=sleep_worker, coordinator_client_factory=self.fake.client,
            **({"harness": "claude"} | overrides),
        )
        self.addCleanup(manager.close)
        return manager

    def draft(self):
        preview = self.manager.preview_project(self.body)
        self.assertFalse(preview["canAdd"])
        self.assertNotIn("validationId", preview["profileDraft"])
        return preview["profileDraft"]

    def validate(self):
        revision = self.draft()["revision"]
        verified = self.manager.preview_project({**self.body, "validateDraft": revision})
        self.assertFalse(verified["canAdd"])
        self.assertEqual(verified["profileDraft"]["revision"], revision)
        return {**self.body, "confirmDraft": True, "validationId": verified["profileDraft"]["validationId"]}

    def unchanged(self):
        self.assertEqual(self.manager.list_projects()["projects"], [])
        self.assertEqual(list(self.data.glob("profile-*")), [])
        self.assertEqual(self.fake.calls, [])

    def test_empty_and_existing_profiles_require_manual_setup(self):
        self.assertIsNone(self.manager.preview_project(self.body)["profileDraft"])
        (self.source / "README.md").symlink_to(self.data)
        self.assertIsNone(self.manager.preview_project(self.body)["profileDraft"])
        (self.source / "pyproject.toml").touch()
        (self.source / "project-profile.json").write_text("{}", encoding="utf-8")
        self.assertIsNone(self.manager.preview_project(self.body)["profileDraft"])
        self.unchanged()

    def test_mixed_project_without_dependencies_only_checks_sample_docs(self):
        (self.source / "pyproject.toml").write_text("unreadable TOML [", encoding="utf-8")
        (self.source / "package.json").write_text(
            '{"scripts":{"test":"touch TEST_RAN"},"dependencies":{"absent":"*"}}', encoding="utf-8"
        )
        (self.source / "go.mod").touch()
        before = {p.name: p.read_bytes() for p in self.source.iterdir()}
        host_files = set(self.data.iterdir())
        with patch.dict("os.environ", {"PATH": ""}):
            draft = self.draft()
            request = self.validate()
        self.unchanged()
        self.assertEqual(set(self.data.iterdir()), host_files)
        added = self.manager.add_project(request)
        self.assertTrue(added["created"])
        project = added["project"]
        self.assertEqual(project["worker"]["state"], "running")
        profile = load_project_profile(project["profilePath"])
        self.assertEqual(profile.source, self.source)
        self.assertEqual(profile.allowed_workspace_modes, ("isolated_copy",))
        self.assertIsNone(profile.test_runner_config)
        self.assertTrue(profile.path.is_relative_to(self.data))
        self.assertEqual(json.loads(profile.path.read_text()), draft["profile"])
        pack, = profile.assertion_packs
        self.assertEqual(json.loads(pack.read_text()), draft["pack"])
        self.assertNotIn(str(self.root), json.dumps(self.fake.calls))
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.source.iterdir()})
        specs = load_assertion_pack(pack)
        check, = acceptance_catalog_for_specs(specs)
        self.assertEqual(check["acceptanceId"], "ANALYSISDOC")
        self.assertEqual(check["assertionCount"], 4)
        self.assertTrue(all(item["paths"] == ["docs/analysis.md"] for item in check["targets"]))
        manager = LocalWorkspaceManager(self.root / "workspaces")
        handle = manager.prepare(str(self.source))
        target = Path(handle.working_copy) / "docs/analysis.md"
        target.parent.mkdir()
        verifier = DeterministicVerifier(manager)
        target.write_text("# Conclusion\n", encoding="utf-8")
        self.assertEqual(verifier.verify(handle, specs).failing_assertion_ids, ["ANALYSISDOC-SECTIONS"])
        target.write_text("# Conclusion\n# Scope\n# Design\n# Test\n# History\n# Risk\n# Reference\n", encoding="utf-8")
        self.assertTrue(verifier.verify(handle, specs).all_pass)
        target.with_name("other.md").touch()
        self.assertEqual(verifier.verify(handle, specs).failing_assertion_ids, ["ANALYSISDOC-SCOPE"])
        self.manager.close()
        reopened = self.host()
        self.assertEqual(reopened.get_project(project["projectId"])["project"]["profilePath"], str(profile.path))

    def test_cannot_bypass_validation_change_source_or_upload_rules(self):
        (self.source / "README.md").touch()
        other = self.root / "other"
        other.mkdir()
        (other / "README.md").touch()
        rev = self.draft()["revision"]
        for extra in (
            {"validateDraft": "not-the-reviewed-version"}, {"profileDraft": {}},
            {"validateDraft": rev, "testRunnerConfig": "package.json"},
            {"validateDraft": rev, "kind": ["git"]},
        ):
            with self.subTest(extra=extra), self.assertRaises(HostError):
                self.manager.preview_project({**self.body, **extra})
        request = self.validate()
        for item in (
            {**self.body, "confirmDraft": True, "validationId": rev},
            {**request, "confirmDraft": 1}, {**request, "profilePath": "/other"},
            {**request, "assertionPacks": []}, {**request, "path": str(other)}, request,
        ):
            with self.assertRaises(HostError):
                self.manager.add_project(item)
        self.unchanged()

    def test_stale_marker_profile_and_expired_receipt(self):
        marker = self.source / "README.md"
        marker.touch()
        request = self.validate()
        marker.write_text("updated", encoding="utf-8")
        with self.assertRaisesRegex(HostError, "changed"):
            self.manager.add_project(request)
        request = self.validate()
        with patch("node.host.profile_draft.time.monotonic", return_value=float("inf")):
            with self.assertRaisesRegex(HostError, "changed"):
                self.manager.add_project(request)
        request = self.validate()
        (self.source / "project-profile.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(HostError):
            self.manager.add_project(request)
        self.unchanged()

    def test_output_blocked_and_failed_validation_do_not_register(self):
        (self.source / "README.md").touch()
        (self.source / "docs").mkdir()
        target = self.source / "docs/analysis.md"
        target.touch()
        preview = self.manager.preview_project(self.body)
        self.assertIsNone(preview["profileDraft"])
        self.assertEqual(preview["warnings"][-1]["code"], "DRAFT_OUTPUT_BLOCKED")
        target.unlink()
        with patch("node.host.profile_draft.validate_pack", side_effect=OSError("inaccessible")):
            with self.assertRaises(HostError) as caught:
                self.validate()
            self.assertEqual(caught.exception.code, "DRAFT_INVALID")
        reviewed = self.validate()
        (self.source / "docs/shortcut").symlink_to(self.data)
        with self.assertRaises(HostError):
            self.manager.add_project(reviewed)
        with self.assertRaises(HostError):
            self.validate()
        self.unchanged()

    def test_read_only_adapter_cannot_start_a_document_profile(self):
        (self.source / "README.md").touch()
        manifest = Path(__file__).resolve().parents[1] / "adapters/dsh/capability.json"
        for options in (
            {"harness": "dsh", "adapter_manifests": [manifest]},
            {"harness": "claude", "claude_permission_mode": "plan"},
            {"harness": "codex", "codex_sandbox": "read-only"},
            {"harness": "codex", "codex_sandbox": "danger-full-access"},
        ):
            with self.subTest(options=options):
                self.manager.close()
                self.manager = self.host(**options)
                preview = self.manager.preview_project(self.body)
                self.assertIsNone(preview["profileDraft"])
                self.assertEqual(preview["warnings"][-1]["code"], "DRAFT_READ_ONLY")
                self.unchanged()

    def test_failed_registration_rolls_back_new_files_and_receipt(self):
        (self.source / "go.mod").touch()
        request = self.validate()
        self.fake.register_error = CoordinatorHttpError(409, code="CONFLICT", message="conflict")
        with self.assertRaises(HostError):
            self.manager.add_project(request)
        with self.assertRaises(HostError):
            self.manager.add_project(request)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.manager.list_projects()["projects"], [])
        self.assertEqual(list(self.data.glob("profile-*")), [])

    def test_git_inspection_runs_no_filters_or_fsmonitor_and_keeps_index(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.source), *args], check=True)
        git("init", "-q")
        marker = self.source / "README.md"
        marker.touch()
        git("add", "README.md")
        git("config", "core.fsmonitor", "touch MONITOR_RAN")
        git("config", "filter.sample.clean", "touch CLEAN_RAN")
        (self.source / ".gitattributes").write_text("README.md filter=sample\n", encoding="utf-8")
        marker.write_text("changed", encoding="utf-8")
        index = self.source / ".git/index"
        before = index.read_bytes()
        self.assertTrue(self.manager.preview_project(self.body)["git"]["dirty"])
        self.validate()
        self.assertFalse((self.source / "MONITOR_RAN").exists())
        self.assertFalse((self.source / "CLEAN_RAN").exists())
        self.assertEqual(index.read_bytes(), before)
        self.unchanged()
