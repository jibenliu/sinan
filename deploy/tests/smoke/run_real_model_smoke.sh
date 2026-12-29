#!/usr/bin/env bash
# OPT-IN in-container real model turn smoke for deploy/ (Codex and Claude).
#
# This is NOT part of `validate.sh` or `run_smoke.sh`: it invokes a real model
# CLI and consumes real model quota. It is gated behind AC_RUN_REAL_MODEL=1.
#
# Harnesses:
#   --harness codex (required; explicit choice — there is no default harness)
#     Uses the host Codex CLI login (~/.codex/auth.json), injected as the
#     `codex_auth` Docker secret. Because Codex 0.179 workspace-write uses
#     bundled bubblewrap, which cannot set up its mount namespace under
#     Docker/Colima's default seccomp/AppArmor as a non-root user, the
#     TEST-ONLY compose.real-model.yaml override runs node-runner as root with
#     CAP_SYS_ADMIN + CAP_SETFCAP and seccomp/AppArmor unconfined. This is an
#     explicit test-only sandbox-enabling posture, NOT a production profile.
#   --harness claude
#     Uses the host Claude CLI auth environment (by default the `env` block of
#     ~/.claude/settings.json, or --claude-auth-file with a dotenv/JSON file),
#     injected as the `claude_auth` Docker secret. The container runs in the
#     UNMODIFIED production node-runner posture (non-root UID 10001,
#     no-new-privileges, default seccomp/AppArmor, no added capabilities).
#
# What it does (both harnesses)
#   1. Copies/injects only the minimal auth material into a private temporary
#      Docker secret under ignored deploy/.smoke/; auth values are never
#      printed. A test-only wrapper entrypoint stages the secret in the
#      disposable container (Codex auth.json or Claude env) and the temp copy
#      plus node_data volume are always deleted on exit.
#   2. Builds the real images and starts coordinator + web + auth-stub edge +
#      node-runner (production entrypoint/runner, real CLI).
#   3. Confirms container egress to the configured provider endpoint (no creds
#      sent) and asserts the runtime posture/sandbox/guard settings.
#   4. Creates a disposable task through Caddy (AC01: web/index.html must
#      contain "Hello from AgentConsistency"), waits for the real START_RUN
#      turn + policy hold + CORRECTION approval, verifies central audit via
#      read-only Q6 (through the edge), decides CORRECTION=CORRECT, waits for
#      the real CORRECT turn + AC01 verification + FINAL approval, then
#      decides FINAL=ACCEPT and waits for DONE.
#   5. Scans service logs/artifacts for auth material (exact values/JWT
#      prefixes) without printing values, then tears everything down.
#
# Sandbox/guard/audit are NOT disabled for either harness. Production
# compose.yaml is unchanged; see deploy/README.md for the Codex sandbox
# posture investigation and the supported host-node path.
#
# Usage:
#   AC_RUN_REAL_MODEL=1 deploy/tests/smoke/run_real_model_smoke.sh --harness codex|claude [--keep]
#       [--auth-file PATH] [--claude-auth-file PATH]
#       [--model MODEL] [--turn-timeout SEC] [--wait-timeout SEC]
#
# Required: AC_RUN_REAL_MODEL=1 (explicit opt-in; real model quota is used).
# Docker/Compose, python3, openssl. For non-default base images, set
# AC_PYTHON_BASE_IMAGE / AC_NODE_BASE_IMAGE as with the other smokes.
# The stack uses compose project "sinan-real-smoke" on 127.0.0.1:18084/18447.
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
REPO_ROOT="$(cd "$DEPLOY_DIR/.." && pwd -P)"
WORK_DIR="$DEPLOY_DIR/.smoke/real-run"
PROJECT="sinan-real-smoke"
PUBLIC_HOST="sinan.real.test"
PUBLIC_URL="https://$PUBLIC_HOST"
HTTP_PORT="${AC_REAL_SMOKE_HTTP_PORT:-18084}"
HTTPS_PORT="${AC_REAL_SMOKE_HTTPS_PORT:-18447}"
EDGE_SUBNET="${AC_REAL_SMOKE_EDGE_SUBNET:-172.31.254.0/24}"
DOCKER_BIN="${AC_DOCKER_BIN:-docker}"
ENV_FILE="$WORK_DIR/real-smoke.env"
COOKIE="sinan_smoke=carol@example.com; sinan_smoke_groups=P9"

AUTH_FILE="${AC_CODEX_AUTH_FILE:-$HOME/.codex/auth.json}"
CLAUDE_AUTH_FILE="${AC_CLAUDE_AUTH_FILE:-$HOME/.claude/settings.json}"
HARNESS=""
MODEL_OVERRIDE="${AC_NODE_MODEL:-}"
TURN_TIMEOUT="${AC_NODE_TURN_TIMEOUT:-300}"
WAIT_TIMEOUT="${AC_REAL_MODEL_WAIT_TIMEOUT:-420}"
AUTH_TMP=""
AUTH_SECRET_PATH=""
COMPOSE_OVERRIDE=""
CLAUDE_BASE_HOST=""
CLAUDE_MODEL_NAME=""
STACK_UP=0
KEEP=0
PASSED=0
SKIPPED=0
TASK_ID=""
APPROVAL_ID=""
TASK_REV=""
MANIFEST_COUNT_START=0
MANIFEST_COUNT_FINAL=0

