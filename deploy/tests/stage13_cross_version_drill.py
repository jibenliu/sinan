#!/usr/bin/env python3
"""Stage 13B — real cross-schema maintenance-window drill (opt-in; not in default suite).

Uses a real **old coordinator image built from old commit `f82662a`**
(8 migrations; legacy tree without deploy/) and the current `agentconsistency`
coordinator image (19 migrations), on an isolated temp compose project/volumes:

  old image starts on temp volume (schema 1..8) → real old HTTP API creates a task
  → `backup.py --leave-stopped` (old state) → swap compose image to current
  coordinator → startup migration 001..008 → 001..019 → health / API read /
  data hash + integrity → old-image-on-019-DB compatibility probe → switch back
  to old image → `restore.py --yes --leave-stopped` old backup → old image
  starts → old state/API restored → cleanup.

Old source is obtained with `git archive f82662a` into a temp dir (no worktree
switch/reset; no commit). The old image is a temp tag only and is removed at the
end. No production volumes/.env/secrets involved.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OLD_COMMIT = "f82662a"
OLD_TAG = "agentconsistency/coordinator:stage13-old-f82662a"
CURRENT_IMAGE = "agentconsistency/coordinator:1.0.0-pilot"
NODE_IMAGE = "agentconsistency/node-runner:1.0.0-pilot"
OLD_BASE_IMAGE = "public.ecr.aws/docker/library/python:3.12-slim"
MIGRATIONS = ROOT / "services" / "coordinator" / "migrations"

OLD_ENTRYPOINT = '''#!/usr/bin/env python3
"""Temp Stage 13B entrypoint for the old f82662a coordinator image (not repo code)."""
import os, sys
sys.path.insert(0, "/app")
from services.coordinator.api import CoordinatorApp, SqliteStore, TaskService, create_server

db_path = os.environ.get("AC_COORDINATOR_DB", "/var/lib/agentconsistency/coordinator/coordinator.sqlite3")
store = SqliteStore(db_path)
service = TaskService(store, enforce_device_scope=False, enforce_pairing_identity=False)
app = CoordinatorApp(service, actor_resolver=None)
server = create_server(app, host="0.0.0.0", port=8080)
print("old coordinator listening on 0.0.0.0:8080 (dev X-Actor; f82662a source)", flush=True)
try:
    server.serve_forever()
finally:
    server.server_close()
    store.close()
'''

OLD_DOCKERFILE = '''FROM public.ecr.aws/docker/library/python:3.12-slim
RUN groupadd --gid 10001 ac && useradd --uid 10001 --gid ac --home-dir /home/ac --create-home --shell /usr/sbin/nologin ac \\
 && mkdir -p /var/lib/agentconsistency/coordinator && chown -R ac:ac /var/lib/agentconsistency
WORKDIR /app
COPY old-src/services /app/services
COPY old-src/node /app/node
COPY old-src/old_entrypoint.py /app/old_entrypoint.py
USER ac
ENV AC_COORDINATOR_DB=/var/lib/agentconsistency/coordinator/coordinator.sqlite3
EXPOSE 8080
HEALTHCHECK --interval=5s --timeout=3s --start-period=5s --retries=10 \\
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/v1/health', timeout=2).status == 200 else 1)"]
CMD ["python", "/app/old_entrypoint.py"]
'''

COMPOSE = '''services:
  coordinator:
    image: ${STAGE13_COORD_IMAGE}
    environment:
      AC_COORDINATOR_DB: /var/lib/agentconsistency/coordinator/coordinator.sqlite3
      AC_IDENTITY_MODE: dev
      AC_ENFORCE_DEVICE_SCOPE: "0"
      AC_ENFORCE_PAIRING_IDENTITY: "0"
      AC_NODE_AUTH_MODE: shared
      AC_NODE_TOKEN: ""
      AC_LOG_LEVEL: INFO
    ports:
      - "127.0.0.1:${STAGE13_HTTP_PORT}:8080"
    volumes:
      - coordinator_data:/var/lib/agentconsistency/coordinator
  node-runner:
    image: agentconsistency/node-runner:1.0.0-pilot
    volumes:
      - node_data:/var/lib/agentconsistency/node
      - node_workspaces:/var/lib/agentconsistency/workspaces
volumes:
  coordinator_data:
  node_data:
  node_workspaces:
'''

DB_SNAPSHOT_PY = r'''
import json, sqlite3, sys, time
conn = sqlite3.connect("/var/lib/agentconsistency/coordinator/coordinator.sqlite3")
conn.row_factory = sqlite3.Row
out = {}
for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
    if table == "sqlite_sequence":
        continue
    cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
    order = ", ".join('"' + c + '"' for c in cols)
    rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY {order}').fetchall()
    out[table] = [dict(r) for r in rows]
print(json.dumps(out, sort_keys=True, default=str, separators=(",", ":")))
'''


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(moment: datetime | None = None) -> str:
    return (moment or utc_now()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def snapshot_hash(data: dict) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def sha_file(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Drill:
    def __init__(self, *, keep: bool = False, verbose: bool = False) -> None:
        self.keep = keep
        self.verbose = verbose
        self.started = utc_now()
        self.stamp = self.started.strftime("%Y%m%dT%H%M%SZ")
        self.base = Path.home() / ".cache" / f"sinan-stage13-crossver-{self.stamp}-{os.getpid()}"
        self.project = f"s13cross{self.stamp.lower()}{os.getpid()}"
        self.evidence_dir = ROOT / ".artifacts" / "compat" / self.project
        self.compose = self.base / "compose.cross.yaml"
        self.env_file = self.base / "drill.env"
        self.backups = self.base / "backups"
        self.safety = self.base / "safety"
        self.port = 0
        self.log_lines: list[str] = []
        self.checks: list[dict] = []
        self.result: dict = {
            "stage": "13B", "kind": "real cross-schema maintenance-window drill",
            "startedAt": iso(self.started), "oldCommit": OLD_COMMIT,
            "isolated": True, "productionTouched": False,
            "checks": [], "summary": {},
        }
        self._cleanup_done = False
        self._old_image_id = ""
        self._current_image_id = ""
        self._old_volume = ""
        self._old_container = ""

    def log(self, message: str) -> None:
        self.log_lines.append(message)
        if self.verbose:
            print(message, flush=True)

    def sanitize(self, text: str) -> str:
        return text.replace(str(self.base), "<DRILL_TMP>").replace(str(Path.home()), "$HOME")

    def check(self, name: str, ok: bool, detail: object = "") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        self.log(("[PASS] " if ok else "[FAIL] ") + name + (f" — {detail}" if detail else ""))
        return bool(ok)

    def require(self, name: str, ok: bool, detail: object = "") -> None:
        if not self.check(name, ok, detail):
            raise RuntimeError(f"check failed: {name} ({detail})")

    def run(self, cmd: list[str], *, timeout: int = 300, check: bool = True,
            stdin_text: str | None = None, quiet: bool = False) -> subprocess.CompletedProcess:
        self.log("$ " + " ".join(cmd))
        proc = subprocess.run(cmd, cwd=str(ROOT), text=True, input=stdin_text,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
        if not quiet:
            if proc.stdout.strip():
                self.log(proc.stdout.rstrip()[:5000])
            if proc.stderr.strip():
                self.log("[stderr] " + proc.stderr.rstrip()[:2000])
        elif proc.returncode != 0 and proc.stderr.strip():
            self.log("[stderr] " + proc.stderr.rstrip()[-2000:])
        if check and proc.returncode != 0:
            raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr.strip()[-3000:]}")
        return proc

    def dc(self, *args: str, timeout: int = 300, check: bool = True, quiet: bool = False,
           stdin_text: str | None = None):
        return self.run(["docker", "compose", "-p", self.project, "--env-file", str(self.env_file),
                         "-f", str(self.compose), *args], timeout=timeout, check=check,
                        quiet=quiet, stdin_text=stdin_text)

    def docker(self, args: list[str], *, timeout: int = 180, check: bool = True, quiet: bool = False):
        return self.run(["docker", *args], timeout=timeout, check=check, quiet=quiet)

    def pick_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    def write_env(self, image: str) -> None:
        self.env_file.write_text(f"STAGE13_COORD_IMAGE={image}\nSTAGE13_HTTP_PORT={self.port}\n")

    def health(self, port: int | None = None, timeout: int = 90) -> tuple[int, str, float]:
        port = self.port if port is None else port
        started = time.monotonic()
        deadline = started + timeout
        code, body = 0, ""
        while time.monotonic() < deadline:
            proc = subprocess.run(
                ["curl", "-s", "-m", "3", "-o", "-", "-w", "\n__STATUS__%{http_code}",
                 f"http://127.0.0.1:{port}/v1/health"],
                text=True, capture_output=True, timeout=10, check=False,
            )
            body, _, status = proc.stdout.rpartition("\n__STATUS__")
            code = int(status.strip()) if status.strip().isdigit() else 0
            if code == 200:
                return code, body.strip(), round(time.monotonic() - started, 1)
            time.sleep(0.5)
        return code, body.strip(), round(time.monotonic() - started, 1)

    def http(self, method: str, path: str, *, payload: object = None, headers: dict | None = None,
             port: int | None = None) -> tuple[int, str]:
        port = self.port if port is None else port
        cmd = ["curl", "-s", "-m", "20", "-X", method, "-H", "X-Actor: alice",
               "-w", "\n__STATUS__%{http_code}"]
        if payload is not None:
            cmd += ["-H", "Content-Type: application/json", "--data-binary", json.dumps(payload)]
        for k, v in (headers or {}).items():
            cmd += ["-H", f"{k}: {v}"]
        cmd.append(f"http://127.0.0.1:{port}{path}")
        proc = self.run(cmd, timeout=40, check=False, quiet=True)
        body, _, status = proc.stdout.rpartition("\n__STATUS__")
        return (int(status.strip()) if status.strip().isdigit() else 0), body

    def snapshot_db(self) -> dict:
        out = self.dc("exec", "-T", "coordinator", "python3", "-",
                      timeout=120, quiet=True, stdin_text=DB_SNAPSHOT_PY).stdout
        return json.loads(out)

    def compose_resources(self) -> dict:
        label = f"label=com.docker.compose.project={self.project}"

        def ids(args: list[str]) -> list[str]:
            return [x.strip() for x in self.docker([*args, "--filter", label], check=False, quiet=True).stdout.splitlines() if x.strip()]

        return {"containers": ids(["ps", "-a", "-q"]), "volumes": ids(["volume", "ls", "-q"]),
                "networks": ids(["network", "ls", "-q"])}

    def write_json(self, name: str, data: object) -> None:
        (self.evidence_dir / name).write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")

    # ---- stages ----------------------------------------------------------
    def prepare(self) -> None:
        self.base.mkdir(parents=True, mode=0o700)
        self.backups.mkdir(mode=0o700)
        self.safety.mkdir(mode=0o700)
        self.port = self.pick_port()
        self.compose.write_text(COMPOSE)
        self.result["environment"] = {
            "composeProject": self.project, "httpPort": self.port,
            "host": "127.0.0.1 (direct HTTP; no Caddy/auth-stub)", "oldCommit": OLD_COMMIT,
            "oldImage": OLD_TAG, "currentImage": CURRENT_IMAGE, "nodeImage": NODE_IMAGE,
            "oldBaseImage": OLD_BASE_IMAGE,
            "note": "old coordinator source from git archive f82662a (legacy tree, 8 migrations); "
                    "temp Dockerfile/entrypoint added outside repo; dev X-Actor identity; no secrets",
        }
        self.result["gitHead"] = self.run(["git", "rev-parse", "--short", "HEAD"], quiet=True).stdout.strip()
        self.result["gitStatusCount"] = len(self.run(["git", "status", "--short"], quiet=True).stdout.splitlines())
        self.result["dockerServer"] = self.docker(["version", "--format", "{{.Server.Version}}"], quiet=True).stdout.strip()
        self.result["oldCommitFull"] = self.run(["git", "rev-parse", OLD_COMMIT], quiet=True).stdout.strip()
        self._current_image_id = self.docker(["image", "inspect", "--format", "{{.Id}}", CURRENT_IMAGE], quiet=True).stdout.strip()
        self.result["currentImageId"] = self._current_image_id

    def build_old_image(self) -> None:
        self.log(f"== git archive {OLD_COMMIT} -> temp source (no worktree switch) ==")
        old_src = self.base / "old-src"
        old_src.mkdir()
        archive = self.base / "old-src.tar"
        self.run(["git", "archive", OLD_COMMIT, "-o", str(archive)], quiet=True)
        self.run(["tar", "-xf", str(archive), "-C", str(old_src)], quiet=True)
        archive.unlink()
        (self.base / "old-src" / "old_entrypoint.py").write_text(OLD_ENTRYPOINT)
        self.run(["git", "show", f"{OLD_COMMIT}:services/coordinator/api.py"], quiet=True, check=False)
        old_migrations = sorted(p.name for p in (old_src / "services" / "coordinator" / "migrations").glob("*.sql"))
        current_migrations = sorted(p.name for p in MIGRATIONS.glob("*.sql"))
        self.result["migrations"] = {
            "oldCount": len(old_migrations), "old": old_migrations,
            "currentCount": len(current_migrations), "current": current_migrations,
            "added": sorted(set(current_migrations) - set(old_migrations)),
            "oldSchemaVersions": [int(n.split("_", 1)[0]) for n in old_migrations],
            "currentSchemaVersions": [int(n.split("_", 1)[0]) for n in current_migrations],
        }
        self.require("old commit has 8 migrations", len(old_migrations) == 8, old_migrations)
        self.require("added migrations are 009–019", [int(n.split("_", 1)[0]) for n in sorted(set(current_migrations) - set(old_migrations))] == list(range(9, 20)))
        (self.base / "Dockerfile.old-coordinator").write_text(OLD_DOCKERFILE)
        self.run(["cp", str(old_src / "old_entrypoint.py"), str(self.base / "old-entrypoint.py")], quiet=True, check=False)
        self.log("== build true old coordinator image from f82662a source ==")
        t_b = time.monotonic()
        build = self.run(["docker", "build", "--pull=false", "-f", str(self.base / "Dockerfile.old-coordinator"),
                          "-t", OLD_TAG, str(self.base)], timeout=600, quiet=True)
        self.result["oldImageBuild"] = {
            "seconds": round(time.monotonic() - t_b, 1), "ok": build.returncode == 0,
            "dockerfileSha256": sha_file(self.base / "Dockerfile.old-coordinator"),
            "entrypointSha256": sha_file(self.base / "old-src" / "old_entrypoint.py"),
            "oldSourceArchiveCommit": OLD_COMMIT,
        }
        (self.base / "old-build.log").write_text(self.sanitize(build.stderr[-12000:]))
        self.require("old coordinator image built", build.returncode == 0)
        shutil.copyfile(self.base / "Dockerfile.old-coordinator", self.evidence_dir / "cross-version-old.Dockerfile")
        shutil.copyfile(self.base / "old-src" / "old_entrypoint.py", self.evidence_dir / "cross-version-old-entrypoint.py")
        shutil.copyfile(self.base / "old-build.log", self.evidence_dir / "cross-version-old-build.log")
        self._old_image_id = self.docker(["image", "inspect", "--format", "{{.Id}}", OLD_TAG], quiet=True).stdout.strip()
        self.result["oldImageId"] = self._old_image_id
        self.result["oldImageInspect"] = json.loads(self.docker(["image", "inspect", OLD_TAG], quiet=True).stdout)[0].get("Id")
        self.require("old image ID differs from current image ID", self._old_image_id != self._current_image_id,
                     (self._old_image_id[:20], self._current_image_id[:20]))

    def stage_old_api(self) -> None:
        self.log("== start old coordinator (f82662a image), schema 1..8 ==")
        self.write_env(OLD_TAG)
        self.dc("up", "--no-start", timeout=180, quiet=True)
        t0 = time.monotonic()
        self.dc("up", "-d", "coordinator", timeout=120, quiet=True)
        code, body, elapsed = self.health(timeout=90)
        self.result["oldStart"] = {"healthHttp": code, "healthBody": body, "seconds": elapsed,
                                   "totalSeconds": round(time.monotonic() - t0, 1)}
        self.require("old coordinator /v1/health 200", code == 200, (code, body))
        snap_before = self.snapshot_db()
        self.result["oldDbBeforeSeed"] = {
            "versions": [r["version"] for r in snap_before.get("schema_migrations", [])],
            "tables": sorted(snap_before),
            "logicalHash": snapshot_hash(snap_before),
        }
        self.require("old DB schema is 1..8", [r["version"] for r in snap_before.get("schema_migrations", [])] == list(range(1, 9)))
        # real old API task creation (old golden payload)
        golden = json.loads((self.base / "old-src" / "contracts" / "goldens" / "t42" / "messages" / "p2-task-create.request.json").read_text())
        nonce = int(time.time())
        golden["clientTaskId"] = f"stage13-crossver-old-{nonce}"
        code, body = self.http("POST", "/v1/tasks", payload=golden,
                               headers={"Idempotency-Key": f"stage13-old-create-{nonce}"})
        self.result["oldApiCreate"] = {"http": code, "body": body[:800]}
        self.require("old API create task -> 201", code == 201, (code, body[:300]))
        created = json.loads(body)
        old_task_id = created.get("taskId")
        old_command_id = created.get("commandId")
        self.result["oldTaskId"] = old_task_id
        self.result["oldStartupCommandId"] = old_command_id
        self.require("old API returned taskId + commandId", bool(old_task_id and old_command_id), created)
        code, body = self.http("GET", f"/v1/tasks/{old_task_id}")
        self.result["oldApiReadTask"] = {"http": code, "phase": (json.loads(body).get("phase") if code == 200 else None)}
        self.require("old API read task -> 200", code == 200, code)
        snap_old = self.snapshot_db()
        old_tables = sorted(snap_old)
        old_data = {t: snap_old[t] for t in old_tables if t != "schema_migrations"}
        self.result["oldState"] = {
            "versions": [r["version"] for r in snap_old.get("schema_migrations", [])],
            "tables": old_tables,
            "logicalHash": snapshot_hash(old_data),
            "rowCounts": {t: len(snap_old.get(t, [])) for t in ("tasks", "goal_versions", "commands", "outbox", "idempotency_keys", "approvals", "leases", "runs")},
            "taskId": old_task_id, "commandId": old_command_id,
            "taskPhase": (json.loads(body).get("phase") if code == 200 else None),
        }
        self._old_data_hash = self.result["oldState"]["logicalHash"]
        self._old_tables = old_tables
        self._old_task_id = old_task_id
        self._old_snapshot = snap_old

    def backup_old_state(self) -> None:
        self.log("== backup.py --leave-stopped (old state) ==")
        cmd = [sys.executable, "deploy/scripts/backup.py",
               "--compose-file", str(self.compose), "--env-file", str(self.env_file),
               "--project-name", self.project, "--backup-dir", str(self.backups),
               "--leave-stopped", "--note", "stage13 old f82662a state pre-upgrade"]
        t0 = time.monotonic()
        self.run(cmd, timeout=300, quiet=True)
        sets = sorted(self.backups.glob("backup-*"))
        self.require("old-state backup set created", len(sets) == 1, [p.name for p in sets])
        bdir = sets[0]
        manifest = json.loads((bdir / "manifest.json").read_text())
        self._manifest_text = (bdir / "manifest.json").read_text()
        self.result["backupOld"] = {
            "set": bdir.name, "createdAt": manifest.get("createdAt"),
            "seconds": round(time.monotonic() - t0, 1),
            "quiescedServices": manifest.get("quiescedServices"),
            "leftStopped": manifest.get("leftStopped"),
            "manifestSha256": sha_file(bdir / "manifest.json"),
            "volumes": [{"key": e["key"], "file": e["file"], "sha256": e["sha256"], "bytes": e["bytes"]} for e in manifest.get("volumes", [])],
        }
        self.require("backup quiesced coordinator (real stop)", manifest.get("quiescedServices") == ["coordinator"], manifest.get("quiescedServices"))
        self.require("backup left stopped", manifest.get("leftStopped") is True)
        for e in manifest["volumes"]:
            self.require(f"archive sha matches manifest: {e['key']}", sha_file(bdir / e["file"]) == e["sha256"])
        # coordinator should now be stopped
        ids = self.docker(["ps", "-q", "--filter", f"label=com.docker.compose.project={self.project}",
                           "--filter", "label=com.docker.compose.service=coordinator"], check=False, quiet=True).stdout.split()
        self.result["backupOld"]["coordinatorRunningAfter"] = bool(ids)
        self.require("coordinator stopped after backup", not ids)
        self._backup_dir = bdir

    def upgrade_current(self) -> None:
        self.log("== switch compose image to CURRENT coordinator; startup migration 008 -> 019 ==")
        self.write_env(CURRENT_IMAGE)
        t0 = time.monotonic()
        self.dc("up", "-d", "coordinator", timeout=180, quiet=True)
        code, body, elapsed = self.health(timeout=90)
        self.result["upgrade"] = {"healthHttp": code, "healthBody": body, "seconds": elapsed,
                                  "totalSeconds": round(time.monotonic() - t0, 1)}
        self.require("current coordinator /v1/health 200", code == 200, (code, body))
        snap = self.snapshot_db()
        versions = [r["version"] for r in snap.get("schema_migrations", [])]
        tables = sorted(snap)
        old_compare = [t for t in self._old_tables if t != "schema_migrations"]
        new_tables = sorted(set(tables) - set(self._old_tables))
        # Old rows gain new columns from 009–018 (e.g. tasks.maker_checker_required,
        # approvals.required_approvals, ...). Compare each old table on its OLD
        # row/column footprint; new columns must simply be additive defaults.
        old_snap = self._old_snapshot
        per_table = {}
        preserved = True
        projected_after = {}
        for table in old_compare:
            old_rows = old_snap.get(table, [])
            new_rows = snap.get(table, [])
            row = {"oldRows": len(old_rows), "newRows": len(new_rows)}
            if old_rows:
                old_keys = sorted(old_rows[0].keys())
                proj = [{k: r.get(k) for k in old_keys} for r in new_rows]
                same = sorted(json.dumps(x, sort_keys=True, default=str) for x in proj) == sorted(
                    json.dumps(x, sort_keys=True, default=str) for x in old_rows)
                row["sameOnOldColumns"] = same
                row["newColumns"] = sorted(set(new_rows[0].keys()) - set(old_keys)) if new_rows else []
                projected_after[table] = proj
                preserved = preserved and same and len(old_rows) == len(new_rows)
            else:
                row["sameOnOldColumns"] = len(new_rows) == 0
                preserved = preserved and len(new_rows) == 0
                projected_after[table] = []
            per_table[table] = row
        self.result["upgrade"].update({
            "versions": versions,
            "newTables": new_tables,
            "oldDataHashBefore": self._old_data_hash,
            "projectedOldDataHashAfter": snapshot_hash(projected_after),
            "dataPreserved": preserved,
            "perOldTable": per_table,
            "versionsContinuous": versions == list(range(1, 20)),
            "rowCountsAfter": {t: len(snap.get(t, [])) for t in ("tasks", "goal_versions", "commands", "outbox", "idempotency_keys", "approvals", "leases", "runs", "sop_versions", "plans")},
            "sopVersions": len(snap.get("sop_versions", [])),
        })
        self.require("migration to 1..19", versions == list(range(1, 20)), versions)
        self.require("old pre-existing tables data preserved on old columns (row count + values)", self.result["upgrade"]["dataPreserved"],
                     {k: v for k, v in per_table.items() if not v.get("sameOnOldColumns")})
        self.require("new tables created", "sop_versions" in new_tables and "plans" in new_tables, new_tables)
        integrity = self.dc("exec", "-T", "coordinator", "python3", "-", quiet=True, stdin_text=(
            "import sqlite3;c=sqlite3.connect('/var/lib/agentconsistency/coordinator/coordinator.sqlite3');"
            "print(c.execute('PRAGMA integrity_check').fetchone()[0], len(c.execute('PRAGMA foreign_key_check').fetchall()))"
        )).stdout.strip()
        self.result["upgrade"]["integrity"] = integrity
        self.require("integrity ok, FK 0", integrity == "ok 0", integrity)
        # current API read of the old-created task
        code, body = self.http("GET", f"/v1/tasks/{self._old_task_id}")
        task = json.loads(body) if code == 200 else {}
        self.result["upgrade"]["currentApiReadTask"] = {"http": code, "taskId": task.get("taskId"), "phase": task.get("phase"), "creator": task.get("creator")}
        self.require("current API reads old task -> 200", code == 200 and task.get("taskId") == self._old_task_id, (code, body[:200]))
        self.require("current API task phase preserved", task.get("phase") == "QUEUED", task.get("phase"))
        code_h, body_h = self.http("GET", "/v1/health")
        self.require("current API /v1/health 200", code_h == 200, code_h)
        self._current_migrated_snapshot = snap
        self._current_migrated_hash = snapshot_hash({t: snap[t] for t in tables if t != "schema_migrations"})

    def old_image_on_019(self) -> None:
        self.log("== probe: old image directly on the 019 DB (compatibility limit) ==")
        # copy a consistent snapshot of the migrated DB out of the running current container
        code = (
            "import sqlite3, base64\n"
            "src=sqlite3.connect('/var/lib/agentconsistency/coordinator/coordinator.sqlite3')\n"
            "dst=sqlite3.connect('/tmp/s13-old019.sqlite3')\n"
            "src.backup(dst); dst.close(); src.close()\n"
            "print(base64.b64encode(open('/tmp/s13-old019.sqlite3','rb').read()).decode())\n"
        )
        out = self.dc("exec", "-T", "coordinator", "python3", "-", quiet=True, stdin_text=code).stdout.strip().splitlines()[-1]
        seed = self.base / "old-on-019"
        seed.mkdir()
        (seed / "coordinator.sqlite3").write_bytes(base64.b64decode(out))
        self._old_volume = f"s13old019{self.stamp.lower()}{os.getpid()}"
        self.docker(["volume", "create", self._old_volume], quiet=True)
        self.docker(["run", "--rm", "--user", "root", "-v", f"{self._old_volume}:/target",
                     "-v", f"{seed}:/seed:ro", CURRENT_IMAGE, "sh", "-c",
                     "cp /seed/coordinator.sqlite3 /target/ && chown -R 10001:10001 /target"], quiet=True)
        port2 = self.pick_port()
        name = f"s13old019-{os.getpid()}"
        self._old_container = name
        self.docker(["run", "-d", "--name", name, "-p", f"127.0.0.1:{port2}:8080",
                     "-v", f"{self._old_volume}:/var/lib/agentconsistency/coordinator", OLD_TAG], quiet=True)
        code, body, elapsed = self.health(port2, timeout=30)
        rec = {"started": code == 200, "healthHttp": code, "healthBody": body[:200], "seconds": elapsed}
        if code == 200:
            c2, b2 = self.http("GET", f"/v1/tasks/{self._old_task_id}", port=port2)
            rec["readOldTaskHttp"] = c2
            try:
                rec["readOldTaskPhase"] = json.loads(b2).get("phase") if c2 == 200 else None
            except Exception:
                rec["readOldTaskPhase"] = None
        logs = self.docker(["logs", "--tail", "30", name], check=False, quiet=True)
        rec["logTail"] = self.sanitize((logs.stdout + logs.stderr)[-2000:])
        self.result["oldImageOn019"] = rec
        self.log(f"old image on 019 DB: started={rec['started']} health={rec['healthHttp']} taskHttpGet={rec.get('readOldTaskHttp')}")
        # cleanup the probe container/volume
        self.docker(["rm", "-f", name], check=False, quiet=True)
        self.docker(["volume", "rm", "-f", self._old_volume], check=False, quiet=True)
        self._old_container = ""

    def rollback_old(self) -> None:
        self.log("== rollback: restore.py --yes --leave-stopped old backup + old image ==")
        self.write_env(OLD_TAG)
        cmd = [sys.executable, "deploy/scripts/restore.py", "--from", str(self._backup_dir),
               "--compose-file", str(self.compose), "--env-file", str(self.env_file),
               "--project-name", self.project, "--yes", "--leave-stopped",
               "--safety-backup-dir", str(self.safety)]
        t0 = time.monotonic()
        proc = self.run(cmd, timeout=360, quiet=True)
        self.result["restore"] = {"seconds": round(time.monotonic() - t0, 1),
                                  "exit": proc.returncode,
                                  "stdoutHasRestored": all(k in proc.stdout for k in ("coordinator_data", "node_data", "node_workspaces")),
                                  "stdoutLeftStopped": "left stopped by request" in proc.stdout}
        self.require("restore --yes exited 0", proc.returncode == 0)
        self.require("restore restored 3 volumes", self.result["restore"]["stdoutHasRestored"])
        self.require("restore --leave-stopped left services stopped", self.result["restore"]["stdoutLeftStopped"])
        ssets = sorted(self.safety.glob("pre-restore-*"))
        self.require("pre-restore safety backup created", len(ssets) == 1, [p.name for p in ssets])
        sdir = ssets[0]
        sman = json.loads((sdir / "manifest.json").read_text())
        self._safety_manifest_text = (sdir / "manifest.json").read_text()
        self.result["restore"]["safetySet"] = sdir.name
        self.result["restore"]["safetyManifestSha256"] = sha_file(sdir / "manifest.json")
        # safety backup should be the migrated 019 state: extract its coordinator DB and check versions
        extract = self.base / "safety_extract"
        extract.mkdir()
        import tarfile
        with tarfile.open(sdir / "coordinator-data.tar.gz", "r:gz") as tf:
            tf.extractall(extract)
        dbfile = next(extract.rglob("coordinator.sqlite3"), None)
        safety_versions = []
        if dbfile is not None:
            import sqlite3
            con = sqlite3.connect(str(dbfile))
            safety_versions = [r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")]
            con.close()
        self.result["restore"]["safetyDbVersions"] = safety_versions
        self.require("safety backup captured migrated 019 state", safety_versions == list(range(1, 20)), safety_versions)

        # start old image against the restored old DB
        self.dc("up", "-d", "coordinator", timeout=180, quiet=True)
        code, body, elapsed = self.health(timeout=90)
        self.result["rollbackOldStart"] = {"healthHttp": code, "healthBody": body, "seconds": elapsed}
        self.require("old image starts after restore /v1/health 200", code == 200, (code, body))
        snap = self.snapshot_db()
        versions = [r["version"] for r in snap.get("schema_migrations", [])]
        data = {t: snap.get(t, []) for t in sorted(snap) if t != "schema_migrations"}
        self.result["rollback"] = {
            "versions": versions,
            "tables": sorted(snap),
            "logicalHash": snapshot_hash(data),
            "logicalHashMatchesOld": snapshot_hash(data) == self._old_data_hash,
            "oldTaskRead": self.http("GET", f"/v1/tasks/{self._old_task_id}")[0],
            "taskIds": [r.get("task_id") for r in snap.get("tasks", [])],
        }
        self.require("restored old DB schema 1..8", versions == list(range(1, 9)), versions)
        self.require("restored old logical data == pre-upgrade old state", self.result["rollback"]["logicalHashMatchesOld"])
        self.require("old API reads restored task -> 200", self.result["rollback"]["oldTaskRead"] == 200)

    def cleanup(self) -> None:
        if self._cleanup_done:
            return
        self._cleanup_done = True
        try:
            self.dc("down", "-v", "--remove-orphans", timeout=240, check=False, quiet=True)
        except Exception as error:
            self.log(f"cleanup warning: {error}")
        for name in (self._old_container,):
            if name:
                self.docker(["rm", "-f", name], check=False, quiet=True)
        self.docker(["rmi", OLD_TAG], check=False, quiet=True)
        for vol in (self._old_volume,):
            if vol:
                self.docker(["volume", "rm", "-f", vol], check=False, quiet=True)
        resources = self.compose_resources()
        old_tag_gone = self.docker(["image", "inspect", OLD_TAG], check=False, quiet=True).returncode != 0
        current_intact = self.docker(["image", "inspect", "--format", "{{.Id}}", CURRENT_IMAGE], check=False, quiet=True).stdout.strip() == self._current_image_id
        self.result["cleanup"] = {"projectResourcesAfter": resources, "oldImageTagRemoved": old_tag_gone,
                                  "currentImageIntact": current_intact, "tempDirRemoved": False}
        if not self.keep:
            try:
                shutil.rmtree(self.base)
                self.result["cleanup"]["tempDirRemoved"] = True
            except OSError:
                pass

    def run_flow(self) -> None:
        self.prepare()
        self.build_old_image()
        self.stage_old_api()
        self.backup_old_state()
        self.upgrade_current()
        self.old_image_on_019()
        self.rollback_old()
        self.cleanup()
        self.require("no project resources remain after cleanup",
                     all(not v for v in self.result["cleanup"]["projectResourcesAfter"].values()),
                     self.result["cleanup"])
        self.require("old temp image tag removed; current image intact",
                     self.result["cleanup"]["oldImageTagRemoved"] and self.result["cleanup"]["currentImageIntact"],
                     self.result["cleanup"])
        self.require("temp dir removed", self.result["cleanup"]["tempDirRemoved"] is True)
        self.result["finishedAt"] = iso()
        self.result["checks"] = self.checks
        self.result["summary"] = {
            "checksTotal": len(self.checks),
            "checksPassed": sum(1 for c in self.checks if c["ok"]),
            "checksFailed": sum(1 for c in self.checks if not c["ok"]),
            "allPassed": all(c["ok"] for c in self.checks),
            "durationSeconds": round((utc_now() - self.started).total_seconds(), 1),
        }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    drill = Drill(keep=args.keep, verbose=args.verbose)
    drill.evidence_dir.mkdir(mode=0o700, parents=True)
    status = 0
    try:
        drill.run_flow()
    except Exception as error:
        print(f"drill error: {error}", file=sys.stderr)
        drill.log(f"[ERROR] {error}")
        status = 1
    finally:
        try:
            drill.cleanup()
        finally:
            try:
                drill.result["checks"] = drill.checks
                drill.result["summary"] = {
                    "checksTotal": len(drill.checks),
                    "checksPassed": sum(1 for c in drill.checks if c["ok"]),
                    "checksFailed": sum(1 for c in drill.checks if not c["ok"]),
                    "allPassed": all(c["ok"] for c in drill.checks),
                    "durationSeconds": round((utc_now() - drill.started).total_seconds(), 1),
                }
                drill.result.setdefault("finishedAt", iso())
                (drill.evidence_dir / "cross-version-drill.json").write_text(
                    json.dumps(json.loads(drill.sanitize(json.dumps(drill.result, default=str))),
                               indent=2, sort_keys=True) + "\n")
                (drill.evidence_dir / "cross-version-drill.log").write_text(
                    drill.sanitize("\n".join(drill.log_lines)) + "\n")
                for name, text in (("cross-version-backup-manifest.json", getattr(drill, "_manifest_text", None)),
                                   ("cross-version-safety-manifest.json", getattr(drill, "_safety_manifest_text", None))):
                    if text is not None:
                        (drill.evidence_dir / name).write_text(drill.sanitize(text))
                for src, dest in ((drill.base / "Dockerfile.old-coordinator", drill.evidence_dir / "cross-version-old.Dockerfile"),
                                  (drill.base / "old-entrypoint.py", drill.evidence_dir / "cross-version-old-entrypoint.py"),
                                  (drill.base / "old-build.log", drill.evidence_dir / "cross-version-old-build.log")):
                    if src.is_file():
                        shutil.copyfile(src, dest)
            except Exception as error:  # pragma: no cover
                print(f"evidence write error: {error}", file=sys.stderr)
    if status == 0:
        print(f"Stage 13B cross-version drill PASS: {sum(1 for c in drill.checks if c['ok'])}/{len(drill.checks)} checks")
    else:
        print(f"Stage 13B cross-version drill FAIL: {sum(1 for c in drill.checks if c['ok'])}/{len(drill.checks)} checks")
    print(f"  evidence: {drill.evidence_dir.relative_to(ROOT)}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
