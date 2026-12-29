#!/usr/bin/env bash
# Local validation for the deploy/ stack. Never starts the production stack and
# never touches real volumes.
#
# Steps:
#   1. render the site configuration or an isolated test configuration and
#      assert the network/port/secret invariants
#   2. bash -n on every deploy shell script, compile every deploy Python file
#   3. run the deploy unit tests (backup/restore, preflight, bootstrap, assets)
#   4. generate ephemeral TLS/secrets fixtures and run preflight.py
#   5. if the Caddy and oauth2-proxy images are present locally, run
#      `caddy validate` and `oauth2-proxy --config-test` through compose
#   6. optionally build the coordinator/web images (--build) and/or the
#      node-runner image (--build-node; needs npm network access)
#
# Usage:
#   deploy/scripts/validate.sh [--build] [--build-node] [--env-file FILE]
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
REPO_ROOT="$(cd "$DEPLOY_DIR/.." && pwd -P)"
ENV_FILE=""
BUILD=0
BUILD_NODE=0
PASSED=0
SKIPPED=0
TMP_DIR="$DEPLOY_DIR/.smoke/validate"
DOCKER_BIN="${AC_DOCKER_BIN:-docker}"
# Fixed dedicated compose project for validation one-offs (`compose run` creates
# the project network/volumes). Cleanup removes only this project's resources.
VALIDATE_PROJECT="sinan-validate"

usage() {
	sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

pass() { PASSED=$((PASSED + 1)); printf '  [PASS] %s\n' "$*"; }
skip() { SKIPPED=$((SKIPPED + 1)); printf '  [SKIP] %s\n' "$*"; }
fail() { printf '  [FAIL] %s\n' "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
	case "$1" in
		--build) BUILD=1; shift ;;
		--build-node) BUILD_NODE=1; shift ;;
		--env-file)
			[[ $# -ge 2 ]] || { echo "error: --env-file requires a value" >&2; exit 2; }
			ENV_FILE="$2"; shift 2 ;;
		-h|--help) usage; exit 0 ;;
		*) echo "error: unknown argument: $1" >&2; exit 2 ;;
	esac
done

cleanup() {
	set +e
	if [[ -n "$VALIDATE_PROJECT" ]]; then
		"$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "${CONFIG_ENV:-$DEPLOY_DIR/.env.example}" \
			-f "$DEPLOY_DIR/compose.yaml" down --volumes --remove-orphans >/dev/null 2>&1 || true
	fi
	if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
		rm -rf "$TMP_DIR"
	fi
}
trap cleanup EXIT

for tool in python3 bash "$DOCKER_BIN"; do
	command -v "$tool" >/dev/null 2>&1 || fail "required tool not found: $tool"
done

echo "==> 1. compose config"
# Reuse a single, explicit test project for local rendering and preflight.
# A supplied site file is always rendered on its own.
mkdir -p "$TMP_DIR"
PYTHONPATH="$DEPLOY_DIR/scripts" python3 - "$DEPLOY_DIR/.env.example" \
    "$REPO_ROOT/examples/demo/compose.env" "$TMP_DIR/validate.env" <<'PYTHON'
import sys
from pathlib import Path

from preflight import parse_env_file

template, demo, output = map(Path, sys.argv[1:])
work = output.parent
overrides = {
    **parse_env_file(demo),
    "AC_NODE_HARNESS": "codex",
    "AC_PUBLIC_HOST": "sinan.validate.test",
    "AC_PUBLIC_URL": "https://sinan.validate.test",
    "AC_OIDC_ISSUER_URL": "https://idp.validate.test/realms/pilot",
    "AC_OIDC_CLIENT_ID": "sinan-validate",
    "AC_OIDC_EMAIL_DOMAINS": "validate.test",
    "AC_TLS_CERT_DIR": str(work / "tls"),
    "AC_SECRETS_DIR": str(work / "secrets"),
    "AC_NODE_ENV_FILE": str(work / "secrets" / "node.env"),
    "AC_OAUTH2_PROXY_ENV_FILE": str(work / "secrets" / "oauth2-proxy.env"),
}
lines = []
for line in template.read_text(encoding="utf-8").splitlines():
    key = line.partition("=")[0].strip()
    lines.append(f"{key}={overrides[key]}" if key in overrides else line)
