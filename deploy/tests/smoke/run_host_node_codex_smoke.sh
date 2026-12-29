#!/usr/bin/env bash
# OPT-IN host-node real Codex write-turn smoke for deploy/ (supported profile).
#
# This exercises the supported host-node Codex path for the commercial-pilot
# stack on a Docker/Colima host where Codex's bundled bubblewrap sandbox cannot
# run inside the unprivileged node-runner container (see deploy/README.md,
# "Codex container sandbox posture" and "Host-node Codex profile"):
#
#   coordinator + web + auth-stub edge + Caddy + host-node-gateway run in
#   containers; the host-node-gateway publishes ONLY node-protocol paths on
#   127.0.0.1:18087 (no coordinator port, no user API). The node runner runs on
#   the HOST with the host Codex CLI and its native OS sandbox (Seatbelt on
#   macOS / the host's working Linux sandbox) and reaches the coordinator ONLY
#   through that loopback gateway using its per-node token.
#
# The host node runner uses the host's existing Codex CLI authentication in
# place (no credential copy); guard/audit/Codex sandbox remain active. The
# smoke also probes the gateway from the host: user API/health/Q6/methods are
# blocked, missing/wrong/foreign node tokens are rejected, and client-supplied
# node identity/trusted-identity headers are stripped. It is gated behind
# AC_RUN_REAL_MODEL=1 because it consumes real model quota. It drives the full
# AC01 flow: create -> START_RUN -> CORRECTION -> CORRECT -> FINAL -> DONE,
# verifies central ContextManifest audit through the read-only Q6 edge route,
# and scans logs/artifacts for credential leaks.
#
# Usage:
#   AC_RUN_REAL_MODEL=1 deploy/tests/smoke/run_host_node_codex_smoke.sh [--keep]
#       [--model MODEL] [--turn-timeout SEC] [--wait-timeout SEC]
#
# Required: AC_RUN_REAL_MODEL=1. Host tools: docker compose, python3, openssl,
# codex CLI (authenticated via `codex login`). Stack uses compose project
# "sinan-host-node-smoke": public edge 127.0.0.1:18088/18449 and the loopback
# host-node gateway 127.0.0.1:18087; coordinator has no published port.
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
REPO_ROOT="$(cd "$DEPLOY_DIR/.." && pwd -P)"
WORK_DIR="$DEPLOY_DIR/.smoke/host-node-run"
PROJECT="${AC_HOST_NODE_SMOKE_PROJECT:-sinan-host-node-smoke}"
WORK_DIR="${AC_HOST_NODE_SMOKE_WORK_DIR:-$WORK_DIR}"
PUBLIC_HOST="sinan.host.test"
PUBLIC_URL="https://$PUBLIC_HOST"
HTTP_PORT="${AC_HOST_NODE_SMOKE_HTTP_PORT:-18088}"
HTTPS_PORT="${AC_HOST_NODE_SMOKE_HTTPS_PORT:-18449}"
EDGE_SUBNET="${AC_HOST_NODE_SMOKE_EDGE_SUBNET:-172.31.253.0/24}"
GATEWAY_PORT="${AC_HOST_NODE_SMOKE_GATEWAY_PORT:-18087}"
N10_TOKEN=""
DOCKER_BIN="${AC_DOCKER_BIN:-docker}"
ENV_FILE="$WORK_DIR/host-node.env"
COOKIE="sinan_smoke=carol@example.com; sinan_smoke_groups=P9"
AUTH_FILE="${AC_CODEX_AUTH_FILE:-$HOME/.codex/auth.json}"
MODEL_OVERRIDE="${AC_NODE_MODEL:-}"
TURN_TIMEOUT="${AC_NODE_TURN_TIMEOUT:-300}"
WAIT_TIMEOUT="${AC_REAL_MODEL_WAIT_TIMEOUT:-420}"
STACK_UP=0
KEEP=0
PASSED=0
SKIPPED=0
HOST_NODE_PID=""
TASK_ID=""
APPROVAL_ID=""
MANIFEST_COUNT_FINAL=0
MODE="full"
EVIDENCE_DIR=""
P4_CANCEL_KIND="${AC_P4_CANCEL_KIND:-CANCEL_RUN}"

