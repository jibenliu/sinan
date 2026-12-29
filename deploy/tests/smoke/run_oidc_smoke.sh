#!/usr/bin/env bash
# Isolated LIVE-OIDC smoke test for deploy/.
#
# Unlike run_smoke.sh (fast fallback using a cookie auth stub), this test keeps
# the REAL oauth2-proxy OIDC gate and runs it against one of two IdPs:
#
#   --idp stub (default, fast)
#     Deterministic test-only OIDC provider (deploy/tests/smoke/oidc_stub.py,
#     wired by tests/smoke/compose.oidc-smoke.yaml): OIDC discovery,
#     authorization-code redirect, RS256 ID token + JWKS verification,
#     userinfo, OIDC groups -> X-Authenticated-Projects.
#   --idp keycloak (opt-in real external IdP implementation)
#     A real Keycloak 26 container (quay.io/keycloak/keycloak:26.0, pulled on
#     demand; Docker Hub is not required), configured by the test-only
#     tests/smoke/compose.keycloak-smoke.yaml override and a rendered realm
#     template (tests/smoke/keycloak-realm.template.json): realm "sinan",
#     client "sinan-smoke", users alice(P9)/bob(none)/dave(P10),
#     carol(P9 + role:P9:approver), grace(P9 + role:approver),
#     frank(role:P9:approver only), badrole(P9 + malformed role:bad role),
#     a groups claim mapper (full.path=false -> bare group names), redirect URI
#     for the Caddy edge and random per-run test credentials. The scripted browser
#     performs Keycloak's real login form (kc-form-login) and authorization-code
#     flow; oauth2-proxy validates Keycloak's RS256 ID token via JWKS.
#
# Both modes exercise the real chain:
#
#   curl (scripted browser) -> Caddy -> oauth2-proxy -> OIDC IdP
#   -> web -> coordinator (trusted-header identity + project claims)
#
# and verify: login redirect, authenticated /identity, project claims from
# OIDC groups (P9 / P10 / none), spoofed identity/project/node headers stripped,
# roles-header spoof stripping and log redaction, OIDC group-to-roles mapping
# (AC_WEB_GROUP_ROLE_PREFIX default role: partitions groups into filtered
# projects + roles; malformed role groups -> 400 INVALID_ROLES; role-only
# groups fail closed for projects; no AC_APPROVER_SUBJECTS), and live
# role-group maker-checker/quorum approval (creator SELF, non-approver
# APPROVER_NOT_AUTHORIZED, project-role carol partial + global-role grace final
# -> DONE) (custom-proxy direct roles forwarding is covered by run_smoke.sh),
# task create/read + claim denial, P3/P4/Q6 through the edge, device-binding
# fallback for an OIDC subject without projects, P6 same-node takeover from an
# OIDC-authenticated creator (202; group→project claim isolation enforced on
# the new route; GET/malformed variants and node-only takeover-bundle routes
# blocked at the edge), stateless GoalCompiler POST /goals/compile (200,
# confirmedBy trusted OIDC actor, GET blocked, unauthenticated/spoofed POST
# stopped at the auth gate), session cookie attributes and
# sign-out, node-runner registration with the per-node token, and log
# redaction/credential scans (including Keycloak test passwords when --idp
# keycloak).
#
# Both IdPs are plain HTTP inside the edge network and are NOT production
# identity providers. A corporate pilot still needs an HTTPS issuer with real
# CA trust, real user provisioning, MFA/consent and IdP-specific claim mapping;
# see deploy/README.md.
#
# Usage:
#   deploy/tests/smoke/run_oidc_smoke.sh [--idp stub|keycloak] [--with-node] [--keep]
#
# The stack runs under compose project "sinan-oidc-smoke" on
# 127.0.0.1:18082/18445 and is always torn down (down --volumes) on exit.
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
REPO_ROOT="$(cd "$DEPLOY_DIR/.." && pwd -P)"
WORK_DIR="$DEPLOY_DIR/.smoke/oidc-run"
PROJECT="sinan-oidc-smoke"
PUBLIC_HOST="sinan.smoke.test"
PUBLIC_URL="https://$PUBLIC_HOST"
HTTP_PORT="${AC_OIDC_SMOKE_HTTP_PORT:-18082}"
HTTPS_PORT="${AC_OIDC_SMOKE_HTTPS_PORT:-18445}"
EDGE_SUBNET="${AC_OIDC_SMOKE_EDGE_SUBNET:-172.31.252.0/24}"
DOCKER_BIN="${AC_DOCKER_BIN:-docker}"
ENV_FILE="$WORK_DIR/oidc-smoke.env"
OIDC_KEY="$WORK_DIR/oidc/oidc-key.pem"
IDP="stub"
COMPOSE_OVERRIDE="$DEPLOY_DIR/tests/smoke/compose.oidc-smoke.yaml"
KEYCLOAK_IMAGE="${AC_KEYCLOAK_IMAGE:-quay.io/keycloak/keycloak:26.0}"
KEYCLOAK_IMPORT_DIR="$WORK_DIR/keycloak/import"
CLIENT_SECRET=""
ALICE_PASSWORD=""
BOB_PASSWORD=""
DAVE_PASSWORD=""
CAROL_PASSWORD=""
GRACE_PASSWORD=""
FRANK_PASSWORD=""
BADROLE_PASSWORD=""
STACK_UP=0
WITH_NODE=0
KEEP=0
PASSED=0
SKIPPED=0
NODE_ENABLED=0

usage() {
	sed -n '2,/^set -euo pipefail$/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

pass() {
	PASSED=$((PASSED + 1))
	printf '  [PASS] %s\n' "$*"
}

skip() {
	SKIPPED=$((SKIPPED + 1))
	printf '  [SKIP] %s\n' "$*"
}

fail() {
	printf '  [FAIL] %s\n' "$*" >&2
	exit 1
}

compose() {
	"$DOCKER_BIN" compose -p "$PROJECT" --env-file "$ENV_FILE" \
		-f "$DEPLOY_DIR/compose.yaml" \
		-f "$COMPOSE_OVERRIDE" "$@"
}

cleanup() {
	local status=$?
	set +e
	trap - EXIT
	if [[ "$STACK_UP" == "1" ]]; then
		echo ""
		echo "cleaning up live-OIDC smoke stack (project $PROJECT) and its volumes..."
		"$DOCKER_BIN" rm -f stage8r-caddy-relay stage8r-keycloak-relay >/dev/null 2>&1 || true
		compose down --volumes --remove-orphans >/dev/null 2>&1 || true
	fi
	if [[ $status -eq 0 && "$KEEP" != "1" ]]; then
		rm -rf "$WORK_DIR"
	else
		echo "live-OIDC smoke artifacts kept at: $WORK_DIR"
	fi
	exit "$status"
}

while [[ $# -gt 0 ]]; do
	case "$1" in
		--idp)
			[[ $# -ge 2 ]] || { echo "error: --idp needs stub or keycloak" >&2; exit 2; }
			IDP="$2"; shift 2 ;;
		--with-node) WITH_NODE=1; shift ;;
		--keep) KEEP=1; shift ;;
		-h|--help) usage; exit 0 ;;
		*) echo "error: unknown argument: $1" >&2; exit 2 ;;
	esac
done

case "$IDP" in
	stub) COMPOSE_OVERRIDE="$DEPLOY_DIR/tests/smoke/compose.oidc-smoke.yaml" ;;
	keycloak) COMPOSE_OVERRIDE="$DEPLOY_DIR/tests/smoke/compose.keycloak-smoke.yaml" ;;
	*) echo "error: --idp must be 'stub' or 'keycloak' (got: $IDP)" >&2; exit 2 ;;
esac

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
if [[ "$IDP" == "keycloak" ]]; then
	if ! "$DOCKER_BIN" image inspect "$KEYCLOAK_IMAGE" >/dev/null 2>&1; then
		echo "==> pulling real external IdP image ($KEYCLOAK_IMAGE; opt-in Keycloak mode)"
		"$DOCKER_BIN" pull "$KEYCLOAK_IMAGE" || {
			echo "error: could not pull $KEYCLOAK_IMAGE; the fast fallback is --idp stub" >&2
			exit 1
		}
	fi
fi

rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR/tls" "$WORK_DIR/secrets" "$WORK_DIR/oidc" "$WORK_DIR/logs" "$WORK_DIR/keycloak"
chmod 700 "$WORK_DIR/secrets"

export AC_SMOKE_OIDC_STUB="$DEPLOY_DIR/tests/smoke/oidc_stub.py"
export AC_SMOKE_OIDC_KEY="$OIDC_KEY"
export AC_KEYCLOAK_IMAGE="$KEYCLOAK_IMAGE"
export AC_KEYCLOAK_IMPORT_DIR="$KEYCLOAK_IMPORT_DIR"

echo "==> generating smoke TLS, secrets and test OIDC RSA key (ephemeral, test-only)"
openssl req -x509 -newkey rsa:2048 -nodes \
	-keyout "$WORK_DIR/tls/privkey.pem" \
	-out "$WORK_DIR/tls/fullchain.pem" \
	-days 2 -subj "/CN=$PUBLIC_HOST" \
	-addext "subjectAltName=DNS:$PUBLIC_HOST" >/dev/null 2>&1
chmod 600 "$WORK_DIR/tls/privkey.pem"
openssl genrsa -traditional -out "$OIDC_KEY" 2048 2>/dev/null
chmod 600 "$OIDC_KEY"
if [[ "$IDP" == "keycloak" ]]; then
	CLIENT_SECRET="$(openssl rand -hex 16)"
	ALICE_PASSWORD="$(openssl rand -hex 12)"
	BOB_PASSWORD="$(openssl rand -hex 12)"
	DAVE_PASSWORD="$(openssl rand -hex 12)"
	CAROL_PASSWORD="$(openssl rand -hex 12)"
	GRACE_PASSWORD="$(openssl rand -hex 12)"
	FRANK_PASSWORD="$(openssl rand -hex 12)"
	BADROLE_PASSWORD="$(openssl rand -hex 12)"
	chmod 755 "$WORK_DIR/keycloak"
	mkdir -p "$KEYCLOAK_IMPORT_DIR"
	chmod 755 "$KEYCLOAK_IMPORT_DIR"
	python3 - "$DEPLOY_DIR/tests/smoke/keycloak-realm.template.json" \
		"$KEYCLOAK_IMPORT_DIR/sinan-realm.json" \
		"$CLIENT_SECRET" "$ALICE_PASSWORD" "$BOB_PASSWORD" "$DAVE_PASSWORD" \
		"$CAROL_PASSWORD" "$GRACE_PASSWORD" "$FRANK_PASSWORD" \
		"$BADROLE_PASSWORD" "$PUBLIC_URL" <<'PY'
import pathlib
import sys

template, dest, client_secret, alice, bob, dave, carol, grace, frank, badrole, public_url = sys.argv[1:12]
text = pathlib.Path(template).read_text(encoding="utf-8")
for placeholder, value in (
    ("__CLIENT_SECRET__", client_secret),
    ("__ALICE_PASSWORD__", alice),
    ("__BOB_PASSWORD__", bob),
    ("__DAVE_PASSWORD__", dave),
    ("__CAROL_PASSWORD__", carol),
    ("__GRACE_PASSWORD__", grace),
    ("__FRANK_PASSWORD__", frank),
    ("__BADROLE_PASSWORD__", badrole),
    ("__PUBLIC_URL__", public_url),
):
    text = text.replace(placeholder, value)
import re

# Any remaining placeholder would silently break the realm import.
leftover = sorted(set(re.findall(r"__[A-Z_]+__", text)))
if leftover:
    raise SystemExit(f"unreplaced realm template placeholders: {leftover}")
out = pathlib.Path(dest)
out.write_text(text, encoding="utf-8")
out.chmod(0o644)
print("rendered test Keycloak realm (test-only credentials generated per run; values not printed)")
PY
else
	CLIENT_SECRET='smoke-client-secret-not-real'
fi
printf '%s' "$CLIENT_SECRET" > "$WORK_DIR/secrets/oauth2-client-secret"
openssl rand 32 > "$WORK_DIR/secrets/oauth2-cookie-secret"
openssl rand -hex 32 > "$WORK_DIR/secrets/node-token"
N10_TOKEN="$(openssl rand -hex 32)"
N10_OLD_TOKEN="$(openssl rand -hex 32)"
chmod 600 "$WORK_DIR/secrets/"*
NODE_TOKEN="$(cat "$WORK_DIR/secrets/node-token")"
python3 - "$WORK_DIR/secrets/node-tokens" "$NODE_TOKEN" "$N10_OLD_TOKEN" "$N10_TOKEN" <<'PY'
import json
import sys

path, n3_token, n10_old, n10_token = sys.argv[1:5]
with open(path, "w", encoding="utf-8") as handle:
    json.dump({"N3": n3_token, "N10": [n10_old, n10_token]}, handle)
    handle.write("\n")
PY
chmod 600 "$WORK_DIR/secrets/node-tokens"

SMOKE_WORK_DIR="$WORK_DIR" \
SMOKE_REPO_ROOT="$REPO_ROOT" \
SMOKE_PUBLIC_HOST="$PUBLIC_HOST" \
SMOKE_PUBLIC_URL="$PUBLIC_URL" \
SMOKE_HTTP_PORT="$HTTP_PORT" \
SMOKE_HTTPS_PORT="$HTTPS_PORT" \
SMOKE_EDGE_SUBNET="$EDGE_SUBNET" \
SMOKE_OIDC_STUB="$AC_SMOKE_OIDC_STUB" \
SMOKE_OIDC_KEY="$OIDC_KEY" \
SMOKE_IDP="$IDP" \
python3 - "$DEPLOY_DIR/.env.example" "$ENV_FILE" <<'PY'
import os
import sys
from pathlib import Path

template = Path(sys.argv[1]).read_text(encoding="utf-8")
work = Path(os.environ["SMOKE_WORK_DIR"])
repo = Path(os.environ["SMOKE_REPO_ROOT"])
overrides = {
    "AC_COMPOSE_PROJECT": "sinan-oidc-smoke",
    "AC_PUBLIC_HOST": os.environ["SMOKE_PUBLIC_HOST"],
    "AC_PUBLIC_URL": os.environ["SMOKE_PUBLIC_URL"],
    "AC_HTTP_BIND": "127.0.0.1",
    "AC_HTTP_PORT": os.environ["SMOKE_HTTP_PORT"],
    "AC_HTTPS_BIND": "127.0.0.1",
    "AC_HTTPS_PORT": os.environ["SMOKE_HTTPS_PORT"],
    "AC_EDGE_SUBNET": os.environ["SMOKE_EDGE_SUBNET"],
    "AC_TLS_CERT_DIR": str(work / "tls"),
    "AC_SECRETS_DIR": str(work / "secrets"),
    # Base compose requires a non-empty https issuer for preflight; the
    # test-only override points the real oauth2-proxy at the internal HTTP IdP
    # instead (Keycloak or the fast stub).
    "AC_OIDC_ISSUER_URL": "https://idp.smoke.test/realms/pilot",
    "AC_OIDC_CLIENT_ID": "sinan-smoke",
    "AC_OIDC_EMAIL_DOMAINS": "smoke.test",
    "AC_OIDC_GROUPS_CLAIM": "groups",
    "AC_NODE_SOURCE_HOST_PATH": str(repo / "examples" / "demo" / "repo"),
    "AC_NODE_ASSERTIONS_HOST_PATH": str(repo / "examples" / "demo"),
    "AC_NODE_ASSERTION_PACKS": "/srv/source/assertions/ac01.json",
    "AC_NODE_ENV_FILE": str(work / "secrets" / "node.env"),
    # Explicit smoke choice: production/deploy requires AC_NODE_HARNESS.
    "AC_NODE_HARNESS": "codex",
    "AC_OAUTH2_PROXY_ENV_FILE": str(work / "secrets" / "oauth2-proxy.env"),
    "AC_SMOKE_OIDC_STUB": os.environ["SMOKE_OIDC_STUB"],
    "AC_SMOKE_OIDC_KEY": os.environ["SMOKE_OIDC_KEY"],
}
lines = []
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
Path(sys.argv[2]).write_text("\n".join(lines) + "\n", encoding="utf-8")
PY

echo "==> preflight"
python3 "$DEPLOY_DIR/scripts/preflight.py" --env-file "$ENV_FILE" \
	>"$WORK_DIR/logs/preflight.log" 2>&1 ||
	{ cat "$WORK_DIR/logs/preflight.log"; fail "preflight failed"; }
pass "preflight.py passed against the live-OIDC smoke environment"

echo "==> building coordinator and web images"
if [[ "${AC_OIDC_SMOKE_SKIP_BUILD:-0}" == "1" ]]; then
	# Opt-in for offline/local-image environments: use the already-present
	# agentconsistency/{coordinator,web}:1.0.0-pilot images instead of rebuilding
	# from Docker Hub base images. Image IDs are recorded by the Stage 8R runner.
	for img in "${AC_COORDINATOR_IMAGE:-agentconsistency/coordinator:1.0.0-pilot}" "${AC_WEB_IMAGE:-agentconsistency/web:1.0.0-pilot}"; do
		"$DOCKER_BIN" image inspect "$img" >/dev/null 2>&1 || fail "AC_OIDC_SMOKE_SKIP_BUILD=1 but local image missing: $img"
	done
	pass "skipped coordinator/web image build (AC_OIDC_SMOKE_SKIP_BUILD=1); using local images"
else
	if ! compose build coordinator web >"$WORK_DIR/logs/build.log" 2>&1; then
		tail -40 "$WORK_DIR/logs/build.log" >&2
		fail "compose build coordinator web failed"
	fi
	pass "built coordinator and web images from deploy/Dockerfiles"
fi

NODE_IMAGE="${AC_NODE_IMAGE:-agentconsistency/node-runner:1.0.0-pilot}"
if [[ "$WITH_NODE" == "1" ]] || "$DOCKER_BIN" image inspect "$NODE_IMAGE" >/dev/null 2>&1; then
	if ! "$DOCKER_BIN" image inspect "$NODE_IMAGE" >/dev/null 2>&1; then
		echo "==> building node-runner image (--with-node; downloads Codex/Claude CLIs)"
		if ! compose build node-runner >"$WORK_DIR/logs/build-node.log" 2>&1; then
			tail -40 "$WORK_DIR/logs/build-node.log" >&2
			if [[ "$WITH_NODE" == "1" ]]; then
				fail "node-runner image build failed (--with-node)"
			fi
			skip "node-runner image build failed; node checks will be skipped"
		fi
	fi
	if "$DOCKER_BIN" image inspect "$NODE_IMAGE" >/dev/null 2>&1; then
		NODE_ENABLED=1
	fi
else
	skip "node-runner image not built (pass --with-node to build it); node checks will be skipped"
fi

if [[ "$IDP" == "keycloak" ]]; then
	IDP_LABEL="real Keycloak external IdP"
	UP_SERVICES=(coordinator web oauth2-proxy keycloak caddy)
