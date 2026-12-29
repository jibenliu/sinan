"""Unit tests for deploy/scripts/backup.py and restore.py.

A fake Docker CLI (deploy/tests/fake_docker.py) maps the three configured
volume mounts onto a temporary data root, so the real scripts run end to end
without a Docker daemon. Positive paths cover quiesce/restart ordering,
archive creation, checksum verification and restore round-trips; negative
paths cover unsafe backup locations, missing confirmation, tampered archives,
path traversal and escaping symlinks.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
SCRIPTS = DEPLOY / "scripts"
FAKE_DOCKER = DEPLOY / "tests" / "fake_docker.py"
PYTHON = sys.executable


class BackupRestoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.data = self.root / "data"
        self.state_file = self.root / "docker-state.json"
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        docker = self.bin_dir / "docker"
        shutil.copy(FAKE_DOCKER, docker)
        docker.chmod(0o755)
        self.backups = self.root / "backups"
        self._seed_data()
        self.state_file.write_text(
            json.dumps({"running": ["coordinator", "node-runner"], "log": []}),
            encoding="utf-8",
        )
        self.env = os.environ.copy()
        self.env["PATH"] = f"{self.bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        self.env["FAKE_DOCKER_STATE"] = str(self.state_file)
        self.env["FAKE_DOCKER_DATA"] = str(self.data)

    def _seed_data(self) -> None:
        (self.data / "coordinator").mkdir(parents=True, exist_ok=True)
        (self.data / "coordinator" / "coordinator.sqlite3").write_text(
            "coordinator-v1", encoding="utf-8"
        )
        (self.data / "node" / "home" / ".codex").mkdir(parents=True, exist_ok=True)
        (self.data / "node" / "node.sqlite3").write_text("node-v1", encoding="utf-8")
        (self.data / "node" / "home" / ".codex" / "auth.json").write_text(
            "{}", encoding="utf-8"
        )
        (self.data / "workspaces" / "run-1").mkdir(parents=True, exist_ok=True)
        workspace_file = self.data / "workspaces" / "run-1" / "file.txt"
        workspace_file.write_text("ws-v1", encoding="utf-8")
        workspace_file.chmod(0o444)  # sealed workspace file, like the node manager

    def run_script(self, script: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [PYTHON, str(SCRIPTS / script), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def read_state(self) -> dict:
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def log_ops(self) -> list[str]:
        return [entry["op"] for entry in self.read_state()["log"]]

    def log_commands(self) -> list[list[str]]:
        return [entry["argv"] for entry in self.read_state()["log"]]

    def backup(self, *extra: str) -> subprocess.CompletedProcess:
        return self.run_script(
            "backup.py",
            "--backup-dir",
            str(self.backups),
            "--env-file",
            str(DEPLOY / ".env.example"),
            *extra,
        )

    def restore(self, source: Path, *extra: str) -> subprocess.CompletedProcess:
        return self.run_script(
            "restore.py",
            "--from",
            str(source),
            "--env-file",
            str(DEPLOY / ".env.example"),
            *extra,
        )

    def backup_sets(self) -> list[Path]:
        return sorted(self.backups.glob("backup-*"))

    def pre_restore_sets(self) -> list[Path]:
        return sorted(self.backups.glob("pre-restore-*"))

    @staticmethod
    def archive_contents(archive_path: Path, destination: Path) -> None:
        destination.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive_path, mode="r:gz") as archive:
            archive.extractall(destination)

    @staticmethod
    def sha256(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    # -- backup ---------------------------------------------------------

    def test_backup_creates_verified_set_and_restarts_services(self) -> None:
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        sets = self.backup_sets()
        self.assertEqual(len(sets), 1)
        set_dir = sets[0]
        manifest = json.loads((set_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], "agentconsistency-backup/v1")
        self.assertEqual(manifest["kind"], "backup")
        self.assertEqual(
            [entry["key"] for entry in manifest["volumes"]],
            ["coordinator_data", "node_data", "node_workspaces"],
        )
        for entry in manifest["volumes"]:
            archive = set_dir / entry["file"]
            self.assertTrue(archive.is_file())
            self.assertEqual(self.sha256(archive), entry["sha256"])
            self.assertEqual(archive.stat().st_size, entry["bytes"])
        self.assertEqual(manifest["quiescedServices"], ["node-runner", "coordinator"])
        self.assertEqual(manifest["restartedServices"], ["coordinator", "node-runner"])
        self.assertFalse(manifest["leftStopped"])

        extracted = self.root / "extracted"
        for entry in manifest["volumes"]:
            self.archive_contents(set_dir / entry["file"], extracted)
        self.assertEqual(
            (extracted / "coordinator.sqlite3").read_text(encoding="utf-8"),
            "coordinator-v1",
        )
        self.assertEqual(
            (extracted / "node.sqlite3").read_text(encoding="utf-8"), "node-v1"
        )
        self.assertTrue((extracted / "home" / ".codex" / "auth.json").is_file())
        self.assertEqual(
            (extracted / "run-1" / "file.txt").read_text(encoding="utf-8"), "ws-v1"
        )

        # Quiesce order: node-runner then coordinator; restart order: coordinator
        # then node-runner. No destructive compose command is ever issued.
        commands = self.log_commands()
        stops = [cmd for cmd in commands if "stop" in cmd]
        starts = [cmd for cmd in commands if "start" in cmd]
        self.assertEqual([cmd[-1] for cmd in stops], ["node-runner", "coordinator"])
        self.assertEqual([cmd[-1] for cmd in starts], ["coordinator", "node-runner"])
        self.assertFalse(
            any(
                token in {"down", "rm", "kill", "volume"}
                for cmd in commands
                for token in cmd
            ),
            "backup must not run destructive compose/docker subcommands",
        )
        self.assertEqual(
            self.read_state()["running"], ["coordinator", "node-runner"]
        )
        self.assertFalse(list(self.backups.glob(".*.tmp-*")))

    def test_node_data_archive_excludes_ephemeral_codex_tmp(self) -> None:
        result = self.backup()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.log_commands()
        node_tar = [
            cmd
            for cmd in commands
            if "run" in cmd
            and "node-runner" in cmd
            and "tar" in cmd
            and "-czf" in cmd
            and "/var/lib/agentconsistency/node" in cmd
        ]
        self.assertEqual(len(node_tar), 1, commands)
        self.assertIn("--exclude=./home/.codex/tmp", node_tar[0])
        self.assertIn("--exclude=./home/.codex/.tmp", node_tar[0])
        coordinator_tar = [
            cmd
            for cmd in commands
            if "run" in cmd
            and "coordinator" in cmd
            and "tar" in cmd
            and "-czf" in cmd
        ]
        self.assertEqual(len(coordinator_tar), 1, commands)
        self.assertFalse(any(arg.startswith("--exclude=") for arg in coordinator_tar[0]))

    def test_backup_leave_stopped_does_not_restart(self) -> None:
        result = self.backup("--leave-stopped")
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads(
            (self.backup_sets()[0] / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertTrue(manifest["leftStopped"])
        self.assertEqual(manifest["restartedServices"], [])
        self.assertEqual(self.read_state()["running"], [])
        self.assertFalse(any("start" in cmd for cmd in self.log_commands()))

    def test_backup_dry_run_writes_nothing(self) -> None:
        result = self.backup("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("backup dry-run", result.stdout)
        self.assertFalse(self.backups.exists())
        self.assertEqual(self.log_ops().count("compose-stop"), 0)
        self.assertEqual(self.read_state()["running"], ["coordinator", "node-runner"])

    def test_backup_refuses_unsafe_backup_directories(self) -> None:
        for unsafe in ("/", str(Path.home()), str(ROOT)):
            result = self.run_script(
                "backup.py", "--backup-dir", unsafe, "--env-file", str(DEPLOY / ".env.example")
            )
            self.assertEqual(result.returncode, 1, unsafe)
            self.assertIn("refusing", result.stderr.lower(), unsafe)
        self.assertEqual(self.log_commands(), [])

    # -- restore --------------------------------------------------------

    def test_restore_roundtrip_with_pre_restore_safety_backup(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        source = self.backup_sets()[0]

        # Mutate the live state after the backup.
        (self.data / "coordinator" / "coordinator.sqlite3").write_text(
            "coordinator-v2", encoding="utf-8"
        )
        (self.data / "workspaces" / "run-2").mkdir()
        (self.data / "workspaces" / "run-2" / "new.txt").write_text(
            "ws-v2", encoding="utf-8"
        )
        (self.data / "node" / "node.sqlite3").write_text("node-v2", encoding="utf-8")

        result = self.restore(source, "--yes", "--safety-backup-dir", str(self.backups))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pre-restore safety backup created", result.stdout)
        self.assertEqual(
            (self.data / "coordinator" / "coordinator.sqlite3").read_text(encoding="utf-8"),
            "coordinator-v1",
        )
        self.assertEqual(
            (self.data / "node" / "node.sqlite3").read_text(encoding="utf-8"),
            "node-v1",
        )
        self.assertEqual(
            (self.data / "workspaces" / "run-1" / "file.txt").read_text(encoding="utf-8"),
            "ws-v1",
        )
        self.assertFalse((self.data / "workspaces" / "run-2").exists())

        safety_sets = self.pre_restore_sets()
        self.assertEqual(len(safety_sets), 1)
        safety_manifest = json.loads(
            (safety_sets[0] / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(safety_manifest["kind"], "pre-restore")
        extracted = self.root / "safety-extracted"
        for entry in safety_manifest["volumes"]:
            self.archive_contents(safety_sets[0] / entry["file"], extracted)
        self.assertEqual(
            (extracted / "coordinator.sqlite3").read_text(encoding="utf-8"),
            "coordinator-v2",
        )
        self.assertTrue((extracted / "run-2" / "new.txt").is_file())

        commands = self.log_commands()
        stops = [cmd[-1] for cmd in commands if "stop" in cmd]
        starts = [cmd[-1] for cmd in commands if "start" in cmd]
        # Two quiesce cycles: the initial backup and the restore.
        self.assertEqual(
            stops, ["node-runner", "coordinator", "node-runner", "coordinator"]
        )
        self.assertEqual(
            starts,
            ["coordinator", "node-runner", "coordinator", "node-runner"],
        )
        self.assertEqual(self.read_state()["running"], ["coordinator", "node-runner"])

    def test_restore_requires_yes_and_makes_no_changes(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        source = self.backup_sets()[0]
        (self.data / "coordinator" / "coordinator.sqlite3").write_text(
            "coordinator-live", encoding="utf-8"
        )
        log_before = len(self.read_state()["log"])
        result = self.restore(source)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--yes", result.stderr)
        self.assertEqual(len(self.read_state()["log"]), log_before)
        self.assertEqual(
            (self.data / "coordinator" / "coordinator.sqlite3").read_text(encoding="utf-8"),
            "coordinator-live",
        )
        self.assertEqual(self.pre_restore_sets(), [])

    def test_restore_dry_run_validates_without_changes(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        source = self.backup_sets()[0]
        log_before = len(self.read_state()["log"])
        result = self.restore(source, "--dry-run", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("dry-run", result.stdout)
        self.assertEqual(len(self.read_state()["log"]), log_before)

    def test_restore_no_safety_backup(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        result = self.restore(
            self.backup_sets()[0],
            "--yes",
            "--no-safety-backup",
            "--safety-backup-dir",
            str(self.backups),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pre_restore_sets(), [])

    def test_restore_leave_stopped(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        result = self.restore(
            self.backup_sets()[0],
            "--yes",
            "--no-safety-backup",
            "--leave-stopped",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_state()["running"], [])

    def test_restore_refuses_tampered_archive_before_docker(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        source = self.backup_sets()[0]
        archive = source / "coordinator-data.tar.gz"
        archive.write_bytes(archive.read_bytes() + b"tamper")
        log_before = len(self.read_state()["log"])
        data_before = (self.data / "coordinator" / "coordinator.sqlite3").read_text(
            encoding="utf-8"
        )
        result = self.restore(source, "--yes", "--no-safety-backup")
        self.assertEqual(result.returncode, 1)
        self.assertIn("checksum mismatch", result.stderr)
        self.assertEqual(len(self.read_state()["log"]), log_before)
        self.assertEqual(
            (self.data / "coordinator" / "coordinator.sqlite3").read_text(encoding="utf-8"),
            data_before,
        )

    def _rewrite_entry(
        self, set_dir: Path, key: str, archive_path: Path, *, filename: str
    ) -> None:
        manifest_path = set_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in manifest["volumes"]:
            if entry["key"] == key:
                entry["file"] = filename
                entry["sha256"] = self.sha256(archive_path)
                entry["bytes"] = archive_path.stat().st_size
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def _make_tar(self, path: Path, members: dict[str, str | None]) -> None:
        with tarfile.open(path, "w:gz") as archive:
            for name, content in members.items():
                if content is None:
                    continue
                data = content.encode("utf-8")
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o644
                archive.addfile(info, io.BytesIO(data))

    def test_restore_rejects_traversal_archive_before_docker(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        source = self.backup_sets()[0]
        self._make_tar(
            source / "coordinator-data.tar.gz",
            {"./coordinator.sqlite3": "ok", "../escape.txt": "evil"},
        )
        self._rewrite_entry(
            source,
            "coordinator_data",
            source / "coordinator-data.tar.gz",
            filename="coordinator-data.tar.gz",
        )
        log_before = len(self.read_state()["log"])
        result = self.restore(source, "--yes", "--no-safety-backup")
        self.assertEqual(result.returncode, 1)
        self.assertIn("traversal", result.stderr)
        self.assertEqual(len(self.read_state()["log"]), log_before)
        self.assertFalse((self.root / "escape.txt").exists())

    def test_restore_rejects_absolute_member_and_escaping_symlink(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        source = self.backup_sets()[0]
        # Absolute path member.
        self._make_tar(source / "coordinator-data.tar.gz", {"/etc/evil": "evil"})
        self._rewrite_entry(
            source,
            "coordinator_data",
            source / "coordinator-data.tar.gz",
            filename="coordinator-data.tar.gz",
        )
        result = self.restore(source, "--yes", "--no-safety-backup")
        self.assertEqual(result.returncode, 1)
        self.assertIn("absolute", result.stderr)

        # Escaping symlink member.
        archive_path = source / "coordinator-data.tar.gz"
        with tarfile.open(archive_path, "w:gz") as archive:
            info = tarfile.TarInfo("./link")
            info.type = tarfile.SYMTYPE
            info.linkname = "../../etc/passwd"
            archive.addfile(info)
        self._rewrite_entry(
            source, "coordinator_data", archive_path, filename="coordinator-data.tar.gz"
        )
        log_before = len(self.read_state()["log"])
        result = self.restore(source, "--yes", "--no-safety-backup")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unsafe link", result.stderr)
        self.assertEqual(len(self.read_state()["log"]), log_before)

    def test_restore_rejects_unknown_volume_and_missing_manifest(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        source = self.backup_sets()[0]
        manifest_path = source / "manifest.json"
        original = manifest_path.read_text(encoding="utf-8")
        manifest = json.loads(original)
        manifest["volumes"][0]["key"] = "evil_volume"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        result = self.restore(source, "--yes", "--no-safety-backup")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown volume", result.stderr)

        manifest_path.write_text(original, encoding="utf-8")
        manifest_path.unlink()
        result = self.restore(source, "--yes", "--no-safety-backup")
        self.assertEqual(result.returncode, 1)
        self.assertIn("manifest", result.stderr)

    def test_restore_rejects_wrong_service_mapping(self) -> None:
        self.assertEqual(self.backup().returncode, 0)
        source = self.backup_sets()[0]
        manifest_path = source / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["volumes"][0]["containerPath"] = "/etc"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        result = self.restore(source, "--yes", "--no-safety-backup")
        self.assertEqual(result.returncode, 1)
        self.assertIn("containerPath", result.stderr)


if __name__ == "__main__":
    unittest.main()
