#!/usr/bin/env python3
"""Stage 11B — full isolated maintenance-window drill (opt-in, NOT in the default suite).

Extends the Stage 10 `up --no-start` drill to a **real isolated deployment stack**:
real `deploy/compose.yaml` + the test-only auth-stub override
(`deploy/tests/smoke/compose.smoke.yaml`), a throwaway compose project, temp
volumes, temp TLS material and dummy secrets under ``$HOME/.cache`` (never
`deploy/.env`, `deploy/secrets`, `deploy/certs` or real volumes).

Steps:
  1. seed a synthetic legacy **001–018** coordinator DB (Stage 10 fixture) and a
     node store with one **CLAIMED** node_inbox row into temp volumes;
  2. `docker compose up -d --wait` → coordinator start applies **019**; all 5
     services healthy (coordinator, node-runner, web, oauth2-proxy auth-stub,
     caddy); read state through the **edge** (`/api/v1/health`, `/api/v1/tasks`);
  3. set short-TTL fixture lease/approval; capture pre-backup snapshot;
  4. real **`deploy/scripts/backup.py --leave-stopped`** → really stops
     node-runner + coordinator (`quiescedServices` non-empty), web/edge stay up;
  5. **image tag swap** (temp old→new tags for coordinator/node-runner; same
     image digest — tag-only swap, honestly labelled) + `up -d --wait`;
     migration/health/edge/read-only checks;
  6. real **`deploy/scripts/restore.py --yes`** rollback + old image tags
     (`up -d --wait`) → stable-table snapshot equals pre-backup, post-upgrade
     marker gone, all services healthy;
  7. U4: real node-runner stop/restart with a CLAIMED coordinator command and
     a seeded CLAIMED node-inbox row → still CLAIMED, no new run, pending empty;
  8. U5: short-TTL lease/approval across the real stop/restart → expires_at
     unchanged, wall-clock expired, state still PENDING;
  9. `down -v --remove-orphans`, remove temp tags, verify no project resources,
     remove temp dir.

Usage:
    python3 deploy/tests/stage11_maintenance_window_drill.py
    python3 deploy/tests/stage11_maintenance_window_drill.py --keep-temp --verbose

Requires Docker daemon, `openssl`, `curl`, and the local images
`agentconsistency/{coordinator,web,node-runner}:1.0.0-pilot`.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import stage10_upgrade_drill as s10  # noqa: E402

COORD_IMAGE = "agentconsistency/coordinator:1.0.0-pilot"
WEB_IMAGE = "agentconsistency/web:1.0.0-pilot"
NODE_IMAGE = "agentconsistency/node-runner:1.0.0-pilot"
SERVICES = ["coordinator", "node-runner", "web", "oauth2-proxy", "caddy"]
ALICE_COOKIE = "sinan_smoke=alice@example.com; sinan_smoke_groups=P9"
CAROL_COOKIE = "sinan_smoke=carol@example.com; sinan_smoke_groups=P9"  # P9 approver (AC_APPROVER_SUBJECTS) can list/read P9 tasks
MIGRATIONS = ROOT / "services" / "coordinator" / "migrations"
COORD_DB = "/var/lib/agentconsistency/coordinator/coordinator.sqlite3"
NODE_DB = "/var/lib/agentconsistency/node/node.sqlite3"


# in-container Python: dump all logical tables as JSON (read-only connection)
DB_SNAPSHOT_PY = r"""
import json, sqlite3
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
print(json.dumps(out, sort_keys=True))
"""

NODE_SNAPSHOT_PY = r"""
import json, sqlite3
conn = sqlite3.connect("/var/lib/agentconsistency/node/node.sqlite3")
conn.row_factory = sqlite3.Row
inbox = [dict(r) for r in conn.execute("SELECT command_id, status FROM node_inbox ORDER BY command_id")]
pending = [r["command_id"] for r in conn.execute("SELECT command_id FROM node_inbox WHERE status='PENDING' ORDER BY rowid")]
meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM node_meta")}
print(json.dumps({"inbox": inbox, "pending": pending, "meta": meta}, sort_keys=True))
"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class Drill11:
    def __init__(self, *, keep_temp: bool = False, verbose: bool = False) -> None:
        self.keep_temp = keep_temp
        self.verbose = verbose
        self.started = utc_now()
        self.stamp = self.started.strftime("%Y%m%dT%H%M%SZ")
        self.tmp = Path.home() / ".cache" / f"sinan-stage11-drill-{self.stamp}-{os.getpid()}"
        self.project = f"s11drill{self.stamp.lower()}{os.getpid()}"
        self.evidence_dir = ROOT / ".artifacts" / "compat" / self.project
        self.host = "sinan.stage11.test"
        self.port_http = 0
        self.port_https = 0
        self.subnet = ""
        self.env_file = self.tmp / "stage11.env"
        self.backups = self.tmp / "backups"
        self.safety = self.tmp / "safety"
        self.log_lines: list[str] = []
        self.checks: list[dict] = []
        self._manifest_texts: dict[str, str] = {}
        self._proj_volumes: dict[str, str] = {}
        self._baseline_volumes: list[str] = []
        self._original_image_ids: dict[str, str] = {}
        self._temp_tags: list[str] = []
        self._cleanup_done = False
        self.result: dict = {
            "stage": "11B",
            "kind": "isolated full maintenance-window drill",
            "startedAt": iso(self.started),
            "isolated": True,
            "productionTouched": False,
            "summary": {},
            "checks": [],
        }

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
        self.log(("[PASS] " if ok else "[FAIL] ") + name + (f" — {detail}" if detail else ""))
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
                self.log(proc.stdout.rstrip()[:6000])
            if proc.stderr.strip():
                self.log("[stderr] " + proc.stderr.rstrip()[:3000])
        elif proc.returncode != 0 and proc.stderr.strip():
            self.log("[stderr] " + proc.stderr.rstrip()[-2000:])
        if check and proc.returncode != 0:
            raise RuntimeError(
                f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr.strip()[-3000:]}"
            )
        return proc

    def dc(self, *args: str, timeout: int = 300, check: bool = True, quiet: bool = False,
           stdin_text: str | None = None):
        return self.run(
            [
                "docker", "compose", "-p", self.project, "--env-file", str(self.env_file),
                "-f", str(ROOT / "deploy" / "compose.yaml"),
                "-f", str(ROOT / "deploy" / "tests" / "smoke" / "compose.smoke.yaml"),
                *args,
            ],
            timeout=timeout, check=check, quiet=quiet, stdin_text=stdin_text,
        )

    def docker(self, args: list[str], *, timeout: int = 180, check: bool = True, quiet: bool = False):
        return self.run(["docker", *args], timeout=timeout, check=check, quiet=quiet)

    def exec_py(self, service: str, code: str, *, timeout: int = 180, check: bool = True) -> str:
        return self.dc(
            "exec", "-T", service, "python3", "-",
            timeout=timeout, check=check, quiet=True, stdin_text=code,
        ).stdout

    # -- setup helpers -----------------------------------------------------
    def pick_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    def pick_subnet(self) -> str:
        used: set[str] = set()
        ids = self.docker(["network", "ls", "-q"], quiet=True).stdout.split()
        if ids:
            out = self.docker(["network", "inspect", "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", *ids],
                              quiet=True).stdout
            used = {part for part in out.split() if part}
        for third in range(249, 230, -1):
            candidate = f"172.31.{third}.0/24"
            if candidate not in used:
                return candidate
        raise RuntimeError("no free drill subnet found in 172.31.231-249")

    def setup_temp(self) -> None:
        self.tmp.mkdir(parents=True, mode=0o700)
        for name in ("tls", "secrets", "logs"):
            (self.tmp / name).mkdir(mode=0o700)
        self.backups.mkdir(mode=0o700)
        self.safety.mkdir(mode=0o700)
        self.port_http = self.pick_port()
        self.port_https = self.pick_port()
        self.subnet = self.pick_subnet()
        self.result["environment"] = {
            "host": self.host,
            "httpPort": self.port_http,
            "httpsPort": self.port_https,
            "composeProject": self.project,
            "edgeSubnet": self.subnet,
            "composeFiles": ["deploy/compose.yaml", "deploy/tests/smoke/compose.smoke.yaml (test-only auth stub)"],
            "images": {"coordinator": COORD_IMAGE, "web": WEB_IMAGE, "node": NODE_IMAGE},
        }
        host = self.host
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(self.tmp / "tls" / "privkey.pem"),
                "-out", str(self.tmp / "tls" / "fullchain.pem"),
                "-days", "2", "-subj", f"/CN={host}",
                "-addext", f"subjectAltName=DNS:{host}",
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        os.chmod(self.tmp / "tls" / "privkey.pem", 0o600)
        secrets_dir = self.tmp / "secrets"
        (secrets_dir / "oauth2-client-secret").write_text("stage11-client-secret-not-real")
        (secrets_dir / "oauth2-cookie-secret").write_bytes(os.urandom(32))
        node_token = secrets.token_hex(32)
        (secrets_dir / "node-token").write_text(node_token)
        (secrets_dir / "node-tokens").write_text(json.dumps({"N9": node_token}) + "\n")
        (secrets_dir / "node.env").write_text("")
        (secrets_dir / "oauth2-proxy.env").write_text("")
        for path in secrets_dir.iterdir():
            os.chmod(path, 0o600)

        self._original_image_ids = {
            name: self.docker(["image", "inspect", "--format", "{{.Id}}", img], quiet=True).stdout.strip()
            for name, img in (("coordinator", COORD_IMAGE), ("web", WEB_IMAGE), ("node-runner", NODE_IMAGE))
        }
        suffix = self.stamp.lower() + str(os.getpid())
        self.old_tags = {
            "coordinator": f"agentconsistency/coordinator:stage11old{suffix}",
            "node-runner": f"agentconsistency/node-runner:stage11old{suffix}",
        }
        self.new_tags = {
            "coordinator": f"agentconsistency/coordinator:stage11new{suffix}",
            "node-runner": f"agentconsistency/node-runner:stage11new{suffix}",
        }
        for key in ("coordinator", "node-runner"):
            original = COORD_IMAGE if key == "coordinator" else NODE_IMAGE
            old, new = self.old_tags[key], self.new_tags[key]
            self.docker(["tag", original, old], quiet=True)
            self.docker(["tag", original, new], quiet=True)
            self._temp_tags += [old, new]
        self.result["imageSwap"] = {
            "note": "temp tag swap only (same image digest/content); no new binary was built/tested",
            "coordinator": {"old": self.old_tags["coordinator"], "new": self.new_tags["coordinator"]},
            "node-runner": {"old": self.old_tags["node-runner"], "new": self.new_tags["node-runner"]},
            "webImage": WEB_IMAGE,
            "imageIds": self._original_image_ids,
        }
        self.log(f"temp project={self.project} host={self.host}:{self.port_https} subnet={self.subnet}")

    def write_env(self, *, coordinator_image: str, node_image: str) -> None:
        host = self.host
        template = (ROOT / "deploy" / ".env.example").read_text()
        overrides = {
            "AC_COMPOSE_PROJECT": self.project,
            "AC_PUBLIC_HOST": host,
            "AC_PUBLIC_URL": f"https://{host}",
            "AC_HTTP_BIND": "127.0.0.1",
            "AC_HTTP_PORT": str(self.port_http),
            "AC_HTTPS_BIND": "127.0.0.1",
            "AC_HTTPS_PORT": str(self.port_https),
            "AC_EDGE_SUBNET": self.subnet,
            "AC_TLS_CERT_DIR": str(self.tmp / "tls"),
            "AC_SECRETS_DIR": str(self.tmp / "secrets"),
            "AC_OIDC_ISSUER_URL": "https://idp.stage11.test/realms/pilot",
            "AC_OIDC_CLIENT_ID": "sinan-stage11",
            "AC_OIDC_EMAIL_DOMAINS": "stage11.test",
            "AC_NODE_SOURCE_HOST_PATH": str(ROOT / "examples" / "demo" / "repo"),
            "AC_NODE_ASSERTIONS_HOST_PATH": str(ROOT / "examples" / "demo"),
            "AC_NODE_ASSERTION_PACKS": "/srv/source/assertions/ac01.json",
            "AC_NODE_ENV_FILE": str(self.tmp / "secrets" / "node.env"),
            "AC_NODE_HARNESS": "codex",
            "AC_NODE_ID": "N9",
            "AC_NODE_PROJECT_ID": "P9",
            "AC_OAUTH2_PROXY_ENV_FILE": str(self.tmp / "secrets" / "oauth2-proxy.env"),
            "AC_SMOKE_AUTH_STUB": str(ROOT / "deploy" / "tests" / "smoke" / "auth_stub.py"),
            "AC_SMOKE_LEGACY_SHARED_NODE_TOKEN": "",
            "AC_APPROVER_SUBJECTS": "P9:carol@example.com,P9:erin@example.com",
            "AC_COORDINATOR_IMAGE": coordinator_image,
            "AC_NODE_IMAGE": node_image,
            "AC_WEB_IMAGE": WEB_IMAGE,
        }
        lines: list[str] = []
        present: set[str] = set()
        for line in template.splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key = line.split("=", 1)[0].strip()
                present.add(key)
                if key in overrides:
                    lines.append(f"{key}={overrides[key]}")
                    continue
            lines.append(line)
        for key, value in overrides.items():
            if key not in present:
                lines.append(f"{key}={value}")
        self.env_file.write_text("\n".join(lines) + "\n")
        os.chmod(self.env_file, 0o600)

    def project_resources(self) -> dict:
        label = f"label=com.docker.compose.project={self.project}"

        def ids(args: list[str]) -> list[str]:
            proc = self.docker([*args, "--filter", label], check=False, quiet=True)
            return [line.strip() for line in proc.stdout.splitlines() if line.strip()]

        return {
            "containers": ids(["ps", "-a", "-q"]),
            "volumes": ids(["volume", "ls", "-q"]),
            "networks": ids(["network", "ls", "-q"]),
        }

    def project_volume(self, key: str) -> str:
        listed = self.docker(
            ["volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={self.project}"],
            quiet=True,
        ).stdout.splitlines()
        matches = [v.strip() for v in listed if v.strip().endswith("_" + key)]
        self.require(f"unique project volume {key}", len(matches) == 1, matches)
        self._proj_volumes[key] = matches[0]
        return matches[0]

    # -- container / API views --------------------------------------------
    def service_states(self) -> dict:
        out: dict[str, dict] = {}
        for service in SERVICES:
            listed = self.docker(
                ["ps", "-a", "-q", "--filter", f"label=com.docker.compose.project={self.project}",
                 "--filter", f"label=com.docker.compose.service={service}"],
                check=False, quiet=True,
            ).stdout.splitlines()
            cid = listed[0].strip() if listed else ""
            if not cid:
                out[service] = {"state": "missing"}
                continue
            info = json.loads(self.docker(["inspect", cid], quiet=True).stdout)[0]
            state = info.get("State", {})
            health = state.get("Health", {}).get("Status") if isinstance(state.get("Health"), dict) else None
            out[service] = {
                "id": cid[:12],
                "state": state.get("Status"),
                "running": state.get("Running"),
                "health": health,
                "image": info.get("Config", {}).get("Image"),
                "imageId": (info.get("Image") or "")[:19],
            }
        return out

    def all_healthy(self, states: dict) -> bool:
        for service in SERVICES:
            st = states.get(service, {})
            if service in ("coordinator", "node-runner", "web", "oauth2-proxy", "caddy"):
                if st.get("state") != "running" or st.get("health") != "healthy":
                    return False
        return True

    def wait_healthy(self, timeout: int = 120) -> dict:
        deadline = time.monotonic() + timeout
        last: dict = {}
        while time.monotonic() < deadline:
            last = self.service_states()
            if self.all_healthy(last):
                return last
            time.sleep(2)
        return last

    def edge(self, path: str, *, cookie: str = ALICE_COOKIE, timeout: int = 30) -> tuple[int, str]:
        url = f"https://{self.host}:{self.port_https}{path}"
        proc = self.run(
            ["curl", "-sk", "--resolve", f"{self.host}:{self.port_https}:127.0.0.1",
             "-H", f"Cookie: {cookie}", "-w", "\n__STATUS__%{http_code}", url],
            timeout=timeout, check=False, quiet=True,
        )
        body, _, status = proc.stdout.rpartition("\n__STATUS__")
        code = int(status.strip()) if status.strip().isdigit() else 0
        self.log(f"GET {path} -> HTTP {code}" + (f" (curl rc {proc.returncode})" if proc.returncode else ""))
        return code, body

    def edge_task_ids(self) -> tuple[int, list[str]]:
        code, body = self.edge("/api/v1/tasks?limit=50", cookie=CAROL_COOKIE)
        ids: list[str] = []
        try:
            payload = json.loads(body)
            ids = [item.get("taskId") for item in payload.get("items", []) if item.get("taskId")]
        except Exception:
            pass
        return code, ids

    def db_snapshot(self) -> dict:
        out = self.exec_py("coordinator", DB_SNAPSHOT_PY, timeout=180)
        return json.loads(out.strip().splitlines()[-1])

    def node_snapshot(self) -> dict:
        out = self.exec_py("node-runner", NODE_SNAPSHOT_PY, timeout=120)
        return json.loads(out.strip().splitlines()[-1])

    # -- fixture seeding ---------------------------------------------------
    def seed_volumes(self, legacy_db: Path, now: datetime) -> dict:
        """Seed coordinator legacy DB + node store (CLAIMED inbox row) into volumes."""
        seed = self.tmp / "seed"
        cseed, nseed = seed / "coordinator_data", seed / "node_data"
        cseed.mkdir(parents=True)
        nseed.mkdir(parents=True)
        shutil.copyfile(legacy_db, cseed / "coordinator.sqlite3")
        node_store_path = nseed / "node.sqlite3"
        node_store = s10.LocalNodeStore(node_store_path)
        node_store._conn.execute(
            "INSERT INTO node_inbox(command_id, payload_json, cursor, status, claim_json, "
            "receipt_json, created_at, updated_at) VALUES (?,?,?,?,?,NULL,?,?)",
            (
                "C-INBOX-CLAIMED-001",
                json.dumps({"commandId": "C-INBOX-CLAIMED-001", "kind": "START_RUN", "payload": {}}),
                "cursor-1", "CLAIMED", json.dumps({"nodeId": "N9"}), iso(now), iso(now),
            ),
        )
        node_store._conn.commit()
        node_store._conn.close()
        for key, source in (("coordinator_data", cseed), ("node_data", nseed)):
            vol = self.project_volume(key)
            self.docker(
                ["run", "--rm", "--user", "root", "-v", f"{vol}:/target",
                 "-v", f"{source}:/seed:ro", COORD_IMAGE, "sh", "-c",
                 "cp -a /seed/. /target/ && chown -R 10001:10001 /target"],
                timeout=180, quiet=True,
            )
        return {"seeded": ["coordinator.sqlite3 (legacy 001-018)", "node.sqlite3 (1 CLAIMED node_inbox row)"]}

    # -- main --------------------------------------------------------------
    def run_drill(self) -> None:
        self.setup_temp()
        self.result["gitHead"] = self.run(["git", "rev-parse", "--short", "HEAD"], check=False, quiet=True).stdout.strip()
        git_status = self.run(["git", "status", "--short"], check=False, quiet=True).stdout.splitlines()
        self.result["gitStatusCount"] = len(git_status)
        self.result["dockerServer"] = self.docker(["version", "--format", "{{.Server.Version}}"], quiet=True).stdout.strip()
        self._baseline_volumes = sorted(
            v.strip() for v in self.docker(["volume", "ls", "--format", "{{.Name}}"], quiet=True).stdout.splitlines() if v.strip()
        )
        self.result["dockerBaseline"] = {
            "volumes": len(self._baseline_volumes),
            "containers": len([x for x in self.docker(["ps", "-a", "-q"], quiet=True).stdout.splitlines() if x.strip()]),
        }
        now = utc_now()

        # ---- 1. legacy fixture + seeding --------------------------------
        self.log("== Setup: legacy 001-018 DB + node CLAIMED inbox fixture ==")
        legacy_db = self.tmp / "legacy-018.sqlite3"
        s10.Drill().build_legacy_db(legacy_db, now)
        legacy_tables = s10.logical_tables(legacy_db)
        legacy_compare = [t for t in legacy_tables if t not in {"schema_migrations", "nodes"}]
        legacy_snapshot = s10.table_data(legacy_db, legacy_compare)
        legacy_hash = s10.snapshot_hash(legacy_snapshot)
        legacy_versions = [r["version"] for r in s10.migration_rows(legacy_db)]
        self.result["legacyFixture"] = {
            "sha256": s10.sha256_bytes(legacy_db.read_bytes()),
            "tables": len(legacy_tables),
            "versions": legacy_versions,
            "logicalHash": legacy_hash,
            "note": "same synthetic 3-task fixture as Stage 10 (T-LEGACY-001 WAITING_DECISION, "
                    "T-LEGACY-002 DONE, T-LEGACY-003 RUNNING with lease & CLAIMED command); not real history",
        }
        self.require("legacy fixture is 001..018", legacy_versions == list(range(1, 19)))

        self.write_env(coordinator_image=self.old_tags["coordinator"], node_image=self.old_tags["node-runner"])
        self.log("== Create temp project resources + seed volumes ==")
        self.dc("up", "--no-start", timeout=300, quiet=True)
        self.require("temp project has 3 volumes", len(self.project_resources()["volumes"]) == 3,
                     self.project_resources())
        for key in ("coordinator_data", "node_data", "node_workspaces"):
            self.project_volume(key)
        seeded = self.seed_volumes(legacy_db, now)
        self.result["seeded"] = seeded

        # ---- 2. real up -d --wait (coordinator migrates 019) ------------
        self.log("== Start stack: docker compose up -d --wait ==")
        t_start = time.monotonic()
        self.dc("up", "-d", "--wait", "--wait-timeout", "300", *SERVICES, timeout=360, quiet=True)
        start_elapsed = round(time.monotonic() - t_start, 1)
        states = self.wait_healthy(120)
        self.result["initialStart"] = {
            "elapsedSeconds": start_elapsed,
            "states": states,
            "allHealthy": self.all_healthy(states),
            "imageRefs": {s: states.get(s, {}).get("image") for s in SERVICES},
        }
        self.log("states: " + json.dumps({s: [st.get("state"), st.get("health"), st.get("image")] for s, st in states.items()}))
        self.require("all 5 services running & healthy after up --wait", self.all_healthy(states), states)
        self.require("initial coordinator image = old tag", states["coordinator"].get("image") == self.old_tags["coordinator"])
        self.require("initial node-runner image = old tag", states["node-runner"].get("image") == self.old_tags["node-runner"])

        # edge read-only checks (deployed path)
        code, body = self.edge("/api/v1/health")
        self.require("edge /api/v1/health -> 200 status ok", code == 200 and '"status": "ok"' in body, code)
        code, task_ids = self.edge_task_ids()
        self.result["initialStart"]["edgeTaskIds"] = task_ids
        self.require("edge tasks read -> 200 with legacy tasks", code == 200 and {"T-LEGACY-001", "T-LEGACY-002"}.issubset(task_ids), task_ids)
        code, detail = self.edge("/api/v1/tasks/T-LEGACY-001", cookie=CAROL_COOKIE)
        self.result["initialStart"]["taskDetailStatus"] = code
        self.require("edge task detail -> 200", code == 200, code)
        self.result["initialStart"]["taskDetailHasWaitingDecision"] = "WAITING_DECISION" in detail or '"phase"' in detail

        # migration + data state after coordinator startup
        snap0 = self.db_snapshot()
        versions0 = [r["version"] for r in snap0.get("schema_migrations", [])]
        tables0 = sorted(snap0)
        integrity0 = self.exec_py(
            "coordinator",
            "import sqlite3;c=sqlite3.connect('/var/lib/agentconsistency/coordinator/coordinator.sqlite3');"
            "print(c.execute('PRAGMA integrity_check').fetchone()[0], len(c.execute('PRAGMA foreign_key_check').fetchall()))",
        ).strip()
        compare_after = {t: snap0.get(t, []) for t in legacy_compare}
        self.result["migration"] = {
            "versions": versions0,
            "newTables": sorted(set(tables0) - set(legacy_tables)),
            "legacyDataHash": legacy_hash,
            "postStartHashExcludingNodes": s10.snapshot_hash(compare_after),
            "dataPreservedExclNodes": s10.snapshot_hash(compare_after) == legacy_hash,
            "integrity": integrity0,
            "nodes": [{k: r.get(k) for k in ("node_id", "project_id", "harness", "last_seen")} for r in snap0.get("nodes", [])],
            "sopVersions": len(snap0.get("sop_versions", [])),
            "integration": "coordinator startup applied 019 on the seeded legacy DB (deployed path)",
        }
        self.require("deployed startup migrated 001-018 -> 1..19", versions0 == list(range(1, 20)), versions0)
        self.require("019 tables present (plans, sop_versions)", {"plans", "sop_versions"}.issubset(set(tables0)))
        self.require("legacy pre-existing data preserved (excluding nodes heartbeat)", s10.snapshot_hash(compare_after) == legacy_hash)
        self.require("coordinator integrity_check ok, FK 0", integrity0 == "ok 0", integrity0)
        self.require("node-runner registered node N9 via real heartbeat", any(r.get("node_id") == "N9" for r in snap0.get("nodes", [])))
        self.result["initialStart"]["nodeLastSeen"] = next((r.get("last_seen") for r in snap0.get("nodes", []) if r.get("node_id") == "N9"), None)

        # ---- 3. short-TTL fixture + pre-backup snapshot ------------------
        self.log("== Set short-TTL lease/approval (30s) + pre-backup snapshot ==")
        ttl_seconds = 30
        ttl_now = utc_now()
        expiry = iso(ttl_now + timedelta(seconds=ttl_seconds))
        self.exec_py(
            "coordinator",
            "import sqlite3\n"
            "c=sqlite3.connect('/var/lib/agentconsistency/coordinator/coordinator.sqlite3')\n"
            f"c.execute(\"UPDATE leases SET expires_at=?, updated_at=? WHERE task_id='T-LEGACY-003'\", ({expiry!r}, {expiry!r}))\n"
            f"c.execute(\"UPDATE approvals SET expires_at=?, updated_at=? WHERE approval_id='A-LEGACY-PENDING'\", ({expiry!r}, {expiry!r}))\n"
            "c.commit(); c.close()\n",
        )
        snap1 = self.db_snapshot()
        pre_backup = self._stable_snapshot(snap1)
        pre_hash = s10.snapshot_hash(pre_backup)
        pre_approval = next(r for r in snap1["approvals"] if r["approval_id"] == "A-LEGACY-PENDING")
        pre_lease = next(r for r in snap1["leases"] if r["task_id"] == "T-LEGACY-003")
        pre_cmds = {r["command_id"]: r["status"] for r in snap1.get("commands", [])}
        pre_task_ids = [r["task_id"] for r in snap1.get("tasks", [])]
        self.result["shortTtlFixture"] = {
            "leaseExpiresAt": pre_lease["expires_at"], "approvalExpiresAt": pre_approval["expires_at"],
            "ttlSeconds": ttl_seconds,
            "note": "approval TTL shortened to 30s from production FINAL 900s to observe wall-clock expiry across the real outage",
        }
        self.result["preBackup"] = {
            "stableHash": pre_hash,
            "taskIds": pre_task_ids,
            "approvalRev": pre_approval["approval_rev"],
            "approvalBoundDigest": pre_approval["bound_digest"],
            "approvalState": pre_approval["state"],
            "commandStatuses": pre_cmds,
            "runCount": len(snap1.get("runs", [])),
            "leaseHolder": pre_lease["holder"], "leaseEpoch": pre_lease["epoch"],
            "nodeLastSeen": next((r.get("last_seen") for r in snap1.get("nodes", []) if r.get("node_id") == "N9"), None),
        }
        self.require("short-TTL approval set & PENDING", pre_approval["state"] == "PENDING" and pre_approval["expires_at"] == expiry)
        self.require("short-TTL lease set", pre_lease["expires_at"] == expiry)

        # ---- 4. backup.py --leave-stopped (real stop/quiesce) ------------
        self.log("== backup.py --leave-stopped (real stop/quiesce) ==")
        backup_cmd = [
            sys.executable, "deploy/scripts/backup.py",
            "--compose-file", "deploy/compose.yaml",
            "--compose-file", "deploy/tests/smoke/compose.smoke.yaml",
            "--env-file", str(self.env_file), "--project-name", self.project,
            "--backup-dir", str(self.backups), "--leave-stopped", "--note", "stage11 isolated maintenance-window drill",
        ]
        t_b = time.monotonic()
        self.run(backup_cmd, timeout=300, quiet=True)
        backup_elapsed = round(time.monotonic() - t_b, 1)
        backup_sets = sorted(self.backups.glob("backup-*"))
        self.require("one backup set created", len(backup_sets) == 1, [p.name for p in backup_sets])
        backup_dir = backup_sets[0]
        manifest = json.loads((backup_dir / "manifest.json").read_text())
        self._manifest_texts["maintenance-backup-manifest.json"] = (backup_dir / "manifest.json").read_text()
        self.result["backup"] = {
            "set": backup_dir.name, "createdAt": manifest.get("createdAt"), "kind": manifest.get("kind"),
            "schema": manifest.get("schema"), "elapsedSeconds": backup_elapsed,
            "quiescedServices": manifest.get("quiescedServices"),
            "restartedServices": manifest.get("restartedServices"),
            "leftStopped": manifest.get("leftStopped"),
            "manifestSha256": s10.sha256_bytes((backup_dir / "manifest.json").read_bytes()),
            "volumes": [
                {"key": e["key"], "file": e["file"], "bytes": e["bytes"], "sha256": e["sha256"], "members": e.get("members")}
                for e in manifest.get("volumes", [])
            ],
        }
        self.require("backup manifest schema v1", manifest.get("schema") == "agentconsistency-backup/v1")
        self.require("backup quiesced node-runner + coordinator (real stop)",
                     set(manifest.get("quiescedServices", [])) == {"node-runner", "coordinator"},
                     manifest.get("quiescedServices"))
        self.require("backup left services stopped (--leave-stopped)", manifest.get("leftStopped") is True)
        for entry in manifest["volumes"]:
            archive = backup_dir / entry["file"]
            self.require(f"archive sha matches manifest: {entry['key']}",
                         s10.sha256_bytes(archive.read_bytes()) == entry["sha256"])
        stopped_states = self.service_states()
        self.result["afterBackup"] = {
            "states": {s: [st.get("state"), st.get("health")] for s, st in stopped_states.items()},
            "coordinatorStopped": stopped_states["coordinator"].get("state") != "running",
            "nodeRunnerStopped": stopped_states["node-runner"].get("state") != "running",
            "webStillRunningHealthy": stopped_states["web"].get("state") == "running" and stopped_states["web"].get("health") == "healthy",
            "caddyStillRunningHealthy": stopped_states["caddy"].get("state") == "running" and stopped_states["caddy"].get("health") == "healthy",
        }
        self.require("coordinator really stopped by backup", self.result["afterBackup"]["coordinatorStopped"])
        self.require("node-runner really stopped by backup", self.result["afterBackup"]["nodeRunnerStopped"])
        self.require("web/edge kept running during backup", self.result["afterBackup"]["webStillRunningHealthy"] and self.result["afterBackup"]["caddyStillRunningHealthy"])
        downtime_start = utc_now()

        # ---- 5. image tag swap -> up -d --wait ----------------------------
        self.log("== Image tag swap old->new + up -d --wait ==")
        self.write_env(coordinator_image=self.new_tags["coordinator"], node_image=self.new_tags["node-runner"])
        t_u = time.monotonic()
        self.dc("up", "-d", "--wait", "--wait-timeout", "300", "coordinator", "node-runner", timeout=360, quiet=True)
        up_elapsed = round(time.monotonic() - t_u, 1)
        new_states = self.wait_healthy(120)
        upgrade_time = utc_now()
        self.result["upgrade"] = {
            "elapsedSeconds": up_elapsed,
            "states": {s: [st.get("state"), st.get("health"), st.get("image"), st.get("id")] for s, st in new_states.items()},
            "allHealthy": self.all_healthy(new_states),
            "coordinatorImage": new_states["coordinator"].get("image"),
            "nodeRunnerImage": new_states["node-runner"].get("image"),
            "coordinatorRecreated": new_states["coordinator"].get("id") != states["coordinator"].get("id"),
            "nodeRunnerRecreated": new_states["node-runner"].get("id") != states["node-runner"].get("id"),
            "imageSwapKind": "temp tag only (same image digest)",
        }
        self.require("all 5 healthy after old->new image tag swap + up", self.all_healthy(new_states), new_states)
        self.require("coordinator recreated on new tag", new_states["coordinator"].get("image") == self.new_tags["coordinator"] and self.result["upgrade"]["coordinatorRecreated"], new_states["coordinator"])
        self.require("node-runner recreated on new tag", new_states["node-runner"].get("image") == self.new_tags["node-runner"] and self.result["upgrade"]["nodeRunnerRecreated"], new_states["node-runner"])
        code, body = self.edge("/api/v1/health")
        self.require("edge health 200 after upgrade", code == 200 and '"status": "ok"' in body, code)
        code, task_ids = self.edge_task_ids()
        self.require("edge tasks 200 after upgrade", code == 200 and {"T-LEGACY-001", "T-LEGACY-002"}.issubset(task_ids), task_ids)

        time.sleep(6)  # let node-runner poll & heartbeat after restart
        snap2 = self.db_snapshot()
        versions2 = [r["version"] for r in snap2.get("schema_migrations", [])]
        stable2 = s10.snapshot_hash(self._stable_snapshot(snap2))
        node2 = self.node_snapshot()
        self.result["afterUpgrade"] = {
            "stableHash": stable2,
            "stableHashMatchesPreBackup": stable2 == pre_hash,
            "versions": versions2,
            "taskIds": [r["task_id"] for r in snap2.get("tasks", [])],
            "commandStatuses": {r["command_id"]: r["status"] for r in snap2.get("commands", [])},
            "runCount": len(snap2.get("runs", [])),
            "nodeLastSeen": next((r.get("last_seen") for r in snap2.get("nodes", []) if r.get("node_id") == "N9"), None),
            "nodeInbox": node2.get("inbox"),
            "nodePending": node2.get("pending"),
            "upgradeCheck": "same image digest; 019 already applied; read-only checks only",
        }
        self.require("migration state still 1..19 after upgrade restart", versions2 == list(range(1, 20)))
        self.require("stable data hash equal pre-backup after upgrade restart (excl. node heartbeat)", stable2 == pre_hash)
        self.require("node-runner resumed (node_run_heartbeat last_seen updated after restart)",
                     self.result["afterUpgrade"]["nodeLastSeen"] is not None and self.result["afterUpgrade"]["nodeLastSeen"] >= iso(downtime_start)[:19],
                     (self.result["afterUpgrade"]["nodeLastSeen"], iso(downtime_start)))
        # post-upgrade write (must disappear on restore)
        marker_now = iso(utc_now())
        self.exec_py(
            "coordinator",
            "import sqlite3\nc=sqlite3.connect('/var/lib/agentconsistency/coordinator/coordinator.sqlite3')\n"
            f"c.execute(\"INSERT OR IGNORE INTO tasks(task_id,project_id,creator,client_task_id,goal_version,phase,rev,created_at,updated_at,maker_checker_required,required_approvals) VALUES ('T-STAGE11-UPGRADE-WRITE','P9','alice','client-stage11-upgrade','g1','QUEUED',1,?,?,0,1)\", ({marker_now!r},{marker_now!r}))\n"
            "c.commit(); c.close()\n",
        )
        snap_marker = self.db_snapshot()
        self.result["afterUpgrade"]["upgradeMarkerPresent"] = any(
            r["task_id"] == "T-STAGE11-UPGRADE-WRITE" for r in snap_marker.get("tasks", [])
        )
        self.require("post-upgrade marker written", self.result["afterUpgrade"]["upgradeMarkerPresent"])

        # ---- 6. U4: real node-runner stop/restart on CLAIMED -------------
        self.log("== U4: CLAIMED command/inbox across real node-runner stop/restart ==")
        u4 = {
            "scope": "real node-runner stop via backup.py --leave-stopped and restart via up -d --wait; "
                     "CLAIMED coordinator command + seeded CLAIMED node_inbox row; no model turn",
            "preBackupCommands": pre_cmds,
            "afterRestartCommands": self.result["afterUpgrade"]["commandStatuses"],
            "preBackupRunCount": self.result["preBackup"]["runCount"],
            "afterRestartRunCount": self.result["afterUpgrade"]["runCount"],
            "nodeInboxAfterRestart": node2.get("inbox"),
            "nodePendingAfterRestart": node2.get("pending"),
            "nodeLastSeenAfterRestart": self.result["afterUpgrade"]["nodeLastSeen"],
            "nodeLastSeenBeforeBackup": self.result["preBackup"]["nodeLastSeen"],
            "claimedCommandStillClaimed": self.result["afterUpgrade"]["commandStatuses"].get("C-LEGACY-CLAIMED-001") == "CLAIMED",
            "noNewRunCreated": self.result["afterUpgrade"]["runCount"] == self.result["preBackup"]["runCount"],
            "nodeInboxClaimedStillClaimed": any(
                r.get("command_id") == "C-INBOX-CLAIMED-001" and r.get("status") == "CLAIMED"
                for r in node2.get("inbox", [])
            ),
            "nodePendingEmpty": node2.get("pending") == [],
        }
        self.result["u4"] = u4
        self.require("U4 CLAIMED coordinator command stays CLAIMED after real node-runner restart", u4["claimedCommandStillClaimed"])
        self.require("U4 no new run created after restart", u4["noNewRunCreated"])
        self.require("U4 CLAIMED node inbox row stays CLAIMED", u4["nodeInboxClaimedStillClaimed"])
        self.require("U4 node pending_commands empty", u4["nodePendingEmpty"])

        # ---- 7. U5: real downtime expiry ---------------------------------
        self.log("== U5: short-TTL lease/approval across real downtime ==")
        now5 = utc_now()
        lease_exp = parse_iso(pre_lease["expires_at"])
        approval_exp = parse_iso(pre_approval["expires_at"])
        if now5 < lease_exp or now5 < approval_exp:
            wait_until = max(lease_exp, approval_exp) + timedelta(seconds=2)
            delay = min(max((wait_until - now5).total_seconds(), 0.0), 45.0)
            self.log(f"waiting {delay:.0f}s to reach TTL expiry")
            time.sleep(delay)
            now5 = utc_now()
        snap3 = self.db_snapshot()
        lease3 = next(r for r in snap3["leases"] if r["task_id"] == "T-LEGACY-003")
        appr3 = next(r for r in snap3["approvals"] if r["approval_id"] == "A-LEGACY-PENDING")
        self.result["u5"] = {
            "scope": "real stop (backup --leave-stopped) + restart (up) with short 30s lease/approval TTL; "
                     "DB-level observation after restart; no long downtime beyond this window; decision API not attempted",
            "leaseExpiresAt": lease3["expires_at"],
            "approvalExpiresAt": appr3["expires_at"],
            "checkedAt": iso(now5),
            "leaseExpiresAtUnchanged": lease3["expires_at"] == pre_lease["expires_at"],
            "approvalExpiresAtUnchanged": appr3["expires_at"] == pre_approval["expires_at"],
            "approvalRevUnchanged": appr3["approval_rev"] == pre_approval["approval_rev"],
            "boundDigestUnchanged": appr3["bound_digest"] == pre_approval["bound_digest"],
            "approvalStateStillPending": appr3["state"] == "PENDING",
            "leaseWallClockExpired": now5 >= lease_exp,
            "approvalWallClockExpired": now5 >= approval_exp,
            "leaseHolderEpochUnchanged": (lease3["holder"], lease3["epoch"]) == (pre_lease["holder"], pre_lease["epoch"]),
            "downtimeStart": iso(downtime_start),
            "upgradeRestartAt": iso(upgrade_time),
            "codeRefs": [
                "services/coordinator/service.py:68 LEASE_SECONDS=45",
                "services/coordinator/service.py:3284 heartbeat extends lease only when a heartbeat is processed",
                "services/coordinator/service.py:10808-10809 lease expiry -> LEASE_INVALID on claim",
                "services/coordinator/service.py:5696 approval expiry -> Expired('approval has expired') on decision",
            ],
        }
        self.require("U5 lease expires_at unchanged across real stop/restart", self.result["u5"]["leaseExpiresAtUnchanged"])
        self.require("U5 approval expires_at/rev/bound_digest unchanged", self.result["u5"]["approvalExpiresAtUnchanged"] and self.result["u5"]["approvalRevUnchanged"] and self.result["u5"]["boundDigestUnchanged"])
        self.require("U5 wall clock expired during/after real downtime", self.result["u5"]["leaseWallClockExpired"] and self.result["u5"]["approvalWallClockExpired"])
        self.require("U5 approval state still PENDING (no auto-extend/expire mutation)", self.result["u5"]["approvalStateStillPending"])

        # ---- 8. restore.py --yes rollback + old image tags ----------------
        self.log("== Rollback: restore.py --yes + old image tags ==")
        self.write_env(coordinator_image=self.old_tags["coordinator"], node_image=self.old_tags["node-runner"])
        restore_base = [
            sys.executable, "deploy/scripts/restore.py",
            "--from", str(backup_dir),
            "--compose-file", "deploy/compose.yaml",
            "--compose-file", "deploy/tests/smoke/compose.smoke.yaml",
            "--env-file", str(self.env_file), "--project-name", self.project,
            "--safety-backup-dir", str(self.safety),
        ]
        t_r = time.monotonic()
        restore_proc = self.run(restore_base + ["--yes"], timeout=360, quiet=True)
        restore_elapsed = round(time.monotonic() - t_r, 1)
        safety_sets = sorted(self.safety.glob("pre-restore-*"))
        self.require("pre-restore safety backup created", len(safety_sets) == 1, [p.name for p in safety_sets])
        safety_dir = safety_sets[0]
        safety_manifest = json.loads((safety_dir / "manifest.json").read_text())
        self._manifest_texts["maintenance-safety-manifest.json"] = (safety_dir / "manifest.json").read_text()
        self.result["restore"] = {
            "elapsedSeconds": restore_elapsed,
            "safetySet": safety_dir.name,
            "safetyManifestSha256": s10.sha256_bytes((safety_dir / "manifest.json").read_bytes()),
            "safetyKind": safety_manifest.get("kind"),
            "stdoutSaysRestarted": "restarted services: coordinator, node-runner" in restore_proc.stdout,
            "stdoutSaysSafety": "pre-restore safety backup created" in restore_proc.stdout,
        }
        self.require("restore --yes exited 0", restore_proc.returncode == 0)
        self.require("restore created pre-restore safety backup", self.result["restore"]["safetyKind"] == "pre-restore" and self.result["restore"]["stdoutSaysSafety"])
        self.require("restore restarted coordinator+node-runner", self.result["restore"]["stdoutSaysRestarted"])

        # containers restarted by restore still have the new image config; roll back to old tags.
        # Remove the restored/new-tag containers first so `up` just creates fresh old-tag
        # containers (avoids compose rename/recreate churn after the tag reverse).
        self.dc("rm", "-sf", "coordinator", "node-runner", timeout=180, check=False, quiet=True)
        self.dc("up", "-d", "--wait", "--wait-timeout", "300", "coordinator", "node-runner", timeout=360, quiet=True)
        restored_states = self.wait_healthy(120)
        restore_time = utc_now()
        self.result["rollback"] = {
            "elapsedSeconds": round(time.monotonic() - t_r, 1),
            "states": {s: [st.get("state"), st.get("health"), st.get("image"), st.get("id")] for s, st in restored_states.items()},
            "allHealthy": self.all_healthy(restored_states),
            "coordinatorImage": restored_states["coordinator"].get("image"),
            "nodeRunnerImage": restored_states["node-runner"].get("image"),
            "oldImagesRestored": restored_states["coordinator"].get("image") == self.old_tags["coordinator"]
            and restored_states["node-runner"].get("image") == self.old_tags["node-runner"],
            "note": "restore.py restarts existing containers (compose start); old image tags applied via `up -d --wait` (recreate after restore).",
        }
        self.require("all 5 healthy after restore + old image tags", self.all_healthy(restored_states), restored_states)
        self.require("coordinator/node-runner back on old image tags", self.result["rollback"]["oldImagesRestored"])

        time.sleep(4)
        snap4 = self.db_snapshot()
        task_ids4 = [r["task_id"] for r in snap4.get("tasks", [])]
        stable4 = s10.snapshot_hash(self._stable_snapshot(snap4))
        # which tables differ pre-backup vs post-restore? (expect nodes heartbeat only)
        tables_all = sorted(set(snap1) | set(snap4))
        differing = [
            t for t in tables_all
            if s10.snapshot_hash({"t": snap1.get(t, [])}) != s10.snapshot_hash({"t": snap4.get(t, [])})
        ]
        self.result["postRestore"] = {
            "stableHash": stable4,
            "stableHashMatchesPreBackup": stable4 == pre_hash,
            "tablesDifferingVsPreBackup": differing,
            "upgradeMarkerGone": "T-STAGE11-UPGRADE-WRITE" not in task_ids4,
            "taskIds": task_ids4,
            "versions": [r["version"] for r in snap4.get("schema_migrations", [])],
            "approvalState": next(r for r in snap4["approvals"] if r["approval_id"] == "A-LEGACY-PENDING")["state"],
            "commandStatuses": {r["command_id"]: r["status"] for r in snap4.get("commands", [])},
            "nodeLastSeen": next((r.get("last_seen") for r in snap4.get("nodes", []) if r.get("node_id") == "N9"), None),
        }
        self.require("post-restore stable snapshot == pre-backup", stable4 == pre_hash)
        self.require("post-upgrade marker gone after restore", self.result["postRestore"]["upgradeMarkerGone"])
        self.require("post-restore DB has versions 1..19", self.result["postRestore"]["versions"] == list(range(1, 20)))
        code, body = self.edge("/api/v1/health")
        self.require("edge health 200 after rollback", code == 200 and '"status": "ok"' in body, code)
        code, task_ids = self.edge_task_ids()
        self.require("edge tasks 200 after rollback & marker absent", code == 200 and "T-STAGE11-UPGRADE-WRITE" not in task_ids and "T-LEGACY-001" in task_ids, task_ids)

        # safety backup had the post-upgrade marker
        safety_marker = self._extract_safety_marker(safety_dir)
        self.result["restore"]["safetyContainsUpgradeMarker"] = safety_marker
        self.require("safety backup captured post-upgrade state (marker present)", safety_marker)

        # ---- 9. cleanup ---------------------------------------------------
        self.log("== Cleanup ==")
        self.cleanup()
        self.require("temp project has no remaining containers/volumes/networks",
                     all(not v for v in self.result.get("cleanup", {}).get("projectResourcesAfter", {}).values()),
                     self.result.get("cleanup"))
        self.require("temp image tags removed; original images intact",
                     self.result.get("cleanup", {}).get("tempImageTagsRemoved") == []
                     and all(k in self._original_image_ids for k in ("coordinator", "web", "node-runner"))
                     and self.result.get("cleanup", {}).get("originalImagesIntact") is True,
                     self.result.get("cleanup"))

    def _stable_snapshot(self, snapshot: dict) -> dict:
        """All logical tables except nodes (live heartbeat mutates last_seen)."""
        return {k: v for k, v in snapshot.items() if k != "nodes"}

    def _extract_safety_marker(self, safety_dir: Path) -> bool:
        target = self.tmp / "safety_extract"
        target.mkdir(exist_ok=True)
        archive = safety_dir / "coordinator-data.tar.gz"
        if not archive.is_file():
            return False
        try:
            with tarfile.open(archive, "r:gz") as tf:
                tf.extractall(target)
            db = next(target.rglob("coordinator.sqlite3"), None)
            if db is None:
                return False
            conn = sqlite3.connect(str(db))
            try:
                row = conn.execute("SELECT COUNT(*) FROM tasks WHERE task_id='T-STAGE11-UPGRADE-WRITE'").fetchone()
                return bool(row[0])
            finally:
                conn.close()
        except Exception as error:
            self.log(f"safety marker check warning: {error}")
            return False

    def cleanup(self) -> None:
        if self._cleanup_done:
            return
        self._cleanup_done = True
        try:
            self.dc("down", "-v", "--remove-orphans", timeout=240, check=False, quiet=True)
        except Exception as error:
            self.log(f"cleanup warning: {error}")
        for tag in self._temp_tags:
            self.docker(["rmi", tag], check=False, quiet=True)
        resources = self.project_resources()
        intact = True
        for key, image_id in self._original_image_ids.items():
            got = self.docker(["image", "inspect", "--format", "{{.Id}}", COORD_IMAGE if key == "coordinator" else (WEB_IMAGE if key == "web" else NODE_IMAGE)],
                              check=False, quiet=True).stdout.strip()
            intact = intact and got == image_id
        self.result["cleanup"] = {
            "projectResourcesAfter": resources,
            "tempImageTagsRemoved": [t for t in self._temp_tags if self.docker(["image", "inspect", t], check=False, quiet=True).returncode == 0],
            "originalImagesIntact": intact,
            "tempDirRemoved": False,
        }
        if not self.keep_temp:
            try:
                shutil.rmtree(self.tmp)
                self.result["cleanup"]["tempDirRemoved"] = True
            except OSError:
                pass

    def write_evidence(self) -> None:
        self.result["summary"] = {
            "checksTotal": len(self.checks),
            "checksPassed": sum(1 for c in self.checks if c["ok"]),
            "checksFailed": sum(1 for c in self.checks if not c["ok"]),
            "allPassed": all(c["ok"] for c in self.checks),
            "durationSeconds": round((utc_now() - self.started).total_seconds(), 1),
        }
        self.result["checks"] = self.checks
        self.result["finishedAt"] = iso(utc_now())
        sanitized = json.loads(self.sanitize(json.dumps(self.result, ensure_ascii=False)))
        (self.evidence_dir / "maintenance-window-drill.json").write_text(
            json.dumps(sanitized, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        )
        (self.evidence_dir / "maintenance-window-drill.log").write_text(
            self.sanitize("\n".join(self.log_lines)) + "\n"
        )
        for name, text in self._manifest_texts.items():
            (self.evidence_dir / name).write_text(self.sanitize(text))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-temp", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    drill = Drill11(keep_temp=args.keep_temp, verbose=args.verbose)
    drill.evidence_dir.mkdir(mode=0o700, parents=True)
    status = 0
    try:
        drill.run_drill()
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
        print(f"Stage 11B drill PASS: {sum(1 for c in drill.checks if c['ok'])}/{len(drill.checks)} checks")
    else:
        print(f"Stage 11B drill FAIL: {sum(1 for c in drill.checks if c['ok'])}/{len(drill.checks)} checks")
    print(f"  evidence: {drill.evidence_dir.relative_to(ROOT)}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