output.write_text("\n".join(lines) + "\n", encoding="utf-8")
PYTHON
if [[ -n "$ENV_FILE" ]]; then
	CONFIG_ENV="$ENV_FILE"
elif [[ -f "$DEPLOY_DIR/.env" ]]; then
	CONFIG_ENV="$DEPLOY_DIR/.env"
else
	CONFIG_ENV="$TMP_DIR/validate.env"
fi
if ! "$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "$CONFIG_ENV" -f "$DEPLOY_DIR/compose.yaml" config --quiet; then
	fail "docker compose config rejected $CONFIG_ENV"
fi
pass "docker compose config accepted deploy/compose.yaml with $(basename "$CONFIG_ENV")"

if "$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "$CONFIG_ENV" \
	-f "$DEPLOY_DIR/compose.yaml" --profile notify config --quiet; then
	pass "docker compose config accepted the optional notify profile (notifier service; excluded from default config)"
else
	fail "docker compose config rejected --profile notify"
fi

if AC_SMOKE_AUTH_STUB="$DEPLOY_DIR/tests/smoke/auth_stub.py" \
	"$DOCKER_BIN" compose --env-file "$CONFIG_ENV" -f "$DEPLOY_DIR/compose.yaml" \
	-f "$DEPLOY_DIR/tests/smoke/compose.smoke.yaml" config --quiet; then
	pass "docker compose config accepted the auth-stub smoke override"
else
	fail "docker compose config rejected tests/smoke/compose.smoke.yaml"
fi
if AC_SMOKE_OIDC_STUB="$DEPLOY_DIR/tests/smoke/oidc_stub.py" \
	AC_SMOKE_OIDC_KEY="$DEPLOY_DIR/.smoke/validate/oidc-key.pem" \
	"$DOCKER_BIN" compose --env-file "$CONFIG_ENV" -f "$DEPLOY_DIR/compose.yaml" \
	-f "$DEPLOY_DIR/tests/smoke/compose.oidc-smoke.yaml" config --quiet; then
	pass "docker compose config accepted the live-OIDC smoke override (test-only IdP)"
else
	fail "docker compose config rejected tests/smoke/compose.oidc-smoke.yaml"
fi
if AC_KEYCLOAK_IMAGE="${AC_KEYCLOAK_IMAGE:-quay.io/keycloak/keycloak:26.0}" \
	AC_KEYCLOAK_IMPORT_DIR="$DEPLOY_DIR/tests/smoke" \
	"$DOCKER_BIN" compose --env-file "$CONFIG_ENV" -f "$DEPLOY_DIR/compose.yaml" \
	-f "$DEPLOY_DIR/tests/smoke/compose.keycloak-smoke.yaml" config --quiet; then
	pass "docker compose config accepted the real Keycloak external-IdP smoke override (test-only; quay.io image)"
else
	fail "docker compose config rejected tests/smoke/compose.keycloak-smoke.yaml"
fi
printf '%s' '{"auth_mode":"chatgpt","tokens":{}}' > "$TMP_DIR/codex-auth.json"
if AC_SMOKE_AUTH_STUB="$DEPLOY_DIR/tests/smoke/auth_stub.py" \
	AC_REAL_MODEL_CODEX_AUTH_FILE="$TMP_DIR/codex-auth.json" \
	AC_REAL_MODEL_ENTRYPOINT_HOST_PATH="$DEPLOY_DIR/tests/smoke/real_model_entrypoint.sh" \
	"$DOCKER_BIN" compose --env-file "$CONFIG_ENV" -f "$DEPLOY_DIR/compose.yaml" \
	-f "$DEPLOY_DIR/tests/smoke/compose.smoke.yaml" \
	-f "$DEPLOY_DIR/tests/smoke/compose.real-model.yaml" config --quiet; then
	pass "docker compose config accepted the opt-in real-model smoke override (test-only auth secret)"
else
	fail "docker compose config rejected tests/smoke/compose.real-model.yaml"
