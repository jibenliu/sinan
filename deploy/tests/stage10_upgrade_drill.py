#!/usr/bin/env python3
"""Stage 10B — isolated upgrade / rollback drill (opt-in, NOT part of the default suite).

What it does (all in a throwaway temp dir + a unique throwaway Docker Compose project):

1. Builds a legacy **001–018** coordinator DB from the migration files, seeds a
   small but referentially-valid set of task/approval/run/lease/command rows,
   then opens it with the current ``SqliteStore`` to apply **019** and verifies
   data / migration / integrity.
2. Seeds the three backup volumes (``coordinator_data``, ``node_data``,
   ``node_workspaces``) in an isolated compose project, runs the real
   ``deploy/scripts/backup.py`` CLI, mutates the volumes (simulating
   post-backup writes), then exercises ``deploy/scripts/restore.py``
   (``--dry-run``, then ``--yes`` with a pre-restore safety backup) and
   verifies the volumes are restored to the pre-backup snapshot.
3. Simulates part of migration 019 already applied without a
   ``schema_migrations`` row, then re-opens with ``SqliteStore`` (U3, bounded:
   019 is idempotent ``IF NOT EXISTS`` DDL; other migrations may not be).
4. Checks U4/U5 boundaries at DB level: a CLAIMED coordinator command and a
   CLAIMED node-inbox row stay CLAIMED and are not returned by
   ``LocalNodeStore.pending_commands()`` (no automatic retry); lease and
   approval expiry timestamps/deep fields are unchanged across migration and
   restore, while wall-clock expiry is reached during the drill (no auto
   extension; no state mutation by background timers).

It must never be run against production data. It never reads or writes
``deploy/.env``, ``deploy/secrets``, real deployment volumes, or the repo DBs;
it only creates new named volumes under its own compose project and removes
them in ``finally``. Each run writes its reports to a new project directory
under ``.artifacts/compat/``.

Usage:
    python3 deploy/tests/stage10_upgrade_drill.py
    python3 deploy/tests/stage10_upgrade_drill.py --keep-temp --verbose

Requirements: Docker daemon + local images
``agentconsistency/coordinator:1.0.0-pilot`` and
``agentconsistency/node-runner:1.0.0-pilot``. The drill creates its temp dir
under ``~/.cache`` because Docker Desktop's file sharing usually excludes
``/tmp``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "services" / "coordinator" / "migrations"
COORD_IMAGE = "agentconsistency/coordinator:1.0.0-pilot"
NODE_IMAGE = "agentconsistency/node-runner:1.0.0-pilot"

sys.path.insert(0, str(ROOT))
from services.coordinator.store import SqliteStore  # noqa: E402
from node.storage.sqlite.store import LocalNodeStore  # noqa: E402


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode())


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def json_dump(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def db_connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def table_names(path: Path) -> list[str]:
    conn = db_connect(path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        return [r["name"] for r in rows]
    finally:
        conn.close()


def table_data(path: Path, tables: list[str]) -> dict:
    """Canonical, order-stable table contents (all columns, sorted rows)."""
    conn = db_connect(path)
    try:
        out: dict[str, list] = {}
        for table in tables:
            cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
            if not cols:
                continue
            order = ", ".join(f'"{c}"' for c in cols)
            rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY {order}').fetchall()
            out[table] = [dict(r) for r in rows]
        return out
    finally:
        conn.close()


def snapshot_hash(data: dict) -> str:
    blob = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256_text(blob)


def key_counts(data: dict) -> dict[str, int]:
    return {table: len(rows) for table, rows in data.items()}


def sqlite_integrity(path: Path) -> dict:
    conn = sqlite3.connect(str(path))
    try:
        integrity = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
        fk = [tuple(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        return {
            "integrity_check": integrity,
            "integrity_ok": integrity == ["ok"],
            "foreign_key_violations": len(fk),
            "journal_mode": mode,
        }
    finally:
        conn.close()


def migration_rows(path: Path) -> list[dict]:
    conn = db_connect(path)
    try:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT version, applied_at FROM schema_migrations ORDER BY version"
            )
        ]
    finally:
        conn.close()


def copy_sqlite_clean(source: Path, target: Path) -> None:
    """Copy a SQLite DB through sqlite3's backup API (single consistent file)."""
    src = sqlite3.connect(str(source))
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
        dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        dst.close()
        src.close()


def logical_tables(path: Path) -> list[str]:
    return [t for t in table_names(path) if t != "sqlite_sequence"]


VOLUME_MANIFEST_PY = r"""
import hashlib, json, os
root = "/target"
files = {}
for dirpath, dirnames, filenames in os.walk(root):
    dirnames.sort()
    for name in sorted(filenames):
        path = os.path.join(dirpath, name)
        rel = os.path.relpath(path, root)
        entry = {"size": os.path.getsize(path)}
        try:
            with open(path, "rb") as handle:
                entry["sha256"] = hashlib.sha256(handle.read()).hexdigest()
        except OSError as error:
            entry["error"] = str(error)
        files[rel] = entry
print(json.dumps({"root": root, "files": files}, sort_keys=True))
"""

READ_FILE_PY = r"""
import base64, sys
with open("/target/" + sys.argv[1], "rb") as handle:
    print(base64.b64encode(handle.read()).decode())
"""

MUTATE_COORDINATOR_PY = r"""
import json, sqlite3, time
now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
conn = sqlite3.connect("/target/coordinator.sqlite3")
conn.execute("PRAGMA foreign_keys = ON")
conn.execute(
    "INSERT INTO tasks (task_id, project_id, creator, client_task_id, goal_version, phase, rev, "
    "current_run_id, created_at, updated_at, maker_checker_required, required_approvals) "
    "VALUES ('T-POSTBACKUP-001','P9','alice','client-postbackup-001','g1','QUEUED',1,NULL,?,?,0,1)",
    (now, now),
)
conn.execute(
    "INSERT INTO goal_versions (task_id, version, parent_version, instruction_ref, allow_json, "
    "deny_json, acceptance_refs_json, source_refs_json, digest, created_at) "
    "VALUES ('T-POSTBACKUP-001','g1',NULL,'goal://postbackup/g1','[\"path:src/**\"]','[]','[\"ac01\"]','[]',?,?)",
    ("sha256:" + "0" * 64, now),
)
conn.commit()
conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
print(json.dumps({"inserted": "T-POSTBACKUP-001"}))
conn.close()
"""


