"""Versioned project profile loading and CLI precedence."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from node.runner import _resolve_runner_options, build_parser
from node.workspace.project_profile import (
    ProjectProfileError,
    load_project_profile,
)


def _write_profile(root: Path, **overrides) -> Path:
    document = {
        "schemaVersion": "1",
        "projectId": "P7",
        "source": "repo",
        "baseRef": "main",
        "workspace": {
            "defaultMode": "git_worktree",
            "allowedModes": ["isolated_copy", "git_worktree"],
            "worktreeRoot": "../worktrees",
        },
        "outputDir": "../out",
        "outputPolicy": {"sessionIndex": False},
        "assertionPacks": ["packs/ac.json", "packs/extra.json"],
        "testRunnerConfig": "tests/runners.json",
        "deliveryProfiles": {"analysis-doc": {"version": "1"}},
    }
    document.update(overrides)
    path = root / "project-profile.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


class ProjectProfileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_relative_paths_resolve_against_profile_directory(self):
        path = _write_profile(self.root)
        profile = load_project_profile(path)
        self.assertEqual(profile.path, path.resolve())
        self.assertEqual(profile.project_id, "P7")
        self.assertEqual(profile.source, (self.root / "repo").resolve())
        self.assertEqual(profile.base_ref, "main")
        self.assertEqual(profile.default_workspace_mode, "git_worktree")
        self.assertEqual(
            profile.allowed_workspace_modes, ("isolated_copy", "git_worktree")
        )
        self.assertEqual(
            profile.worktree_root, (self.root.parent / "worktrees").resolve()
        )
        self.assertEqual(profile.output_dir, (self.root.parent / "out").resolve())
        self.assertFalse(profile.output_session_index)
        self.assertEqual(
            profile.assertion_packs,
            (
                (self.root / "packs/ac.json").resolve(),
                (self.root / "packs/extra.json").resolve(),
            ),
        )
        self.assertEqual(
            profile.test_runner_config,
            (self.root / "tests/runners.json").resolve(),
        )
        self.assertEqual(profile.delivery_profiles, ("analysis-doc",))

    def test_summary_is_bounded_and_path_free(self):
        profile = load_project_profile(_write_profile(self.root))
        summary = profile.summary()
        self.assertEqual(summary["schemaVersion"], "1")
        self.assertEqual(summary["projectId"], "P7")
        self.assertEqual(summary["defaultMode"], "git_worktree")
        self.assertEqual(
            summary["allowedModes"], ["isolated_copy", "git_worktree"]
        )
        self.assertEqual(summary["deliveryProfiles"], ["analysis-doc"])
        self.assertTrue(summary["hasSource"])
        self.assertTrue(summary["hasBaseRef"])
        self.assertTrue(summary["hasWorktreeRoot"])
        self.assertTrue(summary["hasOutputDir"])
        self.assertFalse(summary["outputSessionIndex"])
        self.assertTrue(summary["hasTestRunnerConfig"])
        self.assertEqual(summary["assertionPackCount"], 2)
        serialized = json.dumps(summary)
        self.assertNotIn(str(self.root), serialized)
        self.assertNotIn("packs/ac.json", serialized)

    def test_workspace_exclusion_policy_is_loaded(self):
        profile = load_project_profile(
            _write_profile(
                self.root,
                workspace={
                    "defaultMode": "isolated_copy",
                    "allowedModes": ["isolated_copy"],
                    "exclude": ["node_modules", "target"],
                    "symlinkPolicy": "skip",
                },
            )
        )
        self.assertEqual(profile.default_workspace_mode, "isolated_copy")
        self.assertEqual(profile.workspace_exclude, ("node_modules", "target"))
        self.assertEqual(profile.workspace_symlink_policy, "skip")

    def test_apply_to_source_is_explicit_and_isolated_only(self):
        profile = load_project_profile(
            _write_profile(
                self.root,
                workspace={
                    "defaultMode": "isolated_copy",
                    "allowedModes": ["isolated_copy"],
                },
                outputPolicy={"sessionIndex": True, "applyToSource": True},
            )
        )
        self.assertTrue(profile.output_session_index)
        self.assertTrue(profile.apply_to_source)
        with self.assertRaises(ProjectProfileError):
            load_project_profile(
                _write_profile(
                    self.root,
                    outputPolicy={"applyToSource": True},
                )
            )

    def test_invalid_profiles_are_rejected(self):
        bad_profiles = {
            "wrong schema": {"schemaVersion": "2"},
            "unknown field": {"unexpected": True},
            "unknown workspace field": {"workspace": {"shell": "sh"}},
            "bad default mode": {"workspace": {"defaultMode": "direct"}},
            "default not allowed": {
                "workspace": {
                    "defaultMode": "git_worktree",
                    "allowedModes": ["isolated_copy"],
                }
            },
            "empty allowed modes": {"workspace": {"allowedModes": []}},
            "duplicate allowed modes": {
                "workspace": {"allowedModes": ["isolated_copy", "isolated_copy"]}
            },
            "exclude not list": {"workspace": {"exclude": "node_modules"}},
            "exclude path": {"workspace": {"exclude": ["../node_modules"]}},
            "duplicate exclude": {"workspace": {"exclude": ["cache", "cache"]}},
            "bad symlink policy": {"workspace": {"symlinkPolicy": "follow"}},
            "empty assertion packs": {"assertionPacks": []},
            "output policy not object": {"outputPolicy": []},
            "unknown output policy field": {"outputPolicy": {"layout": "x"}},
            "non-bool session index": {"outputPolicy": {"sessionIndex": "yes"}},
            "non-bool apply to source": {"outputPolicy": {"applyToSource": "yes"}},
            "bad projectId": {"projectId": "../escape"},
            "bad delivery profile id": {"deliveryProfiles": {"bad id": {}}},
            "non-object delivery profile": {"deliveryProfiles": {"x": "y"}},
        }
        for label, overrides in bad_profiles.items():
            with self.subTest(label=label):
                path = _write_profile(self.root, **overrides)
                with self.assertRaises(ProjectProfileError):
                    load_project_profile(path)

    def test_duplicate_json_keys_and_missing_file_are_rejected(self):
        path = self.root / "duplicate.json"
        path.write_text(
            '{"schemaVersion": "1", "schemaVersion": "1"}', encoding="utf-8"
        )
        with self.assertRaises(ProjectProfileError):
            load_project_profile(path)
        with self.assertRaises(ProjectProfileError):
            load_project_profile(self.root / "missing.json")
        not_object = self.root / "array.json"
        not_object.write_text("[]", encoding="utf-8")
        with self.assertRaises(ProjectProfileError):
            load_project_profile(not_object)


class ProjectProfileCliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.profile = load_project_profile(_write_profile(self.root))

    def _parse(self, *extra: str):
        return build_parser().parse_args(
            ["--harness", "codex", *extra]
        )

    def test_profile_supplies_defaults_when_cli_is_omitted(self):
        options = _resolve_runner_options(self._parse(), self.profile)
        self.assertEqual(options["source"], str((self.root / "repo").resolve()))
        self.assertEqual(options["project_id"], "P7")
        self.assertEqual(
            options["assertion_packs"],
            [
                str((self.root / "packs/ac.json").resolve()),
                str((self.root / "packs/extra.json").resolve()),
            ],
        )
        self.assertEqual(options["output_dir"], str((self.root.parent / "out").resolve()))
        self.assertFalse(options["output_session_index"])
        self.assertEqual(options["workspace_mode"], "git_worktree")
        self.assertEqual(
            options["worktree_root"], str((self.root.parent / "worktrees").resolve())
        )
        self.assertEqual(options["base_ref"], "main")
        self.assertEqual(
            options["test_runners"], str((self.root / "tests/runners.json").resolve())
        )
        self.assertEqual(
            options["allowed_workspace_modes"], ("isolated_copy", "git_worktree")
        )
        self.assertEqual(
            options["project_profile"]["projectId"], "P7"
        )
        self.assertEqual(options["workspace_exclude"], ())
        self.assertEqual(options["workspace_symlink_policy"], "reject")

    def test_workspace_exclusion_policy_reaches_runner_options(self):
        profile = load_project_profile(
            _write_profile(
                self.root,
                workspace={
                    "defaultMode": "isolated_copy",
                    "allowedModes": ["isolated_copy"],
                    "exclude": ["node_modules", "target"],
                    "symlinkPolicy": "skip",
                },
            )
        )
        options = _resolve_runner_options(self._parse(), profile)
        self.assertEqual(options["workspace_exclude"], ("node_modules", "target"))
        self.assertEqual(options["workspace_symlink_policy"], "skip")

    def test_apply_policy_reaches_runner_options(self):
        profile = load_project_profile(
            _write_profile(
                self.root,
                workspace={
                    "defaultMode": "isolated_copy",
                    "allowedModes": ["isolated_copy"],
                },
                outputPolicy={"applyToSource": True},
            )
        )
        options = _resolve_runner_options(self._parse(), profile)
        self.assertIs(options["apply_to_source"], True)

    def test_cli_apply_override_wins_over_profile(self):
        profile = load_project_profile(
            _write_profile(
                self.root,
                workspace={
                    "defaultMode": "isolated_copy",
                    "allowedModes": ["isolated_copy"],
                },
                outputPolicy={"applyToSource": True},
            )
        )
        disabled = _resolve_runner_options(
            self._parse("--no-apply-to-source"), profile
        )
        self.assertIs(disabled["apply_to_source"], False)
        enabled = _resolve_runner_options(
            self._parse("--apply-to-source"),
            load_project_profile(
                _write_profile(
                    self.root,
                    workspace={
                        "defaultMode": "isolated_copy",
                        "allowedModes": ["isolated_copy"],
                    },
                )
            ),
        )
        self.assertIs(enabled["apply_to_source"], True)

    def test_cli_flags_override_profile(self):
        args = self._parse(
            "--source",
            "cli-repo",
            "--project-id",
            "P9",
            "--assertion-pack",
            "cli-pack.json",
            "--output-dir",
            "cli-out",
            "--workspace-mode",
            "isolated_copy",
            "--worktree-root",
            "cli-worktrees",
            "--base-ref",
            "HEAD~1",
            "--test-runners",
            "cli-runners.json",
        )
        options = _resolve_runner_options(args, self.profile)
        self.assertEqual(options["source"], "cli-repo")
        self.assertEqual(options["project_id"], "P9")
        self.assertEqual(options["assertion_packs"], ["cli-pack.json"])
        self.assertEqual(options["output_dir"], "cli-out")
        self.assertEqual(options["workspace_mode"], "isolated_copy")
        self.assertEqual(options["worktree_root"], "cli-worktrees")
        self.assertEqual(options["base_ref"], "HEAD~1")
        self.assertEqual(options["test_runners"], "cli-runners.json")

    def test_missing_required_values_are_explained(self):
        with self.assertRaises(ValueError) as caught:
            _resolve_runner_options(self._parse(), None)
        self.assertIn("--source", str(caught.exception))
        args = self._parse("--source", "repo")
        with self.assertRaises(ValueError) as caught:
            _resolve_runner_options(args, None)
        self.assertIn("--assertion-pack", str(caught.exception))

    def test_profile_delivery_catalog_overrides_reach_the_provider(self):
        from node.storage.sqlite.store import LocalNodeStore
        from node.workspace import LocalWorkspaceManager
        from node.workspace.development import DevelopmentWorkspaceProvider
        from node.workspace.planner import GitFacts

        profile = load_project_profile(
            _write_profile(
                self.root,
                deliveryProfiles={"analysis-doc": {"enabled": False}},
            )
        )
        options = _resolve_runner_options(self._parse(), profile)
        catalog = options["delivery_profile_catalog"]
        self.assertIsNotNone(catalog)
        self.assertIsNone(catalog.get("analysis-doc"))
        non_git = self.root / "plain"
        non_git.mkdir()
        workspaces = self.root / "provider-workspaces"
        store = LocalNodeStore(":memory:")
        self.addCleanup(store.close)
        provider = DevelopmentWorkspaceProvider(
            store=store,
            workspace_manager=LocalWorkspaceManager(workspaces),
            project_id="P7",
            source=non_git,
            workspace_root=workspaces,
            node_mode="auto",
            facts=GitFacts(False, False, None, False),
            delivery_catalog=catalog,
        )
        summary = provider.task_summary(
            {
                "goal": {
                    "allow": [
                        {"sourceRef": "requirement#analysis-doc-profile"}
                    ]
                }
            }
        )
        self.assertEqual(summary["delivery"], "code")

    def test_invalid_delivery_profile_override_is_reported_at_startup(self):
        profile = load_project_profile(
            _write_profile(
                self.root,
                deliveryProfiles={"analysis-doc": {"version": "9"}},
            )
        )
        with self.assertRaises(ValueError) as caught:
            _resolve_runner_options(self._parse(), profile)
        self.assertIn("deliveryProfiles", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