fi
printf '%s' 'ANTHROPIC_AUTH_TOKEN=validate-dummy-token' > "$TMP_DIR/claude-auth.env"
if AC_SMOKE_AUTH_STUB="$DEPLOY_DIR/tests/smoke/auth_stub.py" \
	AC_REAL_MODEL_CLAUDE_AUTH_FILE="$TMP_DIR/claude-auth.env" \
	AC_REAL_MODEL_ENTRYPOINT_HOST_PATH="$DEPLOY_DIR/tests/smoke/real_model_entrypoint.sh" \
	"$DOCKER_BIN" compose --env-file "$CONFIG_ENV" -f "$DEPLOY_DIR/compose.yaml" \
	-f "$DEPLOY_DIR/tests/smoke/compose.smoke.yaml" \
	-f "$DEPLOY_DIR/tests/smoke/compose.real-model-claude.yaml" config --quiet; then
	pass "docker compose config accepted the opt-in Claude real-model smoke override (test-only auth env, production posture)"
else
	fail "docker compose config rejected tests/smoke/compose.real-model-claude.yaml"
fi
if AC_SMOKE_AUTH_STUB="$DEPLOY_DIR/tests/smoke/auth_stub.py" \
	"$DOCKER_BIN" compose --env-file "$CONFIG_ENV" -f "$DEPLOY_DIR/compose.yaml" \
	-f "$DEPLOY_DIR/tests/smoke/compose.smoke.yaml" \
	-f "$DEPLOY_DIR/compose.host-node.yaml" config --quiet; then
	pass "docker compose config accepted the supported host-node gateway profile (loopback gateway; no coordinator port)"
else
	fail "docker compose config rejected compose.host-node.yaml"
fi
if "$DOCKER_BIN" compose --env-file "$CONFIG_ENV" -f "$DEPLOY_DIR/compose.yaml" \
	-f "$DEPLOY_DIR/compose.shared-node-token.yaml" config --quiet; then
	pass "docker compose config accepted the legacy shared node-token override (migration/rollback)"
else
	fail "docker compose config rejected compose.shared-node-token.yaml"
fi