else
	IDP_LABEL="test OIDC IdP stub"
	UP_SERVICES=(coordinator web oauth2-proxy oidc-idp caddy)
fi
echo "==> starting stack with real oauth2-proxy + $IDP_LABEL (project $PROJECT)"
STACK_UP=1
if [[ "$NODE_ENABLED" == "1" ]]; then
	UP_SERVICES+=(node-runner)
fi
if ! compose up -d --wait --wait-timeout 240 "${UP_SERVICES[@]}" \
	>"$WORK_DIR/logs/up.log" 2>&1; then
	tail -60 "$WORK_DIR/logs/up.log" >&2
	compose ps >&2 || true
	fail "compose up failed"
fi
pass "stack started and all healthchecks passed ($(IFS=', '; echo "${UP_SERVICES[*]}"))"
if compose logs oauth2-proxy 2>&1 | grep -q "OAuthProxy configured for OpenID Connect Client ID: sinan-smoke"; then
	pass "real oauth2-proxy started and completed OIDC discovery against the $IDP_LABEL"
else
	compose logs oauth2-proxy >&2 || true
	fail "oauth2-proxy did not start OIDC discovery"
fi
if [[ "$IDP" == "keycloak" ]]; then
	compose logs keycloak >"$WORK_DIR/logs/keycloak-start.log" 2>&1 || true
	grep -q "Realm 'sinan' imported" "$WORK_DIR/logs/keycloak-start.log" ||
		fail "Keycloak did not import the test realm 'sinan'"
	keycloak_version=$(grep -o 'Keycloak [0-9][^ ]*' "$WORK_DIR/logs/keycloak-start.log" | head -1 | awk '{print $2}')
	compose exec -T caddy curl -fsS \
		"http://keycloak:8080/realms/sinan/.well-known/openid-configuration" \
		>"$WORK_DIR/logs/keycloak-discovery.json" ||
		fail "could not fetch Keycloak OIDC discovery from the edge network"
	if ! python3 - "$WORK_DIR/logs/keycloak-discovery.json" <<'PY'
import json
import sys

discovery = json.load(open(sys.argv[1], encoding="utf-8"))
issuer = "http://keycloak:8080/realms/sinan"
assert discovery["issuer"] == issuer, discovery.get("issuer")
assert discovery["authorization_endpoint"] == issuer + "/protocol/openid-connect/auth", discovery
assert discovery["token_endpoint"] == issuer + "/protocol/openid-connect/token", discovery
assert discovery["jwks_uri"] == issuer + "/protocol/openid-connect/certs", discovery
assert "RS256" in discovery["id_token_signing_alg_values_supported"], discovery
PY
	then
		fail "Keycloak OIDC discovery document is missing expected endpoints"
	fi
	pass "real Keycloak ${keycloak_version:-26.0} imported realm 'sinan' and served OIDC discovery (authorization/token/JWKS/RS256)"
else
	compose logs oidc-idp >"$WORK_DIR/logs/oidc-idp-start.log" 2>&1 || true
	grep -q "GET /.well-known/openid-configuration" "$WORK_DIR/logs/oidc-idp-start.log" ||
		fail "oauth2-proxy did not fetch OIDC discovery from the test IdP"
	pass "OIDC discovery request observed at the test IdP"
fi

# ---------------------------------------------------------------------------
# Helpers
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

fetch_headers() {
	local raw
	raw=$(edge_curl -s -o /dev/null -D - "$@" | tr -d '\r') || fail "curl headers failed: $*"
	RESPONSE_HEADERS="$raw"
	RESPONSE_STATUS=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'NR==1 {print $2}')
}

json_check() {
	local code="$1"
	local label="$2"
	shift 2
	printf '%s' "$RESPONSE_BODY" | python3 -c "$code" "$@" ||
		fail "$label (HTTP $RESPONSE_STATUS): $RESPONSE_BODY"
}

task_id() {
	printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["taskId"])'
}

task_command_id() {
	printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["commandId"])'
}

# Read one field from the last task-detail response (RESPONSE_BODY).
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

# Internal coordinator call from the Caddy container (backend network), used to
# drive the node protocol with X-Node-Token and to prove browser edge limits.
internal_request() {
	local raw
	raw=$(compose exec -T caddy curl -s -S -w $'\n%{http_code}' "$@") ||
		fail "internal curl failed: $*"
	RESPONSE_STATUS="${raw##*$'\n'}"
	RESPONSE_BODY="${raw%$'\n'*}"
	printf '%s' "$RESPONSE_BODY" > "$WORK_DIR/last-internal-response.json"
}

# Build a P3 request body from the T42 Goal fixture.
p3_payload() {
	python3 - "$REPO_ROOT/quality/fixtures/t42/goldens/messages/p2-task-create.request.json" "$1" "$2" "$3" "$4" <<'PY'
import json
import sys

source, rev, parent, instruction_ref, reason = sys.argv[1:6]
goal = json.loads(open(source, encoding="utf-8").read())["goal"]
goal["instructionRef"] = instruction_ref
print(
    json.dumps(
        {
            "expectedTaskRev": rev,
            "parentGoalVersion": parent,
            "goal": goal,
            "reason": reason,
        },
        separators=(",", ":"),
    )
)
PY
}

# Submit POST /api/v1/tasks/{id}/goals as an OIDC-authenticated user while
# spoofing identity/project/node headers; Caddy must strip them.
post_goals_jar() {
	local task="$1"
	local jar="$2"
	local idempotency_key="$3"
	local payload="$4"
	jar_request "$jar" -X POST \
		-H 'Content-Type: application/json' \
		-H "Idempotency-Key: $idempotency_key" \
		-H 'X-Actor: spoofed-actor' \
		-H 'X-Authenticated-Subject: spoofed-subject@evil.test' \
		-H 'X-Authenticated-Projects: P99' \
		-H 'X-Node-Id: N99' \
		-H 'X-Node-Token: spoofed-node-token' \
		--data-binary "$payload" \
		"https://$PUBLIC_HOST/api/v1/tasks/$task/goals"
}

# Drive a queued START_RUN command to APPLIED using N10's own token.
node_claim_and_apply() {
	local command_id="$1"
	local node_id="$2"
	local claim_body="{\"nodeId\":\"$node_id\",\"capabilityRef\":\"K1\"}"
	internal_request -X POST -H 'Content-Type: application/json' \
		-H "Idempotency-Key: oidc-claim-$command_id" \
		-H "X-Node-Token: $N10_TOKEN" --data-binary "$claim_body" \
		"http://coordinator:8080/v1/commands/$command_id/claim"
	[[ "$RESPONSE_STATUS" == "200" ]] ||
		fail "claim $command_id failed: $RESPONSE_STATUS $RESPONSE_BODY"
	local run_id epoch receipt_body
	run_id=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["runId"])')
	epoch=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["epoch"])')
	receipt_body="{\"runId\":\"$run_id\",\"epoch\":\"$epoch\",\"receiptSeq\":\"1\",\"status\":\"APPLIED\"}"
	internal_request -X POST -H 'Content-Type: application/json' \
		-H "Idempotency-Key: oidc-receipt-$command_id" \
		-H "X-Node-Token: $N10_TOKEN" --data-binary "$receipt_body" \
		"http://coordinator:8080/v1/commands/$command_id/receipts"
	[[ "$RESPONSE_STATUS" == "200" ]] ||
		fail "receipt $command_id failed: $RESPONSE_STATUS $RESPONSE_BODY"
}

# Build a P4 task-control request body.
p4_payload() {
	python3 - "$1" "$2" "$3" "$4" "$5" <<'PY'
import json
import sys

rev, run_id, epoch, kind, reason = sys.argv[1:6]
print(
    json.dumps(
        {
            "expectedTaskRev": rev,
            "runId": run_id,
            "epoch": epoch,
            "kind": kind,
            "reason": reason,
        },
        separators=(",", ":"),
    )
)
PY
}

# Submit POST /api/v1/tasks/{id}/commands as an OIDC-authenticated user while
# spoofing identity/project/node headers; Caddy must strip them.
post_commands_jar() {
	local task="$1"
	local jar="$2"
	local idempotency_key="$3"
	local payload="$4"
	jar_request "$jar" -X POST \
		-H 'Content-Type: application/json' \
		-H "Idempotency-Key: $idempotency_key" \
		-H 'X-Actor: spoofed-actor' \
		-H 'X-Authenticated-Subject: spoofed-subject@evil.test' \
		-H 'X-Authenticated-Projects: P99' \
		-H 'X-Node-Id: N99' \
		-H 'X-Node-Token: spoofed-node-token' \
		--data-binary "$payload" \
		"https://$PUBLIC_HOST/api/v1/tasks/$task/commands"
}

# Claim a queued control command with N10's own token and report an
# explicit UNSUPPORTED receipt (no native turn cancellation; no false cancel).
node_control_unsupported() {
	local command_id="$1"
	local node_id="$2"
	local reason="$3"
	local claim_body="{\"nodeId\":\"$node_id\",\"capabilityRef\":\"K1\"}"
	internal_request -X POST -H 'Content-Type: application/json' \
		-H "Idempotency-Key: oidc-claim-$command_id" \
		-H "X-Node-Token: $N10_TOKEN" --data-binary "$claim_body" \
		"http://coordinator:8080/v1/commands/$command_id/claim"
	[[ "$RESPONSE_STATUS" == "200" ]] ||
		fail "control claim $command_id failed: $RESPONSE_STATUS $RESPONSE_BODY"
	local run_id epoch receipt_body
	run_id=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["runId"])')
	epoch=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["epoch"])')
	receipt_body=$(python3 - "$run_id" "$epoch" "$reason" <<'PY'
import json
import sys

run_id, epoch, reason = sys.argv[1:4]
print(
    json.dumps(
        {
            "runId": run_id,
            "epoch": epoch,
            "receiptSeq": "1",
            "status": "UNSUPPORTED",
            "reason": reason,
        },
        separators=(",", ":"),
    )
)
PY
)
	internal_request -X POST -H 'Content-Type: application/json' \
		-H "Idempotency-Key: oidc-receipt-$command_id" \
		-H "X-Node-Token: $N10_TOKEN" --data-binary "$receipt_body" \
		"http://coordinator:8080/v1/commands/$command_id/receipts"
	[[ "$RESPONSE_STATUS" == "200" ]] ||
		fail "control receipt $command_id failed: $RESPONSE_STATUS $RESPONSE_BODY"
}

# Read a run's state directly from the coordinator SQLite volume (read-only).
coordinator_run_state() {
	compose exec -T coordinator python - "$1" <<'PY'
import os
import sqlite3
import sys

conn = sqlite3.connect(
    "file:" + os.environ["AC_COORDINATOR_DB"] + "?mode=ro",
    uri=True,
)
row = conn.execute(
    "SELECT state FROM runs WHERE run_id = ?",
    (sys.argv[1],),
).fetchone()
print(row[0] if row else "")
PY
}

# Seed one ContextManifest through the node-only E3 API with the node protocol
# token. Prints the stored manifestId.
seed_q6_manifest() {
	local run_id="$1"
	local command_id="$2"
	local plan_ref="$3"
	local p0_digest="$4"
	local goal_version="$5"
	local idempotency_key="$6"
	local body
	body=$(python3 - "$DEPLOY_DIR/tests/smoke/context-manifest-fixture.json" \
		"$command_id" "$plan_ref" "$p0_digest" "$goal_version" <<'PY'
import json
import sys

fixture, command_id, plan_ref, p0_digest, goal_version = sys.argv[1:6]
manifest = json.loads(open(fixture, encoding="utf-8").read())
manifest["planRef"] = plan_ref
manifest["p0Digest"] = p0_digest
manifest["goalVersion"] = goal_version
print(
    json.dumps(
        {"manifest": manifest, "commandId": command_id},
        separators=(",", ":"),
    )
)
PY
)
	internal_request -X POST -H 'Content-Type: application/json' \
		-H "Idempotency-Key: $idempotency_key" \
		-H "X-Node-Token: $N10_TOKEN" --data-binary "$body" \
		"http://coordinator:8080/v1/runs/$run_id/context-manifests"
	[[ "$RESPONSE_STATUS" == "201" ]] ||
		fail "E3 seed for run $run_id failed: $RESPONSE_STATUS $RESPONSE_BODY"
	printf '%s' "$RESPONSE_BODY" | python3 -c '
import json
import sys

response = json.load(sys.stdin)
assert response.get("manifestId"), response
assert response.get("manifestDigest"), response
assert response.get("p0Digest") == sys.argv[2], response
assert response.get("runId") == sys.argv[1], response
assert response.get("goalVersion") == sys.argv[3], response
print(response["manifestId"])
' "$run_id" "$p0_digest" "$goal_version"
}

# Real Keycloak browser login: fetch the OIDC login page, submit the real
# Keycloak sign-in form (username/password), follow the authorization-code
# redirect back through Caddy/oauth2-proxy, and store the oauth2-proxy session
# cookie in the jar. The test password is delivered on stdin (never argv/logs).
# Prints "<final_status> <total_redirect_count>".
keycloak_login() {
	local jar="$1"
	local user="$2"
	local rd="${3:-/identity}"
	local password
	case "$user" in
		alice@smoke.test) password="$ALICE_PASSWORD" ;;
		bob@smoke.test) password="$BOB_PASSWORD" ;;
		dave@smoke.test) password="$DAVE_PASSWORD" ;;
		carol@smoke.test) password="$CAROL_PASSWORD" ;;
		grace@smoke.test) password="$GRACE_PASSWORD" ;;
		frank@smoke.test) password="$FRANK_PASSWORD" ;;
		badrole@smoke.test) password="$BADROLE_PASSWORD" ;;
		*) fail "no Keycloak test password configured for user: $user" ;;
	esac
	{
		printf 'set -eu\n'
		printf "jar='%s'\nuser='%s'\nhost='%s'\npassword='%s'\nrd='%s'\n" \
			"$jar" "$user" "$PUBLIC_HOST" "$password" "$rd"
		cat <<'SH'
rm -f "$jar" /tmp/kc-login.html /tmp/kc-login-final.html
initial=$(curl -sk --resolve "$host:443:127.0.0.1" -c "$jar" -b "$jar" -L \
  -o /tmp/kc-login.html -w '%{http_code} %{num_redirects}' \
  "https://$host/oauth2/start?rd=$rd")
initial_status="${initial%% *}"
initial_redirects="${initial##* }"
if [ "$initial_status" != "200" ]; then
  echo "login page expected 200, got $initial_status"
  exit 1
fi
action=$(grep -o 'action="[^"]*login-actions/authenticate[^"]*"' /tmp/kc-login.html | head -1 | sed 's/^action="//; s/"$//; s/&amp;/\&/g' || true)
if [ -z "$action" ]; then
  echo "Keycloak login form action not found"
  exit 1
fi
final=$(curl -sk --resolve "$host:443:127.0.0.1" -c "$jar" -b "$jar" -L \
  -o /tmp/kc-login-final.html -w '%{http_code} %{num_redirects}' \
  --data-urlencode "username=$user" \
  --data-urlencode "password=$password" \
  --data-urlencode "credentialId=" \
  "$action")
final_status="${final%% *}"
final_redirects="${final##* }"
if [ "$final_status" != "200" ]; then
  echo "login submit expected 200, got $final_status (redirects $final_redirects)"
  exit 1
fi
echo "$final_status $((initial_redirects + final_redirects))"
SH
	} | compose exec -T caddy sh -s
}

# Log in through the real OIDC flow using a scripted browser (curl).
# keycloak: real login form + authorization-code flow (keycloak_login).
# stub: the test IdP auto-authenticates the user selected by the
# oidc_test_user cookie.
# Prints "<final_status> <redirect_count>".
oidc_login() {
	local jar="$1"
	local user="$2"
	if [[ "$IDP" == "keycloak" ]]; then
		keycloak_login "$jar" "$user" "${3:-/identity}"
		return $?
	fi
	compose exec -T caddy sh -s -- "$jar" "$user" "$PUBLIC_HOST" <<'SH'
set -eu
jar="$1"
user="$2"
host="$3"
printf '# Netscape HTTP Cookie File\noidc-idp\tFALSE\t/\tFALSE\t0\toidc_test_user\t%s\n' "$user" > /tmp/oidc-userjar
rm -f "$jar"
curl -sk --resolve "$host:443:127.0.0.1" -c "$jar" -b /tmp/oidc-userjar -b "$jar" -L \
  -o /tmp/oidc-login-body -w '%{http_code} %{num_redirects}' "https://$host/"
SH
}

# Authenticated request using a cookie jar created by oidc_login.
jar_request() {
	local jar="$1"
	shift
	local raw
	raw=$(compose exec -T caddy curl -sk --resolve "$PUBLIC_HOST:443:127.0.0.1" \
		-b "$jar" -s -w $'\n%{http_code}' "$@") || fail "jar curl failed: $*"
	RESPONSE_STATUS="${raw##*$'\n'}"
	RESPONSE_BODY="${raw%$'\n'*}"
	printf '%s' "$RESPONSE_BODY" > "$WORK_DIR/last-response.json"
}

jar_fetch_headers() {
	local jar="$1"
	shift
	local raw
	raw=$(compose exec -T caddy curl -sk --resolve "$PUBLIC_HOST:443:127.0.0.1" \
		-b "$jar" -s -o /dev/null -D - "$@" | tr -d '\r') || fail "jar headers failed: $*"
	RESPONSE_HEADERS="$raw"
	RESPONSE_STATUS=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'NR==1 {print $2}')
}

create_task_payload() {
	python3 - "$REPO_ROOT/quality/fixtures/t42/goldens/messages/p2-task-create.request.json" "$1" "$2" "${3:-N10}" <<'PY'
import json
import sys

source, client_task_id, project_id, node_id = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
data = json.loads(open(source, encoding="utf-8").read())
data["clientTaskId"] = client_task_id
data["projectId"] = project_id
data["nodeId"] = node_id
data["harness"] = "codex"
print(json.dumps(data, separators=(",", ":")))
PY
}

# Creates a task as an OIDC-authenticated user while spoofing every identity,
# project and node header; Caddy must strip them and inject the OIDC values.
create_task() {
	local jar="$1"
	local client_id="$2"
	local project_id="$3"
	local node_id="${4:-N10}"
	local payload
	payload=$(create_task_payload "$client_id" "$project_id" "$node_id")
	jar_request "$jar" -X POST \
		-H 'Content-Type: application/json' \
		-H "Idempotency-Key: oidc-$client_id" \
		-H 'X-Actor: spoofed-actor' \
		-H 'X-Authenticated-Subject: spoofed-subject@evil.test' \
		-H 'X-Authenticated-Projects: P99' \
		-H 'X-Node-Id: N99' \
		-H 'X-Node-Token: spoofed-node-token' \
		-H 'X-Auth-Request-User: spoofed-auth-user' \
		--data-binary "$payload" \
		"https://$PUBLIC_HOST/api/v1/tasks"
}

# ---------------------------------------------------------------------------
# 1. Public edge redirect to the real IdP
# ---------------------------------------------------------------------------

