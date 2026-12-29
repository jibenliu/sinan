#!/usr/bin/env python3
"""Stage 12B — Claude in-container deployed-stack P4 real-model cancel E2E (opt-in).

Isolated temp compose project with the REAL deploy stack:
`deploy/compose.yaml` + `deploy/tests/smoke/compose.smoke.yaml` (auth-stub edge)
+ `deploy/tests/smoke/compose.real-model-claude.yaml` (Claude in-container
production posture: non-root node-runner, acceptEdits + guard; temp `claude_auth`
Docker secret built from the host Claude CLI auth env — never printed).

Flow: `up -d --wait` (coordinator/web/oauth2-proxy-auth-stub/caddy/node-runner)
→ node N3 heartbeat (harness claude) → create task via the Caddy edge (long
no-tools ~3500-word essay) → wait active PREPARING → snapshot → POST P4
CANCEL_RUN through the edge → 202/PENDING/STOPPING → Claude SIGINT /
ClaudeInterrupted → START_RUN REJECTED (never APPLIED), CANCEL_RUN APPLIED D4
receipt, STOPPING→CANCELLED, run CLOSED, lease released, outbox/events →
raw evidence + validator + secret scan → cleanup.

Usage:
    AC_RUN_REAL_MODEL=1 python3 deploy/tests/smoke/run_claude_deployed_p4_cancel.py
    ... --claude-auth-file PATH --evidence-dir DIR --keep

Requires Docker, curl, openssl, local images `agentconsistency/*:1.0.0-pilot`.
Opt-in: invokes a real Claude CLI turn and consumes real model quota.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEPLOY = ROOT / "deploy"
SMOKE = DEPLOY / "tests" / "smoke"
CONTROL_EVIDENCE = ROOT / ".artifacts" / "control-plane"
COORD_IMAGE = "agentconsistency/coordinator:1.0.0-pilot"
WEB_IMAGE = "agentconsistency/web:1.0.0-pilot"
NODE_IMAGE = "agentconsistency/node-runner:1.0.0-pilot"
COMPOSE_FILES = [
    str(DEPLOY / "compose.yaml"),
    str(SMOKE / "compose.smoke.yaml"),
    str(SMOKE / "compose.real-model-claude.yaml"),
]
ALICE_COOKIE = "sinan_smoke=alice@example.com; sinan_smoke_groups=P9"
CAROL_COOKIE = "sinan_smoke=carol@example.com; sinan_smoke_groups=P9"
SERVICES = ["coordinator", "node-runner", "web", "oauth2-proxy", "caddy"]


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(moment: datetime | None = None) -> str:
    return (moment or utc_now()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_ms() -> int:
    return int(time.time() * 1000)


def parse_claude_auth(source: Path) -> tuple[dict[str, str], str, str, int]:
    """Extract allowlisted Claude CLI auth env values (never log values)."""
    raw = source.read_text(encoding="utf-8")
    env: dict[str, str] = {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("env"), dict):
        env = {k: v for k, v in parsed["env"].items() if isinstance(v, str) and v}
    else:
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    allowed = [
        "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
        "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL",
        "ANTHROPIC_SMALL_FAST_MODEL", "CLAUDE_CODE_OAUTH_TOKEN",
        "CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    ]
    values: dict[str, str] = {}
    for key in allowed:
        value = env.get(key)
        if value:
            if "\n" in value or "\r" in value:
                raise SystemExit(f"{key} must be single-line")
            values[key] = value
    if not any(k in env for k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")):
        raise SystemExit("no Claude credential found in auth source")
    base = env.get("ANTHROPIC_BASE_URL", "")
    host = base.split("//", 1)[-1].split("/", 1)[0] if base else ""
    model = env.get("ANTHROPIC_MODEL", "")
    return values, host, model, len(values)


DB_SNAPSHOT_PY = r"""
import json, sqlite3, sys, time
task_id = sys.argv[1]
conn = sqlite3.connect("/var/lib/agentconsistency/coordinator/coordinator.sqlite3")
conn.row_factory = sqlite3.Row

def rows(query, args=()):
    return [dict(r) for r in conn.execute(query, args)]