usage() {
	sed -n '2,/^set -euo pipefail$/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

pass() {
	PASSED=$((PASSED + 1))
	printf '  [PASS] %s\n' "$*"
}

fail() {
	printf '  [FAIL] %s\n' "$*" >&2
	exit 1
}

compose() {
	"$DOCKER_BIN" compose -p "$PROJECT" --env-file "$ENV_FILE" \
		-f "$DEPLOY_DIR/compose.yaml" \
		-f "$DEPLOY_DIR/tests/smoke/compose.smoke.yaml" \
		-f "$COMPOSE_OVERRIDE" "$@"
}

# Print a redacted node-runner log tail on failure (never dump raw auth).
dump_runner_tail() {
	printf '  --- node-runner log tail (redacted) ---\n' >&2
	compose logs --no-color --tail=120 node-runner 2>&1 | python3 -c '
import re
import sys

text = sys.stdin.read()
text = re.sub(r"eyJ[A-Za-z0-9._-]+", "<jwt>", text)
text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+", "<email>", text)
text = re.sub(r"\b[A-Za-z0-9_-]{40,}\b", "<redacted>", text)
for line in text.splitlines()[-80:]:
    print(line)
' >&2 || true
}

cleanup() {
	local status=$?
	set +e
	trap - EXIT
	if [[ "$STACK_UP" == "1" ]]; then
		printf '\ncleaning up real-model smoke stack (project %s) and its volumes...\n' "$PROJECT"
		compose down --volumes --remove-orphans >/dev/null 2>&1 || true
	fi
	if [[ -n "$AUTH_TMP" ]]; then
		rm -rf "$AUTH_TMP"
		AUTH_TMP=""
		printf 'removed temporary model auth copy (never printed)\n'
	fi
	if [[ $status -eq 0 && "$KEEP" != "1" ]]; then
		rm -rf "$WORK_DIR"
	else
		printf 'real-model smoke artifacts kept at: %s\n' "$WORK_DIR"
	fi
	# Verify the smoke left no project resources or temp auth behind.
	if "$DOCKER_BIN" ps -a --format '{{.Names}}' 2>/dev/null | grep -q "^${PROJECT}-"; then
		printf 'WARNING: containers for %s still present\n' "$PROJECT" >&2
	fi
	if "$DOCKER_BIN" volume ls --format '{{.Name}}' 2>/dev/null | grep -q "^${PROJECT}_"; then
		printf 'WARNING: volumes for %s still present\n' "$PROJECT" >&2
	fi
	if "$DOCKER_BIN" network ls --format '{{.Name}}' 2>/dev/null | grep -q "^${PROJECT}_"; then
		printf 'WARNING: networks for %s still present\n' "$PROJECT" >&2
	fi
	exit "$status"
}

while [[ $# -gt 0 ]]; do
	case "$1" in
		--keep) KEEP=1; shift ;;
		--harness)
			[[ $# -ge 2 ]] || { echo "error: --harness needs codex or claude" >&2; exit 2; }
			HARNESS="$2"; shift 2 ;;
		--auth-file)
			[[ $# -ge 2 ]] || { echo "error: --auth-file needs a path" >&2; exit 2; }
			AUTH_FILE="$2"; shift 2 ;;
		--claude-auth-file)
			[[ $# -ge 2 ]] || { echo "error: --claude-auth-file needs a path" >&2; exit 2; }
			CLAUDE_AUTH_FILE="$2"; shift 2 ;;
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

if [[ -z "$HARNESS" ]]; then
	echo "error: --harness is required (explicit choice, no default)." >&2
	echo "       Re-run with: AC_RUN_REAL_MODEL=1 $0 --harness codex [--keep]" >&2
	echo "                or: AC_RUN_REAL_MODEL=1 $0 --harness claude [--keep]" >&2
	exit 2
fi

case "$HARNESS" in
	codex) COMPOSE_OVERRIDE="$DEPLOY_DIR/tests/smoke/compose.real-model.yaml" ;;
	claude) COMPOSE_OVERRIDE="$DEPLOY_DIR/tests/smoke/compose.real-model-claude.yaml" ;;
	*)
		echo "error: --harness must be 'codex' or 'claude' (got: $HARNESS)" >&2
		exit 2
		;;
esac

if [[ "${AC_RUN_REAL_MODEL:-}" != "1" ]]; then
	echo "error: refusing to run without explicit opt-in." >&2
	echo "       This smoke invokes a real model CLI and consumes real model quota." >&2
	echo "       Re-run with: AC_RUN_REAL_MODEL=1 $0 --harness $HARNESS [--keep]" >&2
	exit 2
fi

trap cleanup EXIT

for tool in "$DOCKER_BIN" python3 openssl; do
	command -v "$tool" >/dev/null 2>&1 || {
		echo "error: required tool not found: $tool" >&2
		exit 1
	}
done
	"$DOCKER_BIN" info >/dev/null 2>&1 || {
	echo "error: Docker daemon is not reachable" >&2
	exit 1
}

rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR/tls" "$WORK_DIR/secrets" "$WORK_DIR/logs" "$WORK_DIR/evidence"
chmod 700 "$WORK_DIR/secrets"

# ---------------------------------------------------------------------------
# Minimal temporary auth copy -> Docker secret (never printed, always removed)
# ---------------------------------------------------------------------------
umask 077
mkdir -p "$DEPLOY_DIR/.smoke"
# Keep the temporary secret copy under the repo's ignored deploy/.smoke/ so the
# Colima/Docker VM can bind-mount it as a Docker secret (macOS TMPDIR is not
# mounted into the VM). The directory is removed by the cleanup trap.
AUTH_TMP="$(mktemp -d "$DEPLOY_DIR/.smoke/real-auth.XXXXXX")"
chmod 700 "$AUTH_TMP"

export AC_SMOKE_AUTH_STUB="$DEPLOY_DIR/tests/smoke/auth_stub.py"
export AC_REAL_MODEL_ENTRYPOINT_HOST_PATH="$DEPLOY_DIR/tests/smoke/real_model_entrypoint.sh"

if [[ "$HARNESS" == "codex" ]]; then
	[[ -s "$AUTH_FILE" ]] || {
		echo "error: host Codex auth file not found or empty." >&2
		echo "       Expected: $AUTH_FILE" >&2
		echo "       Run 'codex login' on the host, or pass --auth-file PATH." >&2
		exit 1
	}
	cp "$AUTH_FILE" "$AUTH_TMP/auth.json"
	chmod 600 "$AUTH_TMP/auth.json"
	AUTH_SECRET_PATH="$AUTH_TMP/auth.json"
	if ! python3 - "$AUTH_SECRET_PATH" <<'PY'
import json
import sys

path = sys.argv[1]
data = json.loads(open(path, encoding="utf-8").read())
if not isinstance(data, dict) or not data:
    raise SystemExit("auth file is not a non-empty JSON object")
if not (data.get("tokens") or data.get("OPENAI_API_KEY")):
    raise SystemExit("auth file has no tokens/OPENAI_API_KEY")
print("codex auth copy prepared (JSON shape valid; contents not printed)")
PY
	then
		echo "error: Codex auth file is not usable (missing tokens/OPENAI_API_KEY)" >&2
		exit 1
	fi
	export AC_REAL_MODEL_CODEX_AUTH_FILE="$AUTH_SECRET_PATH"
	pass "prepared private temporary Codex auth secret (contents never printed)"
else
	[[ -s "$CLAUDE_AUTH_FILE" ]] || {
		echo "error: host Claude auth configuration not found or empty." >&2
		echo "       Expected: $CLAUDE_AUTH_FILE (host ~/.claude/settings.json env" >&2
		echo "       with ANTHROPIC_AUTH_TOKEN/ANTHROPIC_BASE_URL, or a dotenv file)." >&2
		echo "       Run 'claude auth login' on the host, or pass --claude-auth-file PATH." >&2
		exit 1
	}
	CLAUDE_META=$(python3 - "$CLAUDE_AUTH_FILE" "$AUTH_TMP/claude-auth.env" <<'PY'
import json
import pathlib
import sys
import urllib.parse

source = pathlib.Path(sys.argv[1])
dest = pathlib.Path(sys.argv[2])
raw = source.read_text(encoding="utf-8")
env = {}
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
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_DEFAULT_FABLE_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_SUBAGENT_MODEL",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
]
lines = []
for key in allowed:
    value = env.get(key)
    if value:
        if "\n" in value or "\r" in value:
            raise SystemExit(f"{key} must be a single line")
        lines.append(f"{key}={value}")
if not any(
    key in env
    for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
):
    raise SystemExit("no Claude credential found in auth source")
dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
dest.chmod(0o600)
base = env.get("ANTHROPIC_BASE_URL", "")
host = urllib.parse.urlsplit(base).hostname or ""
model = env.get("ANTHROPIC_MODEL", "")
print(f"keys={len(lines)}")
print(f"base_host={host}")
print(f"model={model}")
PY
) || {
		rm -f "$AUTH_TMP/claude-auth.env"
		echo "error: host Claude auth configuration is not usable (no ANTHROPIC_AUTH_TOKEN/ANTHROPIC_API_KEY/CLAUDE_CODE_OAUTH_TOKEN)" >&2
		exit 1
	}
	CLAUDE_BASE_HOST=$(printf '%s\n' "$CLAUDE_META" | sed -n 's/^base_host=//p')
	CLAUDE_MODEL_NAME=$(printf '%s\n' "$CLAUDE_META" | sed -n 's/^model=//p')
	CLAUDE_KEY_COUNT=$(printf '%s\n' "$CLAUDE_META" | sed -n 's/^keys=//p')
	AUTH_SECRET_PATH="$AUTH_TMP/claude-auth.env"
	export AC_REAL_MODEL_CLAUDE_AUTH_FILE="$AUTH_SECRET_PATH"
	pass "prepared private temporary Claude auth secret (${CLAUDE_KEY_COUNT:-0} variables; values never printed)"
fi

echo "==> generating disposable smoke TLS/secrets (test-only)"
openssl req -x509 -newkey rsa:2048 -nodes \
	-keyout "$WORK_DIR/tls/privkey.pem" \
	-out "$WORK_DIR/tls/fullchain.pem" \
	-days 2 -subj "/CN=$PUBLIC_HOST" \
	-addext "subjectAltName=DNS:$PUBLIC_HOST" >/dev/null 2>&1
chmod 600 "$WORK_DIR/tls/privkey.pem"
printf '%s' 'real-smoke-client-secret-not-real' > "$WORK_DIR/secrets/oauth2-client-secret"
openssl rand 32 > "$WORK_DIR/secrets/oauth2-cookie-secret"
openssl rand -hex 32 > "$WORK_DIR/secrets/node-token"
python3 - "$WORK_DIR/secrets/node-tokens" "$(cat "$WORK_DIR/secrets/node-token")" <<'PY'
import json
import sys

path, n3_token = sys.argv[1:3]
with open(path, "w", encoding="utf-8") as handle:
    json.dump({"N3": n3_token}, handle)
    handle.write("\n")
PY
: > "$WORK_DIR/secrets/node.env"
: > "$WORK_DIR/secrets/oauth2-proxy.env"
chmod 600 "$WORK_DIR/secrets/"*

SMOKE_WORK_DIR="$WORK_DIR" \
SMOKE_REPO_ROOT="$REPO_ROOT" \
SMOKE_AUTH_STUB="$AC_SMOKE_AUTH_STUB" \
SMOKE_ENTRYPOINT="$AC_REAL_MODEL_ENTRYPOINT_HOST_PATH" \
SMOKE_MODEL="$MODEL_OVERRIDE" \
SMOKE_TURN_TIMEOUT="$TURN_TIMEOUT" \
SMOKE_HARNESS="$HARNESS" \
SMOKE_CODEX_AUTH_FILE="${AC_REAL_MODEL_CODEX_AUTH_FILE:-}" \
SMOKE_CLAUDE_AUTH_FILE="${AC_REAL_MODEL_CLAUDE_AUTH_FILE:-}" \
python3 - "$DEPLOY_DIR/.env.example" "$ENV_FILE" <<'PY'
import os
import sys
from pathlib import Path

template = Path(sys.argv[1]).read_text(encoding="utf-8")
work = Path(os.environ["SMOKE_WORK_DIR"])
repo = Path(os.environ["SMOKE_REPO_ROOT"])
overrides = {
    "AC_COMPOSE_PROJECT": "sinan-real-smoke",
    "AC_PUBLIC_HOST": "sinan.real.test",
    "AC_PUBLIC_URL": "https://sinan.real.test",
    "AC_HTTP_BIND": "127.0.0.1",
    "AC_HTTP_PORT": "18084",
    "AC_HTTPS_BIND": "127.0.0.1",
    "AC_HTTPS_PORT": "18447",
    "AC_EDGE_SUBNET": "172.31.254.0/24",
    "AC_TLS_CERT_DIR": str(work / "tls"),
    "AC_SECRETS_DIR": str(work / "secrets"),
    "AC_OIDC_ISSUER_URL": "https://idp.smoke.test/realms/pilot",
    "AC_OIDC_CLIENT_ID": "sinan-real-smoke",
    "AC_OIDC_EMAIL_DOMAINS": "smoke.test",
    "AC_OIDC_GROUPS_CLAIM": "groups",
    "AC_NODE_SOURCE_HOST_PATH": str(repo / "examples" / "demo" / "repo"),
    "AC_NODE_ASSERTIONS_HOST_PATH": str(repo / "examples" / "demo"),
    "AC_NODE_ASSERTION_PACKS": "/srv/source/assertions/ac01.json",
    "AC_NODE_ENV_FILE": str(work / "secrets" / "node.env"),
    "AC_OAUTH2_PROXY_ENV_FILE": str(work / "secrets" / "oauth2-proxy.env"),
    "AC_NODE_HARNESS": os.environ["SMOKE_HARNESS"],
    "AC_NODE_MODEL": os.environ["SMOKE_MODEL"],
    "AC_NODE_CLAUDE_PERMISSION_MODE": "acceptEdits",
    "AC_NODE_TURN_TIMEOUT": os.environ["SMOKE_TURN_TIMEOUT"],
    "AC_NODE_POLL_SECONDS": "2",
    "AC_NODE_HEARTBEAT_SECONDS": "5",
    "AC_NODE_APPROVAL_TTL_SECONDS": "900",
    "AC_SMOKE_AUTH_STUB": os.environ["SMOKE_AUTH_STUB"],
    "AC_REAL_MODEL_ENTRYPOINT_HOST_PATH": os.environ["SMOKE_ENTRYPOINT"],
}
if os.environ.get("SMOKE_CODEX_AUTH_FILE"):
    overrides["AC_REAL_MODEL_CODEX_AUTH_FILE"] = os.environ["SMOKE_CODEX_AUTH_FILE"]
if os.environ.get("SMOKE_CLAUDE_AUTH_FILE"):
    overrides["AC_REAL_MODEL_CLAUDE_AUTH_FILE"] = os.environ["SMOKE_CLAUDE_AUTH_FILE"]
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
python3 "$DEPLOY_DIR/scripts/preflight.py" --env-file "$ENV_FILE" \
	>"$WORK_DIR/logs/preflight.log" 2>&1 ||
	{ cat "$WORK_DIR/logs/preflight.log"; fail "preflight failed"; }
pass "preflight.py passed against the real-model smoke environment"

# ---------------------------------------------------------------------------
# Request helpers
# ---------------------------------------------------------------------------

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

internal_request() {
	local raw
	raw=$(compose exec -T caddy curl -s -S -w $'\n%{http_code}' "$@") ||
		fail "internal curl failed: $*"
	RESPONSE_STATUS="${raw##*$'\n'}"
	RESPONSE_BODY="${raw%$'\n'*}"
	printf '%s' "$RESPONSE_BODY" > "$WORK_DIR/last-internal-response.json"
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
		edge_request -H "Cookie: $COOKIE" \
			"https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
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
				dump_runner_tail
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
	dump_runner_tail
	fail "timed out after ${timeout}s waiting for $label"
}

wait_for_phase() {
	local want="$1"
	local label="$2"
	local timeout="${3:-120}"
	local start=$SECONDS
	while (( SECONDS - start < timeout )); do
		edge_request -H "Cookie: $COOKIE" \
			"https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
		[[ "$RESPONSE_STATUS" == "200" ]] ||
			fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
		local phase
		phase=$(task_field phase)
		if [[ "$phase" == "$want" ]]; then
			return 0
		fi
		case "$phase" in
			BLOCKED|FAILED|CANCELLED)
				dump_runner_tail
				fail "task entered terminal phase $phase while waiting for $label"
				;;
		esac
		sleep 3
	done
	dump_runner_tail
	fail "timed out after ${timeout}s waiting for $label"
}