echo "==> 1. public edge and OIDC login redirect"
fetch_headers "https://$PUBLIC_HOST/"
[[ "$RESPONSE_STATUS" == "302" ]] || fail "unauthenticated / expected 302, got $RESPONSE_STATUS"
location=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'tolower($1)=="location:" {print $2}')
[[ "$location" == "/oauth2/sign_in?rd=https://$PUBLIC_HOST/" ]] ||
	fail "unauthenticated / redirect location unexpected: $location"
pass "unauthenticated / redirects to oauth2-proxy sign-in"

fetch_headers "https://$PUBLIC_HOST/oauth2/start?rd=/"
[[ "$RESPONSE_STATUS" == "302" ]] || fail "/oauth2/start expected 302, got $RESPONSE_STATUS"
location=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'tolower($1)=="location:" {print $2}')
if [[ "$IDP" == "keycloak" ]]; then
	[[ "$location" == "http://keycloak:8080/realms/sinan/protocol/openid-connect/auth?"* ]] ||
		fail "/oauth2/start did not redirect to the Keycloak authorize endpoint: $location"
else
	[[ "$location" == "http://oidc-idp:8090/authorize?"* ]] ||
		fail "/oauth2/start did not redirect to the test OIDC authorize endpoint: $location"
fi
[[ "$location" == *"client_id=sinan-smoke"* ]] || fail "authorize redirect missing client_id: $location"
[[ "$location" == *"redirect_uri=https%3A%2F%2F$PUBLIC_HOST%2Foauth2%2Fcallback"* ]] ||
	fail "authorize redirect missing expected redirect_uri: $location"
[[ "$location" == *"response_type=code"* ]] || fail "authorize redirect missing response_type=code: $location"
[[ "$location" == *"state="* ]] || fail "authorize redirect missing state: $location"
pass "oauth2-proxy redirects to the $IDP_LABEL authorize endpoint with client_id/redirect_uri/state"

# ---------------------------------------------------------------------------
# 2. Scripted OIDC login, ID token/JWKS validation, identity and session
# ---------------------------------------------------------------------------

echo "==> 2. scripted OIDC login (alice, groups P9)"
if [[ "$IDP" == "keycloak" ]]; then
	compose exec -T caddy curl -sk --resolve "$PUBLIC_HOST:443:127.0.0.1" -L \
		"https://$PUBLIC_HOST/oauth2/start?rd=/" > "$WORK_DIR/logs/keycloak-login-page.html" ||
		fail "could not fetch Keycloak login page through oauth2-proxy/Caddy"
	grep -q 'id="kc-form-login"' "$WORK_DIR/logs/keycloak-login-page.html" ||
		fail "Keycloak login page did not contain kc-form-login"
	grep -q 'name="password"' "$WORK_DIR/logs/keycloak-login-page.html" ||
		fail "Keycloak login page did not contain a password field"
	pass "Keycloak served a real sign-in form (kc-form-login + password field) for the scripted browser"
fi
login_result=$(oidc_login /tmp/cj-alice alice@smoke.test) || fail "alice OIDC login failed"
login_status="${login_result%% *}"
login_redirects="${login_result##* }"
[[ "$login_status" == "200" ]] || fail "alice login final status expected 200, got $login_result"
[[ "$login_redirects" -ge 3 ]] ||
	fail "alice login expected at least 3 redirects (sign_in -> authorize -> callback -> app), got $login_redirects"
pass "alice completed the $IDP_LABEL authorization-code flow (HTTP 200 after $login_redirects redirects)"

compose exec -T caddy cat /tmp/cj-alice >"$WORK_DIR/logs/alice-cookies.txt" 2>/dev/null || true
grep -q '__Host-sinan_sso' "$WORK_DIR/logs/alice-cookies.txt" ||
	fail "session cookie __Host-sinan_sso not present after login"
grep -q '#HttpOnly_sinan.smoke.test' "$WORK_DIR/logs/alice-cookies.txt" ||
	fail "session cookie is not marked HttpOnly"
pass "oauth2-proxy issued an HttpOnly __Host-sinan_sso session cookie for the public host"

jar_request /tmp/cj-alice "https://$PUBLIC_HOST/identity"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice /identity expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["actor"]=="alice@smoke.test", d; assert d["authenticated"] is True, d; assert d["projects"]==["P9"], d; assert d.get("projectClaimsHeader")=="X-Authenticated-Projects", d' \
	"alice identity from OIDC"
pass "/identity reports actor alice@smoke.test and project claims [P9] from OIDC groups"

# Spoofed headers must be stripped even with an authenticated session.
jar_request /tmp/cj-alice \
	-H 'X-Actor: evil' \
	-H 'X-Authenticated-Subject: evil@attacker.test' \
	-H 'X-Authenticated-Projects: P10' \
	-H 'X-Authenticated-Roles: spoofed-role-marker' \
	-H 'X-Auth-Request-Roles: spoofed-role-marker' \
	-H 'X-Node-Id: N3' \
	-H 'X-Node-Token: spoofed-node-token' \
	"https://$PUBLIC_HOST/identity"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "spoofed /identity expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["actor"]=="alice@smoke.test", d; assert d["projects"]==["P9"], d; assert d["rolesHeader"]=="X-Authenticated-Roles", d; assert d["roles"]==[], d; assert "spoofed-role-marker" not in json.dumps(d), d' \
	"spoofed headers must not override OIDC identity"
pass "spoofed X-Actor/X-Authenticated-*/X-Authenticated-Roles/X-Auth-Request-Roles/X-Node-Id/X-Node-Token stripped with a real OIDC session"

# ---------------------------------------------------------------------------
# 3. OIDC project claims: task create/read, deny unlisted project
# ---------------------------------------------------------------------------

echo "==> 3. OIDC project claims on task API"
create_task /tmp/cj-alice "alice-1" "P9"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "alice create P9 expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_ALICE=$(task_id)
json_check 'import json,sys; d=json.load(sys.stdin); assert d["taskId"]==sys.argv[1], d; assert d["phase"]=="QUEUED", d' \
	"alice task create" "$TASK_ALICE"
pass "alice created P9 task $TASK_ALICE using OIDC project claim (no device binding)"

jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ALICE"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["taskId"]==sys.argv[1], d; assert d["creator"]=="alice@smoke.test", d; assert d["projectId"]=="P9", d' \
	"alice task read" "$TASK_ALICE"
pass "alice read her task; creator is the OIDC subject alice@smoke.test"

create_task /tmp/cj-alice "alice-p10" "P10"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "alice create P10 expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "OIDC claim P9 denies alice creating a task in unlisted P10 (403)"

if [[ "$NODE_ENABLED" == "1" ]]; then
	jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/projects/P9/nodes"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "node directory expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
	json_check 'import json,sys; d=json.load(sys.stdin); assert any(n["nodeId"]=="N3" and n["environment"]["harness"]=="codex" for n in d["nodes"]), d' \
		"node N3 should self-register in P9"
	compose logs node-runner >"$WORK_DIR/logs/node-runner.log" 2>&1 || true
	grep -q "node protocol token: configured (source: Docker secret; value not printed)" \
		"$WORK_DIR/logs/node-runner.log" ||
		fail "node-runner did not load the node_token secret"
	compose logs coordinator >"$WORK_DIR/logs/coordinator.log" 2>&1 || true
	grep -q "per-node node protocol authentication enabled" \
		"$WORK_DIR/logs/coordinator.log" ||
		fail "coordinator did not start in per-node token mode"
	pass "coordinator started with the per-node token map; node-runner loaded its own N3 token and registered N3 in P9 alongside real OIDC"
	# Per-node isolation checks (two-node map: N3 and N10; N10 has no runner).
	HEARTBEAT_BODY='{"deviceVersion":"smoke","capabilities":[{"action":"write","mode":"MANAGED_WRITE","modes":["MANAGED_WRITE","IMPLEMENT"]}],"currentLease":{},"lastCursor":"0","projectId":"P9","harness":"codex","capabilityRef":"K1"}'
	internal_request -X PUT -H 'Content-Type: application/json' \
		-H 'Idempotency-Key: oidc-token-missing' --data-binary "$HEARTBEAT_BODY" \
		"http://coordinator:8080/v1/nodes/N10/heartbeat"
	[[ "$RESPONSE_STATUS" == "401" ]] ||
		fail "N10 heartbeat without token expected 401, got $RESPONSE_STATUS: $RESPONSE_BODY"
	internal_request -X PUT -H 'Content-Type: application/json' \
		-H 'Idempotency-Key: oidc-token-foreign' -H "X-Node-Token: $NODE_TOKEN" \
		--data-binary "$HEARTBEAT_BODY" \
		"http://coordinator:8080/v1/nodes/N10/heartbeat"
	[[ "$RESPONSE_STATUS" == "403" ]] ||
		fail "N10 heartbeat with N3 token expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
	json_check 'import json,sys; d=json.load(sys.stdin); assert d.get("code")=="NODE_FORBIDDEN", d' \
		"cross-node token rejection"
	internal_request -X PUT -H 'Content-Type: application/json' \
		-H 'Idempotency-Key: oidc-token-unknown' -H "X-Node-Token: wrong-oidc-token" \
		--data-binary "$HEARTBEAT_BODY" \
		"http://coordinator:8080/v1/nodes/N10/heartbeat"
	[[ "$RESPONSE_STATUS" == "403" ]] ||
		fail "N10 heartbeat with unknown token expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
	internal_request -X PUT -H 'Content-Type: application/json' \
		-H 'Idempotency-Key: oidc-token-ok' -H "X-Node-Token: $N10_TOKEN" \
		--data-binary "$HEARTBEAT_BODY" \
		"http://coordinator:8080/v1/nodes/N10/heartbeat"
	[[ "$RESPONSE_STATUS" == "200" ]] ||
		fail "N10 heartbeat with N10 token expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
	pass "per-node aliases: N10 heartbeat missing 401, N3/unknown tokens 403 NODE_FORBIDDEN, N10 token 200"
else
	skip "node-runner registration (node image not available)"
fi

# ---------------------------------------------------------------------------
# 4. P3 goal revision through the edge (OIDC project claim + edge boundaries)
# ---------------------------------------------------------------------------

echo "==> 4. P3 goal revision through the edge"
fetch_headers -X POST -H 'Content-Type: application/json' --data-binary '{}' \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_ALICE/goals"
[[ "$RESPONSE_STATUS" == "302" ]] ||
	fail "unauthenticated POST goals expected 302, got $RESPONSE_STATUS"
location=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'tolower($1)=="location:" {print $2}')
[[ "$location" == *"/oauth2/sign_in"* ]] ||
	fail "unauthenticated POST goals redirect unexpected: $location"
pass "unauthenticated POST goals redirects to sign-in (302)"

jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ALICE/goals"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "GET goals expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
jar_request /tmp/cj-alice -X PUT -H 'Content-Type: application/json' --data-binary '{}' \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_ALICE/goals"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "PUT goals expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "GET and PUT /api/v1/tasks/{id}/goals stay blocked at the edge (403)"

for spec in \
	"POST /api/v1/nodes/N3/heartbeat" \
	"GET /api/v1/nodes/N3/commands" \
	"POST /api/v1/commands/C1/claim" \
	"POST /api/v1/runs/R1/events" \
	"POST /api/v1/pairings" \
	"POST /api/v1/devices/D1/revoke"; do
	method="${spec%% *}"
	path="${spec#* }"
	jar_request /tmp/cj-alice -X "$method" -H 'Content-Type: application/json' \
		--data-binary '{}' "https://$PUBLIC_HOST$path"
	[[ "$RESPONSE_STATUS" == "403" ]] ||
		fail "$method $path expected edge 403 with real OIDC session, got $RESPONSE_STATUS: $RESPONSE_BODY"
done
pass "node, command, run, pairing and device routes remain 403 at the edge with a real OIDC session"

direct_goals_status=$(compose exec -T caddy curl -s -o /dev/null -w '%{http_code}' \
	-X POST -H 'Content-Type: application/json' --data-binary '{}' \
	"http://web:8081/api/v1/tasks/$TASK_ALICE/goals") || fail "direct web POST goals failed"
[[ "$direct_goals_status" == "401" ]] ||
	fail "direct web POST goals without trusted header expected 401, got $direct_goals_status"
pass "web proxy rejects POST goals without the trusted identity header (401)"

# Alice (OIDC claim P9) drives a P9 task to RUNNING through the token-authenticated
# node protocol, holds it, then submits P3 with spoofed identity/project/node headers.
create_task /tmp/cj-alice "alice-p3" "P9" "N10"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "alice P3 task create expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_P3=$(task_id)
CMD_P3=$(task_command_id)
node_claim_and_apply "$CMD_P3" "N10"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice P3 task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_PHASE=$(task_field phase)
TASK_REV=$(task_field rev)
TASK_GV=$(task_field goalVersion)
[[ "$TASK_PHASE" == "RUNNING" && "$TASK_GV" == "1" ]] ||
	fail "expected alice P3 task RUNNING/goalVersion 1, got phase=$TASK_PHASE goalVersion=$TASK_GV"
HOLD_PAYLOAD="{\"expectedTaskRev\":\"$TASK_REV\",\"reason\":\"oidc hold before P3\"}"
jar_request /tmp/cj-alice -X POST -H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-hold-alice' --data-binary "$HOLD_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3/hold"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice hold expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
HOLD_REV=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["rev"])')

P3_ALICE_PAYLOAD=$(p3_payload "$HOLD_REV" "$TASK_GV" "user-message:oidc:p3-alice" "OIDC P3 revision for alice")
post_goals_jar "$TASK_P3" /tmp/cj-alice "oidc-p3-alice" "$P3_ALICE_PAYLOAD"
[[ "$RESPONSE_STATUS" == "202" ]] ||
	fail "alice P3 expected 202, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["goalVersion"]=="2", d; assert d["previousGoalVersion"]=="1", d; assert d["phase"]=="QUEUED", d; assert d["commandId"], d' \
	"alice P3 response"
P3_ALICE_CMD2=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["commandId"])')
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice P3 task read after P3 expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["goalVersion"]=="2", d; assert d["phase"]=="QUEUED", d; assert d["creator"]=="alice@smoke.test", d; assert d["currentRunId"] is None, d; assert d["goal"]["instructionRef"]=="user-message:oidc:p3-alice", d' \
	"alice task after P3"
ALICE_P3_REV=$(task_field rev)
ALICE_P3_GV=$(task_field goalVersion)
pass "alice (OIDC claim P9) submitted P3 via edge: goalVersion 1 -> 2, QUEUED, currentRunId cleared, spoofed headers ignored"

# ---------------------------------------------------------------------------
# 5. P4 task control through the edge (OIDC claim + edge boundaries)
# ---------------------------------------------------------------------------

echo "==> 5. P4 task control through the edge"
fetch_headers -X POST -H 'Content-Type: application/json' --data-binary '{}' \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3/commands"
[[ "$RESPONSE_STATUS" == "302" ]] ||
	fail "unauthenticated POST commands expected 302, got $RESPONSE_STATUS"
location=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'tolower($1)=="location:" {print $2}')
[[ "$location" == *"/oauth2/sign_in"* ]] ||
	fail "unauthenticated POST commands redirect unexpected: $location"
pass "unauthenticated POST commands redirects to sign-in (302)"

jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/commands/$P3_ALICE_CMD2"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "GET /api/v1/commands/{id} expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3/commands"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "GET /api/v1/tasks/{id}/commands expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
jar_request /tmp/cj-alice -X PUT -H 'Content-Type: application/json' --data-binary '{}' \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3/commands"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "PUT /api/v1/tasks/{id}/commands expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "GET /api/v1/commands/{id}, GET /tasks/{id}/commands and PUT /tasks/{id}/commands stay blocked at the edge (403)"

direct_commands_status=$(compose exec -T caddy curl -s -o /dev/null -w '%{http_code}' \
	-X POST -H 'Content-Type: application/json' --data-binary '{}' \
	"http://web:8081/api/v1/tasks/$TASK_P3/commands") || fail "direct web POST commands failed"
[[ "$direct_commands_status" == "401" ]] ||
	fail "direct web POST commands without trusted header expected 401, got $direct_commands_status"
pass "web proxy rejects POST commands without the trusted identity header (401)"

# Alice (OIDC claim P9) drives her P3-revised task to RUNNING via the new
# START_RUN command, then requests CANCEL_RUN through the edge.
node_claim_and_apply "$P3_ALICE_CMD2" "N10"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
P4_REV=$(task_field rev)
P4_RUN_ID=$(task_field currentRunId)
P4_EPOCH=$(task_field currentRunEpoch)
json_check 'import json,sys; d=json.load(sys.stdin); assert d["phase"]=="RUNNING", d; assert d["currentRunId"], d; assert d["currentRunEpoch"], d' \
	"alice P4 start state"

P4_CANCEL_PAYLOAD=$(p4_payload "$P4_REV" "$P4_RUN_ID" "$P4_EPOCH" "CANCEL_RUN" "OIDC cancel via edge")
post_commands_jar "$TASK_P3" /tmp/cj-alice "oidc-p4-alice" "$P4_CANCEL_PAYLOAD"
[[ "$RESPONSE_STATUS" == "202" ]] ||
	fail "alice P4 CANCEL_RUN expected 202, got $RESPONSE_STATUS: $RESPONSE_BODY"
P4_CANCEL_CMD=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["commandId"])')
json_check 'import json,sys; d=json.load(sys.stdin); assert d["kind"]=="CANCEL_RUN", d; assert d["status"]=="PENDING", d; assert d["phase"]=="STOPPING", d; assert d["commandId"], d' \
	"alice P4 response"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); c=d["latestControlCommand"]; assert d["phase"]=="STOPPING", d; assert c["commandId"]==sys.argv[1], c; assert c["kind"]=="CANCEL_RUN", c; assert c["status"]=="PENDING", c; assert d["currentRunId"]==sys.argv[2], d' \
	"alice task STOPPING before control receipt" "$P4_CANCEL_CMD" "$P4_RUN_ID"
RUN_BEFORE=$(coordinator_run_state "$P4_RUN_ID") || fail "could not read run state before control receipt"
[[ "$RUN_BEFORE" == "STOP_REQUESTED" ]] ||
	fail "expected run STOP_REQUESTED while STOPPING, got $RUN_BEFORE"
pass "alice POST CANCEL_RUN via OIDC edge -> 202 PENDING, task STOPPING, run STOP_REQUESTED (no immediate cancellation)"

node_claim_and_apply "$P4_CANCEL_CMD" "N10"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); c=d["latestControlCommand"]; assert d["phase"]=="CANCELLED", d; assert d["creator"]=="alice@smoke.test", d; assert c["commandId"]==sys.argv[1], c; assert c["status"]=="APPLIED", c; assert c["nativeReceipt"]["status"]=="APPLIED", c' \
	"alice task CANCELLED after control receipt" "$P4_CANCEL_CMD"