class Drill:
    def __init__(self, *, keep_temp: bool = False, verbose: bool = False) -> None:
        self.keep_temp = keep_temp
        self.verbose = verbose
        self.started = utc_now()
        self.stamp = self.started.strftime("%Y%m%dT%H%M%SZ")
        self.tmp = Path.home() / ".cache" / f"sinan-stage10-drill-{self.stamp}-{os.getpid()}"
        self.project = f"s10drill{self.stamp.lower()}{os.getpid()}"
        self.evidence_dir = ROOT / ".artifacts" / "compat" / self.project
        self.compose = self.tmp / "compose.drill.yaml"
        self.seed = self.tmp / "seed"
        self.backups = self.tmp / "backups"
        self.safety = self.tmp / "safety"
        self.log_path = self.tmp / "drill.log"
        self.log_lines: list[str] = []
        self.checks: list[dict] = []
        self.result: dict = {
            "stage": "10B",
            "kind": "isolated upgrade/rollback drill",
            "startedAt": iso(self.started),
            "isolated": True,
            "productionTouched": False,
            "summary": {},
            "checks": [],
        }
        self._volumes: dict[str, str] = {}
        self._baseline_volumes: list[str] = []
        self._cleanup_done = False

    # -- logging / checks -------------------------------------------------
    def log(self, message: str) -> None:
        self.log_lines.append(message)
        if self.verbose:
            print(message, flush=True)

    def sanitize(self, text: str) -> str:
        text = text.replace(str(self.tmp), "<DRILL_TMP>")
        text = text.replace(str(Path.home()), "$HOME")
        return text

    def check(self, name: str, ok: bool, detail: object = "") -> bool:
        entry = {"name": name, "ok": bool(ok), "detail": detail}
        self.checks.append(entry)
        if ok:
            self.log(f"[PASS] {name}" + (f" — {detail}" if detail else ""))
        else:
            self.log(f"[FAIL] {name}" + (f" — {detail}" if detail else ""))
        return bool(ok)

    def require(self, name: str, condition: bool, detail: object = "") -> None:
        if not self.check(name, condition, detail):
            raise RuntimeError(f"drill check failed: {name} ({detail})")

    # -- process helpers ---------------------------------------------------
    def run(
        self,
        cmd: list[str],
        *,
        timeout: int = 300,
        check: bool = True,
        stdin_text: str | None = None,
        quiet: bool = False,
    ) -> subprocess.CompletedProcess:
        self.log("$ " + " ".join(cmd))
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            text=True,
            input=stdin_text,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        if not quiet:
            if proc.stdout.strip():
                self.log(proc.stdout.rstrip())
            if proc.stderr.strip():
                self.log("[stderr] " + proc.stderr.rstrip())
        elif proc.returncode != 0:
            if proc.stderr.strip():
                self.log("[stderr] " + proc.stderr.rstrip()[-2000:])
        if check and proc.returncode != 0:
            raise RuntimeError(
                f"command failed ({proc.returncode}): {' '.join(cmd)}\n"
                f"{proc.stderr.strip()[-3000:]}"
            )
        return proc

    def dc(self, *args: str, timeout: int = 300, check: bool = True):
        return self.run(
            ["docker", "compose", "-f", str(self.compose), "-p", self.project, *args],
            timeout=timeout,
            check=check,
        )

    def docker(
        self,
        args: list[str],
        *,
        timeout: int = 180,
        check: bool = True,
        stdin_text: str | None = None,
        quiet: bool = False,
    ):
        return self.run(
            ["docker", *args], timeout=timeout, check=check, stdin_text=stdin_text, quiet=quiet
        )

    def volume_name(self, key: str) -> str:
        if key in self._volumes:
            return self._volumes[key]
        proc = self.docker(["volume", "ls", "--format", "{{.Name}}"], check=True)
        names = [n.strip() for n in proc.stdout.splitlines() if n.strip()]
        prefix = self.project + "_"
        candidates = [n for n in names if n.startswith(prefix + key)]
        self.require(
            f"unique temp volume for {key}", len(candidates) == 1, candidates
        )
        self._volumes[key] = candidates[0]
        return candidates[0]

    def volume_manifest(self, key: str) -> dict:
        vol = self.volume_name(key)
        proc = self.docker(
            [
                "run", "--rm", "--user", "root",
                "-v", f"{vol}:/target:ro",
                COORD_IMAGE, "python3", "-c", VOLUME_MANIFEST_PY,
            ],
            timeout=120,
            quiet=True,
        )
        return json.loads(proc.stdout.strip().splitlines()[-1])["files"]

    def volume_read_bytes(self, key: str, rel: str) -> bytes:
        import base64

        vol = self.volume_name(key)
        proc = self.docker(
            [
                "run", "--rm", "--user", "root",
                "-v", f"{vol}:/target:ro",
                COORD_IMAGE, "python3", "-c", READ_FILE_PY, rel,
            ],
            timeout=120,
            quiet=True,
        )
        return base64.b64decode(proc.stdout.strip().splitlines()[-1])

    # -- build / seed ------------------------------------------------------
    def write_compose(self) -> None:
        self.compose.write_text(
            "services:\n"
            "  coordinator:\n"
            f"    image: {COORD_IMAGE}\n"
            "    volumes:\n"
            "      - coordinator_data:/var/lib/agentconsistency/coordinator\n"
            "  node-runner:\n"
            f"    image: {NODE_IMAGE}\n"
            "    volumes:\n"
            "      - node_data:/var/lib/agentconsistency/node\n"
            "      - node_workspaces:/var/lib/agentconsistency/workspaces\n"
            "volumes:\n"
            "  coordinator_data:\n"
            "  node_data:\n"
            "  node_workspaces:\n"
        )

    def build_legacy_db(self, path: Path, now: datetime) -> dict:
        """Apply 001–018 (as a legacy release would have) and seed rows."""
        conn = sqlite3.connect(str(path))
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        applied = "2026-12-20T00:00:00Z"
        for migration in sorted(MIGRATIONS.glob("*.sql")):
            version = int(migration.name.split("_", 1)[0])
            if version > 18:
                break
            conn.executescript(migration.read_text())
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (version, applied),
            )
        conn.commit()

        t0 = "2026-12-20T00:00:00Z"
        now_iso = iso(now)
        lease_expiry = iso(now + timedelta(seconds=45))
        approval_expiry = iso(now + timedelta(seconds=45))
        claimed_at = iso(now - timedelta(seconds=20))

        def digest(label: str) -> str:
            return sha256_text(label)

        # node
        conn.execute(
            "INSERT INTO nodes(node_id, project_id, harness, capability_ref, capabilities_json, "
            "device_version, last_seen, last_cursor, created_at, updated_at) "
            "VALUES ('N9','P9','codex','K1','[]','phase1-node',?,NULL,?,?)",
            (now_iso, t0, now_iso),
        )
        # goal versions (must exist before tasks because of FKs from other tables)
        for task_id, goal in (
            ("T-LEGACY-001", "g1"),
            ("T-LEGACY-002", "g1"),
            ("T-LEGACY-003", "g1"),
        ):
            conn.execute(
                "INSERT INTO goal_versions(task_id, version, parent_version, instruction_ref, "
                "allow_json, deny_json, acceptance_refs_json, source_refs_json, digest, created_at) "
                "VALUES (?,?,NULL,?,?,?,?,?,?,?)",
                (
                    task_id,
                    goal,
                    f"goal://{task_id.lower()}/{goal}",
                    '["path:src/**"]',
                    '["path:secrets/**"]',
                    '["ac01"]',
                    "[]",
                    "sha256:" + digest(f"goal:{task_id}"),
                    t0,
                ),
            )
        # tasks
        conn.execute(
            "INSERT INTO tasks(task_id, project_id, creator, client_task_id, goal_version, phase, "
            "rev, current_run_id, created_at, updated_at, scenario_pack_id, scenario_pack_version, "
            "scenario_pack_name, scenario_pack_risk_level, scenario_pack_template_digest, "
            "maker_checker_required, required_approvals) VALUES "
            "('T-LEGACY-001','P9','alice','client-legacy-001','g1','WAITING_DECISION',7,"
            "'R-LEGACY-001',?,?,'dual-approval','1','Dual approval','medium',?,1,2)",
            (t0, now_iso, "sha256:" + digest("pack:dual-approval")),
        )
        conn.execute(
            "INSERT INTO tasks(task_id, project_id, creator, client_task_id, goal_version, phase, "
            "rev, current_run_id, created_at, updated_at, maker_checker_required, required_approvals) "
            "VALUES ('T-LEGACY-002','P9','alice','client-legacy-002','g1','DONE',5,"
            "'R-LEGACY-002',?,?,1,1)",
            (t0, now_iso),
        )
        conn.execute(
            "INSERT INTO tasks(task_id, project_id, creator, client_task_id, goal_version, phase, "
            "rev, current_run_id, created_at, updated_at, maker_checker_required, required_approvals) "
            "VALUES ('T-LEGACY-003','P9','alice','client-legacy-003','g1','RUNNING',3,"
            "'R-LEGACY-003',?,?,0,1)",
            (t0, now_iso),
        )
        # runs
        for run_id, task_id, state, epoch in (
            ("R-LEGACY-001", "T-LEGACY-001", "CLOSED", 1),
            ("R-LEGACY-002", "T-LEGACY-002", "CLOSED", 1),
            ("R-LEGACY-003", "T-LEGACY-003", "ACTIVE", 1),
        ):
            conn.execute(
                "INSERT INTO runs(run_id, task_id, goal_version, plan_ref, node_id, epoch, "
                "native_ref, state, base_ref, candidate_ref, created_at, updated_at) "
                "VALUES (?,?,?,'plan-ref-1','N9',?,NULL,?,NULL,NULL,?,?)",
                (run_id, task_id, "g1", epoch, state, t0, now_iso),
            )
        # approvals: one pending CORRECTION with short TTL, one legacy DECIDED FINAL
        bound1 = "sha256:" + digest("bound:legacy:001")
        bound2 = "sha256:" + digest("bound:legacy:002")
        conn.execute(
            "INSERT INTO approvals(approval_id, task_id, run_id, kind, decision_ref, task_rev, "
            "approval_rev, state, bound_digest, bound_facts_json, choices_json, expires_at, actor, "
            "choice, created_at, updated_at, required_approvals) VALUES "
            "('A-LEGACY-PENDING','T-LEGACY-001','R-LEGACY-001','CORRECTION',NULL,7,3,'PENDING',?,?,?,"
            "?,NULL,NULL,?,?,2)",
            (
                bound1,
                json.dumps(
                    {"expiresAt": approval_expiry, "boundFacts": ["legacy-drill"]},
                    sort_keys=True,
                ),
                json.dumps(["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]),
                approval_expiry,
                t0,
                now_iso,
            ),
        )
        conn.execute(
            "INSERT INTO approvals(approval_id, task_id, run_id, kind, decision_ref, task_rev, "
            "approval_rev, state, bound_digest, bound_facts_json, choices_json, expires_at, actor, "
            "choice, created_at, updated_at, required_approvals) VALUES "
            "('A-LEGACY-DECIDED','T-LEGACY-002','R-LEGACY-002','FINAL','dec-ref-legacy-2',5,2,"
            "'DECIDED',?,?,?,?, 'carol','ACCEPT',?,?,1)",
            (
                bound2,
                json.dumps({"boundFacts": ["legacy-decided"]}, sort_keys=True),
                json.dumps(["ACCEPT", "RETURN"]),
                iso(now - timedelta(seconds=60)),
                t0,
                now_iso,
            ),
        )
        # lease for the in-flight task
        conn.execute(
            "INSERT INTO leases(task_id, run_id, epoch, holder, expires_at, last_ack, created_at, "
            "updated_at) VALUES ('T-LEGACY-003','R-LEGACY-003',1,'N9',?,?,?,?)",
            (lease_expiry, now_iso, t0, now_iso),
        )
        # commands: one APPLIED (history), one CLAIMED (in-flight, must not be auto-retried)
        conn.execute(
            "INSERT INTO commands(command_id, task_id, run_id, epoch, kind, expected_phase, "
            "target_node_id, capability_ref, harness, payload_digest, status, claimed_by, claimed_at, "
            "consumed_at, created_at, updated_at) VALUES "
            "('C-LEGACY-APPLIED-001','T-LEGACY-001','R-LEGACY-001',1,'START_RUN','QUEUED',"
            "'N9','K1','codex',?,'APPLIED','N9',?,?,?,?)",
            (
                "sha256:" + digest("cmd:applied:001"),
                claimed_at,
                now_iso,
                t0,
                now_iso,
            ),
        )
        conn.execute(
            "INSERT INTO commands(command_id, task_id, run_id, epoch, kind, expected_phase, "
            "target_node_id, capability_ref, harness, payload_digest, status, claimed_by, claimed_at, "
            "created_at, updated_at) VALUES "
            "('C-LEGACY-CLAIMED-001','T-LEGACY-003','R-LEGACY-003',1,'START_RUN','QUEUED',"
            "'N9','K1','codex',?,'CLAIMED','N9',?,?,?)",
            (
                "sha256:" + digest("cmd:claimed:001"),
                claimed_at,
                t0,
                now_iso,
            ),
        )
        # idempotency record
        conn.execute(
            "INSERT INTO idempotency_keys(scope, idempotency_key, request_digest, response_json, "
            "resource_id, created_at, updated_at) VALUES "
            "('task.create','legacy-idem-001',?,?,'T-LEGACY-001',?,?)",
            (
                "sha256:" + digest("idem:legacy:001"),
                json.dumps({"taskId": "T-LEGACY-001"}),
                t0,
                now_iso,
            ),
        )
        # outbox row (outbox_id is INTEGER PRIMARY KEY AUTOINCREMENT)
        conn.execute(
            "INSERT INTO outbox(aggregate_type, aggregate_id, event_type, payload_json, "
            "status, created_at, task_id) VALUES "
            "('task','T-LEGACY-001','ApprovalRequested',?,'PENDING',?,?)",
            (
                json.dumps({"taskId": "T-LEGACY-001", "approvalId": "A-LEGACY-PENDING"}),
                t0,
                "T-LEGACY-001",
            ),
        )
        # evidence bundle
        conn.execute(
            "INSERT INTO evidence_bundles(bundle_id, run_id, task_id, workspace_rev, goal_version, "
            "plan_ref, bundle_ref, artifact_ref, assertion_results_json, unresolved_effects_json, "
            "acceptance_eligible, digest, created_at, missing_assertions_json) VALUES "
            "('B-LEGACY-001','R-LEGACY-001','T-LEGACY-001','W1','g1','plan-ref-1',"
            "'evidence/B-LEGACY-001.json','evidence/B-LEGACY-001.artifact',?,?,1,?,?, '[]')",
            (
                json.dumps([{"assertionId": "AC01", "status": "PASS"}]),
                "[]",
                "sha256:" + digest("bundle:legacy:001"),
                t0,
            ),
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()

        return {
            "lease_expires_at": lease_expiry,
            "approval_expires_at": approval_expiry,
            "pending_approval": {
                "approval_id": "A-LEGACY-PENDING",
                "approval_rev": 3,
                "bound_digest": bound1,
                "expires_at": approval_expiry,
                "state": "PENDING",
            },
            "claimed_command_id": "C-LEGACY-CLAIMED-001",
            "seed_note": "3 tasks, 3 runs, 2 approvals (1 PENDING + 1 legacy DECIDED), 1 lease, "
            "2 commands (1 APPLIED + 1 CLAIMED), 1 node, 1 idempotency row, 1 outbox row, "
            "1 evidence bundle; synthetic fixture (not real history).",
        }

    def seed_node_store(self, path: Path, now: datetime) -> dict:
        """Create a real LocalNodeStore DB with one PENDING and one CLAIMED inbox row."""
        store = LocalNodeStore(path)
        store._conn.execute(
            "INSERT INTO node_inbox(command_id, payload_json, cursor, status, claim_json, "
            "receipt_json, created_at, updated_at) VALUES (?,?,?,?,?,NULL,?,?)",
            (
                "C-INBOX-PENDING-001",
                json.dumps({"commandId": "C-INBOX-PENDING-001", "kind": "START_RUN", "payload": {}}),
                "cursor-1",
                "PENDING",
                None,
                iso(now),
                iso(now),
            ),
        )
        store._conn.execute(
            "INSERT INTO node_inbox(command_id, payload_json, cursor, status, claim_json, "
            "receipt_json, created_at, updated_at) VALUES (?,?,?,?,?,NULL,?,?)",
            (
                "C-INBOX-CLAIMED-001",
                json.dumps({"commandId": "C-INBOX-CLAIMED-001", "kind": "START_RUN", "payload": {}}),
                "cursor-2",
                "CLAIMED",
                json.dumps({"nodeId": "N9"}),
                iso(now),
                iso(now),
            ),
        )
        store._conn.commit()
        store._conn.close()
        conn = db_connect(path)
        try:
            rows = {
                r["command_id"]: r["status"]
                for r in conn.execute("SELECT command_id, status FROM node_inbox")
            }
        finally:
            conn.close()
        return {"inbox": rows}

    # -- main phases -------------------------------------------------------
    def run_drill(self) -> None:
        self.tmp.mkdir(parents=True, mode=0o700)
        self.seed.mkdir(mode=0o700)
        self.safety.mkdir(mode=0o700)
        self.write_compose()
        self.log_path.write_text("")

        base_volumes = self.docker(
            ["volume", "ls", "--format", "{{.Name}}"], check=True
        ).stdout.splitlines()
        self._baseline_volumes = sorted(v.strip() for v in base_volumes if v.strip())
        self.result["dockerVolumesBaselineCount"] = len(self._baseline_volumes)
        self.result["dockerVolumesBaselineDigest"] = sha256_text(
            "\n".join(self._baseline_volumes)
        )
        self.result["gitHead"] = self.run(
            ["git", "rev-parse", "--short", "HEAD"], check=False
        ).stdout.strip()
        git_status = self.run(["git", "status", "--short"], check=False).stdout.splitlines()
        self.result["gitStatusCount"] = len(git_status)
        self.result["gitStatusDigest"] = sha256_text("\n".join(git_status))
        docker_version = self.docker(["version", "--format", "{{.Server.Version}}"], check=False)
        self.result["dockerServer"] = docker_version.stdout.strip()

        now = utc_now()

        # ---- Phase 1: legacy 001–018 DB -> current 019 migration -------
        self.log("== Phase 1: legacy 001–018 DB -> current SqliteStore (019) ==")
        legacy_db = self.tmp / "legacy-018.sqlite3"
        self.build_legacy_db(legacy_db, now)
        legacy_tables = logical_tables(legacy_db)
        compare_tables = [t for t in legacy_tables if t != "schema_migrations"]
        legacy_data_before = table_data(legacy_db, compare_tables)
        legacy_hash = snapshot_hash(legacy_data_before)
        legacy_versions = migration_rows(legacy_db)
        self.require(
            "legacy schema_migrations = 1..18",
            [r["version"] for r in legacy_versions] == list(range(1, 19)),
        )
        self.require(
            "legacy DB has no 019 tables",
            "sop_versions" not in legacy_tables and "plans" not in legacy_tables,
        )

        migrated_db = self.tmp / "migrated-019.sqlite3"
        shutil.copyfile(legacy_db, migrated_db)
        store = SqliteStore(str(migrated_db))
        store.close()
        clean_migrated = self.tmp / "migrated-019.clean.sqlite3"
        copy_sqlite_clean(migrated_db, clean_migrated)
        migrated_db = clean_migrated
        migrated_tables = logical_tables(migrated_db)
        migrated_versions = migration_rows(migrated_db)
        # compare only pre-existing, non-migration-bookkeeping tables
        migrated_data_after = table_data(migrated_db, compare_tables)
        migrated_hash = snapshot_hash(migrated_data_after)
        migrated_integrity = sqlite_integrity(migrated_db)
        self.result["phase1_legacy_to_019"] = {
            "legacy_db_sha256": sha256_bytes(legacy_db.read_bytes()),
            "legacy_tables": len(legacy_tables),
            "legacy_versions": [r["version"] for r in legacy_versions],
            "legacy_logical_hash": legacy_hash,
            "migrated_versions": [r["version"] for r in migrated_versions],
            "migrated_versions_continuous_1_19": [
                r["version"] for r in migrated_versions
            ]
            == list(range(1, 20)),
            "migrated_new_tables": sorted(set(migrated_tables) - set(legacy_tables)),
            "pre_existing_tables": len(compare_tables),
            "data_preserved": migrated_hash == legacy_hash,
            "data_hash_before": legacy_hash,
            "data_hash_after": migrated_hash,
            "integrity": migrated_integrity,
            "applied_at_1_18_unchanged": {
                r["version"]: r["applied_at"] for r in legacy_versions
            }
            == {r["version"]: r["applied_at"] for r in migrated_versions if r["version"] <= 18},
            "019_applied_at": next(
                r["applied_at"] for r in migrated_versions if r["version"] == 19
            ),
        }
        self.require("migration 019 applied (versions 1..19)", [
            r["version"] for r in migrated_versions
        ] == list(range(1, 20)))
        self.require("new tables plans+sop_versions created", {"plans", "sop_versions"}.issubset(set(migrated_tables)))
        self.require("pre-existing data identical after 019", migrated_hash == legacy_hash)
        self.require("integrity_check ok after 019", migrated_integrity["integrity_ok"])
        self.require(
            "foreign_key_check empty after 019",
            migrated_integrity["foreign_key_violations"] == 0,
        )

        # add current-version writes (simulating use after upgrade, before the backup)
        conn = db_connect(migrated_db)
        cur = iso(utc_now())
        conn.execute(
            "INSERT INTO tasks(task_id, project_id, creator, client_task_id, goal_version, phase, "
            "rev, current_run_id, created_at, updated_at, maker_checker_required, required_approvals) "
            "VALUES ('T-CURRENT-001','P9','alice','client-current-001','g1','QUEUED',1,NULL,?,?,0,1)",
            (cur, cur),
        )
        conn.execute(
            "INSERT INTO goal_versions(task_id, version, parent_version, instruction_ref, "
            "allow_json, deny_json, acceptance_refs_json, source_refs_json, digest, created_at) "
            "VALUES ('T-CURRENT-001','g1',NULL,'goal://current/g1','[\"path:src/**\"]','[]',"
            "'[\"ac01\"]','[]',?,?)",
            ("sha256:" + sha256_text("goal:current:001"), cur),
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
        clean_current = self.tmp / "current-019.clean.sqlite3"
        copy_sqlite_clean(migrated_db, clean_current)
        migrated_db = clean_current
        current_tables = logical_tables(migrated_db)
        current_data = table_data(migrated_db, current_tables)
        current_hash = snapshot_hash(current_data)
        current_versions = migration_rows(migrated_db)
        self.result["phase1_legacy_to_019"]["current_writes_added"] = ["T-CURRENT-001"]
        self.result["phase1_legacy_to_019"]["current_logical_hash"] = current_hash
        self.result["phase1_legacy_to_019"]["current_row_counts"] = key_counts(current_data)
        self.require(
            "current DB (post-019) has T-CURRENT-001",
            current_data["tasks"] and any(r["task_id"] == "T-CURRENT-001" for r in current_data["tasks"]),
        )

        # ---- U3: partial 019 DDL retry (bounded) -----------------------
        self.log("== U3: partial 019 DDL without schema_migrations row ==")
        partial_db = self.tmp / "u3-partial-019.sqlite3"
        shutil.copyfile(legacy_db, partial_db)
        sql_019 = (MIGRATIONS / "019_sop_plan.sql").read_text()
        cut = sql_019.index("CREATE TABLE IF NOT EXISTS plans")
        partial_ddl = sql_019[:cut]
        conn = sqlite3.connect(str(partial_db))
        conn.executescript(partial_ddl)
        conn.commit()
        conn.close()
        partial_versions = [r["version"] for r in migration_rows(partial_db)]
        partial_tables = logical_tables(partial_db)
        self.require("U3 pre-state: version 19 absent", partial_versions[-1] == 18)
        self.require(
            "U3 pre-state: sop_versions exists, plans missing",
            "sop_versions" in partial_tables and "plans" not in partial_tables,
        )
        store = SqliteStore(str(partial_db))
        store.close()
        u3_versions = [r["version"] for r in migration_rows(partial_db)]
        u3_tables = logical_tables(partial_db)
        u3_data = table_data(partial_db, [t for t in legacy_tables if t != "schema_migrations"])
        u3_integrity = sqlite_integrity(partial_db)
        self.result["u3_partial_019_retry"] = {
            "scenario": "executescript(first half of 019) without inserting schema_migrations(19), "
            "then reopen with current SqliteStore",
            "pre_versions": partial_versions,
            "pre_tables_added": sorted(set(partial_tables) - set(legacy_tables)),
            "post_versions": u3_versions,
            "post_tables_added": sorted(set(u3_tables) - set(legacy_tables)),
            "data_matches_legacy": snapshot_hash(u3_data) == legacy_hash,
            "integrity": u3_integrity,
        }
        self.require("U3 retry recovered to 1..19", u3_versions == list(range(1, 20)))
        self.require(
            "U3 retry created missing plans table and kept data",
            "plans" in u3_tables and snapshot_hash(u3_data) == legacy_hash,
        )

        # ---- seed volumes / node store ----------------------------------
        self.log("== Seed isolated volumes (temp compose project) ==")
        self.dc("up", "--no-start", timeout=300)
        for key in ("coordinator_data", "node_data", "node_workspaces"):
            self.volume_name(key)
        self.require(
            "temp project has exactly its 3 volumes",
            {
                self.volume_name("coordinator_data"),
                self.volume_name("node_data"),
                self.volume_name("node_workspaces"),
            }
            <= set(self.docker(["volume", "ls", "--format", "{{.Name}}"]).stdout.splitlines()),
        )

        # Per-volume seed roots (a volume must contain only its own content).
        c_seed = self.seed / "coordinator_data"
        n_seed = self.seed / "node_data"
        w_seed = self.seed / "node_workspaces"
        for d in (c_seed, n_seed, w_seed):
            d.mkdir(parents=True)
        # coordinator_data: current DB only
        shutil.copyfile(migrated_db, c_seed / "coordinator.sqlite3")
        # node_data: real LocalNodeStore db + marker + ephemeral codex tmp (must be excluded)
        node_store_path = n_seed / "node.sqlite3"
        self.seed_node_store(node_store_path, now)
        (n_seed / "home" / ".codex" / "tmp").mkdir(parents=True)
        (n_seed / "home" / "keep.txt").write_text("keep this file\n")
        (n_seed / "home" / ".codex" / "tmp" / "ephemeral.tmp").write_text("excluded\n")
        # node_workspaces: two small working copies
        (w_seed / "ws-legacy-001" / "src").mkdir(parents=True)
        (w_seed / "ws-legacy-001" / "README.md").write_text("legacy workspace\n")
        (w_seed / "ws-legacy-001" / "src" / "app.py").write_text("print('legacy')\n")
        (w_seed / "ws-current-001").mkdir()
        (w_seed / "ws-current-001" / "notes.md").write_text("current workspace\n")

        for key, seed_root in (
            ("coordinator_data", c_seed),
            ("node_data", n_seed),
            ("node_workspaces", w_seed),
        ):
            vol = self.volume_name(key)
            self.docker(
                [
                    "run", "--rm", "--user", "root",
                    "-v", f"{vol}:/target",
                    "-v", f"{seed_root}:/seed:ro",
                    COORD_IMAGE, "sh", "-c",
                    "cp -a /seed/. /target/ && chown -R 10001:10001 /target",
                ],
                timeout=180,
            )
        pre_manifest = {k: self.volume_manifest(k) for k in ("coordinator_data", "node_data", "node_workspaces")}
        pre_coordinator_db = self.volume_read_bytes("coordinator_data", "coordinator.sqlite3")
        pre_db_on_disk = self.tmp / "pre-backup-coordinator.sqlite3"
        pre_db_on_disk.write_bytes(pre_coordinator_db)
        pre_logical = snapshot_hash(table_data(pre_db_on_disk, logical_tables(pre_db_on_disk)))
        self.result["pre_backup"] = {
            "volume_file_counts": {k: len(v) for k, v in pre_manifest.items()},
            "coordinator_db_sha256": sha256_bytes(pre_coordinator_db),
            "coordinator_logical_hash": pre_logical,
            "node_inbox_rows": {"C-INBOX-PENDING-001": "PENDING", "C-INBOX-CLAIMED-001": "CLAIMED"},
        }
        self.require(
            "pre-backup coordinator DB matches migrated DB",
            pre_logical == current_hash,
        )
        self.require(
            "pre-backup node volume includes ephemeral codex tmp",
            "home/.codex/tmp/ephemeral.tmp" in pre_manifest["node_data"],
        )

        # ---- backup.py --dry-run (runbook §4.1) -------------------------
        self.log("== backup.py --dry-run ==")
        backup_dry = self.run(
            [
                sys.executable, "deploy/scripts/backup.py",
                "--compose-file", str(self.compose),
                "--project-name", self.project,
                "--backup-dir", str(self.backups),
                "--leave-stopped",
                "--note", "stage10 isolated upgrade drill",
                "--dry-run",
            ],
            timeout=120,
        )
        self.result["backup_dry_run"] = {
            "exit": backup_dry.returncode,
            "prints_no_write_plan": "backup dry-run (no files written, no services stopped)" in backup_dry.stdout,
            "would_stop_none_running": "(none running)" in backup_dry.stdout,
            "no_backup_files_written": not self.backups.exists(),
        }
        self.require("backup --dry-run plans without writing", self.result["backup_dry_run"]["prints_no_write_plan"])
        self.require("backup --dry-run writes no backup files", self.result["backup_dry_run"]["no_backup_files_written"])

        # ---- Phase 2: real backup.py CLI --------------------------------
        self.log("== Phase 2: backup.py CLI ==")
        backup_cmd = [
            sys.executable, "deploy/scripts/backup.py",
            "--compose-file", str(self.compose),
            "--project-name", self.project,
            "--backup-dir", str(self.backups),
            "--leave-stopped",
            "--note", "stage10 isolated upgrade drill",
        ]
        self.run(backup_cmd, timeout=300)
        backup_sets = sorted(self.backups.glob("backup-*"))
        self.require("backup set created", len(backup_sets) == 1, [str(p.name) for p in backup_sets])
        backup_dir = backup_sets[0]
        manifest = json.loads((backup_dir / "manifest.json").read_text())
        self._backup_manifest_text = (backup_dir / "manifest.json").read_text()
        shutil.copyfile(backup_dir / "manifest.json", self.tmp / "backup-manifest.json")
        self.result["backup"] = {
            "set_name": backup_dir.name,
            "schema": manifest.get("schema"),
            "kind": manifest.get("kind"),
            "note": manifest.get("note"),
            "createdAt": manifest.get("createdAt"),
            "quiescedServices": manifest.get("quiescedServices"),
            "restartedServices": manifest.get("restartedServices"),
            "leftStopped": manifest.get("leftStopped"),
            "manifest_sha256": sha256_bytes((backup_dir / "manifest.json").read_bytes()),
            "volumes": [
                {
                    "key": e.get("key"),
                    "file": e.get("file"),
                    "sha256": e.get("sha256"),
                    "bytes": e.get("bytes"),
                    "member_count": e.get("members"),
                }
                for e in manifest.get("volumes", [])
            ],
        }
        self.require("backup manifest schema = agentconsistency-backup/v1", manifest.get("schema") == "agentconsistency-backup/v1")
        self.require("backup manifest has 3 volumes", len(manifest.get("volumes", [])) == 3)
        for entry in manifest["volumes"]:
            archive = backup_dir / entry["file"]
            actual = sha256_bytes(archive.read_bytes())
            self.require(f"backup archive {entry['key']} sha256 matches manifest", actual == entry["sha256"])
            self.require(f"backup archive {entry['key']} nonempty", archive.stat().st_size > 0)
        with tarfile.open(backup_dir / "coordinator-data.tar.gz", "r:gz") as tf:
            coord_members = tf.getnames()
        with tarfile.open(backup_dir / "node-data.tar.gz", "r:gz") as tf:
            node_members = tf.getnames()
        with tarfile.open(backup_dir / "node-workspaces.tar.gz", "r:gz") as tf:
            ws_members = tf.getnames()
        self.result["backup"]["archive_members"] = {
            "coordinator_has_db": any(m.endswith("coordinator.sqlite3") for m in coord_members),
            "coordinator_has_no_node_store": not any(m.endswith("node.sqlite3") for m in coord_members),
            "node_has_store": any(m.endswith("node.sqlite3") for m in node_members),
            "node_has_keep": any(m.endswith("home/keep.txt") for m in node_members),
            "node_excludes_ephemeral_tmp": not any(".codex/tmp" in m for m in node_members),
            "workspace_has_readme": any(m.endswith("ws-legacy-001/README.md") for m in ws_members),
            "workspace_has_no_db": not any(m.endswith(".sqlite3") for m in ws_members),
        }
        self.require("backup archive includes coordinator DB", self.result["backup"]["archive_members"]["coordinator_has_db"])
        self.require("coordinator archive has no node store (volume separation)", self.result["backup"]["archive_members"]["coordinator_has_no_node_store"])
        self.require("backup archive includes node store", self.result["backup"]["archive_members"]["node_has_store"])
        self.require("backup excludes ephemeral codex tmp", self.result["backup"]["archive_members"]["node_excludes_ephemeral_tmp"])

        # ---- post-backup mutation ---------------------------------------
        self.log("== Post-backup mutations (simulate writes after backup) ==")
        coord_vol = self.volume_name("coordinator_data")
        self.docker(
            [
                "run", "--rm", "--user", "root",
                "-v", f"{coord_vol}:/target",
                COORD_IMAGE, "python3", "-c", MUTATE_COORDINATOR_PY,
            ],
            timeout=120,
        )
        ws_vol = self.volume_name("node_workspaces")
        self.docker(
            [
                "run", "--rm", "--user", "root",
                "-v", f"{ws_vol}:/target",
                COORD_IMAGE, "sh", "-c",
                "printf 'written after backup\\n' > /target/ws-legacy-001/post-backup.txt "
                "&& chown 10001:10001 /target/ws-legacy-001/post-backup.txt",
            ],
            timeout=120,
        )
        node_vol = self.volume_name("node_data")
        self.docker(
            [
                "run", "--rm", "--user", "root",
                "-v", f"{node_vol}:/target",
                COORD_IMAGE, "sh", "-c",
                "printf 'post-backup node marker\\n' > /target/post-backup.txt "
                "&& chown 10001:10001 /target/post-backup.txt",
            ],
            timeout=120,
        )
        postbackup_manifest = {k: self.volume_manifest(k) for k in ("coordinator_data", "node_data", "node_workspaces")}
        postbackup_db = self.tmp / "postbackup-coordinator.sqlite3"
        postbackup_db.write_bytes(self.volume_read_bytes("coordinator_data", "coordinator.sqlite3"))
        postbackup_tasks = [r["task_id"] for r in table_data(postbackup_db, ["tasks"])["tasks"]]
        self.result["post_backup_mutations"] = {
            "task_added": "T-POSTBACKUP-001" in postbackup_tasks,
            "workspace_file": "ws-legacy-001/post-backup.txt" in postbackup_manifest["node_workspaces"],
            "node_file": "post-backup.txt" in postbackup_manifest["node_data"],
        }
        self.require("post-backup task T-POSTBACKUP-001 exists", "T-POSTBACKUP-001" in postbackup_tasks)
        self.require("post-backup workspace file exists", "ws-legacy-001/post-backup.txt" in postbackup_manifest["node_workspaces"])
        self.require("post-backup node file exists", "post-backup.txt" in postbackup_manifest["node_data"])

        # ---- restore dry-run --------------------------------------------
        self.log("== restore.py --dry-run ==")
        restore_base = [
            sys.executable, "deploy/scripts/restore.py",
            "--from", str(backup_dir),
            "--compose-file", str(self.compose),
            "--project-name", self.project,
            "--safety-backup-dir", str(self.safety),
        ]
        dry = self.run(restore_base + ["--dry-run"], timeout=180)
        after_dry_manifest = {k: self.volume_manifest(k) for k in ("coordinator_data", "node_data", "node_workspaces")}
        self.result["restore_dry_run"] = {
            "exit": dry.returncode,
            "prints_validation_passed": "dry-run: validation passed; nothing was changed" in dry.stdout,
            "no_volume_change": after_dry_manifest == postbackup_manifest,
        }
        self.require("restore --dry-run validates", self.result["restore_dry_run"]["prints_validation_passed"])
        self.require("restore --dry-run changed nothing", after_dry_manifest == postbackup_manifest)

        # ---- restore --yes (with safety backup) -------------------------
        self.log("== restore.py --yes (with pre-restore safety backup) ==")
        restored = self.run(restore_base + ["--yes"], timeout=300)
        safety_sets = sorted(self.safety.glob("pre-restore-*"))
        self.require("pre-restore safety backup created", len(safety_sets) == 1, [p.name for p in safety_sets])
        safety_dir = safety_sets[0]
        safety_manifest = json.loads((safety_dir / "manifest.json").read_text())
        self._safety_manifest_text = (safety_dir / "manifest.json").read_text()
        shutil.copyfile(safety_dir / "manifest.json", self.tmp / "safety-backup-manifest.json")
        self.result["restore"] = {
            "exit": restored.returncode,
            "safety_set": safety_dir.name,
            "safety_kind": safety_manifest.get("kind"),
            "safety_schema": safety_manifest.get("schema"),
            "safety_volumes": [e.get("key") for e in safety_manifest.get("volumes", [])],
            "safety_manifest_sha256": sha256_bytes((safety_dir / "manifest.json").read_bytes()),
            "stdout_has_restored_volumes": all(
                f"restored {k} from " in restored.stdout
                for k in ("coordinator_data", "node_data", "node_workspaces")
            ),
            "services_note": "no services were running before restore; leaving them stopped"
            in restored.stdout,
        }
        self.require("restore --yes exited 0", restored.returncode == 0)
        self.require("restore restored all 3 volumes", self.result["restore"]["stdout_has_restored_volumes"])
        self.require("pre-restore safety manifest kind = pre-restore", safety_manifest.get("kind") == "pre-restore")
        self.require("safety backup contains 3 volumes", len(safety_manifest.get("volumes", [])) == 3)

        # ---- verify restored state --------------------------------------
        self.log("== Verify restored state ==")
        restored_manifest = {k: self.volume_manifest(k) for k in ("coordinator_data", "node_data", "node_workspaces")}
        restored_coord_bytes = self.volume_read_bytes("coordinator_data", "coordinator.sqlite3")
        restored_db_path = self.tmp / "restored-coordinator.sqlite3"
        restored_db_path.write_bytes(restored_coord_bytes)
        restored_tables = logical_tables(restored_db_path)
        restored_data = table_data(restored_db_path, restored_tables)
        restored_hash = snapshot_hash(restored_data)
        restored_integrity = sqlite_integrity(restored_db_path)
        restored_versions = migration_rows(restored_db_path)
        restored_task_ids = [r["task_id"] for r in restored_data["tasks"]]
        self.result["restored"] = {
            "coordinator_db_sha256": sha256_bytes(restored_coord_bytes),
            "db_sha256_matches_pre_backup": sha256_bytes(restored_coord_bytes)
            == self.result["pre_backup"]["coordinator_db_sha256"],
            "logical_hash": restored_hash,
            "matches_pre_backup_logical": restored_hash == pre_logical,
            "task_ids": restored_task_ids,
            "post_backup_task_gone": "T-POSTBACKUP-001" not in restored_task_ids,
            "versions": [r["version"] for r in restored_versions],
            "integrity": restored_integrity,
            "row_counts": key_counts(restored_data),
        }
        self.require("restored coordinator logical data == pre-backup", restored_hash == pre_logical)
        self.require(
            "restored coordinator DB sha256 == pre-backup DB sha256",
            self.result["restored"]["db_sha256_matches_pre_backup"],
        )
        self.require("post-backup task gone after restore", "T-POSTBACKUP-001" not in restored_task_ids)
        self.require("restored DB still has migration 019", restored_versions[-1]["version"] == 19)
        self.require("restored DB integrity ok", restored_integrity["integrity_ok"])

        # node_data: pre snapshot minus excluded ephemeral tmp
        pre_node = dict(pre_manifest["node_data"])
        pre_node.pop("home/.codex/tmp/ephemeral.tmp", None)
        node_equal = {k: v for k, v in pre_node.items()} == restored_manifest["node_data"]
        self.result["restored"]["node_data_equals_pre_except_ephemeral"] = node_equal
        self.result["restored"]["ephemeral_tmp_absent_after_restore"] = (
            "home/.codex/tmp/ephemeral.tmp" not in restored_manifest["node_data"]
        )
        self.result["restored"]["node_post_backup_file_gone"] = (
            "post-backup.txt" not in restored_manifest["node_data"]
        )
        self.require("node_data restored to pre-backup (minus ephemeral codex tmp)", node_equal)
        self.require("restored node_data excludes post-backup marker", self.result["restored"]["node_post_backup_file_gone"])

        self.result["restored"]["workspaces_equal_pre"] = (
            restored_manifest["node_workspaces"] == pre_manifest["node_workspaces"]
        )
        self.result["restored"]["workspace_post_backup_file_gone"] = (
            "ws-legacy-001/post-backup.txt" not in restored_manifest["node_workspaces"]
        )
        self.require("node_workspaces restored to pre-backup", self.result["restored"]["workspaces_equal_pre"])
        self.require("post-backup workspace file gone", self.result["restored"]["workspace_post_backup_file_gone"])

        # safety backup should hold the post-backup state
        with tarfile.open(safety_dir / "node-workspaces.tar.gz", "r:gz") as tf:
            safety_ws_members = tf.getnames()
        with tarfile.open(safety_dir / "coordinator-data.tar.gz", "r:gz") as tf:
            safety_coord_members = tf.getnames()
        self.result["restore"]["safety_contains_postbackup_workspace_file"] = any(
            m.endswith("ws-legacy-001/post-backup.txt") for m in safety_ws_members
        )
        self.result["restore"]["safety_contains_coordinator_db"] = any(
            m.endswith("coordinator.sqlite3") for m in safety_coord_members
        )
        self.require("safety backup contains post-backup workspace file", self.result["restore"]["safety_contains_postbackup_workspace_file"])

        # ---- U4: CLAIMED command / node inbox not auto-retried ----------
        self.log("== U4: CLAIMED command / node inbox boundary (DB-level) ==")
        restored_node_bytes = self.volume_read_bytes("node_data", "node.sqlite3")
        restored_node_db = self.tmp / "restored-node.sqlite3"
        restored_node_db.write_bytes(restored_node_bytes)
        node_store = LocalNodeStore(str(restored_node_db))
        pending = node_store.pending_commands()
        node_store._conn.close()
        conn = db_connect(restored_node_db)
        try:
            inbox = {
                r["command_id"]: r["status"]
                for r in conn.execute("SELECT command_id, status FROM node_inbox ORDER BY command_id")
            }
        finally:
            conn.close()
        coord_conn = db_connect(restored_db_path)
        try:
            coord_cmd_status = {
                r["command_id"]: r["status"]
                for r in coord_conn.execute("SELECT command_id, status FROM commands ORDER BY command_id")
            }
            run_count = coord_conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
            task_count = coord_conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            new_runs = coord_conn.execute(
                "SELECT COUNT(*) FROM runs WHERE run_id NOT IN ('R-LEGACY-001','R-LEGACY-002','R-LEGACY-003')"
            ).fetchone()[0]
        finally:
            coord_conn.close()
        self.result["u4_claimed_boundary"] = {
            "scope": "DB-level simulation only — no real in-flight model turn / no docker stop of a live runner",
            "node_inbox_statuses": inbox,
            "pending_commands_returned": [c["commandId"] for c in pending],
            "claimed_node_command_not_pending": "C-INBOX-CLAIMED-001" not in [c["commandId"] for c in pending],
            "pending_node_command_returned": "C-INBOX-PENDING-001" in [c["commandId"] for c in pending],
            "coordinator_command_statuses": coord_cmd_status,
            "claimed_coordinator_command_stays_claimed": coord_cmd_status.get("C-LEGACY-CLAIMED-001") == "CLAIMED",
            "task_count": task_count,
            "run_count": run_count,
            "new_runs_created": new_runs,
            "code_refs": [
                "node/storage/sqlite/store.py:182-193 pending_commands() selects status='PENDING' only",
                "node/storage/sqlite/store.py:202-218 mark_claimed() only moves PENDING -> CLAIMED",
                "services/coordinator/service.py claim_command()/claim path — 35 §3",
                "no automatic retry/escalation; operator action required (35 §3)",
            ],
        }
        self.require("U4 claimed node command not returned by pending_commands()", self.result["u4_claimed_boundary"]["claimed_node_command_not_pending"])
        self.require("U4 pending node command still returned", self.result["u4_claimed_boundary"]["pending_node_command_returned"])
        self.require("U4 coordinator CLAIMED command stays CLAIMED", self.result["u4_claimed_boundary"]["claimed_coordinator_command_stays_claimed"])
        self.require("U4 no new run created", new_runs == 0)

        # ---- U5: lease / approval expiry across migration+backup+restore --
        self.log("== U5: lease / approval expiry boundary ==")
        approvals = {r["approval_id"]: r for r in restored_data["approvals"]}
        leases = {r["task_id"]: r for r in restored_data["leases"]}
        lease = leases["T-LEGACY-003"]
        approval = approvals["A-LEGACY-PENDING"]
        legacy_pending = legacy_data_before["approvals"]
        legacy_pending_row = next(r for r in legacy_pending if r["approval_id"] == "A-LEGACY-PENDING")
        legacy_lease_row = legacy_data_before["leases"][0]
        checkout_now = utc_now()
        lease_expiry = parse_iso(lease["expires_at"])
        approval_expiry = parse_iso(approval["expires_at"])
        if checkout_now < lease_expiry or checkout_now < approval_expiry:
            wait_until = max(lease_expiry, approval_expiry) + timedelta(seconds=2)
            delay = (wait_until - checkout_now).total_seconds()
            self.log(f"waiting {delay:.0f}s so the fixture lease/approval TTL is reached during downtime")
            time.sleep(max(0.0, min(delay, 60.0)))
            checkout_now = utc_now()
        self.result["u5_expiry_boundary"] = {
            "scope": "DB-level + code-reading boundary; shortened 45s fixture TTLs; no long real "
            "coordinator downtime and no live node heartbeat was exercised",
            "lease_task": "T-LEGACY-003",
            "lease_expires_at": lease["expires_at"],
            "lease_expires_at_unchanged_from_legacy": lease["expires_at"] == legacy_lease_row["expires_at"],
            "lease_holder_epoch_unchanged": (lease["holder"], lease["epoch"]) == ("N9", 1),
            "lease_wall_clock_expired": checkout_now >= lease_expiry,
            "lease_state_persisted_rows": len(leases),
            "approval_id": "A-LEGACY-PENDING",
            "approval_expires_at": approval["expires_at"],
            "approval_expires_at_unchanged_from_legacy": approval["expires_at"] == legacy_pending_row["expires_at"],
            "approval_rev_unchanged": approval["approval_rev"] == legacy_pending_row["approval_rev"] == 3,
            "bound_digest_unchanged": approval["bound_digest"] == legacy_pending_row["bound_digest"],
            "approval_state_still_pending": approval["state"] == "PENDING",
            "approval_wall_clock_expired": checkout_now >= approval_expiry,
            "checked_at": iso(checkout_now),
            "no_auto_extension": (
                lease["expires_at"] == legacy_lease_row["expires_at"]
                and approval["expires_at"] == legacy_pending_row["expires_at"]
            ),
            "code_refs": [
                "services/coordinator/service.py:68 LEASE_SECONDS = 45",
                "services/coordinator/service.py:3284 heartbeat extends lease only when heartbeat is processed",
                "services/coordinator/service.py:10808-10809 lease expiry -> LEASE_INVALID on claim",
                "services/coordinator/service.py:5696 approval expiry -> Expired('approval has expired') on decision",
                "no background timer mutates leases/approvals during coordinator downtime",
            ],
        }
        self.require("U5 lease expires_at unchanged across legacy→019→backup→restore", self.result["u5_expiry_boundary"]["lease_expires_at_unchanged_from_legacy"])
        self.require("U5 approval rev/bound_digest/expires_at unchanged", self.result["u5_expiry_boundary"]["approval_rev_unchanged"] and self.result["u5_expiry_boundary"]["bound_digest_unchanged"] and self.result["u5_expiry_boundary"]["approval_expires_at_unchanged_from_legacy"])
        self.require("U5 lease wall-clock expiry reached during downtime", self.result["u5_expiry_boundary"]["lease_wall_clock_expired"])
        self.require("U5 approval wall-clock expiry reached during downtime", self.result["u5_expiry_boundary"]["approval_wall_clock_expired"])
        self.require("U5 approval state remains PENDING (no auto-cancel/expire mutation)", self.result["u5_expiry_boundary"]["approval_state_still_pending"])

        # ---- post-restore: reopen restored DB (idempotent, no-op migration) --
        reopen_path = self.tmp / "reopen-restored.sqlite3"
        shutil.copyfile(restored_db_path, reopen_path)
        store = SqliteStore(str(reopen_path))
        store.close()
        reopen_clean = self.tmp / "reopen-restored.clean.sqlite3"
        copy_sqlite_clean(reopen_path, reopen_clean)
        reopen_versions = [r["version"] for r in migration_rows(reopen_clean)]
        reopen_data = table_data(reopen_clean, logical_tables(reopen_clean))
        self.result["restored"]["reopen_noop"] = {
            "versions": reopen_versions,
            "data_unchanged": snapshot_hash(reopen_data) == restored_hash,
        }
        self.require(
            "reopening restored DB is a migration no-op",
            reopen_versions == list(range(1, 20))
            and self.result["restored"]["reopen_noop"]["data_unchanged"],
        )

        # ---- cleanup: remove the temp compose project + volumes ---------
        self.log("== Cleanup (temp compose project + volumes) ==")
        self.cleanup()
        self.require(
            "docker volume list restored to pre-drill baseline after cleanup",
            self.result.get("cleanup", {}).get("volume_list_restored") is True,
            self.result.get("cleanup"),
        )
        self.require(
            "no temp volumes remain",
            not self.result.get("cleanup", {}).get("temp_volumes_remaining"),
            self.result.get("cleanup", {}).get("temp_volumes_remaining"),
        )

    def cleanup(self) -> None:
        if self._cleanup_done:
            return
        self._cleanup_done = True
        try:
            if self.compose.is_file():
                self.run(
                    ["docker", "compose", "-f", str(self.compose), "-p", self.project,
                     "down", "-v", "--remove-orphans"],
                    check=False, timeout=180,
                )
        except Exception as error:  # pragma: no cover - best-effort cleanup
            self.log(f"cleanup warning: {error}")
        try:
            after = self.docker(["volume", "ls", "--format", "{{.Name}}"], check=False).stdout.splitlines()
            after = sorted(v.strip() for v in after if v.strip())
            if self._baseline_volumes:
                created = [v for v in set(self._volumes.values()) if v in after]
                self.result["cleanup"] = {
                    "volumes_before": len(self._baseline_volumes),
                    "volumes_after": len(after),
                    "volume_list_restored": after == self._baseline_volumes,
                    "temp_volumes_remaining": created,
                }
            elif self.keep_temp:
                self.log("keep-temp: leaving compose project/volumes for inspection")
        except Exception:
            pass
        if not self.keep_temp:
            try:
                shutil.rmtree(self.tmp)
            except OSError:
                pass

    def write_evidence(self) -> None:
        self.result["summary"] = {
            "checks_total": len(self.checks),
            "checks_passed": sum(1 for c in self.checks if c["ok"]),
            "checks_failed": sum(1 for c in self.checks if not c["ok"]),
            "all_passed": all(c["ok"] for c in self.checks),
            "durationSeconds": round((utc_now() - self.started).total_seconds(), 1),
        }
        self.result["checks"] = self.checks
        self.result["finishedAt"] = iso(utc_now())
        sanitized_json = json.loads(self.sanitize(json.dumps(self.result, ensure_ascii=False)))
        json_dump(self.evidence_dir / "upgrade-drill.json", sanitized_json)
        log_text = self.sanitize("\n".join(self.log_lines)) + "\n"
        (self.evidence_dir / "upgrade-drill.log").write_text(log_text)
        memory_manifests = {
            "backup-manifest.json": getattr(self, "_backup_manifest_text", None),
            "safety-backup-manifest.json": getattr(self, "_safety_manifest_text", None),
        }
        for name, text in memory_manifests.items():
            if text is not None:
                (self.evidence_dir / name).write_text(self.sanitize(text))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-temp", action="store_true", help="keep the temp dir for inspection")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    drill = Drill(keep_temp=args.keep_temp, verbose=args.verbose)
    drill.evidence_dir.mkdir(mode=0o700, parents=True)
    try:
        drill.run_drill()
        status = 0
    except Exception as error:
        print(f"drill error: {error}", file=sys.stderr)
        drill.log(f"[ERROR] {error}")
        status = 1
    finally:
        try:
            drill.cleanup()
        finally:
            try:
                drill.write_evidence()
            except Exception as error:  # pragma: no cover
                print(f"evidence write error: {error}", file=sys.stderr)
    if status == 0:
        print(
            f"Stage 10B drill PASS: {sum(1 for c in drill.checks if c['ok'])}/"
            f"{len(drill.checks)} checks"
        )
    else:
        print(f"Stage 10B drill FAIL: {sum(1 for c in drill.checks if c['ok'])}/{len(drill.checks)} checks")
    print(f"  evidence: {drill.evidence_dir.relative_to(ROOT)}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