usage() {
	sed -n '2,/^set -euo pipefail$/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

pass() { PASSED=$((PASSED + 1)); printf '  [PASS] %s\n' "$*"; }
skip() { SKIPPED=$((SKIPPED + 1)); printf '  [SKIP] %s\n' "$*"; }
fail() { printf '  [FAIL] %s\n' "$*" >&2; exit 1; }

compose() {
	"$DOCKER_BIN" compose -p "$PROJECT" --env-file "$ENV_FILE" \
		-f "$DEPLOY_DIR/compose.yaml" \
		-f "$DEPLOY_DIR/tests/smoke/compose.smoke.yaml" \
		-f "$DEPLOY_DIR/compose.host-node.yaml" "$@"
}

p4_snapshot_db() {
	local dest="$1"
	compose exec -T coordinator python3 - "$TASK_ID" > "$dest" <<'PY'
import json
import os
import sqlite3
import sys
import time

task_id = sys.argv[1]
path = os.environ.get("AC_COORDINATOR_DB") or (
    "/var/lib/agentconsistency/coordinator/coordinator.sqlite3"
)
connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
connection.row_factory = sqlite3.Row


def rows(query, arguments=()):
    return [dict(row) for row in connection.execute(query, arguments)]


payload = {
    "capturedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "tasks": rows("SELECT * FROM tasks WHERE task_id = ?", (task_id,)),
    "commands": rows(
        "SELECT * FROM commands WHERE task_id = ? ORDER BY rowid ASC",
        (task_id,),
    ),
    "runs": rows(
        "SELECT * FROM runs WHERE task_id = ? ORDER BY rowid ASC", (task_id,)
    ),
    "leases": rows("SELECT * FROM leases WHERE task_id = ?", (task_id,)),
    "approvals": rows(
        "SELECT * FROM approvals WHERE task_id = ? ORDER BY rowid ASC",
        (task_id,),
    ),
    "outbox": rows("SELECT * FROM outbox ORDER BY outbox_id ASC"),
    "runEvents": rows(
        "SELECT * FROM run_events WHERE task_id = ? ORDER BY seq ASC",
        (task_id,),
    ),
}
print(json.dumps(payload, indent=2, sort_keys=True, default=str))
PY
}

redact_stream() {
	python3 -c '
import re
import sys

text = sys.stdin.read()
text = re.sub(r"eyJ[A-Za-z0-9._-]+", "<jwt>", text)
text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+", "<email>", text)
text = re.sub(r"\b[A-Za-z0-9_-]{40,}\b", "<redacted>", text)
print(text.strip())
'
}

dump_host_tail() {
	printf '  --- host node log tail (redacted) ---\n' >&2
	if [[ -f "$WORK_DIR/logs/host-node.log" ]]; then
		tail -80 "$WORK_DIR/logs/host-node.log" 2>/dev/null | redact_stream >&2 || true
	fi
}

stop_host_node() {
	set +e
	if [[ -n "$HOST_NODE_PID" ]] && kill -0 "$HOST_NODE_PID" 2>/dev/null; then
		# The runner is started in its own session/process group; terminate the
		# group so any Codex app-server child is stopped too.
		kill -TERM -"$HOST_NODE_PID" 2>/dev/null || kill -TERM "$HOST_NODE_PID" 2>/dev/null
		for _ in 1 2 3 4 5 6 7 8 9 10; do
			kill -0 "$HOST_NODE_PID" 2>/dev/null || break
			sleep 1
		done
		if kill -0 "$HOST_NODE_PID" 2>/dev/null; then
			kill -KILL -"$HOST_NODE_PID" 2>/dev/null || kill -KILL "$HOST_NODE_PID" 2>/dev/null
		fi
	fi
	HOST_NODE_PID=""
	set -e
}

cleanup() {
	local status=$?
	set +e
	trap - EXIT
	stop_host_node
	if [[ "$STACK_UP" == "1" ]]; then
		printf '\ncleaning up host-node smoke stack (project %s) and its volumes...\n' "$PROJECT"
		compose down --volumes --remove-orphans >/dev/null 2>&1 || true
	fi
	if [[ $status -eq 0 && "$KEEP" != "1" ]]; then
		rm -rf "$WORK_DIR"
	else
		printf 'host-node smoke artifacts kept at: %s\n' "$WORK_DIR"
	fi
	if "$DOCKER_BIN" ps -a --format '{{.Names}}' 2>/dev/null | grep -q "^${PROJECT}-"; then
		printf 'WARNING: containers for %s still present\n' "$PROJECT" >&2
	fi
	if pgrep -fl "node.runner.*${WORK_DIR}" >/dev/null 2>&1; then
		printf 'WARNING: host node.runner process still present\n' >&2
	fi
	exit "$status"
}

while [[ $# -gt 0 ]]; do
	case "$1" in
		--keep) KEEP=1; shift ;;
		--p4-cancel) MODE="p4-cancel"; shift ;;
		--evidence-dir)
			[[ $# -ge 2 ]] || { echo "error: --evidence-dir needs a value" >&2; exit 2; }
			EVIDENCE_DIR="$2"; shift 2 ;;
		--cancel-kind)
			[[ $# -ge 2 ]] || { echo "error: --cancel-kind needs a value" >&2; exit 2; }
			P4_CANCEL_KIND="$2"; shift 2 ;;
		--model)
			[[ $# -ge 2 ]] || { echo "error: --model needs a value" >&2; exit 2; }
			MODEL_OVERRIDE="$2"; shift 2 ;;
		--turn-timeout)
			[[ $# -ge 2 ]] || { echo "error: --turn-timeout needs seconds" >&2; exit 2; }
			TURN_TIMEOUT="$2"; shift 2 ;;
		--wait-timeout)
			[[ $# -ge 2 ]] || { echo "error: --wait-timeout needs seconds" >&2; exit 2; }
			WAIT_TIMEOUT="$2"; shift 2 ;;
		-h|--help) usage; exit 0 ;;
		*) echo "error: unknown argument: $1" >&2; exit 2 ;;
	esac
done

if [[ "${AC_RUN_REAL_MODEL:-}" != "1" ]]; then
	echo "error: refusing to run without explicit opt-in." >&2
	echo "       This smoke invokes the real Codex CLI and consumes real model quota." >&2
	echo "       Re-run with: AC_RUN_REAL_MODEL=1 $0 [--keep]" >&2
	exit 2
fi

trap cleanup EXIT

for tool in "$DOCKER_BIN" python3 openssl; do
	command -v "$tool" >/dev/null 2>&1 || { echo "error: required tool not found: $tool" >&2; exit 1; }
done
"$DOCKER_BIN" info >/dev/null 2>&1 || { echo "error: Docker daemon is not reachable" >&2; exit 1; }
command -v codex >/dev/null 2>&1 || { echo "error: host codex CLI not found on PATH; run 'codex login'" >&2; exit 1; }
[[ -s "$AUTH_FILE" ]] || {
	echo "error: host Codex auth file not found or empty: $AUTH_FILE" >&2
	echo "       Run 'codex login' on the host." >&2
	exit 1
}
if ! python3 - "$AUTH_FILE" <<'PY'
import json
import sys

data = json.loads(open(sys.argv[1], encoding="utf-8").read())
if not isinstance(data, dict) or not (data.get("tokens") or data.get("OPENAI_API_KEY")):
    raise SystemExit("no tokens/OPENAI_API_KEY")
PY
then
	echo "error: host Codex auth file is not usable (missing tokens/OPENAI_API_KEY)" >&2
	exit 1
fi

rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR/tls" "$WORK_DIR/secrets" "$WORK_DIR/logs" "$WORK_DIR/evidence"
chmod 700 "$WORK_DIR/secrets"
export AC_SMOKE_AUTH_STUB="$DEPLOY_DIR/tests/smoke/auth_stub.py"
export AC_HOST_NODE_GATEWAY_PORT="$GATEWAY_PORT"

echo "==> generating disposable smoke TLS/secrets (test-only)"
openssl req -x509 -newkey rsa:2048 -nodes \
	-keyout "$WORK_DIR/tls/privkey.pem" \
	-out "$WORK_DIR/tls/fullchain.pem" \
	-days 2 -subj "/CN=$PUBLIC_HOST" \
	-addext "subjectAltName=DNS:$PUBLIC_HOST" >/dev/null 2>&1
chmod 600 "$WORK_DIR/tls/privkey.pem"
printf '%s' 'host-node-client-secret-not-real' > "$WORK_DIR/secrets/oauth2-client-secret"
openssl rand 32 > "$WORK_DIR/secrets/oauth2-cookie-secret"
openssl rand -hex 32 > "$WORK_DIR/secrets/node-token"
openssl rand -hex 32 > "$WORK_DIR/secrets/n10-token"
N10_TOKEN="$(cat "$WORK_DIR/secrets/n10-token")"
python3 - "$WORK_DIR/secrets/node-tokens" "$(cat "$WORK_DIR/secrets/node-token")" "$N10_TOKEN" <<'PY'
import json
import sys

path, n3_token, n10_token = sys.argv[1:4]
with open(path, "w", encoding="utf-8") as handle:
    json.dump({"N3": n3_token, "N10": n10_token}, handle)
    handle.write("\n")
PY
: > "$WORK_DIR/secrets/node.env"
: > "$WORK_DIR/secrets/oauth2-proxy.env"
chmod 600 "$WORK_DIR/secrets/"*

SMOKE_WORK_DIR="$WORK_DIR" \
SMOKE_REPO_ROOT="$REPO_ROOT" \
SMOKE_PROJECT="$PROJECT" \
SMOKE_AUTH_STUB="$DEPLOY_DIR/tests/smoke/auth_stub.py" \
SMOKE_MODEL="$MODEL_OVERRIDE" \
SMOKE_TURN_TIMEOUT="$TURN_TIMEOUT" \
SMOKE_GATEWAY_PORT="$GATEWAY_PORT" \
SMOKE_HTTP_PORT="$HTTP_PORT" \
SMOKE_HTTPS_PORT="$HTTPS_PORT" \
SMOKE_EDGE_SUBNET="$EDGE_SUBNET" \
python3 - "$DEPLOY_DIR/.env.example" "$ENV_FILE" <<'PY'
import os
import sys
from pathlib import Path

template = Path(sys.argv[1]).read_text(encoding="utf-8")
work = Path(os.environ["SMOKE_WORK_DIR"])
repo = Path(os.environ["SMOKE_REPO_ROOT"])
overrides = {
    "AC_COMPOSE_PROJECT": os.environ["SMOKE_PROJECT"],
    "AC_PUBLIC_HOST": "sinan.host.test",
    "AC_PUBLIC_URL": "https://sinan.host.test",
    "AC_HTTP_BIND": "127.0.0.1",
    "AC_HTTP_PORT": os.environ["SMOKE_HTTP_PORT"],
    "AC_HTTPS_BIND": "127.0.0.1",
    "AC_HTTPS_PORT": os.environ["SMOKE_HTTPS_PORT"],
    "AC_EDGE_SUBNET": os.environ["SMOKE_EDGE_SUBNET"],
    "AC_TLS_CERT_DIR": str(work / "tls"),
    "AC_SECRETS_DIR": str(work / "secrets"),
    "AC_OIDC_ISSUER_URL": "https://idp.smoke.test/realms/pilot",
    "AC_OIDC_CLIENT_ID": "sinan-host-node-smoke",
    "AC_OIDC_EMAIL_DOMAINS": "smoke.test",
    "AC_OIDC_GROUPS_CLAIM": "groups",
    "AC_NODE_SOURCE_HOST_PATH": str(repo / "examples" / "demo" / "repo"),
    "AC_NODE_ASSERTIONS_HOST_PATH": str(repo / "examples" / "demo"),
    "AC_NODE_ASSERTION_PACKS": "/srv/source/assertions/ac01.json",
    "AC_NODE_ENV_FILE": str(work / "secrets" / "node.env"),
    # Explicit smoke choice: production/deploy requires AC_NODE_HARNESS.
    "AC_NODE_HARNESS": "codex",
    "AC_OAUTH2_PROXY_ENV_FILE": str(work / "secrets" / "oauth2-proxy.env"),
    "AC_NODE_MODEL": os.environ["SMOKE_MODEL"],
    "AC_NODE_TURN_TIMEOUT": os.environ["SMOKE_TURN_TIMEOUT"],
    "AC_SMOKE_AUTH_STUB": os.environ["SMOKE_AUTH_STUB"],
    "AC_HOST_NODE_GATEWAY_PORT": os.environ["SMOKE_GATEWAY_PORT"],
}
lines = []
for line in template.splitlines():
    if "=" in line and not line.strip().startswith("#"):
        key = line.split("=", 1)[0].strip()
        if key in overrides:
            lines.append(f"{key}={overrides[key]}")
            continue
    lines.append(line)
Path(sys.argv[2]).write_text("\n".join(lines) + "\n", encoding="utf-8")
PY

echo "==> preflight"
python3 "$DEPLOY_DIR/scripts/preflight.py" --host-node --env-file "$ENV_FILE" \
	>"$WORK_DIR/logs/preflight.log" 2>&1 ||
	{ cat "$WORK_DIR/logs/preflight.log"; fail "preflight failed"; }
pass "preflight.py --host-node passed against the host-node smoke environment"

edge_curl() {
	compose exec -T caddy curl -sk --resolve "$PUBLIC_HOST:443:127.0.0.1" "$@"
}

edge_request() {
	local raw
	raw=$(edge_curl -s -w $'\n%{http_code}' "$@") || fail "curl failed: $*"
	RESPONSE_STATUS="${raw##*$'\n'}"
	RESPONSE_BODY="${raw%$'\n'*}"
	printf '%s' "$RESPONSE_BODY" > "$WORK_DIR/last-response.json"
}

json_check() {
	local code="$1"
	local label="$2"
	shift 2
	printf '%s' "$RESPONSE_BODY" | python3 -c "$code" "$@" ||
		fail "$label (HTTP $RESPONSE_STATUS): $RESPONSE_BODY"
}

task_field() {
	printf '%s' "$RESPONSE_BODY" | python3 -c '
import json
import sys

value = json.load(sys.stdin)
for part in sys.argv[1].split("."):
    value = value[int(part)] if part.isdigit() else value[part]
print("" if value is None else value)
' "$1"
}

pending_approval_id() {
	printf '%s' "$RESPONSE_BODY" | python3 -c '
import json
import sys

task = json.load(sys.stdin)
matches = [
    approval
    for approval in task.get("approvals", [])
    if approval.get("kind") == sys.argv[1] and approval.get("state") == "PENDING"
]
print(matches[-1]["approvalId"] if matches else "")
' "$1"
}

approval_summary() {
	printf '%s' "$RESPONSE_BODY" | python3 -c '
import json
import sys

task = json.load(sys.stdin)
print(
    ", ".join(
        str(a.get("kind")) + ":" + str(a.get("state"))
        for a in task.get("approvals", [])
    )
    or "none"
)
'
}

wait_for_approval() {
	local kind="$1"
	local label="$2"
	local timeout="${3:-$WAIT_TIMEOUT}"
	local start=$SECONDS
	local last_phase=""
	local last_mark=-30
	while (( SECONDS - start < timeout )); do
		edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
		[[ "$RESPONSE_STATUS" == "200" ]] ||
			fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
		local phase rev approvals
		phase=$(task_field phase)
		rev=$(task_field rev)
		approvals=$(approval_summary)
		if [[ "$phase" != "$last_phase" ]]; then
			printf '    phase=%s rev=%s approvals=[%s] elapsed=%ss\n' \
				"$phase" "$rev" "$approvals" "$((SECONDS - start))"
			last_phase="$phase"
		fi
		case "$phase" in
			BLOCKED|FAILED|CANCELLED)
				dump_host_tail
				fail "task entered terminal phase $phase while waiting for $label"
				;;
		esac
		local approved
		approved=$(pending_approval_id "$kind")
		if [[ -n "$approved" ]]; then
			APPROVAL_ID="$approved"
			return 0
		fi
		if (( SECONDS - start - last_mark >= 25 )); then
			last_mark=$((SECONDS - start))
			printf '    waiting for %s: phase=%s elapsed=%ss\n' \
				"$label" "$phase" "$((SECONDS - start))"
		fi
		sleep 5
	done
	dump_host_tail
	fail "timed out after ${timeout}s waiting for $label"
}

wait_for_phase() {
	local want="$1"
	local label="$2"
	local timeout="${3:-120}"
	local start=$SECONDS
	while (( SECONDS - start < timeout )); do
		edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
		[[ "$RESPONSE_STATUS" == "200" ]] ||
			fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
		local phase
		phase=$(task_field phase)
		[[ "$phase" == "$want" ]] && return 0
		case "$phase" in
			BLOCKED|FAILED|CANCELLED)
				dump_host_tail
				fail "task entered terminal phase $phase while waiting for $label"
				;;
		esac
		sleep 3
	done
	dump_host_tail
	fail "timed out after ${timeout}s waiting for $label"
}

fetch_manifests() {
	local dest="$1"
	edge_request -H "Cookie: $COOKIE" \
		-H 'X-Actor: spoofed-actor' \
		-H 'X-Authenticated-Subject: spoofed-subject@evil.test' \
		-H 'X-Authenticated-Projects: P99' \
		-H 'X-Node-Id: N99' \
		-H 'X-Node-Token: spoofed-node-token' \
		"https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID/context-manifests?limit=100"
	[[ "$RESPONSE_STATUS" == "200" ]] ||
		fail "edge Q6 context-manifests query expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
	printf '%s' "$RESPONSE_BODY" > "$dest"
}

manifest_count() {
	python3 -c '
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
print(len(data.get("items", [])))
' "$1"
}

manifest_summary() {
	python3 -c '
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
items = data.get("items", [])
runs = sorted({item.get("runId") for item in items if item.get("runId")})
digests = [str(item.get("manifestDigest", ""))[:19] for item in items]
print(f"count={len(items)} runs={len(runs)} digests={digests}")
' "$1"
}

# ---------------------------------------------------------------------------
# Start containerized coordinator/web/edge, then host node runner
# ---------------------------------------------------------------------------

if [[ "${AC_SMOKE_SKIP_BUILD:-0}" == "1" ]]; then
	echo "==> using prebuilt local coordinator/web images (AC_SMOKE_SKIP_BUILD=1)"
	pass "skipped image build; using local agentconsistency images"
else
	echo "==> building coordinator and web images"
	if ! compose build coordinator web >"$WORK_DIR/logs/build.log" 2>&1; then
		tail -50 "$WORK_DIR/logs/build.log" >&2
		fail "compose build failed"
	fi
	pass "built coordinator and web images from deploy/Dockerfiles"
fi

run_gateway_probe() {
	local phase="$1"
	shift
	local output rc
	set +e
	output=$(python3 "$DEPLOY_DIR/tests/smoke/host_node_gateway_probe.py" \
		--gateway-url "http://127.0.0.1:$GATEWAY_PORT" \
		--n3-token-file "$WORK_DIR/secrets/node-token" \
		--n10-token-file "$WORK_DIR/secrets/n10-token" \
		--phase "$phase" "$@" 2>&1)
	rc=$?
	set -e
	printf '%s\n' "$output"
	(( rc == 0 )) || fail "host-node gateway probe ($phase) failed"
}

echo "==> starting containerized coordinator/web/edge + host-node gateway (project $PROJECT, gateway 127.0.0.1:$GATEWAY_PORT)"
STACK_UP=1
if ! compose up -d --wait --wait-timeout 240 coordinator web oauth2-proxy caddy host-node-gateway \
	>"$WORK_DIR/logs/up.log" 2>&1; then
	tail -60 "$WORK_DIR/logs/up.log" >&2
	compose ps >&2 || true
	fail "compose up failed"
fi
pass "containerized coordinator, web, auth-stub edge, Caddy and loopback host-node gateway started (node-runner container intentionally not started)"

compose config --format json > "$WORK_DIR/logs/compose-config.json" ||
	fail "could not render host-node compose config"
if ! python3 - "$WORK_DIR/logs/compose-config.json" "$GATEWAY_PORT" <<'PY'
import json
import sys

config = json.load(open(sys.argv[1], encoding="utf-8"))
port = sys.argv[2]
services = config["services"]
published = {
    name: svc.get("ports")
    for name, svc in services.items()
    if svc.get("ports")
}
assert set(published) == {"caddy", "host-node-gateway"}, published
gateway_ports = published["host-node-gateway"]
assert len(gateway_ports) == 1, gateway_ports
assert gateway_ports[0]["host_ip"] == "127.0.0.1", gateway_ports
assert str(gateway_ports[0]["target"]) == "8080", gateway_ports
assert str(gateway_ports[0]["published"]) == str(port), gateway_ports
coordinator = services["coordinator"]
assert not coordinator.get("ports"), coordinator.get("ports")
assert sorted(coordinator.get("networks", {})) == ["backend"], coordinator.get("networks")
gateway = services["host-node-gateway"]
assert sorted(gateway.get("networks", {})) == ["backend", "edge"], gateway.get("networks")
assert not gateway.get("secrets"), gateway.get("secrets")
assert gateway.get("read_only") is True, gateway.get("read_only")
assert gateway.get("user") == "65534:65534", gateway.get("user")
assert "ALL" in gateway.get("cap_drop", []), gateway.get("cap_drop")
assert "no-new-privileges:true" in gateway.get("security_opt", []), gateway.get("security_opt")
# The public edge still publishes its own HTTP/HTTPS ports only.
caddy = services["caddy"]
assert len(caddy.get("ports", [])) == 2, caddy.get("ports")
PY
then
	fail "host-node compose profile invariants failed"
fi
pass "gateway profile invariants: coordinator unpublished on backend only; only host-node-gateway publishes 127.0.0.1:$GATEWAY_PORT; gateway non-root/read-only/no caps/NNP/no secrets"

run_gateway_probe pre
pass "gateway probe: user API/health/Q6/wrong methods blocked (403); missing token 401; wrong/foreign tokens 403; spoofed X-Node-Id/identity ignored on node routes"

echo "==> starting host node runner (Codex native OS sandbox, host CLI auth in place)"
HOST_RUNNER_START=$(python3 - \
	"$WORK_DIR/logs/host-node.log" \
	"$WORK_DIR/secrets/node-token" \
	"$REPO_ROOT" \
	"http://127.0.0.1:$GATEWAY_PORT" \
	"$WORK_DIR" \
	"$TURN_TIMEOUT" \
	"$MODEL_OVERRIDE" <<'PY'
import os
import pathlib
import subprocess
import sys

(
    log_path,
    token_file,
    repo,
    coordinator_url,
    work,
    turn_timeout,
    model,
) = sys.argv[1:8]
token = pathlib.Path(token_file).read_text(encoding="utf-8").strip()
env = os.environ.copy()
env["AC_NODE_TOKEN"] = token
env["PYTHONPATH"] = repo + os.pathsep + env.get("PYTHONPATH", "")
cmd = [
    sys.executable,
    "-m",
    "node.runner",
    "--coordinator",
    coordinator_url,
    "--node-id",
    "N3",
    "--project-id",
    "P9",
    "--capability-ref",
    "K1",
    "--source",
    f"{repo}/examples/demo/repo",
    "--workspace-root",
    f"{work}/workspaces",
    "--store",
    f"{work}/node.sqlite3",
    "--harness",
    "codex",
    "--assertion-pack",
    f"{repo}/examples/demo/ac01.json",
    "--codex-sandbox",
    "workspace-write",
    "--codex-approval-policy",
    "never",
    "--poll-seconds",
    "2",
    "--heartbeat-seconds",
    "5",
    "--turn-timeout",
    turn_timeout,
    "--approval-ttl-seconds",
    "900",
]
if model:
    cmd += ["--model", model]
log = open(log_path, "ab")
proc = subprocess.Popen(
    cmd,
    env=env,
    stdout=log,
    stderr=subprocess.STDOUT,
    stdin=subprocess.DEVNULL,
    start_new_session=True,
)
print(proc.pid)
PY
) || fail "could not start host node runner"
HOST_NODE_PID=$(printf '%s\n' "$HOST_RUNNER_START" | tail -1 | tr -d '[:space:]')
[[ "$HOST_NODE_PID" =~ ^[0-9]+$ ]] || fail "invalid host node runner pid: $HOST_NODE_PID"
pass "host node runner started (pid $HOST_NODE_PID; host Codex CLI auth used in place, no credential copy)"

# Wait for N3 registration through the edge.
registered=0
for _ in $(seq 1 30); do
	kill -0 "$HOST_NODE_PID" 2>/dev/null || { dump_host_tail; fail "host node runner exited before registering"; }
	edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/projects/P9/nodes"
	if [[ "$RESPONSE_STATUS" == "200" ]] &&
		printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; d=json.load(sys.stdin); raise SystemExit(0 if any(n["nodeId"]=="N3" and n["environment"]["harness"]=="codex" for n in d["nodes"]) else 1)' 2>/dev/null; then
		registered=1
		break
	fi
	sleep 2
done
[[ "$registered" == "1" ]] || { dump_host_tail; fail "host node N3 did not register in P9"; }
grep -q "node protocol token configured for coordinator calls" "$WORK_DIR/logs/host-node.log" 2>/dev/null ||
	fail "host node runner did not report node protocol token configuration"
pass "host node N3 self-registered in P9 (harness codex) through the loopback gateway using its per-node token"

# ---------------------------------------------------------------------------
# Disposable AC01 task through the edge
# ---------------------------------------------------------------------------

echo "==> creating disposable AC01 task through the Caddy edge"
TASK_PAYLOAD=$(python3 - "$REPO_ROOT/quality/fixtures/t42/goldens/messages/p2-task-create.request.json" "$(date +%s)" "$MODE" <<'PY'
import json
import sys

source, nonce, mode = sys.argv[1], sys.argv[2], sys.argv[3]
data = json.loads(open(source, encoding="utf-8").read())
data["clientTaskId"] = f"{'stage11-p4-cancel' if mode == 'p4-cancel' else 'host-node-real'}-{nonce}"
data["projectId"] = "P9"
data["nodeId"] = "N3"
data["harness"] = "codex"
data["mode"] = "MANAGED_WRITE"
data["capabilityRef"] = "K1"
goal = data["goal"]
if mode == "p4-cancel":
    goal["instructionRef"] = (
        "Do not use any tools. Do not create or modify any files. This is a "
        "timeliness experiment for cancellation; the allowed-objects note is "
        "for a later step only. Start writing immediately. Write a detailed "
        "essay of about 2500 words explaining how ocean tides work, their "
        "astronomical causes and their daily patterns. Include the full essay "
        "in one response."
    )
    goal["allow"] = [goal["allow"][0]]
    goal["deny"] = []
else:
    goal["instructionRef"] = (
        "In the isolated workspace, update web/index.html so it contains the exact "
        "text: Hello from AgentConsistency. Modify ONLY web/index.html; do not "
        "read, write, or modify any other file. Keep the change minimal and reply "
        "with a one-line summary when finished."
    )
goal["acceptanceRefs"] = ["AC01"]
print(json.dumps(data, separators=(",", ":")))
PY
)
edge_request -X POST \
	-H 'Content-Type: application/json' \
	-H "Idempotency-Key: host-node-create-$(date +%s)" \
	-H "Cookie: $COOKIE" \
	--data-binary "$TASK_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/tasks"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "task create expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_ID=$(task_field taskId)
[[ -n "$TASK_ID" ]] || fail "task create response missing taskId"
STARTUP_CMD_ID=$(task_field commandId)
pass "created task $TASK_ID (P9, host node N3, codex, AC01, project-claim carol@example.com)"

run_gateway_probe task --task-id "$TASK_ID"
pass "gateway probe: node-marked task read works with N3 token + spoofed X-Node-Id/identity; N10 token/missing token/user Q6 are rejected"

if [[ "$MODE" == "p4-cancel" ]]; then
	# Stage 11A opt-in deployed-stack P4 real-model cancel E2E. Default full
	# AC01 smoke flow below is unchanged unless --p4-cancel was passed.
	# shellcheck source=deploy/tests/smoke/p4_cancel_flow.sh
	source "$DEPLOY_DIR/tests/smoke/p4_cancel_flow.sh"
	run_p4_cancel_flow
	echo ""
	echo "host-node Codex P4-cancel smoke passed: $PASSED check(s)"
	echo "  task: $TASK_ID (phase CANCELLED, START_RUN REJECTED, CANCEL_RUN APPLIED D4)"
	echo "  node: host node runner N3 (host Codex CLI + native OS sandbox; no credential copy)"
	echo "  edge: Caddy/auth-stub user API (Cookie), coordinator/web/oauth2-proxy/caddy/host-node-gateway containers; host node via loopback gateway"
	echo "  evidence: ${EVIDENCE_DIR:-$WORK_DIR/evidence/p4-cancel}"
	exit 0
fi

# ---------------------------------------------------------------------------
# Real START_RUN host turn -> hold -> CORRECTION
# ---------------------------------------------------------------------------

echo "==> waiting for real host Codex START_RUN turn and CORRECTION approval (timeout ${WAIT_TIMEOUT}s)"
wait_for_approval CORRECTION "CORRECTION approval"

edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
AP_RUN_ID=$(task_field currentRunId)
AP_EPOCH=$(task_field currentRunEpoch)
json_check 'import json,sys; d=json.load(sys.stdin); assert d["phase"]=="WAITING_DECISION", d; assert d["currentRunId"], d; assert d["currentRunEpoch"], d' \
	"task should be WAITING_DECISION after real START_RUN"
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["kind"]=="CORRECTION", d; assert d["state"]=="PENDING", d; assert d["executable"] is True, d; assert "CORRECT" in d["choices"], d; assert d["runId"]==sys.argv[1], d' \
	"CORRECTION approval" "$AP_RUN_ID"
pass "real host Codex START_RUN completed: task WAITING_DECISION, run $AP_RUN_ID epoch $AP_EPOCH, CORRECTION approval PENDING"

write_hit=$(find "$WORK_DIR/workspaces" -path "*/web/index.html" -type f -exec grep -l "Hello from AgentConsistency" {} \; 2>/dev/null | head -1) ||
	write_hit=""
[[ -n "$write_hit" ]] ||
	{ dump_host_tail; fail "real host START_RUN did not write AC01 text into the host workspace"; }
pass "host Codex wrote AC01 text into the isolated host workspace: ${write_hit#"$WORK_DIR/workspaces"/}"

fetch_manifests "$WORK_DIR/evidence/context-manifests-start.json"
MANIFEST_COUNT_START=$(manifest_count "$WORK_DIR/evidence/context-manifests-start.json")
[[ "$MANIFEST_COUNT_START" -ge 1 ]] ||
	fail "central ContextManifest audit has no record for the host START_RUN turn"
if ! python3 - "$WORK_DIR/evidence/context-manifests-start.json" <<'PY'
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
items = data["items"]
assert all(item.get("p0Digest") and item.get("manifestDigest") for item in items), items
assert all(item.get("manifest", {}).get("p0Digest") for item in items), items
PY
then
	fail "ContextManifest audit records are missing p0Digest/manifestDigest"
fi
pass "central ContextManifest audit active through edge Q6: $(manifest_summary "$WORK_DIR/evidence/context-manifests-start.json")"

# ---------------------------------------------------------------------------
# CORRECTION = CORRECT -> host CORRECT turn -> verification -> FINAL -> DONE
# ---------------------------------------------------------------------------

echo "==> deciding CORRECTION = CORRECT (host CORRECT turn follows)"
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_REV=$(task_field rev)
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
AP_REV=$(task_field approvalRev)
AP_DIGEST=$(task_field boundDigest)
DECISION_PAYLOAD=$(python3 - "$TASK_REV" "$AP_REV" "$AP_DIGEST" "CORRECT" \
	"host-node smoke: approve CORRECT after real host START_RUN" <<'PY'
import json
import sys

rev, approval_rev, digest, choice, reason = sys.argv[1:6]
print(
    json.dumps(
        {
            "choice": choice,
            "expectedTaskRev": rev,
            "expectedApprovalRev": approval_rev,
            "boundDigest": digest,
            "reason": reason,
        },
        separators=(",", ":"),
    )
)
PY
)
edge_request -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: host-node-correction-decision' \
	-H "Cookie: $COOKIE" \
	--data-binary "$DECISION_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID/decisions"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "CORRECTION decision expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["choice"]=="CORRECT", d; assert d["approvalState"]=="DECIDED", d; assert d["taskId"]==sys.argv[1], d' \
	"CORRECTION decision response" "$TASK_ID"
pass "CORRECTION decided CORRECT (task phase $(task_field taskPhase), command $(task_field commandId))"

echo "==> waiting for real host Codex CORRECT turn, AC01 verification and FINAL approval (timeout ${WAIT_TIMEOUT}s)"
wait_for_approval FINAL "FINAL approval"

edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["phase"]=="AWAITING_ACCEPTANCE", d; assert d["currentRunId"], d' \
	"task should be AWAITING_ACCEPTANCE after verification"
FINAL_RUN_ID=$(task_field currentRunId)
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "FINAL approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["kind"]=="FINAL", d; assert d["state"]=="PENDING", d; assert d["executable"] is True, d; assert "ACCEPT" in d["choices"], d; assert d["runId"]==sys.argv[1], d; f=d["boundFacts"]; assert f.get("bundleId") and f.get("artifactRef") and f.get("workspaceRev"), f' \
	"FINAL approval" "$FINAL_RUN_ID"
pass "real host Codex CORRECT turn completed and AC01 verification passed: task AWAITING_ACCEPTANCE, FINAL approval PENDING"

edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID/events?limit=100"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "task events expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
printf '%s' "$RESPONSE_BODY" > "$WORK_DIR/evidence/task-events-final.json"
EVENT_KINDS=$(python3 - "$WORK_DIR/evidence/task-events-final.json" <<'PY'
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
kinds = [item.get("kind") for item in data.get("items", [])]
for required in ("BundleSubmitted", "ApprovalOpened", "TaskPhaseChanged"):
    assert required in kinds, (required, kinds)
print(",".join(sorted(set(kinds))))
PY
) || fail "task events missing BundleSubmitted/ApprovalOpened/TaskPhaseChanged"
pass "task events show the E2 bundle and FINAL approval were recorded ($EVENT_KINDS)"

fetch_manifests "$WORK_DIR/evidence/context-manifests-final.json"
MANIFEST_COUNT_FINAL=$(manifest_count "$WORK_DIR/evidence/context-manifests-final.json")
[[ "$MANIFEST_COUNT_FINAL" -ge 2 ]] ||
	fail "expected at least 2 central ContextManifest records (START_RUN + CORRECT), got $MANIFEST_COUNT_FINAL"
if ! python3 - "$WORK_DIR/evidence/context-manifests-final.json" "$FINAL_RUN_ID" <<'PY'
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
run_id = sys.argv[2]
items = data["items"]
assert all(item.get("p0Digest") and item.get("manifestDigest") for item in items), items
assert any(item.get("runId") == run_id for item in items), items
assert len({item.get("commandId") for item in items}) >= 2, items
PY
then
	fail "central ContextManifest audit missing per-turn records for START_RUN/CORRECT"
fi
pass "central ContextManifest audit has per-turn records for both host turns: $(manifest_summary "$WORK_DIR/evidence/context-manifests-final.json")"

verified_line=$(grep -a "verified task .*allPass=True eligible=True" "$WORK_DIR/logs/host-node.log" | tail -1 || true)
[[ -n "$verified_line" ]] ||
	{ dump_host_tail; fail "host node runner did not log AC01 verification allPass=True eligible=True"; }
verified_redacted=$(printf '%s' "$verified_line" | redact_stream)
printf '    %s\n' "$verified_redacted"
pass "host node runner verified AC01 (allPass=True, eligible=True) and opened the FINAL approval"

echo "==> deciding FINAL = ACCEPT"
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_REV=$(task_field rev)
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "FINAL approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
AP_REV=$(task_field approvalRev)
AP_DIGEST=$(task_field boundDigest)
FINAL_DECISION_PAYLOAD=$(python3 - "$TASK_REV" "$AP_REV" "$AP_DIGEST" "ACCEPT" \
	"host-node smoke: accept verified AC01 candidate" <<'PY'
import json
import sys

rev, approval_rev, digest, choice, reason = sys.argv[1:6]
print(
    json.dumps(
        {
            "choice": choice,
            "expectedTaskRev": rev,
            "expectedApprovalRev": approval_rev,
            "boundDigest": digest,
            "reason": reason,
        },
        separators=(",", ":"),
    )
)
PY
)
edge_request -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: host-node-final-decision' \
	-H "Cookie: $COOKIE" \
	--data-binary "$FINAL_DECISION_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID/decisions"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "FINAL decision expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["choice"]=="ACCEPT", d; assert d["approvalState"]=="DECIDED", d; assert d["taskId"]==sys.argv[1], d' \
	"FINAL decision response" "$TASK_ID"
wait_for_phase DONE "task DONE" 90

edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "final task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["phase"]=="DONE", d; assert d["creator"]=="carol@example.com", d; assert d["goalVersion"]=="1", d' \
	"final task detail"
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "final approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["kind"]=="FINAL", d; assert d["state"]=="DECIDED", d; assert d["choice"]=="ACCEPT", d' \
	"final approval detail"
pass "FINAL accepted: task $TASK_ID phase=DONE, goalVersion 1, FINAL approval DECIDED/ACCEPT (run $FINAL_RUN_ID)"

# ---------------------------------------------------------------------------
# Sensitive-data scan (host auth file in place; no copy made)
# ---------------------------------------------------------------------------

echo "==> scanning service logs, host-node log and artifacts for auth material (values never printed)"
compose logs --no-color caddy coordinator web oauth2-proxy host-node-gateway >"$WORK_DIR/logs/all-services.log" 2>&1 || true
scan_summary=$(python3 - "$AUTH_FILE" "$WORK_DIR/logs/all-services.log" "$WORK_DIR" \
	"$WORK_DIR/secrets/node-token" "$WORK_DIR/secrets/n10-token" <<'PY'
import json
import pathlib
import sys

auth_path = pathlib.Path(sys.argv[1])
services_log = pathlib.Path(sys.argv[2])
artifacts = pathlib.Path(sys.argv[3])
auth = json.loads(auth_path.read_text(encoding="utf-8"))
values = set()


def collect(value):
    if isinstance(value, dict):
        for item in value.values():
            collect(item)
    elif isinstance(value, list):
        for item in value:
            collect(item)
    elif isinstance(value, str) and len(value) >= 12:
        values.add(value)


collect(auth)
for extra in sys.argv[4:]:
    value = pathlib.Path(extra).read_text(encoding="utf-8").strip()
    if value:
        values.add(value)
services_text = services_log.read_text(encoding="utf-8", errors="replace")
artifact_texts = []
secrets_dir = (artifacts / "secrets").resolve()
for path in sorted(artifacts.rglob("*")):
    if not path.is_file() or path == services_log:
        continue
    try:
        path.resolve().relative_to(secrets_dir)
        continue
    except ValueError:
        pass
    if path.is_file():
        try:
            artifact_texts.append(path.read_text(encoding="utf-8", errors="replace"))
        except UnicodeDecodeError:
            pass
exact_matches = sum(
    1
    for value in values
    if value in services_text or any(value in text for text in artifact_texts)
)
jwt_matches = services_text.count("eyJ")
spoof_leaks = [
    marker
    for marker in ("spoofed-host-node", "evil.test", "sinan_smoke=carol@example.com")
    if marker in services_text
]
print(
    f"credential_strings_checked={len(values)} "
    f"exact_matches_in_logs_or_artifacts={exact_matches} "
    f"jwt_prefix_occurrences_in_service_logs={jwt_matches} "
    f"spoof_marker_leaks={len(spoof_leaks)}"
)
if exact_matches or jwt_matches or spoof_leaks:
    raise SystemExit("auth material found in logs/artifacts")
PY
) || fail "auth material or spoofed identity markers were found in service logs or host-node artifacts"
printf '    %s\n' "$scan_summary"
pass "host Codex auth material, per-node tokens and spoofed identity/cookie markers absent from gateway/service logs, host-node log and artifacts (0 matches)"

echo ""
echo "host-node Codex smoke passed: $PASSED check(s), 0 skipped"
echo "  task: $TASK_ID (phase DONE, AC01 verified by host node runner, FINAL ACCEPT)"
echo "  node: host node runner N3 (host Codex CLI + native OS sandbox; no credential copy)"
echo "  gateway: 127.0.0.1:$GATEWAY_PORT exposes ONLY node-protocol paths; user API/health/Q6 blocked; coordinator unpublished"
echo "  coordinator/web/auth-stub/Caddy/host-node-gateway: containers; host node reached coordinator only via the loopback gateway"
echo "  audit: $MANIFEST_COUNT_FINAL central ContextManifest record(s) for the real turns"
echo "  ExecutionGuard + ContextPolicy + central audit active; production compose.yaml unchanged; supported compose.host-node profile."