RUN_AFTER=$(coordinator_run_state "$P4_RUN_ID") || fail "could not read run state after control receipt"
[[ "$RUN_AFTER" == "CLOSED" ]] ||
	fail "expected run CLOSED after APPLIED control receipt, got $RUN_AFTER"
pass "node control receipt APPLIED -> task CANCELLED, run CLOSED, nativeReceipt APPLIED (protocol-simulated via X-Node-Token)"

# ---------------------------------------------------------------------------
# 6. Read-only Q6 ContextManifest audit through the edge (OIDC session)
# ---------------------------------------------------------------------------

echo "==> 6. read-only Q6 ContextManifest audit through the edge"
create_task /tmp/cj-alice "alice-q6" "P9" "N10"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "alice Q6 task create expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_Q6=$(task_id)
CMD_Q6=$(task_command_id)
node_claim_and_apply "$CMD_Q6" "N10"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice Q6 task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
Q6_RUN_ID=$(task_field currentRunId)
json_check 'import json,sys; d=json.load(sys.stdin); assert d["phase"]=="RUNNING", d; assert d["currentRunId"], d; assert d["goalVersion"]=="1", d' \
	"Q6 task state"
Q6_M1=$(seed_q6_manifest "$Q6_RUN_ID" "$CMD_Q6" "S1" "sha256:smoke-p0-goal-G1" "1" "oidc-e3-q6-1") ||
	fail "could not seed first OIDC Q6 manifest"
Q6_M2=$(seed_q6_manifest "$Q6_RUN_ID" "$CMD_Q6" "S1" "sha256:smoke-p0-goal-G2" "1" "oidc-e3-q6-2") ||
	fail "could not seed second OIDC Q6 manifest"
[[ -n "$Q6_M1" && -n "$Q6_M2" ]] || fail "E3 seed did not return manifest ids"
pass "seeded two ContextManifest rows via node-token E3 for run $Q6_RUN_ID (test fixture)"

# Authentication and method/path boundaries.
fetch_headers "https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests"
[[ "$RESPONSE_STATUS" == "302" ]] ||
	fail "unauthenticated Q6 expected 302, got $RESPONSE_STATUS"
location=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'tolower($1)=="location:" {print $2}')
[[ "$location" == *"/oauth2/sign_in"* ]] ||
	fail "unauthenticated Q6 redirect unexpected: $location"
pass "unauthenticated GET context-manifests redirects to sign-in (302)"

for method in POST PUT PATCH DELETE; do
	jar_request /tmp/cj-alice -X "$method" \
		-H 'Content-Type: application/json' --data-binary '{}' \
		"https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests"
	[[ "$RESPONSE_STATUS" == "403" ]] ||
		fail "$method context-manifests expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
done
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests/extra"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "GET context-manifests/extra expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/runs/$Q6_RUN_ID/context-manifests"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "GET runs/context-manifests expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
jar_request /tmp/cj-alice -X POST -H 'Content-Type: application/json' \
	-H "X-Node-Token: $N10_TOKEN" --data-binary '{}' \
	"https://$PUBLIC_HOST/api/v1/runs/$Q6_RUN_ID/context-manifests"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "POST runs/context-manifests at edge expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "POST/PUT/PATCH/DELETE context-manifests, /context-manifests/extra and /runs/{id}/context-manifests stay blocked at the edge (403)"

direct_q6_status=$(compose exec -T caddy curl -s -o /dev/null -w '%{http_code}' \
	"http://web:8081/api/v1/tasks/$TASK_Q6/context-manifests") ||
	fail "direct web Q6 request failed"
[[ "$direct_q6_status" == "401" ]] ||
	fail "direct web Q6 without trusted header expected 401, got $direct_q6_status"
pass "web proxy rejects Q6 without the trusted identity header (401)"

# Alice (OIDC claim P9, creator) reads the audit; spoofed headers are stripped.
jar_request /tmp/cj-alice \
	-H 'X-Actor: spoofed-actor' \
	-H 'X-Authenticated-Subject: spoofed-subject@evil.test' \
	-H 'X-Authenticated-Projects: P99' \
	-H 'X-Node-Id: N99' \
	-H 'X-Node-Token: spoofed-node-token' \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "alice Q6 expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check '
import json
import sys

data = json.load(sys.stdin)
items = data["items"]
assert len(items) == 2, items
assert [item["manifestId"] for item in items] == [sys.argv[3], sys.argv[4]], items
for item in items:
    assert item["taskId"] == sys.argv[1], item
    assert item["runId"] == sys.argv[2], item
    assert item["goalVersion"] == "1", item
    assert item["p0Digest"], item
    assert item["manifestDigest"], item
    assert item["manifest"]["p0Digest"] == item["p0Digest"], item
assert items[0]["p0Digest"] == "sha256:smoke-p0-goal-G1", items
assert items[1]["p0Digest"] == "sha256:smoke-p0-goal-G2", items
assert "eyJ" not in json.dumps(data), "unexpected token material in Q6 response"
' "alice Q6 manifest list" "$TASK_Q6" "$Q6_RUN_ID" "$Q6_M1" "$Q6_M2"
pass "alice (OIDC claim P9, creator) reads both Q6 manifest summaries through the edge; spoofed headers ignored"

# Query parameters: runId filter, limit and afterCursor pagination.
jar_request /tmp/cj-alice \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests?runId=$Q6_RUN_ID&limit=1"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "Q6 first page expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); items=d["items"]; assert len(items)==1, items; assert items[0]["manifestId"]==sys.argv[1], items; assert d["hasMore"] is True, d; assert d["nextCursor"], d' \
	"Q6 first page" "$Q6_M1"
Q6_NEXT=$(task_field nextCursor)
jar_request /tmp/cj-alice \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests?runId=$Q6_RUN_ID&limit=1&afterCursor=$Q6_NEXT"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "Q6 second page expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); items=d["items"]; assert len(items)==1, items; assert items[0]["manifestId"]==sys.argv[1], items; assert d["hasMore"] is False, d' \
	"Q6 second page" "$Q6_M2"
jar_request /tmp/cj-alice \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests?runId=run-does-not-exist"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "Q6 unknown run filter expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["items"]==[], d' "Q6 run filter"
pass "Q6 query params runId/limit/afterCursor work through the OIDC edge (pagination + run filter)"

# ---------------------------------------------------------------------------
# 7. Second OIDC user (dave, groups P10): claim isolation
# ---------------------------------------------------------------------------

echo "==> 7. OIDC project-claim isolation (dave, groups P10)"
login_result=$(oidc_login /tmp/cj-dave dave@smoke.test) || fail "dave OIDC login failed"
[[ "${login_result%% *}" == "200" ]] || fail "dave login final status expected 200, got $login_result"
jar_request /tmp/cj-dave "https://$PUBLIC_HOST/identity"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "dave /identity expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["actor"]=="dave@smoke.test", d; assert d["projects"]==["P10"], d' \
	"dave identity from OIDC"
pass "dave logged in as dave@smoke.test with OIDC project claims [P10]"

create_task /tmp/cj-dave "dave-1" "P10"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "dave create P10 expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_DAVE=$(task_id)
pass "dave created P10 task $TASK_DAVE using his OIDC project claim"

jar_request /tmp/cj-dave "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ALICE"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "dave reading alice's P9 task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
create_task /tmp/cj-dave "dave-p9" "P9"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "dave create P9 expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
jar_request /tmp/cj-dave "https://$PUBLIC_HOST/api/v1/tasks?projectId=P9"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "dave explicit P9 list filter expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
jar_request /tmp/cj-dave "https://$PUBLIC_HOST/api/v1/tasks"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "dave task list expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); items=d["items"]; assert any(i["taskId"]==sys.argv[1] for i in items), items; assert all(i["projectId"]=="P10" and i["creator"]=="dave@smoke.test" for i in items), items' \
	"dave list filtered to P10/own tasks" "$TASK_DAVE"
pass "dave cannot read/create/list alice's P9 project; his list is filtered to P10 and own tasks"

# P3 cross-project denials: dave (P10 claim) cannot revise alice's P9 task;
# alice (P9 claim) cannot revise dave's P10 task.
P3_DAVE_PAYLOAD=$(p3_payload "$ALICE_P3_REV" "$ALICE_P3_GV" "user-message:oidc:p3-dave" "OIDC P3 dave unlisted")
post_goals_jar "$TASK_P3" /tmp/cj-dave "oidc-p3-dave" "$P3_DAVE_PAYLOAD"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "dave P3 on alice's P9 task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
jar_request /tmp/cj-dave "https://$PUBLIC_HOST/api/v1/tasks/$TASK_DAVE"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "dave task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
DAVE_REV=$(task_field rev)
DAVE_GV=$(task_field goalVersion)
P3_ALICE_P10_PAYLOAD=$(p3_payload "$DAVE_REV" "$DAVE_GV" "user-message:oidc:p3-alice-p10" "OIDC P3 alice on P10")
post_goals_jar "$TASK_DAVE" /tmp/cj-alice "oidc-p3-alice-p10" "$P3_ALICE_P10_PAYLOAD"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "alice P3 on dave's P10 task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "dave cannot revise alice's P9 task and alice cannot revise dave's P10 task (403 unlisted project)"

# P4 cross-project denials: dave (P10 claim) cannot control alice's P9 task;
# alice (P9 claim) cannot control dave's P10 task.
P4_DENY_PAYLOAD=$(p4_payload "1" "run-denied" "1" "CANCEL_RUN" "OIDC P4 denied")
post_commands_jar "$TASK_P3" /tmp/cj-dave "oidc-p4-dave" "$P4_DENY_PAYLOAD"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "dave P4 on alice's P9 task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
post_commands_jar "$TASK_DAVE" /tmp/cj-alice "oidc-p4-alice-p10" "$P4_DENY_PAYLOAD"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "alice P4 on dave's P10 task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "dave cannot control alice's P9 task and alice cannot control dave's P10 task (403 unlisted project)"

# Q6 cross-project denials: dave (P10 claim) cannot read alice's P9 audit;
# alice (P9 claim) cannot read dave's P10 audit.
jar_request /tmp/cj-dave "https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "dave Q6 on alice's P9 task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_DAVE/context-manifests"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "alice Q6 on dave's P10 task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "dave cannot read alice's P9 Q6 audit and alice cannot read dave's P10 Q6 audit (403 unlisted project)"

# ---------------------------------------------------------------------------
# 8. OIDC user without project groups -> device-binding fallback
# ---------------------------------------------------------------------------

echo "==> 8. OIDC user without project claims (bob) and device-binding fallback"
login_result=$(oidc_login /tmp/cj-bob bob@smoke.test) || fail "bob OIDC login failed"
[[ "${login_result%% *}" == "200" ]] || fail "bob login final status expected 200, got $login_result"
jar_request /tmp/cj-bob "https://$PUBLIC_HOST/identity"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "bob /identity expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["actor"]=="bob@smoke.test", d; assert d["projects"]==[], d' \
	"bob identity from OIDC should have no project claims"
pass "bob logged in as bob@smoke.test with no project claims"

create_task /tmp/cj-bob "bob-pre" "P9"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "bob create P9 before pairing expected 403 (device scope), got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "no OIDC project claim falls back to device scope and denies task creation (403)"

P3_BOB_PRE_PAYLOAD=$(p3_payload "$ALICE_P3_REV" "$ALICE_P3_GV" "user-message:oidc:p3-bob-pre" "OIDC P3 bob before pairing")
post_goals_jar "$TASK_P3" /tmp/cj-bob "oidc-p3-bob-pre" "$P3_BOB_PRE_PAYLOAD"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "bob P3 before pairing expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "bob (no claim/device yet) cannot revise alice's task (403 device scope)"

P4_BOB_PRE_PAYLOAD=$(p4_payload "1" "run-denied" "1" "CANCEL_RUN" "OIDC P4 bob before pairing")
post_commands_jar "$TASK_P3" /tmp/cj-bob "oidc-p4-bob-pre" "$P4_BOB_PRE_PAYLOAD"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "bob P4 before pairing expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "bob (no claim/device yet) cannot control alice's task (403 device scope)"

jar_request /tmp/cj-bob -H 'X-Authenticated-Projects: P9' -H 'X-Actor: alice@smoke.test' \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "bob Q6 before pairing expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "bob (no claim/device yet) cannot read Q6 audit even with spoofed project headers (403)"

if ! "$DEPLOY_DIR/scripts/bootstrap-device.sh" \
	--compose-file "$DEPLOY_DIR/compose.yaml" \
	--compose-file "$DEPLOY_DIR/tests/smoke/compose.oidc-smoke.yaml" \
	--env-file "$ENV_FILE" \
	--project-name "$PROJECT" \
	--subject bob@smoke.test \
	--project P9 >"$WORK_DIR/logs/bootstrap-bob.log" 2>&1; then
	cat "$WORK_DIR/logs/bootstrap-bob.log" >&2
	fail "bootstrap-device.sh for bob failed"
fi
grep -q '"owner": "bob@smoke.test"' "$WORK_DIR/logs/bootstrap-bob.log" ||
	fail "bootstrap-device.sh output does not show bob@smoke.test as owner"
pass "operator bootstrap-device.sh created an ACTIVE binding for OIDC subject bob@smoke.test/P9"

create_task /tmp/cj-bob "bob-1" "P9"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "bob create P9 after pairing expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_BOB=$(task_id)
CMD_BOB=$(task_command_id)
pass "bob created P9 task $TASK_BOB after device binding (OIDC subject + fallback path)"

# Bob (device-bound P9, no project claims) drives his task to RUNNING, holds it
# and submits P3; spoofed project headers must be ignored. He still cannot
# revise alice's task (single-owner).
node_claim_and_apply "$CMD_BOB" "N10"
jar_request /tmp/cj-bob "https://$PUBLIC_HOST/api/v1/tasks/$TASK_BOB"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "bob task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_PHASE=$(task_field phase)
TASK_REV=$(task_field rev)
TASK_GV=$(task_field goalVersion)
[[ "$TASK_PHASE" == "RUNNING" && "$TASK_GV" == "1" ]] ||
	fail "expected bob task RUNNING/goalVersion 1, got phase=$TASK_PHASE goalVersion=$TASK_GV"
HOLD_PAYLOAD="{\"expectedTaskRev\":\"$TASK_REV\",\"reason\":\"oidc hold before P3\"}"
jar_request /tmp/cj-bob -X POST -H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-hold-bob' --data-binary "$HOLD_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_BOB/hold"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "bob hold expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
HOLD_REV=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["rev"])')
P3_BOB_PAYLOAD=$(p3_payload "$HOLD_REV" "$TASK_GV" "user-message:oidc:p3-bob" "OIDC P3 revision for bob")
post_goals_jar "$TASK_BOB" /tmp/cj-bob "oidc-p3-bob" "$P3_BOB_PAYLOAD"
[[ "$RESPONSE_STATUS" == "202" ]] ||
	fail "bob P3 on his own task expected 202, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["goalVersion"]=="2", d; assert d["previousGoalVersion"]=="1", d; assert d["phase"]=="QUEUED", d' \
	"bob P3 response"
P3_BOB_CMD=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["commandId"])')
jar_request /tmp/cj-bob "https://$PUBLIC_HOST/api/v1/tasks/$TASK_BOB"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "bob task read after P3 expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["goalVersion"]=="2", d; assert d["phase"]=="QUEUED", d; assert d["goal"]["instructionRef"]=="user-message:oidc:p3-bob", d; assert d["creator"]=="bob@smoke.test", d' \
	"bob task after P3"
pass "bob (device-bound OIDC subject, no project claims) held and revised his task: goalVersion 1 -> 2, spoofed P99 ignored"

# Bob (device-bound P9) drives his P3-revised task to RUNNING, requests
# REQUEST_STOP and the node reports UNSUPPORTED -> task stays STOPPING.
node_claim_and_apply "$P3_BOB_CMD" "N10"
jar_request /tmp/cj-bob "https://$PUBLIC_HOST/api/v1/tasks/$TASK_BOB"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "bob task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
BOB_P4_REV=$(task_field rev)
BOB_P4_RUN_ID=$(task_field currentRunId)
BOB_P4_EPOCH=$(task_field currentRunEpoch)
json_check 'import json,sys; d=json.load(sys.stdin); assert d["phase"]=="RUNNING", d; assert d["currentRunId"], d; assert d["currentRunEpoch"], d' \
	"bob P4 start state"
P4_BOB_STOP_PAYLOAD=$(p4_payload "$BOB_P4_REV" "$BOB_P4_RUN_ID" "$BOB_P4_EPOCH" "REQUEST_STOP" "OIDC stop via edge")
post_commands_jar "$TASK_BOB" /tmp/cj-bob "oidc-p4-bob-stop" "$P4_BOB_STOP_PAYLOAD"
[[ "$RESPONSE_STATUS" == "202" ]] ||
	fail "bob P4 REQUEST_STOP expected 202, got $RESPONSE_STATUS: $RESPONSE_BODY"
P4_BOB_STOP_CMD=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["commandId"])')
json_check 'import json,sys; d=json.load(sys.stdin); assert d["kind"]=="REQUEST_STOP", d; assert d["phase"]=="STOPPING", d; assert d["status"]=="PENDING", d' \
	"bob P4 response"
jar_request /tmp/cj-bob "https://$PUBLIC_HOST/api/v1/tasks/$TASK_BOB"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "bob task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); c=d["latestControlCommand"]; assert d["phase"]=="STOPPING", d; assert c["commandId"]==sys.argv[1], c; assert c["status"]=="PENDING", c' \
	"bob task STOPPING before unsupported receipt" "$P4_BOB_STOP_CMD"
node_control_unsupported "$P4_BOB_STOP_CMD" "N10" "harness has no native turn cancellation"
jar_request /tmp/cj-bob "https://$PUBLIC_HOST/api/v1/tasks/$TASK_BOB"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "bob task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); c=d["latestControlCommand"]; assert d["phase"]=="STOPPING", d; assert d["creator"]=="bob@smoke.test", d; assert c["commandId"]==sys.argv[1], c; assert c["kind"]=="REQUEST_STOP", c; assert c["status"]=="UNSUPPORTED", c; assert c["nativeReceipt"]["status"]=="UNSUPPORTED", c; assert c["nativeReceipt"]["reason"]=="harness has no native turn cancellation", c' \
	"bob task STOPPING after unsupported receipt" "$P4_BOB_STOP_CMD"
BOB_RUN_STATE=$(coordinator_run_state "$BOB_P4_RUN_ID") || fail "could not read bob run state"
[[ "$BOB_RUN_STATE" == "STOP_REQUESTED" ]] ||
	fail "expected bob run STOP_REQUESTED after UNSUPPORTED receipt, got $BOB_RUN_STATE"
pass "REQUEST_STOP + node UNSUPPORTED receipt leaves bob's task STOPPING and run STOP_REQUESTED (no false cancellation; reason exposed)"

jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_P3"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "alice task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
ALICE_REV_NOW=$(task_field rev)
ALICE_GV_NOW=$(task_field goalVersion)
P3_BOB_OTHER_PAYLOAD=$(p3_payload "$ALICE_REV_NOW" "$ALICE_GV_NOW" "user-message:oidc:p3-bob-other" "OIDC P3 bob on alice task")
post_goals_jar "$TASK_P3" /tmp/cj-bob "oidc-p3-bob-other" "$P3_BOB_OTHER_PAYLOAD"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "bob P3 on alice's P9 task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "bob (same P9 device binding) cannot revise alice's task (403 single-owner)"

P4_BOB_OTHER_PAYLOAD=$(p4_payload "1" "run-denied" "1" "CANCEL_RUN" "OIDC P4 bob on alice task")
post_commands_jar "$TASK_P3" /tmp/cj-bob "oidc-p4-bob-other" "$P4_BOB_OTHER_PAYLOAD"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "bob P4 on alice's task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "bob (same P9 device binding) cannot control alice's task (403 single-owner)"

# Q6 for a device-bound OIDC user: bob reads audit rows for his own task
# (run 2, goalVersion 2), seeded via node-token E3; he still cannot read
# alice's audit (single-owner).
Q6_BOB_M=$(seed_q6_manifest "$BOB_P4_RUN_ID" "$P3_BOB_CMD" "S1" \
	"sha256:smoke-p0-bob-G2" "2" "oidc-e3-q6-bob") ||
	fail "could not seed bob Q6 manifest"
jar_request /tmp/cj-bob \
	-H 'X-Actor: spoofed-actor' \
	-H 'X-Authenticated-Subject: spoofed-subject@evil.test' \
	-H 'X-Authenticated-Projects: P10' \
	-H 'X-Node-Id: N99' -H 'X-Node-Token: spoofed-node-token' \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_BOB/context-manifests"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "bob Q6 on own task expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); items=d["items"]; assert len(items)==1, items; item=items[0]; assert item["manifestId"]==sys.argv[1], item; assert item["taskId"]==sys.argv[2], item; assert item["runId"]==sys.argv[3], item; assert item["goalVersion"]=="2", item; assert item["p0Digest"]=="sha256:smoke-p0-bob-G2", item' \
	"bob Q6 own task" "$Q6_BOB_M" "$TASK_BOB" "$BOB_P4_RUN_ID"
pass "bob (device-bound OIDC subject, creator) reads Q6 audit for his own goalVersion 2 task; spoofed headers ignored"

jar_request /tmp/cj-bob "https://$PUBLIC_HOST/api/v1/tasks/$TASK_Q6/context-manifests"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "bob Q6 on alice's task expected 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "bob (same P9 device binding) cannot read alice's Q6 audit (403 single-owner)"

# ---------------------------------------------------------------------------
# 9. Takeover and goal-compile allowlists through the real OIDC edge
# ---------------------------------------------------------------------------

echo "==> 9. takeover and goal-compile allowlists through the OIDC edge"

# Assert a request from an authenticated OIDC session is rejected by the Caddy
# edge allowlist (403 FORBIDDEN before web/coordinator), never proxied/404/405.
oidc_edge_expect_blocked() {
	local jar="$1"
	local method="$2"
	local path="$3"
	if [[ "$method" == "GET" || "$method" == "HEAD" ]]; then
		jar_request "$jar" -X "$method" "https://$PUBLIC_HOST$path"
	else
		jar_request "$jar" -X "$method" -H 'Content-Type: application/json' \
			--data-binary '{}' "https://$PUBLIC_HOST$path"
	fi
	[[ "$RESPONSE_STATUS" == "403" ]] ||
		fail "$method $path expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
	printf '%s' "$RESPONSE_BODY" | python3 -c '
import json, sys
d = json.load(sys.stdin)
assert d.get("code") == "FORBIDDEN", d
assert "not exposed through the public edge" in d.get("message", ""), d
'
}

# 9a. Explicit same-node takeover via the OIDC-authenticated creator.
create_task /tmp/cj-alice "oidc-takeover" "P9" "N10"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "OIDC takeover task create expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
TASK_TAKEOVER=$(task_id)
CMD_TAKEOVER=$(task_command_id)
node_claim_and_apply "$CMD_TAKEOVER" "N10"

jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_TAKEOVER"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "OIDC takeover task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
TAKEOVER_PHASE=$(task_field phase)
TAKEOVER_REV=$(task_field rev)
TAKEOVER_GV=$(task_field goalVersion)
TAKEOVER_RUN=$(task_field currentRunId)
TAKEOVER_EPOCH=$(task_field currentRunEpoch)
[[ "$TAKEOVER_PHASE" == "RUNNING" && -n "$TAKEOVER_RUN" && -n "$TAKEOVER_EPOCH" ]] ||
	fail "OIDC takeover task expected RUNNING with run/epoch, got phase=$TAKEOVER_PHASE run=$TAKEOVER_RUN epoch=$TAKEOVER_EPOCH"

HOLD_PAYLOAD="{\"expectedTaskRev\":\"$TAKEOVER_REV\",\"reason\":\"OIDC smoke hold before takeover\"}"
jar_request /tmp/cj-alice -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-hold-takeover' \
	-H 'X-Actor: spoofed-actor' \
	-H 'X-Authenticated-Subject: spoofed-subject@evil.test' \
	-H 'X-Authenticated-Projects: P99' \
	-H 'X-Node-Id: N99' -H 'X-Node-Token: spoofed-node-token' \
	--data-binary "$HOLD_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_TAKEOVER/hold"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "OIDC takeover hold expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d["phase"]=="HOLDING", d' "OIDC takeover hold phase"
HOLD_REV=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["rev"])')

TAKEOVER_PAYLOAD=$(python3 - "$HOLD_REV" "$TAKEOVER_RUN" "$TAKEOVER_EPOCH" <<'PY'
import json
import sys

rev, run_id, epoch = sys.argv[1:4]
print(
    json.dumps(
        {
            "expectedTaskRev": rev,
            "runId": run_id,
            "epoch": epoch,
            "reason": "OIDC smoke explicit takeover",
        },
        separators=(",", ":"),
    )
)
PY
)
# Allowed POST takeover: alice's real OIDC session + P9 group→project claim
# authorize the takeover; spoofed identity/project/actor/node headers are
# stripped by Caddy. A 202 from the coordinator (not edge 403/404/405) proves
# the route is exposed and the trusted OIDC subject/P9 claim were used.
jar_request /tmp/cj-alice -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-takeover-1' \
	-H 'X-Actor: spoofed-actor' \
	-H 'X-Authenticated-Subject: spoofed-subject@evil.test' \
	-H 'X-Authenticated-Projects: P99' \
	-H 'X-Node-Id: N99' \
	-H 'X-Node-Token: spoofed-node-token' \
	-H 'X-Auth-Request-User: spoofed-auth-user' \
	--data-binary "$TAKEOVER_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_TAKEOVER/takeover"
[[ "$RESPONSE_STATUS" == "202" ]] ||
	fail "OIDC POST takeover through edge expected 202 from coordinator, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys
d = json.load(sys.stdin)
task, run_id, rev, gv = sys.argv[1:5]
assert d["taskId"] == task, d
assert d["fromRunId"] == run_id, d
assert d["targetNodeId"] == "N10", d
assert d["phase"] == "QUEUED", d
assert d["taskRev"] == str(int(rev) + 1), d
assert d["goalVersion"] == gv, d
assert d["reason"] == "OIDC smoke explicit takeover", d
assert d["commandId"], d' \
	"OIDC takeover response" "$TASK_TAKEOVER" "$TAKEOVER_RUN" "$HOLD_REV" "$TAKEOVER_GV"
TAKEOVER_CMD=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["commandId"])')
pass "OIDC-authenticated POST /api/v1/tasks/{id}/takeover allowed through the edge (202; group→project claim authorizes; spoofed identity/project/node headers stripped)"

jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_TAKEOVER"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "OIDC takeover task read expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys
d = json.load(sys.stdin)
rev, gv = sys.argv[1:3]
assert d["phase"] == "QUEUED", d
assert d["rev"] == str(int(rev) + 1), d
assert d["goalVersion"] == gv, d
assert d["currentRunId"] is None, d
assert d["creator"] == "alice@smoke.test", d' \
	"OIDC takeover task state" "$HOLD_REV" "$TAKEOVER_GV"
pass "OIDC takeover queued a new run: task QUEUED, rev incremented, goalVersion unchanged, creator alice@smoke.test (spoofed identity ignored)"

internal_request -H "X-Node-Token: $N10_TOKEN" \
	"http://coordinator:8080/v1/nodes/N10/commands?afterCursor=0&waitSeconds=0"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "OIDC N10 D2 pull after takeover expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys
command_id, run_id = sys.argv[1:3]
cmds = json.load(sys.stdin)["commands"]
match = [
    c for c in cmds
    if c.get("commandId") == command_id
    and c.get("kind") == "START_RUN"
    and c.get("takeoverFromRunId") == run_id
]
assert match, cmds
assert match[-1].get("status") == "PENDING", match[-1]' \
	"OIDC N10 takeover START_RUN" "$TAKEOVER_CMD" "$TAKEOVER_RUN"
pass "per-node D2 pull sees the OIDC takeover START_RUN ($TAKEOVER_CMD, takeoverFromRunId=$TAKEOVER_RUN, PENDING)"

# Group→project claim isolation on the new route: dave (P10 OIDC claim) can
# reach the coordinator on POST takeover for alice's P9 task, but the
# coordinator denies it via project claims — a coordinator 403, not edge 403.
jar_request /tmp/cj-dave -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-takeover-dave' \
	-H 'X-Authenticated-Projects: P9' \
	--data-binary "$TAKEOVER_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_TAKEOVER/takeover"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "dave OIDC takeover on alice's P9 task expected coordinator 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
printf '%s' "$RESPONSE_BODY" | python3 -c '
import json, sys
d = json.load(sys.stdin)
assert d.get("code") == "FORBIDDEN", d
msg = d.get("message", "")
assert "not exposed through the public edge" not in msg, d
assert "project" in msg.lower(), d
' || fail "dave OIDC takeover denial was not a coordinator project-claim rejection: $RESPONSE_BODY"
pass "dave (P10 OIDC claim) reaches the coordinator on POST takeover for alice's P9 task and is denied 403 by project claims (group→project isolation on the new route)"

# GET/PUT/PATCH/DELETE takeover and extra/run-prefixed variants are blocked at
# the edge for the authenticated OIDC session (403 FORBIDDEN; never proxied).
for spec in \
	"GET /api/v1/tasks/$TASK_TAKEOVER/takeover" \
	"PUT /api/v1/tasks/$TASK_TAKEOVER/takeover" \
	"PATCH /api/v1/tasks/$TASK_TAKEOVER/takeover" \
	"DELETE /api/v1/tasks/$TASK_TAKEOVER/takeover" \
	"POST /api/v1/tasks/$TASK_TAKEOVER/takeover/extra" \
	"POST /api/v1/tasks/$TASK_TAKEOVER/takeover%2Fextra" \
	"POST /api/v1/runs/$TAKEOVER_RUN/takeover"; do
	method="${spec%% *}"
	path="${spec#* }"
	oidc_edge_expect_blocked /tmp/cj-alice "$method" "$path"
done
pass "GET/PUT/PATCH/DELETE takeover and extra/run-prefixed variants are blocked at the edge for an authenticated OIDC session (403)"

# Unauthenticated takeover with spoofed identity/node headers is stopped at the
# Caddy auth gate before reaching the coordinator.
fetch_headers -X POST -H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-takeover-unauth' \
	-H 'X-Actor: spoofed-actor' \
	-H 'X-Authenticated-Subject: alice@smoke.test' \
	-H 'X-Authenticated-Projects: P9' \
	-H 'X-Node-Id: N10' \
	-H 'X-Node-Token: spoofed-node-token' \
	--data-binary "$TAKEOVER_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/tasks/$TASK_TAKEOVER/takeover"
[[ "$RESPONSE_STATUS" == "302" ]] ||
	fail "unauthenticated OIDC POST takeover expected 302 from auth gate, got $RESPONSE_STATUS: $RESPONSE_BODY"
location=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'tolower($1)=="location:" {print $2}')
[[ "$location" == *"/oauth2/sign_in"* ]] ||
	fail "unauthenticated OIDC takeover redirect location unexpected: $location"
pass "unauthenticated POST takeover with spoofed identity/project/node headers is stopped at the OIDC auth gate (302 sign_in)"

# Node-only takeover workspace-bundle endpoints are NOT exposed to an
# authenticated OIDC browser session, even with a real node token header.
for spec in \
	"GET /api/v1/takeovers/T1/workspace-bundle" \
	"POST /api/v1/takeovers/T1/workspace-bundle" \
	"GET /api/v1/takeovers/$TASK_TAKEOVER/workspace-bundle" \
	"POST /api/v1/takeovers/$TASK_TAKEOVER/workspace-bundle" \
	"POST /api/v1/takeovers/T1/workspace-bundle/extra" \
	"POST /api/v1/takeovers/T1/workspace-bundle%2Fextra"; do
	method="${spec%% *}"
	path="${spec#* }"
	if [[ "$method" == "GET" ]]; then
		jar_request /tmp/cj-alice -X "$method" \
			-H 'X-Node-Id: N10' -H "X-Node-Token: $N10_TOKEN" \
			-H 'X-Actor: spoofed-actor' \
			"https://$PUBLIC_HOST$path"
	else
		jar_request /tmp/cj-alice -X "$method" \
			-H 'Content-Type: application/json' \
			-H 'X-Node-Id: N10' -H "X-Node-Token: $N10_TOKEN" \
			-H 'X-Actor: spoofed-actor' \
			--data-binary '{}' \
			"https://$PUBLIC_HOST$path"
	fi
	[[ "$RESPONSE_STATUS" == "403" ]] ||
		fail "$method $path expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
	printf '%s' "$RESPONSE_BODY" | python3 -c '
import json, sys
d = json.load(sys.stdin)
assert d.get("code") == "FORBIDDEN", d
assert "not exposed through the public edge" in d.get("message", ""), d
'
done
pass "node-only /takeovers/{id}/workspace-bundle endpoints (GET/POST + extra) are blocked at the edge for an authenticated OIDC session (403, never 404/405)"

# 9b. Stateless GoalCompiler through the OIDC edge.
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "alice task list before OIDC compile expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
printf '%s' "$RESPONSE_BODY" > "$WORK_DIR/logs/oidc-compile-tasks-before.json"

COMPILE_REQ='只修改 web/index.html，禁止修改 ac/store.py。AC01'
COMPILE_PAYLOAD=$(python3 - "$COMPILE_REQ" <<'PY'
import json
import sys

print(json.dumps({"requirement": sys.argv[1]}, separators=(",", ":")))
PY
)
jar_request /tmp/cj-alice -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-compile-1' \
	-H 'X-Actor: spoofed-actor' \
	-H 'X-Authenticated-Subject: spoofed-subject@evil.test' \
	-H 'X-Authenticated-Projects: P99' \
	-H 'X-Node-Id: N99' \
	-H 'X-Node-Token: spoofed-node-token' \
	-H 'X-Auth-Request-User: spoofed-auth-user' \
	--data-binary "$COMPILE_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/goals/compile"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "OIDC POST goals/compile through edge expected 200 from coordinator, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys
d = json.load(sys.stdin)
requirement, actor = sys.argv[1:3]
goal = d["suggestedGoal"]
assert goal["instructionRef"] == requirement, goal
clauses = goal["allow"] + goal["deny"]
assert clauses, goal
assert all(c.get("confirmedBy") == actor for c in clauses), clauses
allow_refs = [c.get("objectRef") for c in goal["allow"]]
deny_refs = [c.get("objectRef") for c in goal["deny"]]
assert any("web/index.html" in str(ref) for ref in allow_refs), allow_refs
assert any("ac/store.py" in str(ref) for ref in deny_refs), deny_refs
assert isinstance(d.get("warnings"), list), d
assert isinstance(d.get("unresolvedQuestions"), list), d' \
	"OIDC compile_goal response" "$COMPILE_REQ" "alice@smoke.test"

jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "alice task list after OIDC compile expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
printf '%s' "$RESPONSE_BODY" > "$WORK_DIR/logs/oidc-compile-tasks-after.json"
if ! python3 - "$WORK_DIR/logs/oidc-compile-tasks-before.json" "$WORK_DIR/logs/oidc-compile-tasks-after.json" <<'PY'
import json
import sys

before = json.load(open(sys.argv[1], encoding="utf-8"))
after = json.load(open(sys.argv[2], encoding="utf-8"))
ids_before = sorted(item["taskId"] for item in before.get("items", []))
ids_after = sorted(item["taskId"] for item in after.get("items", []))
assert ids_before == ids_after, (ids_before, ids_after)
PY
then
	fail "OIDC goal compile changed alice's task list (must be stateless)"
fi
pass "OIDC-authenticated POST /api/v1/goals/compile allowed through the edge (200; suggestedGoal confirmedBy alice@smoke.test; spoofed headers stripped; task list unchanged/stateless)"

for spec in \
	"GET /api/v1/goals/compile" \
	"PUT /api/v1/goals/compile" \
	"PATCH /api/v1/goals/compile" \
	"DELETE /api/v1/goals/compile" \
	"POST /api/v1/goals/compile/extra" \
	"POST /api/v1/goals/compile%2Fextra" \
	"POST /api/v1/tasks/T1/goals/compile" \
	"POST /api/v1/goals"; do
	method="${spec%% *}"
	path="${spec#* }"
	oidc_edge_expect_blocked /tmp/cj-alice "$method" "$path"
done
pass "GET/PUT/PATCH/DELETE /api/v1/goals/compile and extra/task-prefixed/goals variants are blocked at the edge for an authenticated OIDC session (403)"

# Unauthenticated GET compile is blocked at the edge; unauthenticated POST with
# spoofed identity/project/node headers (even a real node token) cannot bypass
# the Caddy auth gate.
fetch_headers "https://$PUBLIC_HOST/api/v1/goals/compile"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "unauthenticated OIDC GET goals/compile expected edge 403, got $RESPONSE_STATUS: $RESPONSE_BODY"
fetch_headers -X POST -H 'Content-Type: application/json' \
	-H 'X-Actor: spoofed-actor' \
	-H 'X-Authenticated-Subject: alice@smoke.test' \
	-H 'X-Authenticated-Projects: P9' \
	-H 'X-Node-Id: N10' \
	-H "X-Node-Token: $N10_TOKEN" \
	--data-binary "$COMPILE_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/goals/compile"
[[ "$RESPONSE_STATUS" == "302" ]] ||
	fail "unauthenticated/spoofed OIDC POST goals/compile expected 302 from auth gate, got $RESPONSE_STATUS: $RESPONSE_BODY"
location=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'tolower($1)=="location:" {print $2}')
[[ "$location" == *"/oauth2/sign_in"* ]] ||
	fail "unauthenticated OIDC compile redirect location unexpected: $location"