# Fetch a task's central ContextManifest audit rows through the Caddy edge
# (read-only Q6 GET; spoofed identity/project/node headers sent to prove
# stripping) as the task creator.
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
# Build and start the real stack
# ---------------------------------------------------------------------------

echo "==> building images (coordinator, web, node-runner with real CLIs)"
if ! compose build coordinator web node-runner >"$WORK_DIR/logs/build.log" 2>&1; then
	tail -50 "$WORK_DIR/logs/build.log" >&2
	fail "compose build failed"
fi
pass "built coordinator, web and node-runner images from deploy/Dockerfiles"

if [[ "$HARNESS" == "codex" ]]; then
	HARNESS_LABEL="Codex"
else
	HARNESS_LABEL="Claude"
fi

echo "==> starting stack (project $PROJECT, 127.0.0.1:$HTTP_PORT/$HTTPS_PORT)"
STACK_UP=1
if ! compose up -d --wait --wait-timeout 240 \
	coordinator web oauth2-proxy caddy node-runner \
	>"$WORK_DIR/logs/up.log" 2>&1; then
	tail -60 "$WORK_DIR/logs/up.log" >&2
	compose ps >&2 || true
	fail "compose up failed"
fi
pass "stack started and all healthchecks passed (incl. node-runner with real ${HARNESS_LABEL} CLI)"