CONFIG_JSON=$("$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "$CONFIG_ENV" -f "$DEPLOY_DIR/compose.yaml" config --format json)
printf '%s' "$CONFIG_JSON" | python3 -c '
import json, sys

config = json.load(sys.stdin)
services = config["services"]
assert "notifier" not in services, sorted(services)
published = {name: svc.get("ports") for name, svc in services.items() if svc.get("ports")}
assert set(published) == {"caddy"}, published
assert config["networks"]["backend"]["internal"] is True, config["networks"]["backend"]
assert "node-egress" in config["networks"], config["networks"]
assert services["coordinator"]["environment"]["AC_IDENTITY_MODE"] == "trusted-header"
assert services["web"]["environment"]["AC_WEB_IDENTITY_MODE"] == "trusted-header"
node = services["node-runner"]
assert node["environment"]["AC_NODE_ASSERTION_PACKS"].strip()
mounts = {m["target"]: m for m in node["volumes"]}
for target in ("/srv/source/repo", "/srv/source/assertions"):
    mount = mounts[target]
    assert mount["type"] == "bind" and mount["read_only"] is True, target
    assert not mount.get("bind", {}).get("create_host_path"), target
assert services["coordinator"]["read_only"] is True
assert services["web"]["read_only"] is True
assert services["oauth2-proxy"]["read_only"] is True
assert all(svc.get("restart") == "unless-stopped" for svc in services.values())
assert all("healthcheck" in svc for svc in services.values())
assert set(config["volumes"]) == {"coordinator_data", "node_data", "node_workspaces"}
assert set(config["secrets"]) == {"oauth2_client_secret", "oauth2_cookie_secret", "node_token", "node_tokens"}
assert [s["source"] for s in services["coordinator"]["secrets"]] == ["node_tokens"], services["coordinator"]["secrets"]
assert [s["source"] for s in services["node-runner"]["secrets"]] == ["node_token"], services["node-runner"]["secrets"]
assert services["coordinator"]["environment"]["AC_NODE_AUTH_MODE"] == "per-node"
assert "node_tokens" not in [s["source"] for s in services["node-runner"].get("secrets", [])]
assert "node_token" not in [s["source"] for s in services["coordinator"].get("secrets", [])]
assert "node_token" not in [s["source"] for s in services["web"].get("secrets", [])]
assert "node_token" not in [s["source"] for s in services["caddy"].get("secrets", [])]
assert "node_tokens" not in [s["source"] for s in services["web"].get("secrets", [])]
assert "node_tokens" not in [s["source"] for s in services["caddy"].get("secrets", [])]
print("compose invariants: only caddy publishes ports; backend is internal; 3 app volumes; 4 secrets; node_tokens only on coordinator; node_token only on node-runner")
'
pass "compose invariants: only caddy publishes ports, backend network is internal, healthchecks/restart/read_only set"

NOTIFIER_JSON=$("$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "$CONFIG_ENV" \
	-f "$DEPLOY_DIR/compose.yaml" --profile notify config --format json)
printf '%s' "$NOTIFIER_JSON" | python3 -c '
import json, sys

config = json.load(sys.stdin)
services = config["services"]
notifier = services["notifier"]
coordinator = services["coordinator"]
assert notifier.get("profiles") == ["notify"], notifier.get("profiles")
assert notifier.get("image") == coordinator.get("image"), (
    notifier.get("image"), coordinator.get("image")
)
assert notifier.get("command") == [
    "python", "-m", "services.coordinator.notifier", "--loop"
], notifier.get("command")
assert not notifier.get("ports"), notifier.get("ports")
assert not notifier.get("expose"), notifier.get("expose")
assert sorted(notifier.get("networks", {})) == ["backend", "notify-egress"], notifier.get("networks")
assert "notify-egress" in config["networks"], config["networks"]
assert config["networks"]["notify-egress"].get("internal") is not True, config["networks"]["notify-egress"]
egress_users = [
    name for name, svc in services.items()
    if "notify-egress" in svc.get("networks", {})
]
assert egress_users == ["notifier"], egress_users
assert notifier.get("read_only") is True, notifier.get("read_only")
assert "ALL" in notifier.get("cap_drop", []), notifier.get("cap_drop")
assert "no-new-privileges:true" in notifier.get("security_opt", []), notifier.get("security_opt")
assert notifier.get("restart") == "unless-stopped", notifier.get("restart")
assert notifier.get("logging"), notifier.get("logging")
assert notifier.get("depends_on", {}).get("coordinator", {}).get("condition") == "service_healthy", notifier.get("depends_on")
assert not notifier.get("secrets"), notifier.get("secrets")
volumes = {v["source"]: v for v in notifier.get("volumes", [])}
assert "coordinator_data" in volumes, volumes
assert volumes["coordinator_data"]["target"] == "/var/lib/agentconsistency/coordinator", volumes
assert volumes["coordinator_data"].get("read_only") is not True, volumes
coordinator_volumes = {v["source"]: v for v in coordinator.get("volumes", [])}
assert coordinator_volumes["coordinator_data"]["target"] == volumes["coordinator_data"]["target"]
env = notifier["environment"]
for key in (
    "AC_NOTIFY_DB",
    "AC_COORDINATOR_DB",
    "AC_NOTIFY_WEBHOOK_URL",
    "AC_NOTIFY_SECRET",
    "AC_NOTIFY_FORMAT",
    "AC_NOTIFY_EVENTS",
    "AC_NOTIFY_PUBLIC_URL",
    "AC_NOTIFY_TIMEOUT_SECONDS",
    "AC_NOTIFY_MAX_ATTEMPTS",
    "AC_NOTIFY_BACKOFF_SECONDS",
    "AC_NOTIFY_POLL_SECONDS",
    "AC_NOTIFY_BACKFILL",
):
    assert isinstance(env.get(key), str), f"notifier env {key} missing"
db_path = "/var/lib/agentconsistency/coordinator/coordinator.sqlite3"
assert env["AC_COORDINATOR_DB"] == db_path, "notifier AC_COORDINATOR_DB must match coordinator DB path"
assert env["AC_NOTIFY_DB"] == db_path, "notifier AC_NOTIFY_DB must use the shared coordinator_data DB path"
# Never print webhook URL / HMAC secret / public URL values in assertion text.
assert env["AC_NOTIFY_WEBHOOK_URL"] == "" or env["AC_NOTIFY_WEBHOOK_URL"].startswith(("http://", "https://")), "AC_NOTIFY_WEBHOOK_URL must be empty or http(s)"
assert env["AC_NOTIFY_PUBLIC_URL"] == "" or env["AC_NOTIFY_PUBLIC_URL"].startswith(("http://", "https://")), "AC_NOTIFY_PUBLIC_URL must be empty or http(s)"
assert env["AC_NOTIFY_FORMAT"] in {"generic", "slack", "teams", "feishu", "dingtalk"}, "AC_NOTIFY_FORMAT invalid"
events = {part.strip() for part in env["AC_NOTIFY_EVENTS"].split(",") if part.strip()}
assert events and events <= {"ApprovalOpened", "ApprovalDecided", "ApprovalSuperseded"}, "AC_NOTIFY_EVENTS invalid"
assert float(env["AC_NOTIFY_TIMEOUT_SECONDS"]) > 0, "AC_NOTIFY_TIMEOUT_SECONDS must be > 0"
assert 1 <= int(env["AC_NOTIFY_MAX_ATTEMPTS"]) <= 1000, "AC_NOTIFY_MAX_ATTEMPTS invalid"
assert float(env["AC_NOTIFY_BACKOFF_SECONDS"]) >= 0, "AC_NOTIFY_BACKOFF_SECONDS invalid"
assert float(env["AC_NOTIFY_POLL_SECONDS"]) > 0, "AC_NOTIFY_POLL_SECONDS invalid"
assert env["AC_NOTIFY_BACKFILL"].strip().lower() in {"0", "1", "true", "false", "yes", "no", "on", "off", ""}, "AC_NOTIFY_BACKFILL invalid"
for forbidden in ("AC_NODE_TOKEN", "AC_NODE_TOKENS"):
    assert forbidden not in env, forbidden
healthcheck = notifier.get("healthcheck") or {}
test = healthcheck.get("test") or []
assert test[:3] == ["CMD", "python", "-m"] or test[:2] == ["CMD", "python"], test
assert "--status" in test, test
print("notifier profile invariants: backend + notify-egress only, no ports, shared read/write coordinator_data, coordinator image, webhook/secret env wired, --status healthcheck, no node secrets")
'
pass "notifier profile invariants: backend + notify-egress only, no ports, shared coordinator_data DB, coordinator image, webhook/secret env wired, --status healthcheck"

HOST_NODE_JSON=$("$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "$CONFIG_ENV" \
	-f "$DEPLOY_DIR/compose.yaml" -f "$DEPLOY_DIR/compose.host-node.yaml" config --format json)
printf '%s' "$HOST_NODE_JSON" | python3 -c '
import json, sys

config = json.load(sys.stdin)
services = config["services"]
published = {name: svc.get("ports") for name, svc in services.items() if svc.get("ports")}
assert set(published) == {"caddy", "host-node-gateway"}, published
gateway_ports = published["host-node-gateway"]
assert len(gateway_ports) == 1, gateway_ports
assert gateway_ports[0]["host_ip"] == "127.0.0.1", gateway_ports
assert str(gateway_ports[0]["target"]) == "8080", gateway_ports
assert not services["coordinator"].get("ports"), services["coordinator"].get("ports")
assert sorted(services["coordinator"].get("networks", {})) == ["backend"], services["coordinator"].get("networks")
gateway = services["host-node-gateway"]
assert sorted(gateway.get("networks", {})) == ["backend", "edge"], gateway.get("networks")
assert not gateway.get("secrets"), gateway.get("secrets")
assert gateway.get("read_only") is True, gateway.get("read_only")
assert gateway.get("user") == "65534:65534", gateway.get("user")
assert "ALL" in gateway.get("cap_drop", []), gateway.get("cap_drop")
assert "no-new-privileges:true" in gateway.get("security_opt", []), gateway.get("security_opt")
assert services["coordinator"]["environment"]["AC_IDENTITY_MODE"] == "trusted-header"
print("host-node profile invariants: coordinator unpublished on backend only; only host-node-gateway publishes loopback; gateway hardened")
'
pass "host-node gateway invariants: coordinator unpublished/backend-only, gateway loopback-only + non-root/read-only/no caps/no secrets"

echo "==> 2. shell and Python syntax"
for script in \
	"$DEPLOY_DIR/scripts/validate.sh" \
	"$DEPLOY_DIR/scripts/bootstrap-device.sh" \
	"$DEPLOY_DIR/node/entrypoint.sh" \
	"$DEPLOY_DIR/tests/smoke/run_smoke.sh" \
	"$DEPLOY_DIR/tests/smoke/run_oidc_smoke.sh" \
	"$DEPLOY_DIR/tests/smoke/run_real_model_smoke.sh" \
	"$DEPLOY_DIR/tests/smoke/run_host_node_codex_smoke.sh" \
	"$DEPLOY_DIR/tests/smoke/real_model_entrypoint.sh"; do
	bash -n "$script" || fail "bash -n failed: $script"
done
pass "bash -n passed for 8 deploy shell scripts"

python3 - "$DEPLOY_DIR" <<'PY'
import sys
from pathlib import Path

root = Path(sys.argv[1])
count = 0
for path in sorted(root.rglob("*.py")):
    if any(part in {".smoke", "backups", "certs"} for part in path.parts):
        continue
    compile(path.read_text(encoding="utf-8"), str(path), "exec")
    count += 1
print(f"compiled {count} Python files")
PY
pass "all deploy Python files compile"

echo "==> 3. deploy unit tests"
if ! python3 -m unittest discover -s "$DEPLOY_DIR/tests" -p 'test_*.py' -v; then
	fail "deploy unit tests failed"
fi
pass "deploy unit tests passed"

echo "==> 4. preflight with ephemeral TLS/secrets fixtures"
mkdir -p "$TMP_DIR/tls" "$TMP_DIR/secrets"
chmod 700 "$TMP_DIR/secrets"
if command -v openssl >/dev/null 2>&1; then
	openssl req -x509 -newkey rsa:2048 -nodes \
		-keyout "$TMP_DIR/tls/privkey.pem" -out "$TMP_DIR/tls/fullchain.pem" \
		-days 2 -subj "/CN=sinan.validate.test" \
		-addext "subjectAltName=DNS:sinan.validate.test" >/dev/null 2>&1
	chmod 600 "$TMP_DIR/tls/privkey.pem"
	printf '%s' 'validate-client-secret-not-real' > "$TMP_DIR/secrets/oauth2-client-secret"
	openssl rand 32 > "$TMP_DIR/secrets/oauth2-cookie-secret"
	openssl rand -hex 32 > "$TMP_DIR/secrets/node-token"
	NODE_TOKEN="$(cat "$TMP_DIR/secrets/node-token")"
	python3 - "$TMP_DIR/secrets/node-tokens" "$NODE_TOKEN" "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" <<'PY'
import json
import sys

path, n3_token, n10_old, n10_token = sys.argv[1:5]
with open(path, "w", encoding="utf-8") as handle:
    json.dump({"N3": n3_token, "N10": [n10_old, n10_token]}, handle)
    handle.write("\n")
PY
	chmod 600 "$TMP_DIR/secrets/"*
fi
python3 "$DEPLOY_DIR/scripts/preflight.py" --env-file "$TMP_DIR/validate.env" \
	>"$TMP_DIR/preflight.log" 2>&1 || { cat "$TMP_DIR/preflight.log"; fail "preflight failed"; }
grep -q "preflight passed" "$TMP_DIR/preflight.log" || { cat "$TMP_DIR/preflight.log"; fail "preflight did not pass"; }
pass "preflight.py passed with ephemeral certs/secrets and compose config"
python3 "$DEPLOY_DIR/scripts/preflight.py" --host-node --env-file "$TMP_DIR/validate.env" \
	>"$TMP_DIR/preflight-host-node.log" 2>&1 || { cat "$TMP_DIR/preflight-host-node.log"; fail "preflight --host-node failed"; }
grep -q "preflight passed" "$TMP_DIR/preflight-host-node.log" || { cat "$TMP_DIR/preflight-host-node.log"; fail "preflight --host-node did not pass"; }
pass "preflight.py --host-node passed (gateway port/Caddyfile/override + host-node compose config)"

echo "==> 5. image-level config validation (Caddy / oauth2-proxy)"
CADDY_IMAGE=$(grep '^AC_CADDY_IMAGE=' "$TMP_DIR/validate.env" | cut -d= -f2-)
OAUTH2_IMAGE=$(grep '^AC_OAUTH2_PROXY_IMAGE=' "$TMP_DIR/validate.env" | cut -d= -f2-)
if "$DOCKER_BIN" image inspect "$CADDY_IMAGE" >/dev/null 2>&1; then
	if "$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "$TMP_DIR/validate.env" -f "$DEPLOY_DIR/compose.yaml" \
		run --rm --no-deps -T --entrypoint caddy caddy \
		validate --config /etc/caddy/Caddyfile --adapter caddyfile \
		>"$TMP_DIR/caddy-validate.log" 2>&1 && grep -q "Valid configuration" "$TMP_DIR/caddy-validate.log"; then
		pass "caddy validate accepted deploy/caddy/Caddyfile ($CADDY_IMAGE)"
	else
		tail -20 "$TMP_DIR/caddy-validate.log" >&2
		fail "caddy validate failed"
	fi
else
	skip "caddy validate (image $CADDY_IMAGE not present locally)"
fi
if "$DOCKER_BIN" image inspect "$CADDY_IMAGE" >/dev/null 2>&1; then
	if "$DOCKER_BIN" run --rm --entrypoint caddy \
		-v "$DEPLOY_DIR/caddy/host-node-gateway.Caddyfile:/etc/caddy/host-node-gateway.Caddyfile:ro" \
		"$CADDY_IMAGE" validate --config /etc/caddy/host-node-gateway.Caddyfile --adapter caddyfile \
		>"$TMP_DIR/gateway-caddy-validate.log" 2>&1 &&
		grep -q "Valid configuration" "$TMP_DIR/gateway-caddy-validate.log"; then
		pass "caddy validate accepted deploy/caddy/host-node-gateway.Caddyfile ($CADDY_IMAGE)"
	else
		tail -20 "$TMP_DIR/gateway-caddy-validate.log" >&2
		fail "host-node gateway caddy validate failed"
	fi
else
	skip "host-node gateway caddy validate (image $CADDY_IMAGE not present locally)"
fi
if "$DOCKER_BIN" image inspect "$OAUTH2_IMAGE" >/dev/null 2>&1; then
	if "$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "$TMP_DIR/validate.env" -f "$DEPLOY_DIR/compose.yaml" \
		run --rm --no-deps -T --entrypoint /bin/oauth2-proxy oauth2-proxy --config-test \
		>"$TMP_DIR/oauth2-config-test.log" 2>&1 && grep -q "configuration is valid" "$TMP_DIR/oauth2-config-test.log"; then
		pass "oauth2-proxy --config-test accepted the compose service configuration ($OAUTH2_IMAGE)"
	else
		tail -20 "$TMP_DIR/oauth2-config-test.log" >&2
		fail "oauth2-proxy config test failed"
	fi
else
	skip "oauth2-proxy --config-test (image $OAUTH2_IMAGE not present locally)"
fi

echo "==> 6. optional image builds"
if [[ "$BUILD" == "1" ]]; then
	if "$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "$TMP_DIR/validate.env" -f "$DEPLOY_DIR/compose.yaml" \
		build coordinator web >"$TMP_DIR/build.log" 2>&1; then
		pass "built coordinator and web images"
	else
		tail -30 "$TMP_DIR/build.log" >&2
		fail "compose build coordinator web failed"
	fi
else
	skip "image builds (pass --build to build coordinator/web, --build-node for node-runner)"
fi
if [[ "$BUILD_NODE" == "1" ]]; then
	if "$DOCKER_BIN" compose -p "$VALIDATE_PROJECT" --env-file "$TMP_DIR/validate.env" -f "$DEPLOY_DIR/compose.yaml" \
		build node-runner >"$TMP_DIR/build-node.log" 2>&1; then
		pass "built node-runner image (Codex/Claude CLIs installed)"
	else
		tail -30 "$TMP_DIR/build-node.log" >&2
		fail "compose build node-runner failed"
	fi
fi

echo ""
echo "validation passed: $PASSED check(s), $SKIPPED skipped"
echo "note: this script never starts the production stack. For an isolated end-to-end smoke run:"
echo "  deploy/tests/smoke/run_smoke.sh --with-node"