pass "unauthenticated GET /goals/compile is blocked at the edge (403), and unauthenticated/spoofed/node-token POST is stopped at the OIDC auth gate (302 sign_in)"

# ---------------------------------------------------------------------------
# 10. OIDC group-to-roles mapping and role-group maker-checker/quorum
# ---------------------------------------------------------------------------

echo "==> 10. OIDC group-to-roles mapping and role-group maker-checker/quorum"

# 10a) Role groups are partitioned: role:... groups become roles and are never
# forwarded as project claims; projects are filtered; spoofed client role /
# project headers are stripped by Caddy and ignored.
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/identity" \
	-H 'X-Authenticated-Roles: P9:approver' \
	-H 'X-Authenticated-Projects: P9,role:P9:approver' \
	-H 'X-Auth-Request-Roles: spoofed-oidc-role' \
	-H 'X-Actor: spoofed-actor'
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "alice spoofed role/group /identity expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["actor"]=="alice@smoke.test", d
assert d["projects"]==["P9"], d
assert d["roles"]==[], d
assert d["rolesSource"]=="none", d
assert d["groupRolePrefix"]=="role:", d
assert "spoofed-oidc-role" not in json.dumps(d), d' \
	"alice spoofed role/group headers ignored"
pass "spoofed client X-Authenticated-Roles/X-Authenticated-Projects/X-Auth-Request-Roles ignored: alice keeps projects [P9], roles [], rolesSource none, groupRolePrefix role:"

login_result=$(oidc_login /tmp/cj-carol carol@smoke.test) || fail "carol OIDC login failed"
[[ "${login_result%% *}" == "200" ]] || fail "carol login final status expected 200, got $login_result"
jar_request /tmp/cj-carol "https://$PUBLIC_HOST/identity"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "carol /identity expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["actor"]=="carol@smoke.test", d
assert d["projects"]==["P9"], d
assert "role:" not in ",".join(d["projects"]), d
assert d["roles"]==["P9:approver"], d
assert d["rolesSource"]=="groups", d
assert d["groupRolePrefix"]=="role:", d' \
	"carol group-role identity"
pass "carol (OIDC groups P9 + role:P9:approver): /identity projects [P9], roles [P9:approver] from groups (role: group filtered out of projects), rolesSource=groups"

login_result=$(oidc_login /tmp/cj-grace grace@smoke.test) || fail "grace OIDC login failed"
[[ "${login_result%% *}" == "200" ]] || fail "grace login final status expected 200, got $login_result"
jar_request /tmp/cj-grace "https://$PUBLIC_HOST/identity"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "grace /identity expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["actor"]=="grace@smoke.test", d
assert d["projects"]==["P9"], d
assert d["roles"]==["approver"], d
assert d["rolesSource"]=="groups", d
assert d["groupRolePrefix"]=="role:", d' \
	"grace global group-role identity"
pass "grace (OIDC groups P9 + role:approver): /identity projects [P9], roles [approver] from groups, rolesSource=groups"

login_result=$(oidc_login /tmp/cj-frank frank@smoke.test) || fail "frank OIDC login failed"
[[ "${login_result%% *}" == "200" ]] || fail "frank login final status expected 200, got $login_result"
jar_request /tmp/cj-frank "https://$PUBLIC_HOST/identity"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "frank /identity expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["actor"]=="frank@smoke.test", d
assert d["projects"]==[], d
assert d["roles"]==["P9:approver"], d
assert d["rolesSource"]=="groups", d' \
	"frank role-only identity"
create_task /tmp/cj-frank "frank-1" "P9"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "role-only frank create P9 expected 403 (fail closed, no device fallback), got $RESPONSE_STATUS: $RESPONSE_BODY"
pass "frank (groups role:P9:approver only): projects [] (fail-closed, present-but-empty claims, no device fallback), roles [P9:approver]; P9 task create denied 403"

login_result=$(oidc_login /tmp/cj-badrole badrole@smoke.test "/") || fail "badrole OIDC login failed"
[[ "${login_result%% *}" == "200" ]] || fail "badrole login final status expected 200, got $login_result"
jar_request /tmp/cj-badrole "https://$PUBLIC_HOST/identity"
[[ "$RESPONSE_STATUS" == "400" ]] ||
	fail "malformed role group /identity expected 400 INVALID_ROLES, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d.get("code")=="INVALID_ROLES", d; assert "bad role" not in json.dumps(d), d' \
	"badrole identity 400"
jar_request /tmp/cj-badrole "https://$PUBLIC_HOST/api/v1/tasks"
[[ "$RESPONSE_STATUS" == "400" ]] ||
	fail "malformed role group API expected 400 INVALID_ROLES, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d.get("code")=="INVALID_ROLES", d; assert "bad role" not in json.dumps(d), d' \
	"badrole API 400"
pass "malformed role group (role:bad role) -> 400 INVALID_ROLES on both /identity and API; token is not echoed and is never forwarded as a project/role"

# 10b) Live maker-checker/quorum approval through role groups (no
# AC_APPROVER_SUBJECTS): alice creates a dual-approval task; N10 START_RUN +
# E2 PASS AC01 opens the FINAL approval (requiredApprovals=2); creator alice
# gets SELF_APPROVAL_FORBIDDEN (even spoofing role headers); dave (P10,
# non-approver) gets APPROVER_NOT_AUTHORIZED; carol (P9:approver group)
# records the partial ACCEPT; grace (approver group) finalizes -> DONE.
ROLE_TASK_PAYLOAD=$(python3 - "$REPO_ROOT/quality/fixtures/t42/goldens/messages/p2-task-create.request.json" <<'PY'
import json
import sys

data = json.loads(open(sys.argv[1], encoding="utf-8").read())
data["clientTaskId"] = "alice-role-quorum"
data["projectId"] = "P9"
data["nodeId"] = "N10"
data["harness"] = "codex"
data["scenarioPackId"] = "dual-approval"
# Keep the E2 bundle small: the task goal asserts AC01 (the round's example
# acceptance ref); the pack policy (maker-checker/quorum) is still authoritative.
data["goal"]["acceptanceRefs"] = ["AC01"]
print(json.dumps(data, separators=(",", ":")))
PY
)
jar_request /tmp/cj-alice -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-role-quorum' \
	-H 'X-Authenticated-Roles: P9:approver' \
	-H 'X-Authenticated-Projects: P9,role:P9:approver' \
	-H 'X-Auth-Request-Roles: spoofed-oidc-role' \
	-H 'X-Actor: spoofed-actor' \
	--data-binary "$ROLE_TASK_PAYLOAD" \
	"https://$PUBLIC_HOST/api/v1/tasks"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "alice role-group dual-approval create expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
ROLE_TASK=$(task_id)
ROLE_CMD=$(task_command_id)
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$ROLE_TASK"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "role-group task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["creator"]=="alice@smoke.test", d
assert d["scenarioPack"]["id"]=="dual-approval", d
assert d["approvalPolicy"]=={"correction":"required","final":"required","makerChecker":True,"requiredApprovals":2}, d
assert d["phase"]=="QUEUED", d' "role-group dual-approval task"
pass "alice created dual-approval task $ROLE_TASK via OIDC edge (spoofed role/project headers ignored); Q1 approvalPolicy requiredApprovals=2, scenarioPack dual-approval"

node_claim_and_apply "$ROLE_CMD" "N10"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$ROLE_TASK"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "role-group task after START_RUN expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
ROLE_PHASE=$(task_field phase)
ROLE_RUN=$(task_field currentRunId)
ROLE_EPOCH=$(task_field currentRunEpoch)
ROLE_GV=$(task_field goalVersion)
[[ "$ROLE_PHASE" == "RUNNING" && -n "$ROLE_RUN" && -n "$ROLE_EPOCH" ]] ||
	fail "role-group task expected RUNNING with run/epoch, got phase=$ROLE_PHASE run=$ROLE_RUN epoch=$ROLE_EPOCH"
ROLE_STREAM="node-N10-$ROLE_RUN"
ROLE_NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
ROLE_EVENT_PAYLOAD=$(python3 - "$ROLE_TASK" "$ROLE_RUN" "$ROLE_EPOCH" "$ROLE_GV" "$ROLE_STREAM" "$ROLE_NOW" <<'PY'
import json
import sys

task_id, run_id, epoch, goal_version, stream_id, observed_at = sys.argv[1:7]
event = {
    "schemaVersion": "1",
    "eventId": "oidc-role-evt-1",
    "kind": "ActionProposed",
    "taskId": task_id,
    "runId": run_id,
    "epoch": epoch,
    "goalVersion": goal_version,
    "streamId": stream_id,
    "seq": "0",
    "causedBy": "EVT0",
    "turnRef": "U1",
    "parentCallId": None,
    "action": "write",
    "objectRef": "path:web/index.html",
    "effect": "NONE_CONFIRMED",
    "payloadRef": "local:oidc-role-evt-1",
    "observedAt": observed_at,
}
print(json.dumps({"epoch": epoch, "streamId": stream_id, "events": [event]}, separators=(",", ":")))
PY
)
internal_request -X POST -H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-role-events-1' \
	-H "X-Node-Token: $N10_TOKEN" --data-binary "$ROLE_EVENT_PAYLOAD" \
	"http://coordinator:8080/v1/runs/$ROLE_RUN/events"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "role-group run event ingest expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
ROLE_BUNDLE_PAYLOAD=$(python3 - "$ROLE_GV" <<'PY'
import json
import sys

goal_version = sys.argv[1]
print(
    json.dumps(
        {
            "workspaceRev": "W1",
            "goalVersion": goal_version,
            "planRef": "S1",
            "bundleRef": "B1",
            "assertionResults": [
                {
                    "assertionId": "AC01",
                    "inputsDigest": "sha256:oidc-role-inputs",
                    "expected": "PASS",
                    "actual": "PASS",
                    "status": "PASS",
                    "source": "INDEPENDENT_VERIFIER",
                    "evidenceRef": "evidence:AC01",
                    "verifierVersion": "verifier@1.0.0",
                }
            ],
            "artifactRef": "artifact:W1",
        },
        separators=(",", ":"),
    )
)
PY
)
internal_request -X POST -H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-role-bundle-1' \
	-H "X-Node-Token: $N10_TOKEN" --data-binary "$ROLE_BUNDLE_PAYLOAD" \
	"http://coordinator:8080/v1/runs/$ROLE_RUN/bundles"
[[ "$RESPONSE_STATUS" == "201" ]] ||
	fail "role-group E2 bundle expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["acceptanceEligible"] is True, d
assert d["unresolvedEffects"]==[], d
assert d["missingAssertionIds"]==[], d
assert d["approvalId"], d' "role-group E2 bundle"
ROLE_APPROVAL=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["approvalId"])')
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$ROLE_TASK"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "role-group task after E2 expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
ROLE_TASK_REV=$(task_field rev)
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["phase"]=="AWAITING_ACCEPTANCE", d
assert d["approvalPolicy"]["requiredApprovals"]==2, d
assert any(a["approvalId"]==sys.argv[1] and a["kind"]=="FINAL" and a["state"]=="PENDING" and a["requiredApprovals"]==2 for a in d["approvals"]), d["approvals"]' \
	"role-group FINAL approval opened" "$ROLE_APPROVAL"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/approvals/$ROLE_APPROVAL"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "role-group FINAL approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["kind"]=="FINAL" and d["state"]=="PENDING", d
assert d["requiredApprovals"]==2 and d["decisionCount"]==0 and d["approvalsRemaining"]==2, d
assert "ACCEPT" in d["choices"], d' "role-group FINAL approval detail"
ROLE_BOUND=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["boundDigest"])')
pass "N10 START_RUN + NONE_CONFIRMED run event + E2 PASS AC01 bundle -> AWAITING_ACCEPTANCE and FINAL approval $ROLE_APPROVAL (PENDING, requiredApprovals=2) for the role-group quorum task"

role_decision_body() {
	python3 - "$1" "$2" "$3" "$4" <<'PY'
import json
import sys

task_rev, approval_rev, bound_digest, choice = sys.argv[1:5]
print(
    json.dumps(
        {
            "choice": choice,
            "expectedTaskRev": task_rev,
            "expectedApprovalRev": approval_rev,
            "boundDigest": bound_digest,
            "reason": "oidc role-group acceptance",
        },
        separators=(",", ":"),
    )
)
PY
}

ROLE_DECISION_1=$(role_decision_body "$ROLE_TASK_REV" "1" "$ROLE_BOUND" "ACCEPT")
# Creator alice: denied even while spoofing role/project/group headers.
jar_request /tmp/cj-alice -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-role-alice' \
	-H 'X-Authenticated-Roles: P9:approver' \
	-H 'X-Authenticated-Projects: P9,role:P9:approver' \
	-H 'X-Auth-Request-Roles: spoofed-oidc-role' \
	--data-binary "$ROLE_DECISION_1" \
	"https://$PUBLIC_HOST/api/v1/approvals/$ROLE_APPROVAL/decisions"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "role-group creator decision expected 403 SELF_APPROVAL_FORBIDDEN, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d.get("code")=="SELF_APPROVAL_FORBIDDEN", d' \
	"role-group creator denial"
pass "creator alice (OIDC, even spoofing role/group headers) is denied 403 SELF_APPROVAL_FORBIDDEN on the role-group quorum approval"

# dave (P10, no role group): not an authorized P9 approver.
jar_request /tmp/cj-dave -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-role-dave' \
	-H 'X-Authenticated-Roles: P9:approver' \
	-H 'X-Authenticated-Projects: P9,role:P9:approver' \
	--data-binary "$ROLE_DECISION_1" \
	"https://$PUBLIC_HOST/api/v1/approvals/$ROLE_APPROVAL/decisions"
[[ "$RESPONSE_STATUS" == "403" ]] ||
	fail "role-group non-approver dave expected 403 APPROVER_NOT_AUTHORIZED, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert d.get("code")=="APPROVER_NOT_AUTHORIZED", d' \
	"role-group non-approver denial"
pass "dave (P10, no role group, spoofing role headers) is denied 403 APPROVER_NOT_AUTHORIZED on the P9 quorum approval"

# carol (project-scoped role group P9:approver) records the first ACCEPT.
jar_request /tmp/cj-carol -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-role-carol' \
	--data-binary "$ROLE_DECISION_1" \
	"https://$PUBLIC_HOST/api/v1/approvals/$ROLE_APPROVAL/decisions"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "carol (role group P9:approver) partial ACCEPT expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["approvalState"]=="PENDING", d
assert d["choice"]=="ACCEPT", d
assert d["requiredApprovals"]==2 and d["decisionCount"]==1 and d["approvalsRemaining"]==1, d
assert d["approvalRev"]=="2", d
assert d["taskRev"]==sys.argv[1], d
assert d.get("taskPhase")=="AWAITING_ACCEPTANCE", d
assert d.get("commandId") is None, d' "carol role-group partial ACCEPT" "$ROLE_TASK_REV"
jar_request /tmp/cj-grace "https://$PUBLIC_HOST/api/v1/projects/P9/overview"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "role-group grace overview expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["access"]["canApproveMakerChecker"] is True, d["access"]
tasks=d["tasks"]
item=[i for i in d["queue"] if i["approvalId"]==sys.argv[1]]
assert item, d["queue"]
item=item[0]
assert item["requiredApprovals"]==2 and item["decisionCount"]==1 and item["approvalsRemaining"]==1, item
assert d["approvals"]["partiallyApproved"]>=1, d["approvals"]
assert any(i["approvalId"]==sys.argv[1] for i in d["queue"]), d["queue"]' \
	"role-group grace overview" "$ROLE_APPROVAL"
jar_request /tmp/cj-carol "https://$PUBLIC_HOST/api/v1/projects/P9/overview"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "role-group carol overview expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin); assert not [i for i in d["queue"] if i["approvalId"]==sys.argv[1]], d["queue"]' \
	"role-group carol excluded from queue" "$ROLE_APPROVAL"
pass "carol (project role group P9:approver) partial FINAL:ACCEPT -> 200 PENDING/count1/remain1/rev2/no command; grace overview shows canApproveMakerChecker, partiallyApproved, queue required2/decided1/remaining1; carol excluded"

# grace (global role group approver + P9 claim) finalizes the quorum -> DONE.
ROLE_DECISION_2=$(role_decision_body "$ROLE_TASK_REV" "2" "$ROLE_BOUND" "ACCEPT")
jar_request /tmp/cj-grace -X POST \
	-H 'Content-Type: application/json' \
	-H 'Idempotency-Key: oidc-role-grace' \
	--data-binary "$ROLE_DECISION_2" \
	"https://$PUBLIC_HOST/api/v1/approvals/$ROLE_APPROVAL/decisions"
[[ "$RESPONSE_STATUS" == "200" ]] ||
	fail "grace (role group approver) final ACCEPT expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["approvalState"]=="DECIDED", d
assert d["choice"]=="ACCEPT", d
assert d["requiredApprovals"]==2 and d["decisionCount"]==2 and d["approvalsRemaining"]==0, d
assert d["approvalRev"]=="3", d
assert d["taskPhase"]=="DONE", d
assert d["taskRev"]==str(int(sys.argv[1])+1), d
assert d.get("commandId") is None, d' "grace role-group final ACCEPT" "$ROLE_TASK_REV"
jar_request /tmp/cj-carol "https://$PUBLIC_HOST/api/v1/approvals/$ROLE_APPROVAL"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "role-group final approval view expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["state"]=="DECIDED" and d["choice"]=="ACCEPT", d
assert d["actor"]=="grace@smoke.test" and d["decidedBy"]=="grace@smoke.test", d
assert d["requiredApprovals"]==2 and d["decisionCount"]==2 and d["approvalsRemaining"]==0, d
assert [x["actor"] for x in d["decisions"]]==["carol@smoke.test","grace@smoke.test"], d["decisions"]
assert [x["choice"] for x in d["decisions"]]==["ACCEPT","ACCEPT"], d["decisions"]' \
	"role-group final approval view"
jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$ROLE_TASK"
[[ "$RESPONSE_STATUS" == "200" ]] || fail "role-group final task view expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
json_check 'import json,sys; d=json.load(sys.stdin)
assert d["phase"]=="DONE" and d["creator"]=="alice@smoke.test", d
assert d["scenarioPack"]["id"]=="dual-approval", d
assert d["approvalPolicy"]["requiredApprovals"]==2, d' "role-group final task view"
pass "grace (global role group approver + P9 claim) final FINAL:ACCEPT -> 200 DECIDED/count2/remain0/rev3/task DONE; decisions [carol/ACCEPT, grace/ACCEPT], actor/decidedBy grace; task DONE with dual-approval policy preserved (no AC_APPROVER_SUBJECTS)"

