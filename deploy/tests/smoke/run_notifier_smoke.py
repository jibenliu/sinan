#!/usr/bin/env python3
"""Focused live smoke for the optional `notify` profile (Round 3).

Exercises the real coordinator image + notifier module + migration 016 through
the production compose files and a test-only local webhook receiver:

* builds/starts coordinator + receiver (no Caddy/OIDC/node needed);
* seeds a real P9 task, START_RUN claim/receipt, P5 hold and A1 CORRECTION
  approval through the coordinator API (inside the coordinator container);
* runs the notifier via `docker compose --profile notify run ... --once
  --backfill` and verifies one `ApprovalOpened` POST to the local receiver
  (headers, payload whitelist, deep link, HMAC-SHA256 over raw body, logs);
* verifies `--status` JSON, disabled-empty-URL `--status`/`--once` behavior and
  that delivery leaves task/approval state unchanged;
* decides A3 CORRECTION=CORRECT and verifies incremental `ApprovalDecided`
  delivery without duplicating the earlier notification.

Test-only: the receiver, random webhook secret and temp env/TLS/secrets live
under ignored deploy/.smoke/ and are removed on success. Never part of
production. Run with the same ECR base-image env overrides as the other smokes.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOY_DIR = REPO_ROOT / "deploy"
SMOKE_DIR = Path(__file__).resolve().parent
PROJECT = "sinan-notifier-smoke"
PUBLIC_HOST = "sinan.notify.test"
PUBLIC_URL = f"https://{PUBLIC_HOST}"
RECEIVER_URL = "http://notify-receiver:8099/hook"
DEFAULT_WORK_DIR = DEPLOY_DIR / ".smoke" / "notifier-run"
DOCKER_BIN = os.environ.get("DOCKER_BIN", "docker")

FAILED = False
PASSED = 0


def pass_(message: str) -> None:
    global PASSED
    PASSED += 1
    print(f"  [PASS] {message}", flush=True)


def fail(message: str) -> None:
    raise RuntimeError(message)


def compose(
    work: Path,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    timeout: int = 300,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    command = [
        DOCKER_BIN,
        "compose",
        "-p",
        PROJECT,
        "--env-file",
        str(work / "notifier.env"),
        "-f",
        str(DEPLOY_DIR / "compose.yaml"),
        "-f",
        str(SMOKE_DIR / "compose.notifier-smoke.yaml"),
        *args,
    ]
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    result = subprocess.run(
        command,
        input=input_text,
        capture_output=True,
        text=True,
        env=full_env,
        timeout=timeout,
    )
    if check and result.returncode != 0:
        fail(
            f"command failed ({result.returncode}): {' '.join(args)}\n"
            f"stdout:\n{result.stdout[-2000:]}\nstderr:\n{result.stderr[-2000:]}"
        )
    return result


SEED_OPEN_SCRIPT = r'''
import json, os, sys, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone

BASE = "http://127.0.0.1:8080"
P2 = json.loads(os.environ["AC_SMOKE_P2_JSON"])
P2.update({"clientTaskId": "notifier-smoke-task", "projectId": "P9", "nodeId": "N3", "harness": "codex"})
USER = {"X-Authenticated-Subject": "alice@example.com", "X-Authenticated-Projects": "P9"}
with open("/run/secrets/node_tokens", encoding="utf-8") as handle:
    token_map = json.load(handle)
n3_tokens = token_map["N3"]
NODE_TOKEN = n3_tokens[0] if isinstance(n3_tokens, list) else n3_tokens


def req(method, path, headers, body=None, expect=(200,)):
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
    hdrs = {"Accept": "application/json", **headers}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    request = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as error:
        status = error.code
        raw = error.read()
    if status not in expect:
        raise SystemExit(f"{method} {path} -> HTTP {status}: {raw[:600]!r}")
    return json.loads(raw or b"{}")


created = req("POST", "/v1/tasks", {**USER, "Idempotency-Key": "notifier-smoke-task-create"}, P2, expect=(201,))
task_id, command_id = created["taskId"], created["commandId"]
claim = req("POST", f"/v1/commands/{command_id}/claim", {"X-Node-Token": NODE_TOKEN, "Idempotency-Key": "notifier-smoke-claim"}, {"nodeId": "N3", "capabilityRef": "K1"})
run_id, epoch = claim["runId"], claim["epoch"]
req("POST", f"/v1/commands/{command_id}/receipts", {"X-Node-Token": NODE_TOKEN, "Idempotency-Key": "notifier-smoke-receipt"}, {"runId": run_id, "epoch": epoch, "receiptSeq": "1", "status": "APPLIED"})
task = req("GET", f"/v1/tasks/{task_id}", USER)
assert task["phase"] == "RUNNING", task
hold = req("POST", f"/v1/tasks/{task_id}/hold", {**USER, "Idempotency-Key": "notifier-smoke-hold"}, {"expectedTaskRev": task["rev"], "reason": "notifier smoke hold"})
assert hold["phase"] == "HOLDING", hold
expires_at = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
choices = ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]
approval = req(
    "POST",
    f"/v1/runs/{run_id}/approvals",
    {"X-Node-Token": NODE_TOKEN, "Idempotency-Key": "notifier-smoke-approval"},
    {
        "kind": "CORRECTION",
        "decisionRef": "D1",
        "expectedTaskRev": hold["rev"],
        "boundFacts": {
            "taskId": task_id,
            "runId": run_id,
            "nodeId": "N3",
            "epoch": epoch,
            "goalVersion": task["goalVersion"],
            "planRef": "S1",
            "workspaceRev": "W0",
            "decisionRef": "D1",
            "originalActionDigest": "sha256:call-X1",
            "replacementPlanDigest": "sha256:kfix",
            "capabilityRef": "K1",
            "allowedChoiceSet": choices,
            "expiresAt": expires_at,
        },
        "choices": choices,
        "expiresAt": expires_at,
    },
    expect=(201,),
)
print("SEED_RESULT:" + json.dumps({"taskId": task_id, "runId": run_id, "approvalId": approval["approvalId"], "taskRev": approval["taskRev"], "approvalRev": approval["approvalRev"], "boundDigest": approval["boundDigest"]}))
'''

STATE_SCRIPT = r'''
import json, os, sys, urllib.error, urllib.request

BASE = "http://127.0.0.1:8080"
USER = {"X-Authenticated-Subject": "alice@example.com", "X-Authenticated-Projects": "P9", "Accept": "application/json"}
MODE = os.environ["AC_SMOKE_MODE"]


def req(method, path, headers, body=None, expect=(200,)):
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
    hdrs = {"Accept": "application/json", **headers}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    request = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as error:
        status = error.code
        raw = error.read()
    if status not in expect:
        raise SystemExit(f"{method} {path} -> HTTP {status}: {raw[:600]!r}")
    return json.loads(raw or b"{}")


if MODE == "inspect":
    task = req("GET", f"/v1/tasks/{os.environ['AC_SMOKE_TASK_ID']}", USER)
    approval = req("GET", f"/v1/approvals/{os.environ['AC_SMOKE_APPROVAL_ID']}", USER)
    print("STATE_RESULT:" + json.dumps({"taskPhase": task["phase"], "approvalState": approval["state"], "choice": approval["choice"], "decidedBy": approval["decidedBy"]}))
elif MODE == "decide":
    decision = req(
        "POST",
        f"/v1/approvals/{os.environ['AC_SMOKE_APPROVAL_ID']}/decisions",
        {**USER, "Idempotency-Key": "notifier-smoke-decision"},
        {
            "choice": "CORRECT",
            "expectedTaskRev": os.environ["AC_SMOKE_TASK_REV"],
            "expectedApprovalRev": os.environ["AC_SMOKE_APPROVAL_REV"],
            "boundDigest": os.environ["AC_SMOKE_BOUND_DIGEST"],
            "reason": "notifier smoke decision",
        },
    )
    print("DECIDE_RESULT:" + json.dumps({"taskPhase": decision["taskPhase"], "approvalState": decision["approvalState"], "choice": decision["choice"]}))
else:
    raise SystemExit(f"unsupported AC_SMOKE_MODE={MODE!r}")
'''


def run_exec(work: Path, script: str, extra_env: dict[str, str] | None = None) -> dict[str, Any]:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    command = [
        DOCKER_BIN,
        "compose",
        "-p",
        PROJECT,
        "--env-file",
        str(work / "notifier.env"),
        "-f",
        str(DEPLOY_DIR / "compose.yaml"),
        "-f",
        str(SMOKE_DIR / "compose.notifier-smoke.yaml"),
        "exec",
        "-T",
    ]
    for key, value in (extra_env or {}).items():
        command += ["-e", f"{key}={value}"]
    command += ["coordinator", "python", "-"]
    result = subprocess.run(
        command,
        input=script,
        capture_output=True,
        text=True,
        env=env,
        timeout=90,
    )
    if result.returncode != 0:
        fail(
            f"coordinator exec failed ({result.returncode})\n"
            f"stdout:\n{result.stdout[-2000:]}\nstderr:\n{result.stderr[-2000:]}"
        )
    for line in reversed(result.stdout.splitlines()):
        for prefix in ("SEED_RESULT:", "STATE_RESULT:", "DECIDE_RESULT:"):
            if line.startswith(prefix):
                return json.loads(line[len(prefix):])
    fail(f"no result line in coordinator exec output: {result.stdout[-1000:]}")
    return {}


def read_records(path: Path, *, minimum: int, timeout: float = 15.0) -> list[dict[str, Any]]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.is_file():
            records: list[dict[str, Any]] = []
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
            if len(records) >= minimum:
                return records
        time.sleep(0.2)
    return []


def header_map(record: dict[str, Any]) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in (record.get("headers") or {}).items()}


def expected_signature(secret: str, body: str) -> str:
    digest = hmac.new(
        secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return "sha256=" + digest


def verify_common(
    record: dict[str, Any],
    *,
    event: str,
    secret: str,
    expected_delivery_prefix: str = "ntf-",
) -> dict[str, Any]:
    headers = header_map(record)
    if record.get("method") != "POST" or record.get("path") != "/hook":
        fail(f"unexpected receiver request: {record.get('method')} {record.get('path')}")
    if not headers.get("content-type", "").startswith("application/json"):
        fail(f"bad content-type: {headers.get('content-type')}")
    if headers.get("user-agent") != "AgentConsistency-Notifier/1.0":
        fail(f"bad user-agent: {headers.get('user-agent')}")
    if headers.get("x-agentconsistency-event") != event:
        fail(f"bad event header: {headers.get('x-agentconsistency-event')} != {event}")
    delivery_id = headers.get("x-agentconsistency-delivery", "")
    if not delivery_id.startswith(expected_delivery_prefix):
        fail(f"bad delivery header: {delivery_id!r}")
    signature = headers.get("x-agentconsistency-signature")
    expected = expected_signature(secret, record["body"])
    if signature != expected:
        fail("HMAC signature mismatch on receiver request")
    payload = json.loads(record["body"])
    if payload.get("schemaVersion") != "1" or payload.get("event") != event:
        fail(f"unexpected payload header: {payload.get('schemaVersion')} {payload.get('event')}")
    if payload.get("deliveryId") != delivery_id:
        fail(f"payload deliveryId mismatch: {payload.get('deliveryId')} != {delivery_id}")
    return payload


def build_env(work: Path, *, receiver_script: Path, receiver_dir: Path) -> str:
    template = (DEPLOY_DIR / ".env.example").read_text(encoding="utf-8")
    notify_secret = secrets.token_hex(32)
    overrides = {
        "AC_COMPOSE_PROJECT": PROJECT,
        "AC_PUBLIC_HOST": PUBLIC_HOST,
        "AC_PUBLIC_URL": PUBLIC_URL,
        "AC_TLS_CERT_DIR": str(work / "tls"),
        "AC_SECRETS_DIR": str(work / "secrets"),
        "AC_OIDC_ISSUER_URL": "https://idp.notify.test/realms/pilot",
        "AC_OIDC_CLIENT_ID": "sinan-notify",
        "AC_OIDC_EMAIL_DOMAINS": "notify.test",
        "AC_NODE_SOURCE_HOST_PATH": str(REPO_ROOT / "examples" / "demo" / "repo"),
        "AC_NODE_ASSERTIONS_HOST_PATH": str(REPO_ROOT / "examples" / "demo"),
        "AC_NODE_ASSERTION_PACKS": "/srv/source/assertions/ac01.json",
        "AC_NODE_ENV_FILE": str(work / "secrets" / "node.env"),
        # Explicit smoke choice: production/deploy requires AC_NODE_HARNESS.
        "AC_NODE_HARNESS": "codex",
        "AC_OAUTH2_PROXY_ENV_FILE": str(work / "secrets" / "oauth2-proxy.env"),
        "AC_APPROVER_SUBJECTS": "",
        "AC_NOTIFY_WEBHOOK_URL": RECEIVER_URL,
        "AC_NOTIFY_SECRET": notify_secret,
        "AC_NOTIFY_FORMAT": "generic",
        "AC_NOTIFY_EVENTS": "ApprovalOpened,ApprovalDecided",
        "AC_NOTIFY_PUBLIC_URL": PUBLIC_URL,
        "AC_NOTIFY_TIMEOUT_SECONDS": "5",
        "AC_NOTIFY_MAX_ATTEMPTS": "2",
        "AC_NOTIFY_BACKOFF_SECONDS": "5",
        "AC_NOTIFY_POLL_SECONDS": "1",
        "AC_NOTIFY_BACKFILL": "0",
        "AC_NOTIFY_RECEIVER_SCRIPT": str(receiver_script),
        "AC_NOTIFY_RECEIVER_DIR": str(receiver_dir),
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
    (work / "notifier.env").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return notify_secret


def make_secrets(work: Path) -> None:
    secrets_dir = work / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(secrets_dir, 0o700)
    (secrets_dir / "oauth2-client-secret").write_text("notify-smoke-client-secret-not-real", encoding="utf-8")
    (secrets_dir / "oauth2-cookie-secret").write_bytes(secrets.token_bytes(32))
    n3_token = secrets.token_hex(32)
    (secrets_dir / "node-token").write_text(n3_token + "\n", encoding="utf-8")
    (secrets_dir / "node-tokens").write_text(json.dumps({"N3": n3_token}) + "\n", encoding="utf-8")
    for name in ("oauth2-client-secret", "oauth2-cookie-secret", "node-token", "node-tokens"):
        os.chmod(secrets_dir / name, 0o600)


def cleanup_stack(work: Path, *, keep: bool, failed: bool) -> None:
    result = compose(
        work,
        ["--profile", "notify", "down", "--volumes", "--remove-orphans"],
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        print(f"warning: compose down returned {result.returncode}: {result.stderr[-500:]}", file=sys.stderr)
    if not keep and not failed:
        shutil.rmtree(work, ignore_errors=True)
        print("cleaned up notifier smoke stack (project sinan-notifier-smoke) and its volumes")
    else:
        print(f"notifier smoke artifacts kept at: {work}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="keep .smoke/notifier-run artifacts")
    parser.add_argument("--no-build", action="store_true", help="reuse the existing coordinator image")
    args = parser.parse_args(argv)

    global FAILED
    work = DEFAULT_WORK_DIR
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    receiver_dir = work / "receiver"
    receiver_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(receiver_dir, 0o777)
    receiver_out = receiver_dir / "received.jsonl"
    receiver_script = SMOKE_DIR / "notify_receiver.py"
    make_secrets(work)
    notify_secret = build_env(
        work, receiver_script=receiver_script, receiver_dir=receiver_dir
    )

    stack_up = False
    try:
        if not args.no_build:
            build = compose(
                work,
                ["--profile", "notify", "build", "coordinator"],
                timeout=600,
                check=False,
            )
            if build.returncode != 0:
                fail(
                    "compose build coordinator failed:\n"
                    + build.stdout[-1500:]
                    + "\n"
                    + build.stderr[-1500:]
                )
        pass_("built coordinator image (includes services.coordinator.notifier and migration 016)")

        up = compose(
            work,
            [
                "--profile",
                "notify",
                "up",
                "-d",
                "--wait",
                "coordinator",
                "notify-receiver",
            ],
            timeout=300,
            check=False,
        )
        if up.returncode != 0:
            fail(
                "compose up coordinator notify-receiver failed:\n"
                + up.stdout[-1500:]
                + "\n"
                + up.stderr[-1500:]
            )
        stack_up = True
        pass_("coordinator + test-only local webhook receiver started and healthy (no published ports)")

        p2_json = (REPO_ROOT / "quality" / "fixtures" / "t42" / "goldens" / "messages" / "p2-task-create.request.json").read_text(encoding="utf-8")
        seed = run_exec(work, SEED_OPEN_SCRIPT, {"AC_SMOKE_P2_JSON": p2_json})
        task_id, approval_id = seed["taskId"], seed["approvalId"]
        pass_(
            "seeded real approval via coordinator API: task WAITING_DECISION, A1 CORRECTION approval PENDING "
            f"({task_id} / {approval_id})"
        )

        # First notifier pass: --once --backfill processes the outbox from 0,
        # delivering ApprovalOpened (other event types are filtered).
        open_run = compose(
            work,
            [
                "--profile",
                "notify",
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "notifier",
                "python",
                "-m",
                "services.coordinator.notifier",
                "--once",
                "--backfill",
            ],
            timeout=120,
            check=False,
        )
        open_log = open_run.stdout + open_run.stderr
        (work / "logs").mkdir(exist_ok=True)
        (work / "logs" / "notifier-open.log").write_text(open_log, encoding="utf-8")
        if open_run.returncode != 0:
            fail(f"notifier --once --backfill failed ({open_run.returncode}): {open_log[-1500:]}")

        records = read_records(receiver_out, minimum=1)
        if not records:
            fail("receiver did not receive an ApprovalOpened webhook")
        opened_records = [
            r
            for r in records
            if header_map(r).get("x-agentconsistency-event") == "ApprovalOpened"
        ]
        if len(opened_records) != 1:
            fail(f"expected exactly one ApprovalOpened delivery, got {len(opened_records)}")
        payload = verify_common(opened_records[0], event="ApprovalOpened", secret=notify_secret)
        expected_link = (
            f"{PUBLIC_URL}/?task={urllib.parse.quote(task_id, safe='')}"
            f"&approval={urllib.parse.quote(approval_id, safe='')}"
        )
        if payload.get("taskId") != task_id or payload.get("approvalId") != approval_id:
            fail(f"payload IDs mismatch: {payload.get('taskId')} / {payload.get('approvalId')}")
        if payload.get("projectId") != "P9" or payload.get("kind") != "CORRECTION":
            fail(f"payload metadata mismatch: {payload.get('projectId')} / {payload.get('kind')}")
        if payload.get("deepLink") != expected_link:
            fail(f"deep link mismatch: {payload.get('deepLink')} != {expected_link}")
        body = opened_records[0]["body"]
        for forbidden in (
            "instructionRef",
            "boundFacts",
            '"reason"',
            '"allow"',
            '"deny"',
            '"goal":',
        ):
            if forbidden in body:
                fail(f"forbidden field marker {forbidden!r} appeared in notification body")
        pass_(
            "notifier delivered ApprovalOpened to local receiver (POST /hook; event/delivery headers, "
            "HMAC-SHA256 verified, whitelisted payload + deep link)"
        )

        # Delivery must not mutate task/approval state.
        state = run_exec(
            work,
            STATE_SCRIPT,
            {
                "AC_SMOKE_MODE": "inspect",
                "AC_SMOKE_TASK_ID": task_id,
                "AC_SMOKE_APPROVAL_ID": approval_id,
            },
        )
        if state.get("taskPhase") != "WAITING_DECISION" or state.get("approvalState") != "PENDING":
            fail(f"notifier altered task/approval state: {state}")
        pass_("notification delivery left task WAITING_DECISION and approval PENDING unchanged")

        status_run = compose(
            work,
            [
                "--profile",
                "notify",
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "notifier",
                "python",
                "-m",
                "services.coordinator.notifier",
                "--status",
            ],
            timeout=60,
            check=False,
        )
        if status_run.returncode != 0:
            fail(f"notifier --status failed ({status_run.returncode}): {status_run.stderr[-1000:]}")
        status = json.loads(status_run.stdout.strip().splitlines()[-1])
        deliveries = status.get("deliveries") or {}
        if (
            status.get("schemaVersion") != "1"
            or status.get("enabled") is not True
            or status.get("dbReady") is not True
            or not isinstance(status.get("cursor"), int)
            or status["cursor"] <= 0
            or deliveries.get("sent", 0) < 1
            or deliveries.get("failed") != 0
            or deliveries.get("pending") != 0
            or deliveries.get("retry") != 0
        ):
            fail(f"unexpected notifier --status: {status}")
        pass_(
            "notifier --status JSON: enabled=true, dbReady=true, sent="
            f"{deliveries.get('sent')}, cursor={status.get('cursor')}, no pending/retry/failed"
        )

        # Disabled behavior: empty URL means --status/--once exit 0 and send
        # nothing (no additional receiver record).
        before_count = len(records)
        disabled_status = compose(
            work,
            [
                "--profile",
                "notify",
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "-e",
                "AC_NOTIFY_WEBHOOK_URL=",
                "notifier",
                "python",
                "-m",
                "services.coordinator.notifier",
                "--status",
            ],
            timeout=60,
            check=False,
        )
        if disabled_status.returncode != 0:
            fail(f"disabled --status expected exit 0, got {disabled_status.returncode}: {disabled_status.stderr[-800:]}")
        disabled_json = json.loads(disabled_status.stdout.strip().splitlines()[-1])
        if disabled_json.get("enabled") is not False or disabled_json.get("dbReady") is not True:
            fail(f"disabled --status JSON mismatch: {disabled_json}")
        disabled_once = compose(
            work,
            [
                "--profile",
                "notify",
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "-e",
                "AC_NOTIFY_WEBHOOK_URL=",
                "notifier",
                "python",
                "-m",
                "services.coordinator.notifier",
                "--once",
            ],
            timeout=60,
            check=False,
        )
        if disabled_once.returncode != 0:
            fail(f"disabled --once expected exit 0, got {disabled_once.returncode}: {disabled_once.stderr[-800:]}")
        time.sleep(0.7)
        current_records = read_records(receiver_out, minimum=before_count, timeout=2.0)
        if len(current_records) != before_count:
            fail("disabled notifier unexpectedly delivered a webhook")
        pass_("notifier disabled (empty URL): --status enabled=false/dbReady=true and --once both exit 0 without delivery")

        # A3 decision -> ApprovalDecided incremental delivery, no duplicate opened.
        decision = run_exec(
            work,
            STATE_SCRIPT,
            {
                "AC_SMOKE_MODE": "decide",
                "AC_SMOKE_TASK_ID": task_id,
                "AC_SMOKE_APPROVAL_ID": approval_id,
                "AC_SMOKE_TASK_REV": str(seed["taskRev"]),
                "AC_SMOKE_APPROVAL_REV": str(seed["approvalRev"]),
                "AC_SMOKE_BOUND_DIGEST": seed["boundDigest"],
            },
        )
        if decision.get("taskPhase") != "CORRECTING" or decision.get("approvalState") != "DECIDED":
            fail(f"unexpected A3 decision result: {decision}")
        pass_("A3 CORRECTION=CORRECT decided as alice through coordinator API (task CORRECTING, approval DECIDED)")

        decide_run = compose(
            work,
            [
                "--profile",
                "notify",
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "notifier",
                "python",
                "-m",
                "services.coordinator.notifier",
                "--once",
            ],
            timeout=120,
            check=False,
        )
        decide_log = decide_run.stdout + decide_run.stderr
        (work / "logs" / "notifier-decide.log").write_text(decide_log, encoding="utf-8")
        if decide_run.returncode != 0:
            fail(f"notifier --once (decided) failed ({decide_run.returncode}): {decide_log[-1500:]}")
        records = read_records(receiver_out, minimum=2)
        decided_records = [
            r
            for r in records
            if header_map(r).get("x-agentconsistency-event") == "ApprovalDecided"
        ]
        if len(decided_records) != 1:
            fail(f"expected exactly one ApprovalDecided delivery, got {len(decided_records)}")
        opened_after = [
            r
            for r in records
            if header_map(r).get("x-agentconsistency-event") == "ApprovalOpened"
        ]
        if len(opened_after) != 1:
            fail(f"ApprovalOpened was re-delivered ({len(opened_after)})")
        decided_payload = verify_common(decided_records[0], event="ApprovalDecided", secret=notify_secret)
        if (
            decided_payload.get("choice") != "CORRECT"
            or decided_payload.get("actor") != "alice@example.com"
            or decided_payload.get("deepLink") != expected_link
        ):
            fail(f"unexpected ApprovalDecided payload: {decided_payload}")
        pass_("notifier delivered ApprovalDecided incrementally (choice=CORRECT, actor=alice, deep link; ApprovalOpened not duplicated)")

        # Logs must never contain URL, HMAC secret, or payload body.
        combined_logs = open_log + decide_log
        for needle in (RECEIVER_URL, "notify-receiver", notify_secret, '"schemaVersion"', "boundFacts"):
            if needle in combined_logs:
                fail(f"sensitive marker {needle!r} found in notifier logs")
        if "ApprovalOpened" not in open_log or "ApprovalDecided" not in decide_log:
            fail("notifier logs did not record the delivered events")
        pass_("notifier logs contain no webhook URL, HMAC secret or payload body (delivery IDs/events only)")

        print("")
        print(f"notifier smoke passed: {PASSED} check(s), 0 skipped")
        print("  project: sinan-notifier-smoke (notifier profile + test-only receiver; no published ports)")
        return 0
    except Exception as error:  # noqa: BLE001
        FAILED = True
        print(f"  [FAIL] {error}", file=sys.stderr)
        return 1
    finally:
        if stack_up:
            cleanup_stack(work, keep=args.keep, failed=FAILED)
        elif not args.keep:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
