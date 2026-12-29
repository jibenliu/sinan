"""Generic Host: discovery, profile trust, registry, supervision and APIs."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

from node.adapters.sync.http import CoordinatorHttpError
from node.host import discovery
from node.host.client import HostAdminClient
from node.host.errors import HostError
from node.host.manager import HostManager
from node.host.server import create_server


def write_sample_project(
    parent: Path,
    name: str = "source",
    *,
    acceptance_id: str = "AC01",
) -> tuple[Path, Path]:
    source = parent / name
    source.mkdir(parents=True)
    (source / "acceptance").mkdir()
    (source / "notes.txt").write_text("hello\n", encoding="utf-8")
    pack = source / "acceptance" / "ac01.json"
    pack.write_text(
        json.dumps(
            {
                "acceptanceId": acceptance_id,
                "title": "notes exists",
                "assertions": [
                    {
                        "assertionId": f"{acceptance_id}-1",
                        "kind": "file_exists",
                        "path": "notes.txt",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    profile = source / "project-profile.json"
    profile.write_text(
        json.dumps(
            {
                "schemaVersion": "1",
                "source": ".",
                "assertionPacks": [f"acceptance/{pack.name}"],
                "workspace": {"allowedModes": ["isolated_copy"]},
            }
        ),
        encoding="utf-8",
    )
    return source, profile


def sleep_worker(_record):
    return [sys.executable, "-c", "import time; time.sleep(30)"]


class FakeCoordinator:
    def __init__(self) -> None:
        self.projects: dict[str, dict] = {}
        self.calls: list[tuple[str, str, dict]] = []
        self.register_error: CoordinatorHttpError | None = None
        self.remove_error: CoordinatorHttpError | None = None
        self._sequence = 0

    def client(self, node_id: str, token: str | None):
        coordinator = self

        class Client:
            def register_project(self, worker_node_id, *, payload, idempotency_key):
                coordinator.calls.append((worker_node_id, "register", payload))
                if coordinator.register_error is not None:
                    raise coordinator.register_error
                project_id = payload.get("projectId")
                if not project_id:
                    coordinator._sequence += 1
                    project_id = f"prj-{coordinator._sequence}"
                record = {
                    **payload,
                    "projectId": project_id,
                    "workerNodeId": worker_node_id,
                }
                coordinator.projects[project_id] = record
                return {
                    "created": True,
                    "project": {
                        "projectId": project_id,
                        "displayName": payload["displayName"],
                    },
                }

            def remove_project(self, worker_node_id, project_id, *, idempotency_key):
                coordinator.calls.append(
                    (worker_node_id, "remove", {"projectId": project_id})
                )
                if coordinator.remove_error is not None:
                    raise coordinator.remove_error
                if project_id not in coordinator.projects:
                    raise CoordinatorHttpError(
                        404,
                        code="NOT_FOUND",
                        message="project not found",
                    )
                coordinator.projects.pop(project_id, None)
                return {"projectId": project_id, "removed": True}

        return Client()


class HostDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sinan-host-discover-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def test_inspect_git_root_and_subdirectory_folder_mode(self):
        repo = self.root / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "remote",
                "add",
                "origin",
                "https://user:secret@example.com/team/repo.git",
            ],
            check=True,
        )
        info = discovery.inspect_source(str(repo))
        self.assertEqual(info["kind"], "git")
        self.assertTrue(info["at_git_root"])
        self.assertEqual(
            info["git_remote_identity"],
            "https://example.com/team/repo.git",
        )
        self.assertTrue(info["fingerprint"].startswith("sha256:"))
        self.assertNotIn("secret", info["git_remote_identity"])

        child = repo / "packages" / "app"
        child.mkdir(parents=True)
        sub = discovery.inspect_source(str(child))
        self.assertEqual(sub["kind"], "folder")
        self.assertTrue(sub["requires_folder_mode"])
        self.assertEqual(sub["git_root"], repo)
        with self.assertRaises(HostError) as caught:
            discovery.inspect_source(str(child), requested_kind="git")
        self.assertEqual(caught.exception.code, "GIT_SUBDIRECTORY")

    def test_inspect_rejects_root_and_home_and_lists_directories(self):
        with self.assertRaises(HostError) as root_error:
            discovery.inspect_source("/")
        self.assertEqual(root_error.exception.code, "UNSAFE_PATH")
        with self.assertRaises(HostError) as home_error:
            discovery.inspect_source(str(self.root), home=self.root)
        self.assertEqual(home_error.exception.code, "UNSAFE_PATH")
        (self.root / ".hidden").mkdir()
        (self.root / "project").mkdir()
        (self.root / "project" / ".git").mkdir()
        listing = discovery.list_directories(str(self.root), home=self.root)
        names = [entry["name"] for entry in listing["entries"]]
        self.assertEqual(names, ["project"])
        self.assertTrue(listing["entries"][0]["isGitRoot"])
        self.assertEqual(listing["parent"], str(self.root.parent))

    def test_profile_validation_is_explicit_and_checks_source_and_paths(self):
        source, profile = write_sample_project(self.root)
        info = discovery.inspect_source(str(source), home=self.root / "home")
        candidates = discovery.discover_profile_candidates(source)
        self.assertEqual(candidates, [profile.resolve()])
        validated = discovery.validate_profile_for_source(
            profile,
            source=info,
            explicit=True,
        )
        self.assertTrue(validated["assertionPackCount"] >= 1)
        self.assertEqual(validated["acceptanceCatalog"][0]["acceptanceId"], "AC01")
        self.assertEqual(validated["projectId"], None)

        other = self.root / "other"
        other.mkdir()
        bad_source = other / "bad-profile.json"
        bad_source.write_text(
            json.dumps(
                {
                    "schemaVersion": "1",
                    "source": "../elsewhere",
                    "assertionPacks": [str(source / "acceptance/ac01.json")],
                }
            )
        )
        with self.assertRaises(HostError) as mismatch:
            discovery.validate_profile_for_source(bad_source, source=info)
        self.assertEqual(mismatch.exception.code, "PROFILE_SOURCE_MISMATCH")

        bad_output = other / "bad-output-profile.json"
        bad_output.write_text(
            json.dumps(
                {
                    "schemaVersion": "1",
                    "source": "../source",
                    "assertionPacks": ["../source/acceptance/ac01.json"],
                    "outputDir": "../source/out",
                }
            )
        )
        with self.assertRaises(HostError) as overlap:
            discovery.validate_profile_for_source(bad_output, source=info)
        self.assertEqual(overlap.exception.code, "PROFILE_PATH_OVERLAP")

        no_packs = other / "no-packs.json"
        no_packs.write_text(
            json.dumps({"schemaVersion": "1", "source": "../source"})
        )
        with self.assertRaises(HostError) as missing_packs:
            discovery.validate_profile_for_source(no_packs, source=info)
        self.assertEqual(missing_packs.exception.code, "PROFILE_INVALID")


class HostManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sinan-host-manager-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source, self.profile = write_sample_project(self.root)
        self.data = self.root / "host-data"
        self.fake = FakeCoordinator()
        self.managers: list[HostManager] = []
        self.addCleanup(self._close_managers)

    def _close_managers(self):
        for manager in reversed(self.managers):
            manager.close()
        self.managers.clear()

    def manager(self, **overrides):
        kwargs = {
            "coordinator_url": "http://127.0.0.1:1",
            "data_dir": self.data,
            "harness": "claude",
            "host_id": "host-test",
            "host_label": "test-machine",
            "argv_builder": sleep_worker,
            "coordinator_client_factory": self.fake.client,
            "retry_seconds": 0.1,
            "max_restarts": 1,
        }
        kwargs.update(overrides)
        manager = HostManager(**kwargs)
        self.managers.append(manager)
        return manager

    def wait_state(self, manager, project_id, state, timeout=4.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            view = manager.get_project(project_id)["project"]
            if view["worker"]["state"] == state:
                return view
            time.sleep(0.05)
        self.fail(
            f"worker for {project_id} did not reach {state}: "
            f"{manager.get_project(project_id)}"
        )

    def test_add_preview_register_and_supervise_two_projects(self):
        manager = self.manager()
        preview = manager.preview_project({"path": str(self.source)})
        self.assertTrue(preview["canAdd"])
        self.assertEqual(preview["kind"], "folder")
        self.assertEqual(
            preview["profileCandidates"][0]["relativePath"],
            "project-profile.json",
        )
        added = manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "displayName": "Project Nine",
                "nodeId": "N3",
            }
        )
        self.assertTrue(added["created"])
        project = added["project"]
        self.assertEqual(project["projectId"], "P9")
        self.assertEqual(project["displayName"], "Project Nine")
        self.assertEqual(project["worker"]["nodeId"], "N3")
        self.assertEqual(project["worker"]["state"], "running")
        self.assertEqual(project["sourcePath"], str(self.source.resolve()))
        node_id, kind, payload = self.fake.calls[0]
        self.assertEqual((node_id, kind), ("N3", "register"))
        self.assertEqual(payload["hostId"], "host-test")
        self.assertEqual(payload["sourceLabel"], "source")
        self.assertNotIn("sourcePath", payload)
        self.assertNotIn("path", payload)
        self.assertNotIn(str(self.source), json.dumps(payload))

        # Default worker command uses per-project isolated state outside source.
        record = manager._state["projects"][0]
        argv = manager._default_argv(record)
        store = Path(argv[argv.index("--store") + 1])
        workspace = Path(argv[argv.index("--workspace-root") + 1])
        output = Path(argv[argv.index("--output-dir") + 1])
        worktree = Path(argv[argv.index("--worktree-root") + 1])
        for path in (store, workspace, output, worktree):
            self.assertFalse(path.resolve().is_relative_to(self.source.resolve()))
            self.assertTrue(path.resolve().is_relative_to(self.data.resolve()))
        self.assertEqual(argv[argv.index("--project-id") + 1], "P9")
        self.assertEqual(argv[argv.index("--node-id") + 1], "N3")
        self.assertEqual(argv[argv.index("--harness") + 1], "claude")

        # A second project gets its own worker, state and node identity.
        source2, profile2 = write_sample_project(self.root, "second")
        second = manager.add_project(
            {
                "path": str(source2),
                "profilePath": str(profile2),
                "projectId": "P10",
                "nodeId": "N4",
            }
        )
        self.assertTrue(second["created"])
        self.assertEqual(
            {item["projectId"] for item in manager.list_projects()["projects"]},
            {"P9", "P10"},
        )
        self.assertEqual(
            {call[0] for call in self.fake.calls if call[1] == "register"},
            {"N3", "N4"},
        )
        self.assertTrue(
            manager.get_project("P9")["project"]["worker"]["pid"]
            != manager.get_project("P10")["project"]["worker"]["pid"]
        )

    def test_output_settings_override_profile_and_restart_worker_argv(self):
        manager = self.manager()
        added = manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        self.assertTrue(added["created"])
        output = self.root / "published"
        updated = manager.update_project_output(
            "P9", {"applyToSource": False, "directory": str(output)}
        )["project"]
        self.assertEqual(updated["outputSettings"]["applyToSource"], False)
        self.assertEqual(updated["outputSettings"]["directory"], str(output.resolve()))
        self.assertEqual(
            updated["outputSettings"]["effectiveDirectory"], str(output.resolve())
        )
        record = manager._state["projects"][0]
        argv = manager._default_argv(record)
        self.assertEqual(argv[argv.index("--output-dir") + 1], str(output.resolve()))
        self.assertIn("--no-apply-to-source", argv)
        self.assertNotIn("--apply-to-source", argv)
        reset = manager.update_project_output(
            "P9", {"applyToSource": True, "directory": None}
        )["project"]
        self.assertEqual(reset["outputSettings"]["directory"], None)
        self.assertEqual(reset["outputSettings"]["applyToSource"], True)
        argv = manager._default_argv(record)
        self.assertIn("--apply-to-source", argv)
        self.assertEqual(
            argv[argv.index("--output-dir") + 1],
            str((self.data / "projects" / "P9" / "output").resolve()),
        )
        with self.assertRaises(HostError) as invalid:
            manager.update_project_output(
                "P9", {"applyToSource": True, "directory": str(self.source)}
            )
        self.assertEqual(invalid.exception.code, "OUTPUT_DIRECTORY_SOURCE_OVERLAP")
        with self.assertRaises(HostError) as host_data:
            manager.update_project_output(
                "P9", {"applyToSource": True, "directory": str(self.data / "other")}
            )
        self.assertEqual(host_data.exception.code, "OUTPUT_DIRECTORY_HOST_DATA")
        with self.assertRaises(HostError) as incomplete:
            manager.update_project_output("P9", {"applyToSource": True})
        self.assertEqual(incomplete.exception.code, "INVALID_REQUEST")

    def test_output_settings_refuse_to_interrupt_an_active_task(self):
        manager = self.manager()
        manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        record = manager._state["projects"][0]
        store = manager._project_data(record) / "node.sqlite3"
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
        settings = {"applyToSource": True, "directory": str(self.root / "published")}
        with self.assertRaises(HostError) as busy:
            manager.update_project_output("P9", settings)
        self.assertEqual(busy.exception.code, "PROJECT_HAS_ACTIVE_TASKS")
        self.assertNotIn("outputSettings", record)
        self.assertTrue(
            manager.get_project("P9")["project"]["worker"]["state"] in {"running", "restarting"}
        )
        with sqlite3.connect(store) as conn:
            conn.execute("DELETE FROM node_meta WHERE key='current_lease'")
        updated = manager.update_project_output("P9", settings)["project"]
        self.assertEqual(updated["outputSettings"]["directory"], settings["directory"])

    def test_missing_profile_suggests_checks_without_reading_scripts_or_registering(self):
        manager = self.manager()
        folder = self.source.parent / "unconfigured"
        folder.mkdir()
        (folder / "package.json").write_text("invalid json", encoding="utf-8")
        (folder / "pyproject.toml").write_text("", encoding="utf-8")
        (folder / "README.md").symlink_to(self.profile)
        (folder / "go.mod").mkdir()
        before = set(folder.iterdir())
        preview = manager.preview_project({"path": str(folder)})
        self.assertEqual(preview["suggestedChecks"], [
            {"marker": "pyproject.toml", "kind": "Python"},
            {"marker": "package.json", "kind": "JavaScript"},
        ])
        self.assertFalse(preview["canAdd"])
        self.assertEqual(manager.list_projects()["projects"], [])
        self.assertEqual(before, set(folder.iterdir()))
        self.assertEqual(manager.preview_project({"path": str(self.source)})["suggestedChecks"], [])

    def test_add_requires_explicit_profile_and_check_registration(self):
        manager = self.manager()
        with self.assertRaises(HostError) as missing:
            manager.add_project({"path": str(self.source)})
        self.assertEqual(missing.exception.code, "PROFILE_REQUIRED")
        self.fake.register_error = CoordinatorHttpError(
            409,
            code="PROJECT_ALREADY_BOUND",
            message="project is already registered to another host",
        )
        with self.assertRaises(HostError) as conflict:
            manager.add_project(
                {
                    "path": str(self.source),
                    "profilePath": str(self.profile),
                    "projectId": "P9",
                }
            )
        self.assertEqual(conflict.exception.code, "PROJECT_ALREADY_BOUND")
        self.assertEqual(conflict.exception.status, 409)
        self.assertEqual(manager.list_projects()["projects"], [])
        self.assertFalse((self.data / "projects" / "P9").exists())

    def test_add_rejects_overlapping_sources_and_host_data_overlap(self):
        manager = self.manager()
        manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        nested = self.source / "nested"
        nested.mkdir()
        (nested / "acceptance").mkdir()
        (nested / "acceptance" / "ac01.json").write_text(
            (self.source / "acceptance" / "ac01.json").read_text()
        )
        nested_profile = nested / "project-profile.json"
        nested_profile.write_text(self.profile.read_text())
        preview = manager.preview_project({"path": str(nested)})
        self.assertFalse(preview["canAdd"])
        self.assertEqual(preview["blockingErrors"][0]["code"], "PROJECT_PATH_OVERLAP")
        with self.assertRaises(HostError) as overlap:
            manager.add_project(
                {
                    "path": str(nested),
                    "profilePath": str(nested_profile),
                    "projectId": "P10",
                }
            )
        self.assertEqual(overlap.exception.code, "PROJECT_PATH_OVERLAP")

        inside_data = self.data / "inside"
        inside_data.mkdir(parents=True)
        (inside_data / "notes.txt").write_text("x")
        (inside_data / "acceptance").mkdir()
        (inside_data / "acceptance" / "ac01.json").write_text(
            (self.source / "acceptance" / "ac01.json").read_text()
        )
        (inside_data / "project-profile.json").write_text(
            (self.source / "project-profile.json").read_text()
        )
        with self.assertRaises(HostError) as host_overlap:
            manager.add_project(
                {
                    "path": str(inside_data),
                    "profilePath": str(inside_data / "project-profile.json"),
                }
            )
        self.assertEqual(host_overlap.exception.code, "HOST_DATA_OVERLAP")

    def test_remove_requires_coordinator_success_and_stops_worker(self):
        manager = self.manager()
        manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        runtime = manager._workers["P9"]
        process = runtime.process
        self.assertIsNotNone(process)
        self.fake.remove_error = CoordinatorHttpError(
            409,
            code="PROJECT_HAS_ACTIVE_TASKS",
            message="project has active tasks",
        )
        with self.assertRaises(HostError) as active:
            manager.remove_project("P9")
        self.assertEqual(active.exception.code, "PROJECT_HAS_ACTIVE_TASKS")
        self.assertEqual(len(manager.list_projects()["projects"]), 1)
        self.assertIsNone(process.poll())

        self.fake.remove_error = None
        removed = manager.remove_project("P9")
        self.assertTrue(removed["removed"])
        self.assertEqual(manager.list_projects()["projects"], [])
        self.assertIsNotNone(process.poll())
        self.assertEqual(self.fake.calls[-1][1], "remove")
        self.assertTrue((self.data / "host.json").is_file())

    def test_single_instance_lock_and_startup_reconcile(self):
        manager = self.manager()
        with self.assertRaises(HostError) as locked:
            HostManager(
                coordinator_url="http://127.0.0.1:1",
                data_dir=self.data,
                harness="claude",
                host_id="host-test",
                argv_builder=sleep_worker,
                coordinator_client_factory=self.fake.client,
            )
        self.assertEqual(locked.exception.code, "HOST_ALREADY_RUNNING")
        manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        manager.close()
        reopened = self.manager()
        view = self.wait_state(reopened, "P9", "running")
        self.assertEqual(view["worker"]["nodeId"], "N3")
        self.assertTrue(
            any(call[1] == "register" and call[0] == "N3" for call in self.fake.calls)
        )

    def test_startup_degrades_when_source_or_profile_changes(self):
        manager = self.manager()
        manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        manager.close()
        self.profile.unlink()
        reopened = self.manager()
        view = reopened.get_project("P9")["project"]
        self.assertEqual(view["worker"]["state"], "degraded")
        self.assertIn("PROFILE_NOT_FOUND", view["worker"]["error"])
        manager2 = reopened
        manager2.close()
        self.managers.remove(manager2)

    def test_worker_failure_is_bounded_and_visible(self):
        manager = self.manager(
            argv_builder=lambda _record: [
                sys.executable,
                "-c",
                "import sys; sys.exit(3)",
            ],
            max_restarts=0,
        )
        added = manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        view = self.wait_state(manager, "P9", "failed")
        self.assertIn("exited with code 3", view["worker"]["error"])
        self.assertGreaterEqual(added["project"]["worker"]["pid"] or 0, 0)

    def test_node_token_map_requires_provisioned_worker(self):
        manager = self.manager(node_tokens={"N3": "token-n3"})
        with self.assertRaises(HostError) as missing:
            manager.add_project(
                {
                    "path": str(self.source),
                    "profilePath": str(self.profile),
                    "projectId": "P9",
                }
            )
        self.assertEqual(missing.exception.code, "NODE_TOKEN_NOT_CONFIGURED")
        added = manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        self.assertTrue(added["created"])


class HostAdminApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sinan-host-api-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source, self.profile = write_sample_project(self.root)
        self.fake = FakeCoordinator()
        self.manager = HostManager(
            coordinator_url="http://127.0.0.1:1",
            data_dir=self.root / "host-data",
            harness="claude",
            host_id="host-api",
            host_label="api-machine",
            admin_token="test-admin-token",
            argv_builder=sleep_worker,
            coordinator_client_factory=self.fake.client,
        )
        self.server = create_server(self.manager, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.manager.close()

    def client(self, token: str | None, *, token_file: Path | None = None):
        return HostAdminClient(
            self.base_url,
            token=token,
            token_file=token_file,
        )

    def test_admin_api_authentication_health_and_directory_chooser(self):
        unauthenticated = self.client(None)
        self.assertEqual(unauthenticated.health()["hostId"], "host-api")
        with self.assertRaises(HostError) as missing:
            unauthenticated.list_projects()
        self.assertEqual(missing.exception.code, "HOST_TOKEN_MISSING")
        with self.assertRaises(HostError) as wrong:
            self.client("wrong-token").list_projects()
        self.assertEqual(wrong.exception.status, 401)
        token_file = self.root / "host-data" / "host.token"
        self.assertEqual(token_file.read_text().strip(), "test-admin-token")
        self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)
        client = self.client(None, token_file=token_file)
        status = client.status()
        self.assertEqual(status["hostId"], "host-api")
        self.assertEqual(status["projectCount"], 0)
        (self.root / ".hidden").mkdir()
        listing = client.browse(str(self.root))
        self.assertIn("source", [entry["name"] for entry in listing["entries"]])
        self.assertNotIn(".hidden", [entry["name"] for entry in listing["entries"]])
        home = client.browse()
        self.assertEqual(Path(home["path"]), Path.home().resolve())

    def test_admin_api_preview_add_conflict_list_and_remove(self):
        client = self.client("test-admin-token")
        preview = client.preview({"path": str(self.source)})
        self.assertTrue(preview["canAdd"])
        added = client.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        self.assertTrue(added["created"])
        self.assertEqual(
            [item["projectId"] for item in client.list_projects()["projects"]],
            ["P9"],
        )
        published = self.root / "published"
        updated = client.update_project_output(
            "P9", {"applyToSource": False, "directory": str(published)}
        )["project"]
        self.assertEqual(updated["outputSettings"]["applyToSource"], False)
        self.assertEqual(
            updated["outputSettings"]["directory"], str(published.resolve())
        )
        with self.assertRaises(HostError) as invalid:
            client.update_project_output(
                "P9", {"applyToSource": True, "directory": "relative/path"}
            )
        self.assertEqual(invalid.exception.code, "INVALID_OUTPUT_DIRECTORY")
        # Exact repeats are idempotent while the path is already registered.
        repeated = client.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        self.assertFalse(repeated["created"])
        self.assertEqual(repeated["project"]["projectId"], "P9")
        with self.assertRaises(HostError) as conflicting:
            client.add_project(
                {
                    "path": str(self.source),
                    "profilePath": str(self.profile),
                    "projectId": "P10",
                    "nodeId": "N4",
                }
            )
        self.assertEqual(conflicting.exception.status, 409)
        self.assertEqual(conflicting.exception.code, "PROJECT_PATH_ALREADY_REGISTERED")
        removed = client.remove_project("P9")
        self.assertTrue(removed["removed"])
        self.assertEqual(client.list_projects()["projects"], [])


class HostCoordinatorIntegrationTests(unittest.TestCase):
    def setUp(self):
        from services.coordinator.api import CoordinatorApp, create_server as coordinator_server
        from services.coordinator.service import TaskService, UuidIdGenerator
        from services.coordinator.store import SqliteStore

        self.tmp = tempfile.TemporaryDirectory(prefix="sinan-host-coord-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source, self.profile = write_sample_project(self.root)
        self.store = SqliteStore(self.root / "coordinator.sqlite3")
        self.addCleanup(self.store.close)
        self.service = TaskService(self.store, ids=UuidIdGenerator())
        self.app = CoordinatorApp(self.service, node_token=())
        self.coord_server = coordinator_server(self.app, port=0)
        self.coord_thread = threading.Thread(
            target=self.coord_server.serve_forever,
            daemon=True,
        )
        self.coord_thread.start()
        host, port = self.coord_server.server_address[:2]
        self.coord_url = f"http://{host}:{port}"
        self.manager = HostManager(
            coordinator_url=self.coord_url,
            data_dir=self.root / "host-data",
            harness="claude",
            host_id="host-integration",
            host_label="integration-machine",
            admin_token="integration-token",
            argv_builder=sleep_worker,
        )
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.manager.close()
        self.coord_server.shutdown()
        self.coord_server.server_close()
        self.coord_thread.join(timeout=2)

    def _get(self, path: str, headers: dict[str, str] | None = None):
        request = Request(
            self.coord_url + path,
            headers=headers or {"X-Actor": "actor:U7"},
        )
        with urlopen(request, timeout=5) as response:
            return json.loads(response.read())

    def test_document_draft_published_by_real_worker_without_model_or_project_tools(self):
        self.manager.close()
        source = self.root / "starter"
        source.mkdir()
        (source / "package.json").touch()
        # One heartbeat and a nonblocking pull let the real runner exit
        # before the coordinator fixture closes its database.
        self.manager = HostManager(
            coordinator_url=self.coord_url, data_dir=self.root / "runner-data",
            harness="claude", host_id="host-draft", supervise=False, poll_seconds=0,
            argv_builder=lambda record: [*self.manager._default_argv(record), "--once"],
        )
        body = {"path": str(source)}
        draft = self.manager.preview_project(body)["profileDraft"]
        reviewed = self.manager.preview_project({**body, "validateDraft": draft["revision"]})
        with patch.object(self.manager, "_worker_env", return_value={
            "HOME": str(self.root), "PATH": str(self.root / "empty-bin"), "NO_PROXY": "*",
            "TMPDIR": str(self.root), "PYTHONDONTWRITEBYTECODE": "1",
        }):
            added = self.manager.add_project({
                **body, "confirmDraft": True, "validationId": reviewed["profileDraft"]["validationId"],
            })
        project_id = added["project"]["projectId"]
        process = self.manager._workers[project_id].process
        if process is not None:
            self.assertEqual(process.wait(timeout=10), 0)
        view = self._get(f"/v1/projects/{project_id}/nodes")
        online = [node for node in view["nodes"] if node["online"] and node.get("acceptanceChecks")]
        self.assertEqual(len(online), 1)
        check, = online[0]["acceptanceChecks"]
        self.assertEqual(check["acceptanceId"], "ANALYSISDOC")
        self.assertEqual(len(check["targets"]), 4)
        self.assertNotIn(str(source), json.dumps(view))

    def test_host_registration_appears_in_coordinator_without_paths(self):
        added = self.manager.add_project(
            {
                "path": str(self.source),
                "profilePath": str(self.profile),
                "projectId": "P9",
                "nodeId": "N3",
            }
        )
        self.assertTrue(added["created"])
        payload = self._get("/v1/projects")
        self.assertEqual([p["projectId"] for p in payload["projects"]], ["P9"])
        project = payload["projects"][0]
        self.assertTrue(project["registered"])
        self.assertEqual(project["displayName"], "source")
        self.assertEqual(project["hostLabel"], "integration-machine")
        self.assertEqual(project["sourceLabel"], "source")
        self.assertEqual(project["kind"], "folder")
        self.assertEqual(project["workerNodeId"], "N3")
        self.assertNotIn(str(self.source), json.dumps(payload))
        self.assertNotIn(str(self.profile), json.dumps(payload))
        # The node directory gains Host metadata once the worker heartbeats;
        # registration is visible even before that.
        self.assertEqual(project["nodeCount"], 0)
        removed = self.manager.remove_project("P9")
        self.assertTrue(removed["removed"])
        payload = self._get("/v1/projects")
        self.assertEqual(payload["projects"], [])


if __name__ == "__main__":
    unittest.main()