# ---------------------------------------------------------------------------
# 10c. Stage 8R real-browser approval E2E (opt-in: AC_STAGE8R_BROWSER=1)
#      Reuses the live Keycloak/Caddy/oauth2-proxy stack; REAL Chrome logs in
#      through the Keycloak login form, sees the Stage 8 default Approvals
#      view, and records the two real quorum approvals (carol partial ->
#      grace final) to DONE. No route mock, no fixed clock, no fixture.
# ---------------------------------------------------------------------------
if [[ "${AC_STAGE8R_BROWSER:-0}" == "1" ]]; then
	echo "==> 10c. Stage 8R real-browser OIDC approval E2E (Keycloak + Chrome)"
	S8_EVIDENCE="${AC_STAGE8R_EVIDENCE_DIR:?set AC_STAGE8R_EVIDENCE_DIR for Stage 8R browser evidence}"
	mkdir -p "$S8_EVIDENCE/screens" "$S8_EVIDENCE/api" "$S8_EVIDENCE/logs"
	S8_TASK_PAYLOAD=$(python3 - "$REPO_ROOT/quality/fixtures/t42/goldens/messages/p2-task-create.request.json" <<'PY'
import json
import sys
data = json.loads(open(sys.argv[1], encoding="utf-8").read())
data["clientTaskId"] = "alice-stage8r-browser-quorum"
data["projectId"] = "P9"
data["nodeId"] = "N10"
data["harness"] = "codex"
data["scenarioPackId"] = "dual-approval"
data["goal"]["acceptanceRefs"] = ["AC01"]
print(json.dumps(data, separators=(",", ":")))
PY
)
	jar_request /tmp/cj-alice -X POST \
		-H 'Content-Type: application/json' \
		-H 'Idempotency-Key: oidc-stage8r-browser-task' \
		--data-binary "$S8_TASK_PAYLOAD" \
		"https://$PUBLIC_HOST/api/v1/tasks"
	[[ "$RESPONSE_STATUS" == "201" ]] || fail "stage8r task create expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
	S8_TASK=$(task_id)
	S8_CMD=$(task_command_id)
	pass "Stage 8R browser task created via real OIDC edge: $S8_TASK (dual-approval, requiredApprovals=2)"
	node_claim_and_apply "$S8_CMD" "N10"
	jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$S8_TASK"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage8r task detail expected 200, got $RESPONSE_STATUS"
	S8_PHASE=$(task_field phase); S8_RUN=$(task_field currentRunId); S8_EPOCH=$(task_field currentRunEpoch); S8_GV=$(task_field goalVersion)
	[[ "$S8_PHASE" == "RUNNING" && -n "$S8_RUN" && -n "$S8_EPOCH" ]] || fail "stage8r task expected RUNNING, got phase=$S8_PHASE"
	S8_STREAM="node-N10-$S8_RUN"
	S8_NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
	S8_EVENT_PAYLOAD=$(python3 - "$S8_TASK" "$S8_RUN" "$S8_EPOCH" "$S8_GV" "$S8_STREAM" "$S8_NOW" <<'PY'
import json, sys
task_id, run_id, epoch, goal_version, stream_id, observed_at = sys.argv[1:7]
event = {"schemaVersion": "1", "eventId": "stage8r-evt-1", "kind": "ActionProposed", "taskId": task_id, "runId": run_id, "epoch": epoch, "goalVersion": goal_version, "streamId": stream_id, "seq": "0", "causedBy": "EVT0", "turnRef": "U1", "parentCallId": None, "action": "write", "objectRef": "path:web/index.html", "effect": "NONE_CONFIRMED", "payloadRef": "local:stage8r-evt-1", "observedAt": observed_at}
print(json.dumps({"epoch": epoch, "streamId": stream_id, "events": [event]}, separators=(",", ":")))
PY
)
	internal_request -X POST -H 'Content-Type: application/json' -H 'Idempotency-Key: oidc-stage8r-events-1' -H "X-Node-Token: $N10_TOKEN" --data-binary "$S8_EVENT_PAYLOAD" "http://coordinator:8080/v1/runs/$S8_RUN/events"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage8r run event ingest expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
	S8_BUNDLE_PAYLOAD=$(python3 - "$S8_GV" <<'PY'
import json, sys
goal_version = sys.argv[1]
print(json.dumps({"workspaceRev": "W1", "goalVersion": goal_version, "planRef": "S1", "bundleRef": "B1", "assertionResults": [{"assertionId": "AC01", "inputsDigest": "sha256:stage8r-inputs", "expected": "PASS", "actual": "PASS", "status": "PASS", "source": "INDEPENDENT_VERIFIER", "evidenceRef": "evidence:AC01", "verifierVersion": "verifier@1.0.0"}], "artifactRef": "artifact:W1"}, separators=(",", ":")))
PY
)
	internal_request -X POST -H 'Content-Type: application/json' -H 'Idempotency-Key: oidc-stage8r-bundle-1' -H "X-Node-Token: $N10_TOKEN" --data-binary "$S8_BUNDLE_PAYLOAD" "http://coordinator:8080/v1/runs/$S8_RUN/bundles"
	[[ "$RESPONSE_STATUS" == "201" ]] || fail "stage8r E2 bundle expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
	S8_APPROVAL=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["approvalId"])')
	jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$S8_TASK"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage8r task after E2 expected 200"
	S8_PHASE=$(task_field phase)
	[[ "$S8_PHASE" == "AWAITING_ACCEPTANCE" ]] || fail "stage8r task expected AWAITING_ACCEPTANCE after E2 bundle, got $S8_PHASE"
	jar_request /tmp/cj-carol "https://$PUBLIC_HOST/api/v1/approvals/$S8_APPROVAL"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage8r FINAL approval expected 200, got $RESPONSE_STATUS"
	printf '%s' "$RESPONSE_BODY" > "$S8_EVIDENCE/api/approval-before-browser.json"
	pass "Stage 8R task $S8_TASK at AWAITING_ACCEPTANCE; FINAL approval $S8_APPROVAL PENDING (2 distinct approvers needed)"

	# Temp TCP relays so real Chrome on the host can reach the test stack's
	# throwaway hostnames (sinan.smoke.test:443 -> caddy:443; keycloak:8080 ->
	# keycloak:8080). DNS mapping for test hostnames only; no route interception.
	S8_NET=$(docker inspect "$(compose ps -q caddy)" --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' | tr ' ' '\n' | grep -E '(^|_)edge$' | head -1)
	[[ -n "$S8_NET" ]] || fail "could not resolve OIDC smoke edge network from caddy container"
	cat > "$WORK_DIR/s8r_relay.py" <<'PY'
import socket, sys, threading
listen_port = int(sys.argv[1]); target_host = sys.argv[2]; target_port = int(sys.argv[3])
def pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError as error:
        print("relay pipe error: %r" % (error,), flush=True)
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("0.0.0.0", listen_port)); srv.listen(128)
while True:
    client, _ = srv.accept()
    try:
        upstream = socket.create_connection((target_host, target_port))
    except OSError as error:
        print("relay upstream %s:%s error: %r" % (target_host, target_port, error), flush=True)
        client.close(); continue
    threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
    threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()
PY
	S8_RELAY_IMAGE="${AC_STAGE8R_RELAY_IMAGE:-public.ecr.aws/docker/library/python:3.12-slim}"
	S8_CADDY_IP=$(docker inspect "$(compose ps -q caddy)" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["NetworkSettings"]["Networks"][sys.argv[1]]["IPAddress"])' "$S8_NET")
	S8_KC_IP=$(docker inspect "$(compose ps -q keycloak)" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["NetworkSettings"]["Networks"][sys.argv[1]]["IPAddress"])' "$S8_NET")
	[[ -n "$S8_CADDY_IP" && -n "$S8_KC_IP" ]] || fail "could not resolve caddy/keycloak edge IPs"
	docker rm -f stage8r-caddy-relay stage8r-keycloak-relay >/dev/null 2>&1 || true
	docker run -d --name stage8r-caddy-relay --network "$S8_NET" -p 127.0.0.1:443:443 -v "$WORK_DIR/s8r_relay.py:/relay.py:ro" "$S8_RELAY_IMAGE" python3 /relay.py 443 "$S8_CADDY_IP" 443 >/dev/null || fail "could not start temp caddy relay on 127.0.0.1:443"
	docker run -d --name stage8r-keycloak-relay --network "$S8_NET" -p 127.0.0.1:8080:8080 -v "$WORK_DIR/s8r_relay.py:/relay.py:ro" "$S8_RELAY_IMAGE" python3 /relay.py 8080 "$S8_KC_IP" 8080 >/dev/null || fail "could not start temp keycloak relay on 127.0.0.1:8080"
	sleep 1
	docker ps --filter name=stage8r- --format '{{.Names}} {{.Status}} {{.Ports}}' > "$S8_EVIDENCE/logs/relay-ps.txt" 2>&1 || true
	S8_CADDY_PROBE=$(curl -k -s -m 10 -o /dev/null -w '%{http_code}' --resolve "$PUBLIC_HOST:443:127.0.0.1" "https://$PUBLIC_HOST/" || true)
	S8_KC_PROBE=$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H 'Host: keycloak:8080' "http://127.0.0.1:8080/realms/sinan/.well-known/openid-configuration" || true)
	docker logs stage8r-caddy-relay > "$S8_EVIDENCE/logs/relay-caddy.log" 2>&1 || true
	docker logs stage8r-keycloak-relay > "$S8_EVIDENCE/logs/relay-keycloak.log" 2>&1 || true
	echo "   relay probes: caddy443=$S8_CADDY_PROBE keycloak8080=$S8_KC_PROBE (caddy IP=$S8_CADDY_IP keycloak IP=$S8_KC_IP on $S8_NET)"
	[[ "$S8_CADDY_PROBE" == "302" || "$S8_CADDY_PROBE" == "200" ]] || { cat "$S8_EVIDENCE/logs/relay-caddy.log" >&2; fail "temp caddy relay probe failed (HTTP $S8_CADDY_PROBE)"; }
	[[ "$S8_KC_PROBE" == "200" ]] || { cat "$S8_EVIDENCE/logs/relay-keycloak.log" >&2; fail "temp keycloak relay probe failed (HTTP $S8_KC_PROBE)"; }
	# Keep the simulated N10 run lease alive while real Chrome/Keycloak logins run.
	# (LEASE_SECONDS is 45s; the smoke's N10 is protocol-simulated, so unlike the
	# real node-runner it would otherwise never heartbeat/currentLease-renew.)
	(
		while true; do
			S8_HB=$(python3 - "$S8_TASK" "$S8_RUN" "$S8_EPOCH" <<'PY'
import json, sys
task, run, epoch = sys.argv[1:4]
print(json.dumps({"deviceVersion": "smoke", "capabilities": [{"action": "write", "mode": "MANAGED_WRITE", "modes": ["MANAGED_WRITE", "IMPLEMENT"]}], "currentLease": {"taskId": task, "runId": run, "epoch": epoch}, "lastCursor": "0", "projectId": "P9", "harness": "codex", "capabilityRef": "K1"}, separators=(",", ":")))
PY
)
			internal_request -X PUT -H 'Content-Type: application/json' -H "Idempotency-Key: s8r-lease-$(date +%s%N)" -H "X-Node-Token: $N10_TOKEN" --data-binary "$S8_HB" "http://coordinator:8080/v1/nodes/N10/heartbeat" >/dev/null 2>&1 || true
			sleep 15
		done
	) &
	S8_KEEPALIVE_PID=$!
	S8_BROWSER_RC=0
	STAGE8R_BASE_URL="https://$PUBLIC_HOST" \
	STAGE8R_TASK_ID="$S8_TASK" \
	STAGE8R_APPROVAL_ID="$S8_APPROVAL" \
	STAGE8R_CAROL_USER="carol" \
	STAGE8R_CAROL_PASSWORD="$CAROL_PASSWORD" \
	STAGE8R_GRACE_USER="grace" \
	STAGE8R_GRACE_PASSWORD="$GRACE_PASSWORD" \
	STAGE8R_EVIDENCE_DIR="$S8_EVIDENCE" \
	node "$REPO_ROOT/quality/ui/stage8r_live_oidc_browser.mjs" > "$S8_EVIDENCE/logs/browser-node-stdout.log" 2>&1 || S8_BROWSER_RC=$?
	kill "$S8_KEEPALIVE_PID" 2>/dev/null || true
	wait "$S8_KEEPALIVE_PID" 2>/dev/null || true
	if [[ "$S8_BROWSER_RC" != "0" ]]; then
		tail -30 "$S8_EVIDENCE/logs/browser-node-stdout.log" >&2 || true
		cp "$S8_EVIDENCE/live-browser.log" "$S8_EVIDENCE/logs/" 2>/dev/null || true
		fail "Stage 8R live browser helper failed (see $S8_EVIDENCE)"
	fi
	pass "real Chrome (Playwright) logged in through Keycloak as carol and grace; FINAL quorum completed 1/2 -> DONE (N10 lease renewed during browser via node heartbeat)"
	jar_request /tmp/cj-grace "https://$PUBLIC_HOST/api/v1/tasks/$S8_TASK"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage8r task final detail expected 200, got $RESPONSE_STATUS"
	printf '%s' "$RESPONSE_BODY" > "$S8_EVIDENCE/api/task-final-via-curl.json"
	json_check 'import json,sys; d=json.load(sys.stdin); assert d["phase"]=="DONE", d' "Stage 8R browser task final DONE via API"
	jar_request /tmp/cj-carol "https://$PUBLIC_HOST/api/v1/approvals/$S8_APPROVAL"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage8r FINAL approval final detail expected 200"
	printf '%s' "$RESPONSE_BODY" > "$S8_EVIDENCE/api/approval-final-via-curl.json"
	json_check 'import json,sys
d=json.load(sys.stdin)
assert d["state"]=="DECIDED" and d["decisionCount"]==2 and d["approvalsRemaining"]==0, d
actors=[x.get("actor") for x in d.get("decisions",[])]
assert "carol@smoke.test" in actors and "grace@smoke.test" in actors, actors' "Stage 8R browser FINAL approval DECIDED by carol+grace"
	printf '%s\t%s\t%s\n' "$S8_TASK" "$S8_APPROVAL" "$S8_RUN" > "$S8_EVIDENCE/logs/stage8r-ids.tsv"
	pass "Stage 8R verified via OIDC API: task $S8_TASK DONE; approval $S8_APPROVAL DECIDED carol+grace"
fi

# ---------------------------------------------------------------------------
# 10d. Stage 17A A1 CORRECTION real-browser E2E (opt-in: AC_STAGE17_A1_BROWSER=1)
#      Real Keycloak/Caddy/Chrome path: plain P9 task -> N10 protocol-simulated
#      START_RUN -> real node-token POST /runs/{run}/approvals (kind=CORRECTION)
#      -> task WAITING_DECISION -> carol real login -> Stage 8 A1 default view
#      -> click "Approve correction" (CORRECT) -> DECIDED, task CORRECTING,
#      CORRECT command queued, events recorded. No route mock/clock/fixture.
# ---------------------------------------------------------------------------
if [[ "${AC_STAGE17_A1_BROWSER:-0}" == "1" ]]; then
	echo "==> 10d. Stage 17A A1 CORRECTION real-browser OIDC approval E2E (Keycloak + Chrome)"
	S17_EVIDENCE="${AC_STAGE17_A1_EVIDENCE_DIR:?set AC_STAGE17_A1_EVIDENCE_DIR for Stage 17A A1 evidence}"
	mkdir -p "$S17_EVIDENCE/screens" "$S17_EVIDENCE/api" "$S17_EVIDENCE/logs"
	# makerChecker=true + requiredApprovals=1: carol (P9:approver) is an authorized
	# approver and can read the task workspace (a plain makerChecker=false task is
	# creator-only for task reads -> 403 "task is owned by another subject");
	# a single CORRECT decision still finalizes this A1 approval and moves the
	# task to CORRECTING (not FINAL/quorum).
	A1_TASK_PAYLOAD=$(python3 - "$REPO_ROOT/quality/fixtures/t42/goldens/messages/p2-task-create.request.json" <<'PY'
import json, sys
d = json.loads(open(sys.argv[1], encoding="utf-8").read())
d["clientTaskId"] = "alice-stage17-a1"
d["projectId"] = "P9"
d["nodeId"] = "N10"
d["harness"] = "codex"
d["approvalPolicy"] = {"makerChecker": True, "requiredApprovals": 1}
d["goal"]["acceptanceRefs"] = ["AC01"]
print(json.dumps(d, separators=(",", ":")))
PY
)
	jar_request /tmp/cj-alice -X POST -H 'Content-Type: application/json' -H 'Idempotency-Key: oidc-stage17-a1-task' --data-binary "$A1_TASK_PAYLOAD" "https://$PUBLIC_HOST/api/v1/tasks"
	[[ "$RESPONSE_STATUS" == "201" ]] || fail "stage17 A1 task create expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
	A1_TASK=$(task_id)
	A1_CMD=$(task_command_id)
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/task-created.json"
	pass "Stage 17A A1 task created via real OIDC edge: $A1_TASK (P9, makerChecker=true, requiredApprovals=1, node N10)"
	node_claim_and_apply "$A1_CMD" "N10"
	jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$A1_TASK"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage17 A1 task detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/task-running-before-a1.json"
	A1_PHASE=$(task_field phase); A1_RUN=$(task_field currentRunId); A1_EPOCH=$(task_field currentRunEpoch); A1_GV=$(task_field goalVersion); A1_REV=$(task_field rev)
	[[ "$A1_PHASE" == "RUNNING" && -n "$A1_RUN" && -n "$A1_EPOCH" ]] || fail "stage17 A1 task expected RUNNING, got phase=$A1_PHASE"
	# A1 CORRECTION approval opens legally only from HOLDING (or WAITING_DECISION);
	# RUNNING -> WAITING_DECISION is rejected by the state machine (first attempt
	# observed 409 INVALID_TASK_STATE). alice holds the task via the real OIDC edge
	# (HOLD_FOR_INSPECTION), then the node-token open applies SCENE_STABLE.
	jar_request /tmp/cj-alice -X POST -H 'Content-Type: application/json' -H 'Idempotency-Key: oidc-stage17-a1-hold' --data-binary "{\"expectedTaskRev\":\"$A1_REV\",\"reason\":\"stage17 A1 correction inspection\"}" "https://$PUBLIC_HOST/api/v1/tasks/$A1_TASK/hold"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage17 A1 hold expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
	jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$A1_TASK"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage17 A1 task after hold expected 200"
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/task-holding-before-a1.json"
	A1_PHASE=$(task_field phase); A1_REV=$(task_field rev)
	[[ "$A1_PHASE" == "HOLDING" ]] || fail "stage17 A1 task expected HOLDING after hold, got $A1_PHASE"
	pass "alice held task via OIDC edge (RUNNING -> HOLDING, rev $A1_REV); A1 CORRECTION opens from HOLDING"
	A1_EXPIRES=$(python3 -c 'import datetime as d; print((d.datetime.now(d.timezone.utc)+d.timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ"))')
	A1_OPEN_BODY=$(python3 - "$A1_TASK" "$A1_RUN" "$A1_EPOCH" "$A1_GV" "$A1_REV" "$A1_EXPIRES" <<'PY'
import json, sys
task, run, epoch, gv, rev, expires = sys.argv[1:7]
choices = ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]
bf = {"taskId": task, "runId": run, "nodeId": "N10", "epoch": epoch, "goalVersion": gv, "planRef": "S1", "workspaceRev": "W0", "decisionRef": "D1", "originalActionDigest": "sha256:stage17-a1-original", "replacementPlanDigest": "sha256:stage17-a1-replacement", "capabilityRef": "K1", "allowedChoiceSet": choices, "expiresAt": expires}
print(json.dumps({"kind": "CORRECTION", "decisionRef": "D1", "expectedTaskRev": int(rev), "boundFacts": bf, "choices": choices, "expiresAt": expires}, separators=(",", ":")))
PY
)
	internal_request -X POST -H 'Content-Type: application/json' -H 'Idempotency-Key: oidc-stage17-a1-open' -H "X-Node-Token: $N10_TOKEN" --data-binary "$A1_OPEN_BODY" "http://coordinator:8080/v1/runs/$A1_RUN/approvals"
	[[ "$RESPONSE_STATUS" == "201" ]] || fail "stage17 A1 open CORRECTION approval expected 201, got $RESPONSE_STATUS: $RESPONSE_BODY"
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/approval-open-via-node.json"
	A1_APPROVAL=$(printf '%s' "$RESPONSE_BODY" | python3 -c 'import json,sys; print(json.load(sys.stdin)["approvalId"])')
	jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$A1_TASK"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage17 A1 task detail after open expected 200, got $RESPONSE_STATUS"
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/task-waiting-decision-before-browser.json"
	json_check 'import json,sys