compose logs node-runner >"$WORK_DIR/logs/node-runner-start.log" 2>&1 || true
grep -q "node protocol token: configured" "$WORK_DIR/logs/node-runner-start.log" ||
	fail "node-runner did not load the node_token secret"
grep -q "starting node N3 in project P9 (harness ${HARNESS}" \
	"$WORK_DIR/logs/node-runner-start.log" ||
	fail "node-runner did not start with the ${HARNESS} harness"

if [[ "$HARNESS" == "codex" ]]; then
	grep -q "real-model-entrypoint: staged Codex auth from Docker secret" \
		"$WORK_DIR/logs/node-runner-start.log" ||
		fail "test wrapper did not stage Codex auth from the Docker secret"
	pass "node-runner loaded Codex auth from Docker secret and node protocol token (values not printed)"
	auth_meta=$(compose exec -T node-runner sh -c \
		'test -s "$HOME/.codex/auth.json" && stat -c "%a %U" "$HOME/.codex/auth.json"') ||
		fail "staged Codex auth file is missing in the node-runner container"
	[[ "$auth_meta" == "600 root" ]] ||
		fail "unexpected staged auth metadata: $auth_meta (expected 600 root under the test-only override)"
	pass "staged auth file present with mode 600 (metadata only: $auth_meta)"

	runtime_ev=$(compose exec -T node-runner sh -c '
printf "uid=%s cap_eff=%s seccomp=%s apparmor=%s codex_sandbox=%s approval_policy=%s\n" \
  "$(id -u)" \
  "$(awk "/^CapEff:/{print \$2}" /proc/self/status)" \
  "$(awk "/^Seccomp:/{print \$2}" /proc/self/status)" \
  "$(cat /proc/self/attr/current 2>/dev/null || echo unknown)" \
  "${AC_NODE_CODEX_SANDBOX:-}" "${AC_NODE_CODEX_APPROVAL_POLICY:-}"
') || fail "could not read node-runner runtime settings"
	printf '    %s\n' "$runtime_ev"
	printf '%s' "$runtime_ev" | grep -q "codex_sandbox=workspace-write" ||
		fail "Codex sandbox is not workspace-write: $runtime_ev"
	printf '%s' "$runtime_ev" | grep -q "approval_policy=never" ||
		fail "Codex approval policy is not never: $runtime_ev"
	printf '%s' "$runtime_ev" | grep -q "uid=0 " ||
		fail "expected test-only root override for Codex bwrap: $runtime_ev"
	if compose config --format json 2>/dev/null | grep -qE 'danger-full-access|dangerously-bypass-approvals-and-sandbox'; then
		fail "compose config unexpectedly enables a Codex sandbox bypass"
	fi
	pass "Codex sandbox=workspace-write, approval_policy=never; no bypass flags; guard/audit left enabled"
	printf '    note: TEST-ONLY node-runner runtime override (root + CAP_SYS_ADMIN + seccomp/apparmor unconfined)\n'
	printf '          is required for Codex bundled bubblewrap in this Docker/Colima environment.\n'
else
	grep -q "real-model-entrypoint: loaded .* Claude auth env variable" \
		"$WORK_DIR/logs/node-runner-start.log" ||
		fail "test wrapper did not load Claude auth env from the Docker secret"
	# `compose exec` gets a fresh environment, so inspect the running
	# node.runner process's inherited environment without printing values.
	claude_env_check=$(compose exec -T node-runner sh -c '
for d in /proc/[0-9]*; do
  cmd=$(tr "\0" " " < "$d/cmdline" 2>/dev/null || true)
  case "$cmd" in
    python3*node.runner*) ;;
    *) continue ;;
  esac
  env_text=$(tr "\0" "\n" < "$d/environ" 2>/dev/null || true)
  printf "%s\n" "$env_text" | grep -q "^ANTHROPIC_AUTH_TOKEN=." && echo credential_set
  printf "%s\n" "$env_text" | grep -q "^ANTHROPIC_API_KEY=." && echo credential_set
  printf "%s\n" "$env_text" | grep -q "^CLAUDE_CODE_OAUTH_TOKEN=." && echo credential_set
  printf "%s\n" "$env_text" | grep -q "^ANTHROPIC_BASE_URL=." && echo base_url_set
  break