payload = {
    "capturedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "tasks": rows("SELECT * FROM tasks WHERE task_id = ?", (task_id,)),
    "commands": rows("SELECT * FROM commands WHERE task_id = ? ORDER BY rowid ASC", (task_id,)),
    "runs": rows("SELECT * FROM runs WHERE task_id = ? ORDER BY rowid ASC", (task_id,)),
    "leases": rows("SELECT * FROM leases WHERE task_id = ?", (task_id,)),
    "approvals": rows("SELECT * FROM approvals WHERE task_id = ? ORDER BY rowid ASC", (task_id,)),
    "outbox": rows("SELECT * FROM outbox ORDER BY outbox_id ASC"),
    "runEvents": rows("SELECT * FROM run_events WHERE task_id = ? ORDER BY seq ASC", (task_id,)),
}
print(json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")))
"""

NODE_SNAPSHOT_PY = r"""
import json, os, sqlite3, time
path = os.environ.get("AC_NODE_STORE") or "/var/lib/agentconsistency/node/node.sqlite3"
conn = sqlite3.connect(path, timeout=5)
conn.row_factory = sqlite3.Row

def rows(query, args=()):
    return [dict(r) for r in conn.execute(query, args)]

meta = {r["key"]: r["value"] for r in rows("SELECT * FROM node_meta")}
lease = {}
if meta.get("current_lease"):
    try:
        lease = json.loads(meta["current_lease"])
    except json.JSONDecodeError:
        lease = {"raw": meta["current_lease"]}
events = []
for row in rows("SELECT * FROM node_events ORDER BY seq ASC"):
    payload = row.get("payload_json")
    try:
        payload = json.loads(payload)
    except (TypeError, json.JSONDecodeError):
        pass
    events.append({"seq": row.get("seq"), "eventType": row.get("event_type"),
                   "payload": payload, "createdAt": row.get("created_at")})
inbox = []
for row in rows("SELECT * FROM node_inbox ORDER BY created_at ASC"):
    receipt = row.get("receipt_json")
    try:
        receipt = json.loads(receipt) if receipt else None
    except json.JSONDecodeError:
        pass
    payload = row.get("payload_json")
    try:
        payload = json.loads(payload) if payload else None
    except json.JSONDecodeError:
        pass
    inbox.append({"commandId": row.get("command_id"), "status": row.get("status"),
                  "payload": payload, "receipt": receipt,
                  "claimedAt": row.get("created_at"), "updatedAt": row.get("updated_at")})
print(json.dumps({"capturedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  "currentLease": lease, "events": events,
                  "eventTypes": [e["eventType"] for e in events], "inbox": inbox},
                 sort_keys=True, default=str, separators=(",", ":")))
"""


class ClaudeP4Drill:
    def __init__(self, *, cancel_kind: str, auth_file: Path, evidence_dir: Path,
                 keep: bool = False, verbose: bool = False, wait_timeout: int = 240) -> None:
        self.cancel_kind = cancel_kind
        self.auth_source = auth_file
        self.evidence_dir = evidence_dir
        self.keep = keep
        self.verbose = verbose
        self.wait_timeout = wait_timeout
        self.started = utc_now()
        self.stamp = self.started.strftime("%Y%m%dT%H%M%SZ")
        self.tmp = Path.home() / ".cache" / f"sinan-stage12-claude-p4-{self.stamp}-{os.getpid()}"
        self.project = f"s12claude{self.stamp.lower()}{os.getpid()}"
        self.host = "sinan.stage12.test"
        self.port_http = 0
        self.port_https = 0
        self.subnet = ""
        self.env_file = self.tmp / "stage12.env"
        self.log_lines: list[str] = []
        self.checks: list[dict] = []
        self.auth_env_path: Path | None = None
        self.secret_values: list[str] = []
        self.node_token = ""
        self.result: dict = {
            "stage": "12B", "kind": "deployed-stack Claude in-container P4 cancel E2E",
            "startedAt": iso(self.started), "cancelKind": cancel_kind, "harness": "claude",
            "layer": "deployed stack: Caddy/auth-stub edge + coordinator/web/oauth2-proxy/node-runner containers; "
                     "in-container Claude CLI (production node-runner posture); temp compose project",
            "productionTouched": False,
            "checks": [], "summary": {},
        }
        self._cleanup_done = False

    def log(self, message: str) -> None:
        self.log_lines.append(message)
        if self.verbose:
            print(message, flush=True)

    def sanitize(self, text: str) -> str:
        text = text.replace(str(self.tmp), "<DRILL_TMP>")
        text = text.replace(str(Path.home()), "$HOME")
        return text

    def check(self, name: str, ok: bool, detail: object = "") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        self.log(("[PASS] " if ok else "[FAIL] ") + name + (f" — {detail}" if detail else ""))
        return bool(ok)

    def require(self, name: str, ok: bool, detail: object = "") -> None:
        if not self.check(name, ok, detail):
            raise RuntimeError(f"check failed: {name} ({detail})")

    # ---- subprocess helpers ---------------------------------------------
    def run(self, cmd: list[str], *, timeout: int = 300, check: bool = True,
            stdin_text: str | None = None, quiet: bool = False) -> subprocess.CompletedProcess:
        self.log("$ " + " ".join(cmd))
        proc = subprocess.run(cmd, cwd=str(ROOT), text=True, input=stdin_text,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout, check=False)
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
        cmd = ["docker", "compose", "-p", self.project, "--env-file", str(self.env_file)]
        for f in COMPOSE_FILES:
            cmd += ["-f", f]
        cmd += list(args)
        return self.run(cmd, timeout=timeout, check=check, quiet=quiet, stdin_text=stdin_text)

    def docker(self, args: list[str], *, timeout: int = 180, check: bool = True, quiet: bool = False):
        return self.run(["docker", *args], timeout=timeout, check=check, quiet=quiet)

    # ---- environment -----------------------------------------------------
    def pick_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    def pick_subnet(self) -> str:
        used: set[str] = set()
        ids = self.docker(["network", "ls", "-q"], quiet=True).stdout.split()
        if ids:
            out = self.docker(["network", "inspect", "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", *ids], quiet=True).stdout
            used = {p for p in out.split() if p}
        for third in range(248, 231, -1):
            candidate = f"172.31.{third}.0/24"
            if candidate not in used:
                return candidate
        raise RuntimeError("no free subnet found")

    def setup(self) -> None:
        if os.environ.get("AC_RUN_REAL_MODEL") != "1":
            print("error: refusing without AC_RUN_REAL_MODEL=1 (real Claude CLI quota).", file=sys.stderr)
            raise SystemExit(2)
        self.tmp.mkdir(parents=True, mode=0o700)
        for name in ("tls", "secrets", "logs"):
            (self.tmp / name).mkdir(mode=0o700)
        self.port_http = self.pick_port()
        self.port_https = self.pick_port()
        self.subnet = self.pick_subnet()
        self.evidence_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        # host Claude auth env -> private temp dotenv (values never logged/evidence)
        values, base_host, model, key_count = parse_claude_auth(self.auth_source)
        auth_dir = self.tmp / "auth"
        auth_dir.mkdir(mode=0o700)
        self.auth_env_path = auth_dir / "claude-auth.env"
        self.auth_env_path.write_text("\n".join(f"{k}={v}" for k, v in values.items()) + "\n")
        os.chmod(self.auth_env_path, 0o600)
        self.secret_values = [v for v in values.values() if len(v) >= 8]

        host = self.host
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", str(self.tmp / "tls" / "privkey.pem"),
             "-out", str(self.tmp / "tls" / "fullchain.pem"),
             "-days", "2", "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host}"],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        os.chmod(self.tmp / "tls" / "privkey.pem", 0o600)
        secrets_dir = self.tmp / "secrets"
        (secrets_dir / "oauth2-client-secret").write_text("stage12-client-secret-not-real")
        (secrets_dir / "oauth2-cookie-secret").write_bytes(os.urandom(32))
        self.node_token = secrets.token_hex(32)
        (secrets_dir / "node-token").write_text(self.node_token)
        (secrets_dir / "node-tokens").write_text(json.dumps({"N3": self.node_token}) + "\n")
        (secrets_dir / "node.env").write_text("")
        (secrets_dir / "oauth2-proxy.env").write_text("")
        for p in secrets_dir.iterdir():
            os.chmod(p, 0o600)
        self.secret_values += [self.node_token]
        self.result["environment"] = {
            "host": host, "httpPort": self.port_http, "httpsPort": self.port_https,
            "composeProject": self.project, "edgeSubnet": self.subnet,
            "composeFiles": ["deploy/compose.yaml", "deploy/tests/smoke/compose.smoke.yaml",
                             "deploy/tests/smoke/compose.real-model-claude.yaml"],
            "claude": {"authSource": "host ~/.claude/settings.json env (temp hidden copy)",
                       "keyCount": key_count, "baseHost": base_host, "model": model,
                       "note": "third-party Anthropic-compatible gateway from host Claude CLI settings; not Anthropic-hosted Claude"},
            "images": {"coordinator": COORD_IMAGE, "web": WEB_IMAGE, "node": NODE_IMAGE},
            "nodeHarness": "claude", "claudePermissionMode": "acceptEdits",
            "nodeId": "N3", "nodeRunnerPosture": "production node-runner posture (non-root UID 10001; no added caps; default seccomp/AppArmor)",
        }
        self.write_env()

    def write_env(self) -> None:
        template = (DEPLOY / ".env.example").read_text()
        overrides = {
            "AC_COMPOSE_PROJECT": self.project,
            "AC_PUBLIC_HOST": self.host,
            "AC_PUBLIC_URL": f"https://{self.host}",
            "AC_HTTP_BIND": "127.0.0.1", "AC_HTTP_PORT": str(self.port_http),
            "AC_HTTPS_BIND": "127.0.0.1", "AC_HTTPS_PORT": str(self.port_https),
            "AC_EDGE_SUBNET": self.subnet,
            "AC_TLS_CERT_DIR": str(self.tmp / "tls"),
            "AC_SECRETS_DIR": str(self.tmp / "secrets"),
            "AC_OIDC_ISSUER_URL": "https://idp.smoke.test/realms/pilot",
            "AC_OIDC_CLIENT_ID": "sinan-stage12-claude",
            "AC_OIDC_EMAIL_DOMAINS": "smoke.test",
            "AC_OIDC_GROUPS_CLAIM": "groups",
            "AC_NODE_SOURCE_HOST_PATH": str(ROOT / "examples" / "demo" / "repo"),
            "AC_NODE_ASSERTIONS_HOST_PATH": str(ROOT / "examples" / "demo"),
            "AC_NODE_ASSERTION_PACKS": "/srv/source/assertions/ac01.json",
            "AC_NODE_ENV_FILE": str(self.tmp / "secrets" / "node.env"),
            "AC_OAUTH2_PROXY_ENV_FILE": str(self.tmp / "secrets" / "oauth2-proxy.env"),
            "AC_NODE_HARNESS": "claude",
            "AC_NODE_MODEL": "",
            "AC_NODE_CLAUDE_PERMISSION_MODE": "acceptEdits",
            "AC_NODE_TURN_TIMEOUT": "300",
            "AC_NODE_POLL_SECONDS": "2",
            "AC_NODE_HEARTBEAT_SECONDS": "5",
            "AC_NODE_APPROVAL_TTL_SECONDS": "900",
            "AC_NODE_ID": "N3",
            "AC_NODE_PROJECT_ID": "P9",
            "AC_SMOKE_AUTH_STUB": str(SMOKE / "auth_stub.py"),
            "AC_REAL_MODEL_ENTRYPOINT_HOST_PATH": str(SMOKE / "real_model_entrypoint.sh"),
            "AC_REAL_MODEL_CLAUDE_AUTH_FILE": str(self.auth_env_path),
            "AC_APPROVER_SUBJECTS": "P9:carol@example.com,P9:erin@example.com",
            "AC_COORDINATOR_IMAGE": COORD_IMAGE, "AC_WEB_IMAGE": WEB_IMAGE, "AC_NODE_IMAGE": NODE_IMAGE,
        }
        lines, present = [], set()
        for line in template.splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key = line.split("=", 1)[0].strip()
                present.add(key)
                if key in overrides:
                    lines.append(f"{key}={overrides[key]}")
                    continue
            lines.append(line)
        for k, v in overrides.items():
            if k not in present:
                lines.append(f"{k}={v}")
        self.env_file.write_text("\n".join(lines) + "\n")
        os.chmod(self.env_file, 0o600)

    # ---- edge / views ----------------------------------------------------
    def edge(self, method: str, path: str, *, payload: object = None,
             cookie: str = CAROL_COOKIE, extra_headers: list[str] | None = None,
             timeout: int = 30) -> tuple[int, str]:
        cmd = ["curl", "-sk", "--resolve", f"{self.host}:{self.port_https}:127.0.0.1",
               "-X", method, "-H", f"Cookie: {cookie}", "-w", "\n__STATUS__%{http_code}"]
        if payload is not None:
            cmd += ["-H", "Content-Type: application/json", "--data-binary", json.dumps(payload, separators=(",", ":"))]
        for h in (extra_headers or []):
            cmd += ["-H", h]
        cmd.append(f"https://{self.host}:{self.port_https}{path}")
        proc = self.run(cmd, timeout=timeout, check=False, quiet=True)
        body, _, status = proc.stdout.rpartition("\n__STATUS__")
        code = int(status.strip()) if status.strip().isdigit() else 0
        if code not in (200, 201, 202):
            self.log(f"{method} {path} -> HTTP {code} (curl rc {proc.returncode})")
        return code, body

    def get_task(self, task_id: str) -> tuple[int, dict]:
        code, body = self.edge("GET", f"/api/v1/tasks/{task_id}")
        try:
            return code, json.loads(body)
        except Exception:
            return code, {}

    def get_task_raw(self, task_id: str) -> tuple[int, str]:
        return self.edge("GET", f"/api/v1/tasks/{task_id}")

    def service_states(self) -> dict:
        out = {}
        for service in SERVICES:
            ids = self.docker(
                ["ps", "-a", "-q", "--filter", f"label=com.docker.compose.project={self.project}",
                 "--filter", f"label=com.docker.compose.service={service}"],
                check=False, quiet=True,
            ).stdout.splitlines()
            cid = ids[0].strip() if ids else ""
            if not cid:
                out[service] = {"state": "missing"}
                continue
            info = json.loads(self.docker(["inspect", cid], quiet=True).stdout)[0]
            st = info.get("State", {})
            health = st.get("Health", {}).get("Status") if isinstance(st.get("Health"), dict) else None
            out[service] = {"id": cid[:12], "state": st.get("Status"), "health": health,
                            "image": info.get("Config", {}).get("Image")}
        return out

    def all_healthy(self, states: dict) -> bool:
        return all(states.get(s, {}).get("state") == "running" and states.get(s, {}).get("health") == "healthy"
                   for s in SERVICES)

    def wait_healthy(self, timeout: int = 120) -> dict:
        deadline = time.monotonic() + timeout
        states: dict = {}
        while time.monotonic() < deadline:
            states = self.service_states()
            if self.all_healthy(states):
                return states
            time.sleep(2)
        return states

    # ---- snapshots -------------------------------------------------------
    def snapshot_db(self, task_id: str) -> dict:
        out = self.dc("exec", "-T", "coordinator", "python3", "-", task_id,
                      timeout=120, quiet=True, stdin_text=DB_SNAPSHOT_PY).stdout
        return json.loads(out)

    def snapshot_node(self) -> dict:
        out = self.dc("exec", "-T", "node-runner", "python3", "-",
                      timeout=120, quiet=True, stdin_text=NODE_SNAPSHOT_PY).stdout
        return json.loads(out)

    def write_json(self, name: str, data: object) -> None:
        (self.evidence_dir / name).write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")

    # ---- main ------------------------------------------------------------
    def run_flow(self) -> None:
        self.setup()
        self.result["gitHead"] = self.run(["git", "rev-parse", "--short", "HEAD"], quiet=True).stdout.strip()
        git_status = self.run(["git", "status", "--short"], quiet=True).stdout.splitlines()
        self.result["gitStatusCount"] = len(git_status)
        self.result["dockerServer"] = self.docker(["version", "--format", "{{.Server.Version}}"], quiet=True).stdout.strip()

        self.log("== up -d --wait (coordinator, web, oauth2-proxy auth-stub, caddy, node-runner/claude) ==")
        t0 = time.monotonic()
        self.dc("up", "-d", "--wait", "--wait-timeout", "300", *SERVICES, timeout=360, quiet=True)
        states = self.wait_healthy(120)
        self.result["start"] = {"elapsedSeconds": round(time.monotonic() - t0, 1), "states": states,
                                "allHealthy": self.all_healthy(states)}
        self.require("all 5 services healthy after up -d --wait", self.all_healthy(states),
                     {s: [states[s].get("state"), states[s].get("health")] for s in SERVICES})

        # wait for node N3 heartbeat registration with harness=claude
        node_row = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            out = self.dc("exec", "-T", "coordinator", "python3", "-",
                          quiet=True, stdin_text=(
                              "import sqlite3,json\nc=sqlite3.connect('/var/lib/agentconsistency/coordinator/coordinator.sqlite3')\n"
                              "c.row_factory=sqlite3.Row\nprint(json.dumps([dict(r) for r in c.execute(\"SELECT node_id,project_id,harness,last_seen FROM nodes WHERE node_id='N3'\")]))\n"
                          )).stdout.strip().splitlines()[-1]
            rows = json.loads(out)
            if rows and rows[0].get("harness") == "claude":
                node_row = rows[0]
                break
            time.sleep(1)
        self.result["start"]["nodeRegistration"] = node_row
        self.require("node N3 registered with harness=claude", bool(node_row), node_row)

        # ---- create disposable task through the Caddy edge ---------------
        self.log("== create disposable long-essay task through the edge ==")
        golden = json.loads((ROOT / "quality" / "fixtures" / "t42" / "goldens" / "messages" / "p2-task-create.request.json").read_text())
        nonce = int(time.time())
        golden["clientTaskId"] = f"stage12-claude-{self.cancel_kind.lower()}-{nonce}"
        golden["projectId"] = "P9"
        golden["nodeId"] = "N3"
        golden["harness"] = "claude"
        golden["mode"] = "MANAGED_WRITE"
        golden["capabilityRef"] = "K1"
        goal = golden["goal"]
        goal["instructionRef"] = (
            "Do not use any tools. Do not create or modify any files. This is a "
            "timeliness experiment for cancellation; the allowed-objects note is "
            "for a later step only. Start writing immediately. Write a detailed "
            "essay of about 3500 words explaining how ocean tides work, their "
            "astronomical causes and their daily patterns. Include the full essay "
            "in one response."
        )
        goal["allow"] = [goal["allow"][0]]
        goal["deny"] = []
        goal["acceptanceRefs"] = ["AC01"]
        code, body = self.edge("POST", "/api/v1/tasks", payload=golden,
                               extra_headers=[f"Idempotency-Key: stage12-claude-create-{nonce}"])
        self.write_json("task-create-response.json", {"status": code, "body": json.loads(body) if body else None})
        self.require("task create through edge -> 201", code == 201, code)
        created = json.loads(body)
        task_id = created.get("taskId")
        startup_cmd_id = created.get("commandId")
        self.require("task create returned taskId + startup commandId", bool(task_id and startup_cmd_id), (task_id, startup_cmd_id))
        self.log(f"task {task_id} startup {startup_cmd_id}")

        # ---- wait for active PREPARING turn ------------------------------
        self.log("== wait for real Claude START_RUN turn to enter PREPARING ==")
        started_at, started_ms = iso(), now_ms()
        deadline = time.monotonic() + self.wait_timeout
        phase = ""
        detail: dict = {}
        while time.monotonic() < deadline:
            c, detail = self.get_task(task_id)
            phase = detail.get("phase", "")
            if c != 200:
                raise RuntimeError(f"task detail HTTP {c}")
            if phase == "PREPARING":
                break
            if phase in ("WAITING_DECISION", "HOLDING", "VERIFYING", "AWAITING_ACCEPTANCE", "DONE", "FAILED", "BLOCKED", "CANCELLED"):
                self.log(f"real turn ended before P4 cancel (phase {phase})")
                raise RuntimeError(f"turn ended before P4 cancel: {phase}")
            time.sleep(0.25)
        self.require("real Claude turn reached PREPARING", phase == "PREPARING", phase)
        self.write_json("task-active-before-delay.json", detail)
        # Let the real model start generating; long no-tools essay keeps it in flight.
        time.sleep(0.6)
        c, detail = self.get_task(task_id)
        phase = detail.get("phase", "")
        self.require("real Claude turn still PREPARING at P4 time", c == 200 and phase == "PREPARING", phase)
        self.write_json("task-active-at-p4.json", detail)
        task_rev = str(detail.get("rev"))
        run_id = detail.get("currentRunId")
        epoch = detail.get("currentRunEpoch")
        self.require("task detail has rev/run/epoch", bool(task_rev and run_id and epoch), (task_rev, run_id, epoch))

        self.write_json("db-active.json", self.snapshot_db(task_id))
        self.write_json("node-local-active.json", self.snapshot_node())

        # ---- POST P4 cancel/stop through the Caddy edge ------------------
        self.log(f"== POST P4 {self.cancel_kind} through the Caddy edge ==")
        payload = {"expectedTaskRev": task_rev, "runId": run_id, "epoch": epoch,
                   "kind": self.cancel_kind, "reason": "Stage 12 deployed-stack Claude P4 real-model cancel E2E"}
        p4_at, p4_ms = iso(), now_ms()
        code, body = self.edge("POST", f"/api/v1/tasks/{task_id}/commands", payload=payload,
                               extra_headers=[f"Idempotency-Key: stage12-claude-p4-{nonce}"])
        self.write_json("p4-post-response.json", json.loads(body) if body else {"status": code})
        self.require(f"P4 {self.cancel_kind} accepted -> 202 PENDING STOPPING",
                     code == 202 and json.loads(body).get("status") == "PENDING"
                     and json.loads(body).get("phase") == "STOPPING"
                     and json.loads(body).get("kind") == self.cancel_kind,
                     (code, body[:400]))
        p4 = json.loads(body)
        cancel_cmd_id = p4.get("commandId")
        self.require("P4 response has commandId", bool(cancel_cmd_id), p4)

        # Immediate STOPPING snapshot (may race with a fast control step).
        code, stopping_raw = self.get_task_raw(task_id)
        (self.evidence_dir / "task-stopping.json").write_text(stopping_raw + ("\n" if not stopping_raw.endswith("\n") else ""))
        stopping_phase = ""
        try:
            stopping_phase = json.loads(stopping_raw).get("phase", "")
        except Exception:
            pass
        self.write_json("db-stopping.json", self.snapshot_db(task_id))
        self.write_json("node-local-stopping.json", self.snapshot_node())

        # ---- wait for CANCELLED ------------------------------------------
        self.log("== wait for STOPPING -> CANCELLED ==")
        phases = ["STOPPING"]
        if stopping_phase:
            phases.append(stopping_phase)
        deadline2 = time.monotonic() + 120
        final_detail: dict = {}
        while time.monotonic() < deadline2:
            c, final_detail = self.get_task(task_id)
            phase = final_detail.get("phase", "")
            if phase and phase not in phases:
                phases.append(phase)
            if phase == "CANCELLED":
                break
            if phase in ("FAILED", "BLOCKED"):
                raise RuntimeError(f"task entered {phase} while waiting for CANCELLED")
            time.sleep(0.2)
        self.require("task reached CANCELLED", phase == "CANCELLED", (phase, phases))
        finished_at, finished_ms = iso(), now_ms()
        (self.evidence_dir / "task-final.json").write_text(json.dumps(final_detail, indent=2, sort_keys=True) + "\n")

        code, events_raw = self.edge("GET", f"/api/v1/tasks/{task_id}/events?limit=100")
        self.require("task events read -> 200", code == 200, code)
        (self.evidence_dir / "task-events-final.json").write_text(events_raw + ("\n" if not events_raw.endswith("\n") else ""))
        code, manifests_raw = self.edge("GET", f"/api/v1/tasks/{task_id}/context-manifests?limit=100")
        self.require("context manifests read -> 200", code == 200, code)
        (self.evidence_dir / "context-manifests-final.json").write_text(manifests_raw + ("\n" if not manifests_raw.endswith("\n") else ""))

        db_final = self.snapshot_db(task_id)
        node_final = self.snapshot_node()
        self.write_json("db-final.json", db_final)
        self.write_json("node-local-final.json", node_final)
        (self.evidence_dir / "observed-phases.txt").write_text(",".join(phases) + "\n")

        # Command projections from coordinator DB
        rows = {r.get("command_id"): r for r in db_final.get("commands", [])}

        def projection(row: dict) -> dict:
            receipt = row.get("native_receipt_json")
            if isinstance(receipt, str) and receipt:
                try:
                    receipt = json.loads(receipt)
                except json.JSONDecodeError:
                    pass
            return {"commandId": row.get("command_id"), "taskId": row.get("task_id"),
                    "runId": row.get("run_id"), "epoch": None if row.get("epoch") is None else str(row.get("epoch")),
                    "kind": row.get("kind"), "status": row.get("status"), "nativeReceipt": receipt,
                    "claimedBy": row.get("claimed_by"), "createdAt": row.get("created_at"),
                    "source": "coordinator SQLite commands row (public edge blocks Q3 GET /commands/{id})"}

        for cid, name in ((startup_cmd_id, "command-startup-final.json"), (cancel_cmd_id, "command-cancel-final.json")):
            if cid not in rows:
                raise RuntimeError(f"missing command in db-final: {cid}")
            self.write_json(name, projection(rows[cid]))

        run_meta = {
            "startedAt": started_at, "p4PostedAt": p4_at, "finishedAt": finished_at,
            "elapsedMs": finished_ms - started_ms, "p4ToFinishedMs": finished_ms - p4_ms,
            "observedPhases": phases, "p4Kind": self.cancel_kind,
            "taskId": task_id, "runId": run_id, "epoch": epoch,
            "expectedTaskRevAtP4": task_rev, "startupCommandId": startup_cmd_id,
            "cancelCommandId": cancel_cmd_id, "harness": "claude", "layer": "deployed-stack in-container Claude",
            "p4PostedHttp": 202,
        }
        self.write_json("run-meta.json", run_meta)

        # ---- redacted service logs ---------------------------------------
        self.log("== collect redacted service logs ==")
        raw_logs = self.dc("logs", "--no-color", "caddy", "coordinator", "web", "oauth2-proxy", "node-runner",
                           timeout=120, check=False, quiet=True).stdout
        redacted = re.sub(r"eyJ[A-Za-z0-9._-]+", "<jwt>", raw_logs)
        redacted = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+", "<email>", redacted)
        redacted = re.sub(r"\b[A-Za-z0-9_-]{40,}\b", "<redacted>", redacted)
        (self.evidence_dir / "service-logs-redacted.txt").write_text(redacted)

        # ---- base validator (Stage 11 validator; same artifact shape) ----
        self.log("== run validate_p4_cancel_evidence.py ==")
        val_env = dict(os.environ)
        val_env["P4_EXPECTED_KIND"] = self.cancel_kind
        val = subprocess.run(
            [sys.executable, str(SMOKE / "validate_p4_cancel_evidence.py"), str(self.evidence_dir),
             str(self.auth_env_path), str(self.tmp / "secrets" / "node-token")],
            cwd=str(ROOT), text=True, capture_output=True, timeout=180, check=False, env=val_env,
        )
        try:
            validation = json.loads(val.stdout)
        except json.JSONDecodeError:
            validation = {"ok": False, "raw": val.stdout[-2000:], "stderr": val.stderr[-2000:]}
        self.write_json("validation-summary.json", validation)
        self.require("validate_p4_cancel_evidence.py ok (50 checks)", val.returncode == 0 and validation.get("ok") is True,
                     validation.get("failures", [])[:8] if isinstance(validation.get("failures"), list) else validation.get("raw"))
        self.result["validation"] = {"ok": validation.get("ok"), "checks": len(validation.get("checks", {})),
                                     "failures": validation.get("failures", [])}

        # ---- extra secret scan (per-value; validator's scan + ours) ------
        self.log("== extra secret scan ==")
        all_text = "\n".join(
            p.read_text(encoding="utf-8", errors="replace")
            for p in sorted(self.evidence_dir.rglob("*")) if p.is_file()
        )
        leaked = [i for i, v in enumerate(self.secret_values) if v and v in all_text]
        scan = {"valuesChecked": len(self.secret_values), "leakedValues": len(leaked),
                "jwtPrefixCount": all_text.count("eyJ"), "ok": not leaked and "eyJ" not in all_text}
        self.write_json("secret-scan.json", scan)
        self.require("no secret values / JWT prefix in evidence", scan["ok"], scan)

        # ---- cleanup -----------------------------------------------------
        self.log("== cleanup ==")
        self.cleanup()
        self.require("no project containers/volumes/networks remain",
                     all(not v for v in self.result.get("cleanup", {}).get("projectResourcesAfter", {}).values()),
                     self.result.get("cleanup"))
        self.require("temp auth/env/tls dir removed", self.result.get("cleanup", {}).get("tempDirRemoved") is True,
                     self.result.get("cleanup"))

        # ---- summary -----------------------------------------------------
        self.result["ids"] = {"taskId": task_id, "runId": run_id, "epoch": epoch,
                              "startupCommandId": startup_cmd_id, "cancelCommandId": cancel_cmd_id}
        self.result["timings"] = {"elapsedMs": run_meta["elapsedMs"], "p4ToFinishedMs": run_meta["p4ToFinishedMs"],
                                  "startedAt": started_at, "p4PostedAt": p4_at, "finishedAt": finished_at,
                                  "observedPhases": phases}
        self.result["finishedAt"] = finished_at
        self.result["checks"] = self.checks
        self.result["summary"] = {"checksTotal": len(self.checks),
                                  "checksPassed": sum(1 for c in self.checks if c["ok"]),
                                  "checksFailed": sum(1 for c in self.checks if not c["ok"]),
                                  "allPassed": all(c["ok"] for c in self.checks)}
        self.write_json("run-summary.json", self.result)

    def cleanup(self) -> None:
        if self._cleanup_done:
            return
        self._cleanup_done = True
        try:
            self.dc("down", "-v", "--remove-orphans", timeout=240, check=False, quiet=True)
        except Exception as error:
            self.log(f"cleanup warning: {error}")
        label = f"label=com.docker.compose.project={self.project}"

        def ids(args: list[str]) -> list[str]:
            return [x.strip() for x in self.docker([*args, "--filter", label], check=False, quiet=True).stdout.splitlines() if x.strip()]

        resources = {"containers": ids(["ps", "-a", "-q"]), "volumes": ids(["volume", "ls", "-q"]),
                     "networks": ids(["network", "ls", "-q"])}
        self.result["cleanup"] = {"projectResourcesAfter": resources, "tempDirRemoved": False}
        if not self.keep:
            try:
                shutil.rmtree(self.tmp)
                self.result["cleanup"]["tempDirRemoved"] = True
            except OSError:
                pass
        else:
            self.log(f"keep: temp dir {self.tmp}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cancel-kind", choices=["CANCEL_RUN", "REQUEST_STOP"], default="CANCEL_RUN")
    ap.add_argument("--claude-auth-file", type=Path, default=Path.home() / ".claude" / "settings.json")
    ap.add_argument("--evidence-dir", type=Path, help="new or empty directory for this run")
    ap.add_argument("--wait-timeout", type=int, default=240)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    if args.evidence_dir is None:
        CONTROL_EVIDENCE.mkdir(parents=True, exist_ok=True)
        args.evidence_dir = Path(tempfile.mkdtemp(
            prefix=f"claude-p4-{args.cancel_kind.lower()}-", dir=CONTROL_EVIDENCE
        ))
    elif args.evidence_dir.exists() and (
        not args.evidence_dir.is_dir() or any(args.evidence_dir.iterdir())
    ):
        ap.error("--evidence-dir must point to a new or empty directory")
    drill = ClaudeP4Drill(cancel_kind=args.cancel_kind, auth_file=args.claude_auth_file,
                          evidence_dir=args.evidence_dir, keep=args.keep, verbose=args.verbose,
                          wait_timeout=args.wait_timeout)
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
                }
                if drill.evidence_dir:
                    drill.evidence_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                    (drill.evidence_dir / "run-summary.json").write_text(
                        json.dumps(drill.result, indent=2, sort_keys=True, default=str) + "\n")
                    (drill.evidence_dir / "run.log").write_text(drill.sanitize("\n".join(drill.log_lines)) + "\n")
            except Exception as error:  # pragma: no cover
                print(f"evidence write error: {error}", file=sys.stderr)
    if status == 0:
        print(f"Stage 12B Claude deployed P4 {args.cancel_kind} PASS: {sum(1 for c in drill.checks if c['ok'])}/{len(drill.checks)} checks")
    else:
        print(f"Stage 12B Claude deployed P4 {args.cancel_kind} FAIL: {sum(1 for c in drill.checks if c['ok'])}/{len(drill.checks)} checks")
    if args.evidence_dir.is_relative_to(ROOT):
        print(f"  evidence: {args.evidence_dir.relative_to(ROOT)}")
    else:
        print("  evidence: see --evidence-dir")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