d=json.load(sys.stdin)
assert d["phase"]=="WAITING_DECISION", d
a=next((x for x in d.get("approvals",[]) if x.get("approvalId")==sys.argv[1]), None)
assert a is not None and a["kind"]=="CORRECTION" and a["state"]=="PENDING", d.get("approvals")
assert a.get("requiredApprovals")==1, a
' "Stage 17A A1 task WAITING_DECISION with PENDING CORRECTION approval (requiredApprovals=1)" "$A1_APPROVAL"
	jar_request /tmp/cj-carol "https://$PUBLIC_HOST/api/v1/approvals/$A1_APPROVAL"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage17 A1 approval detail expected 200, got $RESPONSE_STATUS: $RESPONSE_BODY"
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/approval-before-browser.json"
	pass "real node-token POST /runs/{run}/approvals opened CORRECTION A1 $A1_APPROVAL (PENDING, requiredApprovals=1); task phase WAITING_DECISION"

	# Temp TCP relays so real Chrome on the host can reach the test stack's
	# throwaway hostnames (sinan.smoke.test:443 -> caddy:443; keycloak:8080 ->
	# keycloak:8080). DNS mapping for test hostnames only; no route interception.
	A1_NET=$(docker inspect "$(compose ps -q caddy)" --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' | tr ' ' '\n' | grep -E '(^|_)edge$' | head -1)
	[[ -n "$A1_NET" ]] || fail "could not resolve OIDC smoke edge network from caddy container"
	cat > "$WORK_DIR/s8r_relay.py" <<'PY'
import socket, sys, threading
listen_port = int(sys.argv[1]); target_host = sys.argv[2]; target_port = int(sys.argv[3])
def pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError as error:
        print("relay pipe error: %r" % (error,), flush=True)
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("0.0.0.0", listen_port)); srv.listen(128)
while True:
    client, _ = srv.accept()
    try:
        upstream = socket.create_connection((target_host, target_port))
    except OSError as error:
        print("relay upstream %s:%s error: %r" % (target_host, target_port, error), flush=True)
        client.close(); continue
    threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
    threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()
PY
	A1_RELAY_IMAGE="${AC_STAGE17_A1_RELAY_IMAGE:-public.ecr.aws/docker/library/python:3.12-slim}"
	A1_CADDY_IP=$(docker inspect "$(compose ps -q caddy)" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["NetworkSettings"]["Networks"][sys.argv[1]]["IPAddress"])' "$A1_NET")
	A1_KC_IP=$(docker inspect "$(compose ps -q keycloak)" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["NetworkSettings"]["Networks"][sys.argv[1]]["IPAddress"])' "$A1_NET")
	[[ -n "$A1_CADDY_IP" && -n "$A1_KC_IP" ]] || fail "could not resolve caddy/keycloak edge IPs"
	docker rm -f stage8r-caddy-relay stage8r-keycloak-relay >/dev/null 2>&1 || true
	docker run -d --name stage8r-caddy-relay --network "$A1_NET" -p 127.0.0.1:443:443 -v "$WORK_DIR/s8r_relay.py:/relay.py:ro" "$A1_RELAY_IMAGE" python3 /relay.py 443 "$A1_CADDY_IP" 443 >/dev/null || fail "could not start temp caddy relay on 127.0.0.1:443"
	docker run -d --name stage8r-keycloak-relay --network "$A1_NET" -p 127.0.0.1:8080:8080 -v "$WORK_DIR/s8r_relay.py:/relay.py:ro" "$A1_RELAY_IMAGE" python3 /relay.py 8080 "$A1_KC_IP" 8080 >/dev/null || fail "could not start temp keycloak relay on 127.0.0.1:8080"
	sleep 1
	docker ps --filter name=stage8r- --format '{{.Names}} {{.Status}} {{.Ports}}' > "$S17_EVIDENCE/logs/relay-ps.txt" 2>&1 || true
	A1_CADDY_PROBE=$(curl -k -s -m 10 -o /dev/null -w '%{http_code}' --resolve "$PUBLIC_HOST:443:127.0.0.1" "https://$PUBLIC_HOST/" || true)
	A1_KC_PROBE=$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H 'Host: keycloak:8080' "http://127.0.0.1:8080/realms/sinan/.well-known/openid-configuration" || true)
	docker logs stage8r-caddy-relay > "$S17_EVIDENCE/logs/relay-caddy.log" 2>&1 || true
	docker logs stage8r-keycloak-relay > "$S17_EVIDENCE/logs/relay-keycloak.log" 2>&1 || true
	echo "   relay probes: caddy443=$A1_CADDY_PROBE keycloak8080=$A1_KC_PROBE (caddy IP=$A1_CADDY_IP keycloak IP=$A1_KC_IP on $A1_NET)"
	[[ "$A1_CADDY_PROBE" == "302" || "$A1_CADDY_PROBE" == "200" ]] || { cat "$S17_EVIDENCE/logs/relay-caddy.log" >&2; fail "temp caddy relay probe failed (HTTP $A1_CADDY_PROBE)"; }
	[[ "$A1_KC_PROBE" == "200" ]] || { cat "$S17_EVIDENCE/logs/relay-keycloak.log" >&2; fail "temp keycloak relay probe failed (HTTP $A1_KC_PROBE)"; }

	# Keep the simulated N10 run lease alive while real Chrome/Keycloak login runs.
	(
		while true; do
			A1_HB=$(python3 - "$A1_TASK" "$A1_RUN" "$A1_EPOCH" <<'PY'
import json, sys
task, run, epoch = sys.argv[1:4]
print(json.dumps({"deviceVersion": "smoke", "capabilities": [{"action": "write", "mode": "MANAGED_WRITE", "modes": ["MANAGED_WRITE", "IMPLEMENT"]}], "currentLease": {"taskId": task, "runId": run, "epoch": epoch}, "lastCursor": "0", "projectId": "P9", "harness": "codex", "capabilityRef": "K1"}, separators=(",", ":")))
PY
)
			internal_request -X PUT -H 'Content-Type: application/json' -H "Idempotency-Key: s17-a1-lease-$(date +%s%N)" -H "X-Node-Token: $N10_TOKEN" --data-binary "$A1_HB" "http://coordinator:8080/v1/nodes/N10/heartbeat" >/dev/null 2>&1 || true
			sleep 15
		done
	) &
	A1_KEEPALIVE_PID=$!
	A1_BROWSER_RC=0
	STAGE17_A1_BASE_URL="https://$PUBLIC_HOST" \
	STAGE17_A1_TASK_ID="$A1_TASK" \
	STAGE17_A1_APPROVAL_ID="$A1_APPROVAL" \
	STAGE17_A1_CAROL_USER="carol" \
	STAGE17_A1_CAROL_PASSWORD="$CAROL_PASSWORD" \
	STAGE17_A1_EVIDENCE_DIR="$S17_EVIDENCE" \
	node "$REPO_ROOT/quality/ui/stage8r_a1_browser.mjs" > "$S17_EVIDENCE/logs/browser-node-stdout.log" 2>&1 || A1_BROWSER_RC=$?
	kill "$A1_KEEPALIVE_PID" 2>/dev/null || true
	wait "$A1_KEEPALIVE_PID" 2>/dev/null || true
	if [[ "$A1_BROWSER_RC" != "0" ]]; then
		tail -30 "$S17_EVIDENCE/logs/browser-node-stdout.log" >&2 || true
		cp "$S17_EVIDENCE/live-browser.log" "$S17_EVIDENCE/logs/" 2>/dev/null || true
		fail "Stage 17A A1 live browser helper failed (see $S17_EVIDENCE)"
	fi
	pass "real Chrome (Playwright) login as carol -> A1 default view -> primary 'Approve correction' clicked -> real CORRECT decision"

	jar_request /tmp/cj-carol "https://$PUBLIC_HOST/api/v1/approvals/$A1_APPROVAL"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage17 A1 final approval detail expected 200"
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/approval-final-via-curl.json"
	json_check 'import json,sys
d=json.load(sys.stdin)
assert d["kind"]=="CORRECTION", d
assert d["state"]=="DECIDED" and d["decisionCount"]==1 and d["approvalsRemaining"]==0, d
assert any(x.get("actor")=="carol@smoke.test" and x.get("choice")=="CORRECT" for x in d.get("decisions",[])), d.get("decisions")
' "Stage 17A A1 CORRECTION approval DECIDED by carol@smoke.test with choice CORRECT"
	jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$A1_TASK"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage17 A1 final task detail expected 200"
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/task-correcting-after-browser.json"
	json_check 'import json,sys
d=json.load(sys.stdin)
assert d["phase"]=="CORRECTING", d
assert int(d["rev"])>int(sys.argv[1]), (d["rev"], sys.argv[1])
' "Stage 17A A1 task moved WAITING_DECISION -> CORRECTING; task rev advanced" "$A1_REV"
	jar_request /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$A1_TASK/events?limit=100"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage17 A1 events expected 200, got $RESPONSE_STATUS"
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/events-after-correct.json"
	json_check 'import json,sys
d=json.load(sys.stdin)
k=[e.get("kind") for e in d.get("items",[])]
# single-approver final A1: ApprovalDecided + TaskPhaseChanged + CommandQueued;
# ApprovalDecisionRecorded is the quorum-partial event and is not emitted here.
for need in ("ApprovalDecided","TaskPhaseChanged","CommandQueued"):
    assert need in k, (need, k)
' "Stage 17A A1 events include ApprovalDecided + TaskPhaseChanged + CommandQueued"
	internal_request -H "X-Node-Token: $N10_TOKEN" "http://coordinator:8080/v1/nodes/N10/commands?afterCursor=0&waitSeconds=0"
	[[ "$RESPONSE_STATUS" == "200" ]] || fail "stage17 A1 node command pull expected 200, got $RESPONSE_STATUS"
	printf '%s' "$RESPONSE_BODY" > "$S17_EVIDENCE/api/node-commands-after-correct.json"
	# Node command list items carry commandId/kind/status/runId/epoch/expectedPhase
	# (no taskId field): identify the CORRECT command by kind + runId + PENDING.
	json_check 'import json,sys
d=json.load(sys.stdin)
cmds=d.get("commands",[])
assert any(c.get("kind")=="CORRECT" and c.get("runId")==sys.argv[1] and c.get("status")=="PENDING" and c.get("expectedPhase")=="CORRECTING" for c in cmds), cmds
' "Stage 17A A1 CORRECT command queued for N10 (PENDING, runId/expectedPhase match)" "$A1_RUN"
	printf '%s\t%s\t%s\t%s\t%s\n' "$A1_TASK" "$A1_APPROVAL" "$A1_RUN" "$A1_EPOCH" "$A1_REV" > "$S17_EVIDENCE/logs/stage17a1-ids.tsv"
	pass "Stage 17A A1 verified via OIDC API: approval $A1_APPROVAL DECIDED(CORRECT, carol); task $A1_TASK CORRECTING; CORRECT command queued"
fi

# ---------------------------------------------------------------------------
# 11. Session sign-out
# ---------------------------------------------------------------------------

echo "==> 11. session sign-out"
signout=$(compose exec -T caddy curl -sk --resolve "$PUBLIC_HOST:443:127.0.0.1" \
	-b /tmp/cj-alice -c /tmp/cj-alice -o /dev/null -D - \
	"https://$PUBLIC_HOST/oauth2/sign_out?rd=/" | tr -d '\r') || fail "sign_out request failed"
signout_status=$(printf '%s\n' "$signout" | awk 'NR==1 {print $2}')
[[ "$signout_status" == "302" ]] || fail "sign_out expected 302, got $signout_status"
printf '%s\n' "$signout" | grep -qi '^set-cookie: __Host-sinan_sso=;' ||
	fail "sign_out did not clear the session cookie"
pass "oauth2-proxy sign_out redirects and clears __Host-sinan_sso"

jar_fetch_headers /tmp/cj-alice "https://$PUBLIC_HOST/identity"
[[ "$RESPONSE_STATUS" == "302" ]] ||
	fail "after sign_out, /identity should redirect to sign_in, got $RESPONSE_STATUS"
location=$(printf '%s\n' "$RESPONSE_HEADERS" | awk 'tolower($1)=="location:" {print $2}')
[[ "$location" == *"/oauth2/sign_in"* ]] ||
	fail "after sign_out, /identity redirect location unexpected: $location"
jar_fetch_headers /tmp/cj-alice "https://$PUBLIC_HOST/api/v1/tasks/$TASK_ALICE"
[[ "$RESPONSE_STATUS" == "302" ]] ||
	fail "after sign_out, API should redirect to sign_in, got $RESPONSE_STATUS"
pass "after sign_out, /identity and API require a fresh OIDC login (302 to sign_in)"

# ---------------------------------------------------------------------------
# 12. Log redaction
# ---------------------------------------------------------------------------

echo "==> 12. log redaction"
caddy_logs=$(compose logs caddy 2>&1 || true)
# Authorization code/state must not appear in logged request URIs (the OAuth
# /oauth2/start redirect Location response header legitimately contains the
# authorize URL with response_type=code and state; that is not a credential).
# Caddy deletes code/state/session_state/iss from callback URIs; any remaining
# query parameter on /oauth2/callback or a code/state query param is a leak.
uri_leak_pattern='"uri":"[^"]*[?&](code|state)=|"uri":"[^"]*/oauth2/callback\?'
if printf '%s' "$caddy_logs" | grep -Eq "oidc_test_user|__Host-sinan_sso|X-Authenticated-Projects|X-Authenticated-Subject|X-Authenticated-Roles|X-Auth-Request-Groups|X-Auth-Request-Roles|X-Node-Token|spoofed-node-token|spoofed-role-marker|spoofed-oidc-role|alice@smoke\.test|dave@smoke\.test|carol@smoke\.test|grace@smoke\.test|frank@smoke\.test|badrole@smoke\.test|role:P9:approver|role:bad role|$uri_leak_pattern"; then
	printf '%s\n' "$caddy_logs" | grep -E "oidc_test_user|__Host-sinan_sso|X-Authenticated-Projects|X-Authenticated-Subject|X-Authenticated-Roles|X-Auth-Request-Groups|X-Auth-Request-Roles|X-Node-Token|spoofed-node-token|spoofed-role-marker|spoofed-oidc-role|alice@smoke\.test|dave@smoke\.test|carol@smoke\.test|grace@smoke\.test|frank@smoke\.test|badrole@smoke\.test|role:P9:approver|role:bad role|$uri_leak_pattern" | head -3 >&2
	fail "sensitive values found in Caddy logs"
fi
proxy_logs=$(compose logs oauth2-proxy 2>&1 || true)
if printf '%s' "$proxy_logs" | grep -Eq 'code=|state='; then
	printf '%s\n' "$proxy_logs" | grep -E 'code=|state=' | head -3 >&2
	fail "OIDC authorization code/state found in oauth2-proxy logs"
fi
pass "Caddy logs contain no session cookies, OIDC users, identity/roles/group-role/node headers or code/state request URIs; oauth2-proxy callback logging excludes code/state"

if [[ "$IDP" == "keycloak" ]]; then
	service_logs=$( { compose logs caddy coordinator node-runner keycloak; } 2>&1 || true )
	keycloak_logs=$(compose logs keycloak 2>&1 || true)
else
	service_logs=$( { compose logs caddy coordinator node-runner oidc-idp; } 2>&1 || true )
	keycloak_logs=""
fi
for token_value in "$NODE_TOKEN" "$N10_TOKEN" "$N10_OLD_TOKEN"; do
	if printf '%s' "$service_logs" | grep -Fq "$token_value"; then
		fail "a node protocol token value appeared in service logs"
	fi
done
if [[ "$IDP" == "keycloak" ]]; then
	for secret_value in "$CLIENT_SECRET" "$ALICE_PASSWORD" "$BOB_PASSWORD" "$DAVE_PASSWORD" "$CAROL_PASSWORD" "$GRACE_PASSWORD" "$FRANK_PASSWORD" "$BADROLE_PASSWORD"; do
		[[ -n "$secret_value" ]] || continue
		if printf '%s' "$service_logs" | grep -Fq "$secret_value"; then
			fail "a Keycloak test credential (client secret or user password) appeared in service logs"
		fi
	done
	if printf '%s' "$keycloak_logs" | grep -Fq 'eyJ'; then
		fail "JWT/token material appeared in Keycloak logs"
	fi
	pass "Keycloak test passwords/client secret, JWT prefixes and per-node token values never appear in service logs"
else
	if printf '%s' "$service_logs" | grep -Fq "smoke-client-secret-not-real"; then
		fail "OIDC client secret appeared in service logs"
	fi
	pass "OIDC client secret and per-node token values never appear in service logs"
fi

echo ""
echo "live-OIDC smoke passed: $PASSED check(s), $SKIPPED skipped"
if [[ "$IDP" == "keycloak" ]]; then
	echo "  real external IdP: Keycloak (quay.io/keycloak/keycloak:26.0) at http://keycloak:8080/realms/sinan"
	echo "                     (test-only compose.keycloak-smoke.yaml + rendered realm; plain HTTP, never production)"
else
	echo "  test-only IdP: http://oidc-idp:8090 (compose.oidc-smoke.yaml; never production)"
fi
echo "  public URL used inside containers: $PUBLIC_URL (published on 127.0.0.1:$HTTPS_PORT for reference)"
echo "  compose project: $PROJECT"