done') || fail "could not inspect Claude auth env in node-runner"
	printf '%s\n' "$claude_env_check" | grep -q "credential_set" ||
		fail "Claude credential env is missing in node-runner"
	printf '%s\n' "$claude_env_check" | grep -q "base_url_set" ||
		fail "ANTHROPIC_BASE_URL is missing in node-runner"
	pass "node-runner loaded Claude auth env from Docker secret and node protocol token (values not printed)"

	runtime_ev=$(compose exec -T node-runner sh -c '
printf "uid=%s cap_eff=%s seccomp=%s apparmor=%s no_new_privs=%s claude_permission=%s\n" \
  "$(id -u)" \
  "$(awk "/^CapEff:/{print \$2}" /proc/self/status)" \
  "$(awk "/^Seccomp:/{print \$2}" /proc/self/status)" \
  "$(cat /proc/self/attr/current 2>/dev/null || echo unknown)" \
  "$(awk "/^NoNewPrivs:/{print \$2}" /proc/self/status)" \
  "${AC_NODE_CLAUDE_PERMISSION_MODE:-}"
') || fail "could not read node-runner runtime settings"
	printf '    %s\n' "$runtime_ev"
	printf '%s' "$runtime_ev" | grep -q "uid=10001 " ||
		fail "expected production non-root uid 10001 for Claude container: $runtime_ev"
	printf '%s' "$runtime_ev" | grep -q "no_new_privs=1" ||
		fail "expected no-new-privileges for Claude container: $runtime_ev"
	printf '%s' "$runtime_ev" | grep -q "seccomp=2" ||
		fail "expected default seccomp for Claude container: $runtime_ev"
	printf '%s' "$runtime_ev" | grep -q "apparmor=docker-default" ||
		fail "expected default AppArmor profile for Claude container: $runtime_ev"
	printf '%s' "$runtime_ev" | grep -q "claude_permission=acceptEdits" ||
		fail "expected Claude permission mode acceptEdits: $runtime_ev"
	printf '%s' "$runtime_ev" | grep -Eq "cap_eff=0+ " ||
		fail "expected no Linux capabilities for Claude container: $runtime_ev"
	if compose config --format json 2>/dev/null | grep -qE 'danger-full-access|dangerously-bypass-approvals-and-sandbox|seccomp=unconfined|apparmor=unconfined|SYS_ADMIN|"user": "0:0"'; then
		fail "compose config unexpectedly weakens the node-runner posture for Claude"
	fi
	pass "Claude ran in the unmodified production posture (uid 10001, no-new-privileges, default seccomp/AppArmor, no added caps); no bypass flags"
	printf '    note: Claude Code CLI uses host Claude CLI auth/gateway env and the deployed ExecutionGuard + audit path.\n'
fi

echo "==> checking container egress to model provider endpoints (no credentials sent)"
if [[ "$HARNESS" == "codex" ]]; then
	EGRESS_HOSTS="chatgpt.com api.openai.com"
else
	[[ -n "$CLAUDE_BASE_HOST" ]] ||
		fail "Claude auth configuration has no ANTHROPIC_BASE_URL host for egress verification"
	EGRESS_HOSTS="$CLAUDE_BASE_HOST api.anthropic.com"
fi
egress=$(compose exec -T -e EGRESS_HOSTS="$EGRESS_HOSTS" node-runner python3 - <<'PY'
import os
import socket
import time
import urllib.error
import urllib.request

results = []
for host in os.environ["EGRESS_HOSTS"].split():
    try:
        socket.gethostbyname(host)
        started = time.time()
        request = urllib.request.Request(
            f"https://{host}/",
            headers={"User-Agent": "curl/8"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                status = response.status
        except urllib.error.HTTPError as error:
            status = error.code
        results.append(f"{host}={status}({time.time() - started:.1f}s)")
    except Exception as error:  # noqa: BLE001 - report connectivity failure
        raise SystemExit(f"{host} unreachable: {type(error).__name__}: {error}")
print(" ".join(results))
PY
) || fail "node-runner container cannot reach model provider endpoints: $egress"
pass "container egress to provider endpoints confirmed: $egress"

edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/projects/P9/nodes"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "node directory expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert any(n["nodeId"]=="N3" and n["environment"]["harness"]==sys.argv[1] for n in d["nodes"]), d' \
	"node N3 should self-register in P9" "$HARNESS"
pass "node N3 self-registered in P9 (harness $HARNESS) before task creation"

# ---------------------------------------------------------------------------
# Create the disposable task through the public edge
# ---------------------------------------------------------------------------

echo "==> creating disposable AC01 task through the Caddy edge"
TASK_PAYLOAD=$(python3 - "$REPO_ROOT/quality/fixtures/t42/goldens/messages/p2-task-create.request.json" "$(date +%s)" "$HARNESS" <<'PY'
import json
import sys
import time

source, nonce, harness = sys.argv[1], sys.argv[2], sys.argv[3]
data = json.loads(open(source, encoding="utf-8").read())
data["clientTaskId"] = f"real-model-{nonce}"
data["projectId"] = "P9"
data["nodeId"] = "N3"
data["harness"] = harness
data["mode"] = "MANAGED_WRITE"
data["capabilityRef"] = "K1"
goal = data["goal"]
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
	-H "Idempotency-Key: real-model-create-$(date +%s)" \
	-H "Cookie: $COOKIE" \
	--data-binary "$TASK_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/tasks"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "task create expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_ID=$(task_field taskId)
[[ -n "$TASK_ID" ]] || fail "task create response missing taskId"
pass "created task $TASK_ID (P9, N3, $HARNESS, AC01, project-claim carol@example.com)"

# ---------------------------------------------------------------------------
# Real START_RUN turn -> policy HOLD -> CORRECTION approval
# ---------------------------------------------------------------------------

echo "==> waiting for real ${HARNESS_LABEL} START_RUN turn and CORRECTION approval (timeout ${WAIT_TIMEOUT}s)"
wait_for_approval CORRECTION "CORRECTION approval"

edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_PHASE=$(task_field phase)
TASK_REV=$(task_field rev)
AP_RUN_ID=$(task_field currentRunId)
AP_EPOCH=$(task_field currentRunEpoch)
json_check 'import json,sys; d=json.load(sys.stdin); assert d["phase"]=="WAITING_DECISION", d; assert d["currentRunId"], d; assert d["currentRunEpoch"], d' \
	"task should be WAITING_DECISION after real START_RUN"
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
AP_KIND=$(task_field kind)
AP_STATE=$(task_field state)
AP_REV=$(task_field approvalRev)
AP_DIGEST=$(task_field boundDigest)
AP_RUN=$(task_field runId)
json_check 'import json,sys; d=json.load(sys.stdin); assert d["kind"]=="CORRECTION", d; assert d["state"]=="PENDING", d; assert d["executable"] is True, d; assert "CORRECT" in d["choices"], d; assert d["runId"]==sys.argv[1], d' \
	"CORRECTION approval" "$AP_RUN_ID"
pass "real ${HARNESS_LABEL} START_RUN completed: task WAITING_DECISION, run $AP_RUN_ID epoch $AP_EPOCH, CORRECTION approval PENDING (executable, choices include CORRECT)"

# Inspect the isolated workspace inside the node-runner container to confirm
# the model actually wrote the requested file (not simulation).
write_hit=$(compose exec -T node-runner sh -c \
	'find /var/lib/agentconsistency/workspaces -path "*/web/index.html" -type f -exec grep -l "Hello from AgentConsistency" {} \; 2>/dev/null | head -1') ||
	write_hit=""
[[ -n "$write_hit" ]] ||
	{ dump_runner_tail; fail "real START_RUN did not write AC01 text into the isolated workspace"; }
pass "model wrote AC01 text into the isolated workspace: ${write_hit#/var/lib/agentconsistency/workspaces/}"

# Central ContextManifest audit (Q6 internal user query; not edge-exposed).
fetch_manifests "$WORK_DIR/evidence/context-manifests-start.json"
MANIFEST_COUNT_START=$(manifest_count "$WORK_DIR/evidence/context-manifests-start.json")
[[ "$MANIFEST_COUNT_START" -ge 1 ]] ||
	fail "central ContextManifest audit has no record for the real START_RUN turn"
if ! python3 - "$WORK_DIR/evidence/context-manifests-start.json" <<'PY'
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
items = data["items"]
assert all(item.get("p0Digest") and item.get("manifestDigest") for item in items), items
assert all(item.get("manifest", {}).get("p0Digest") for item in items), items
assert any(item.get("runId") for item in items), items
PY
then
	fail "ContextManifest audit records are missing p0Digest/manifestDigest"
fi
pass "central ContextManifest audit active: $(manifest_summary "$WORK_DIR/evidence/context-manifests-start.json")"

# ---------------------------------------------------------------------------
# CORRECTION: approve CORRECT -> real CORRECT turn -> verification -> FINAL
# ---------------------------------------------------------------------------

echo "==> deciding CORRECTION = CORRECT (real ${HARNESS_LABEL} CORRECT turn follows)"
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_REV=$(task_field rev)
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
AP_REV=$(task_field approvalRev)
AP_DIGEST=$(task_field boundDigest)
DECISION_PAYLOAD=$(python3 - "$TASK_REV" "$AP_REV" "$AP_DIGEST" "CORRECT" \
	"real-model smoke: approve CORRECT after real START_RUN" <<'PY'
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
	-H 'Idempotency-Key: real-model-correction-decision' \
	-H "Cookie: $COOKIE" \
	--data-binary "$DECISION_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID/decisions"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "CORRECTION decision expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["choice"]=="CORRECT", d; assert d["approvalState"]=="DECIDED", d; assert d["taskId"]==sys.argv[1], d' \
	"CORRECTION decision response" "$TASK_ID"
pass "CORRECTION decided CORRECT (task phase $(task_field taskPhase), command $(task_field commandId))"

echo "==> waiting for real ${HARNESS_LABEL} CORRECT turn, AC01 verification and FINAL approval (timeout ${WAIT_TIMEOUT}s)"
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
pass "real ${HARNESS_LABEL} CORRECT turn completed and AC01 verification passed: task AWAITING_ACCEPTANCE, FINAL approval PENDING (bundle/artifact bound)"

# The FINAL approval is only opened when the E2 bundle was acceptance-eligible.
edge_request -H "Cookie: $COOKIE" \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID/events?limit=100"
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
pass "central ContextManifest audit has per-turn records for both real turns: $(manifest_summary "$WORK_DIR/evidence/context-manifests-final.json")"

compose logs node-runner >"$WORK_DIR/logs/node-runner-run.log" 2>&1 || true
verified_line=$(grep -a "verified task .*allPass=True eligible=True" "$WORK_DIR/logs/node-runner-run.log" | tail -1 || true)
[[ -n "$verified_line" ]] ||
	{ dump_runner_tail; fail "node-runner did not log AC01 verification allPass=True eligible=True"; }
verified_redacted=$(printf '%s' "$verified_line" | redact_stream)
printf '    %s\n' "$verified_redacted"
pass "node-runner verified AC01 (allPass=True, eligible=True) and opened the FINAL approval (${HARNESS_LABEL})"

# ---------------------------------------------------------------------------
# FINAL acceptance -> DONE
# ---------------------------------------------------------------------------

echo "==> deciding FINAL = ACCEPT"
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_REV=$(task_field rev)
edge_request -H "Cookie: $COOKIE" "https://$PUBLIC_HOST/api/v1/approvals/$APPROVAL_ID"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "FINAL approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
AP_REV=$(task_field approvalRev)
AP_DIGEST=$(task_field boundDigest)
FINAL_DECISION_PAYLOAD=$(python3 - "$TASK_REV" "$AP_REV" "$AP_DIGEST" "ACCEPT" \
	"real-model smoke: accept verified AC01 candidate" <<'PY'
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
	-H 'Idempotency-Key: real-model-final-decision' \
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
# Sensitive-data scan: auth material must not appear in logs/artifacts
# ---------------------------------------------------------------------------

echo "==> scanning service logs and smoke artifacts for auth material (values never printed)"
compose logs --no-color caddy coordinator web oauth2-proxy node-runner \
	>"$WORK_DIR/logs/all-services.log" 2>&1 || true
scan_summary=$(python3 - "$AUTH_SECRET_PATH" "$WORK_DIR/logs/all-services.log" "$WORK_DIR" <<'PY'
import json
import pathlib
import sys

auth_path = pathlib.Path(sys.argv[1])
services_log = pathlib.Path(sys.argv[2])
artifacts = pathlib.Path(sys.argv[3])

values = set()
raw_auth = auth_path.read_text(encoding="utf-8")
if raw_auth.lstrip().startswith("{"):
    auth = json.loads(raw_auth)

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
else:
    # Claude auth env secret: only credential-like values are secrets.
    for line in raw_auth.splitlines():
        if "=" not in line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        key = key.strip().upper()
        value = value.strip()
        if any(marker in key for marker in ("TOKEN", "KEY", "SECRET")) and len(value) >= 12:
            values.add(value)
services_text = services_log.read_text(encoding="utf-8", errors="replace")
artifact_texts = []
for path in sorted(artifacts.rglob("*")):
    if path.is_file() and path != services_log:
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
print(
    f"credential_strings_checked={len(values)} "
    f"exact_matches_in_logs_or_artifacts={exact_matches} "
    f"jwt_prefix_occurrences_in_service_logs={jwt_matches}"
)
if exact_matches or jwt_matches:
    raise SystemExit("auth material found in logs/artifacts")
PY
) || fail "auth material was found in service logs or smoke artifacts"
printf '    %s\n' "$scan_summary"
pass "auth material absent from service logs and smoke artifacts (exact credential values and JWT prefixes checked; 0 matches)"

echo ""
echo "real-model smoke passed: $PASSED check(s), 0 skipped"
echo "  task: $TASK_ID (phase DONE, AC01 verified by node-runner, FINAL ACCEPT)"
if [[ "$HARNESS" == "codex" ]]; then
	echo "  model: ${MODEL_OVERRIDE:-Codex provider default} (Codex CLI in node-runner container)"
else
	echo "  model: ${MODEL_OVERRIDE:-${CLAUDE_MODEL_NAME:-Claude CLI configured model}} (Claude Code CLI in node-runner container)"
fi
echo "  audit: $MANIFEST_COUNT_FINAL central ContextManifest record(s) for the real turns"
echo "  ExecutionGuard + ContextPolicy + central audit active (no bypass)"
if [[ "$HARNESS" == "codex" ]]; then
	echo "  Codex sandbox=workspace-write, approval_policy=never"
	echo "  NOTE: node-runner ran with the TEST-ONLY privilege override (root + CAP_SYS_ADMIN +"
	echo "        CAP_SETFCAP + seccomp/apparmor unconfined) needed by Codex bundled bubblewrap"
	echo "        in this Docker/Colima environment; production compose.yaml is unchanged (see README)."
else
	echo "  Claude posture: production node-runner (non-root UID 10001, no-new-privileges, default"
	echo "                 seccomp/AppArmor, no added capabilities); permission-mode acceptEdits"
	echo "  NOTE: real Claude Code CLI turn ran in-container with the unmodified production posture;"
	echo "        auth/gateway came from the host Claude CLI configuration (values never printed)."
fi
