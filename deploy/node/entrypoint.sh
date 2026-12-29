#!/usr/bin/env bash
# Node runner container entrypoint.
#
# Validates the mounted source repository, assertion packs and harness CLI,
# then execs `python3 -m node.runner` as PID 1 (or the child of docker-init when
# compose `init: true` is set). Extra arguments (for example `--once`) are
# appended to the runner command, so:
#
#   docker compose run --rm --no-deps node-runner --once
#
# performs one heartbeat/command pull without starting a long-lived loop.
#
# Credentials are never printed or passed on the command line. API keys may be
# supplied through deploy/secrets/node.env (compose env_file) or the CLI login
# files persisted in the node_data volume under $HOME. The node's own protocol
# token is read from the Docker secret mounted at /run/secrets/node_token into
# AC_NODE_TOKEN and exported to the runner environment only (never argv); the
# coordinator binds it to AC_NODE_ID through its per-node token map (legacy
# shared mode uses the same secret on both sides).
set -euo pipefail
umask 077
cd /app

: "${AC_COORDINATOR_URL:=http://coordinator:8080}"
: "${AC_NODE_ID:=N3}"
: "${AC_NODE_PROJECT_ID:=P9}"
: "${AC_NODE_CAPABILITY_REF:=K1}"
: "${AC_NODE_SOURCE_DIR:=/srv/source/repo}"
: "${AC_NODE_WORKSPACE_ROOT:=/var/lib/agentconsistency/workspaces}"
: "${AC_NODE_STORE:=/var/lib/agentconsistency/node/node.sqlite3}"
: "${AC_NODE_CODEX_SANDBOX:=workspace-write}"
: "${AC_NODE_CODEX_APPROVAL_POLICY:=never}"
: "${AC_NODE_CLAUDE_PERMISSION_MODE:=acceptEdits}"
: "${AC_NODE_MODEL:=}"
: "${AC_NODE_POLL_SECONDS:=2}"
: "${AC_NODE_HEARTBEAT_SECONDS:=15}"
: "${AC_NODE_TURN_TIMEOUT:=300}"
: "${AC_NODE_APPROVAL_TTL_SECONDS:=900}"

log() {
	printf '%s node-entrypoint: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2
}

die() {
	log "ERROR: $*"
	exit 1
}

# Harness is an explicit operator choice: never default to codex. Validate it
# before any CLI/credential checks so a missing value fails closed clearly.
[[ -n "${AC_NODE_HARNESS:-}" ]] || die "AC_NODE_HARNESS is required (set it explicitly to codex or claude; there is no default)"
[[ -n "${AC_NODE_ASSERTION_PACKS:-}" ]] || die "AC_NODE_ASSERTION_PACKS is required (set at least one container path under /srv/source/assertions/)"

[[ -d "$AC_NODE_SOURCE_DIR" ]] || die "source directory not found: $AC_NODE_SOURCE_DIR (check AC_NODE_SOURCE_HOST_PATH)"
[[ -r "$AC_NODE_SOURCE_DIR" ]] || die "source directory is not readable: $AC_NODE_SOURCE_DIR"

# Split AC_NODE_ASSERTION_PACKS on whitespace and/or commas.
packs_raw="${AC_NODE_ASSERTION_PACKS//,/ }"
read -r -a packs <<< "$packs_raw"
[[ "${#packs[@]}" -gt 0 ]] || die "AC_NODE_ASSERTION_PACKS must list at least one assertion pack"
for pack in "${packs[@]}"; do
	[[ -f "$pack" ]] || die "assertion pack not found: $pack (check AC_NODE_ASSERTIONS_HOST_PATH / AC_NODE_ASSERTION_PACKS)"
	[[ -r "$pack" ]] || die "assertion pack is not readable: $pack"
done

# Persistent state directories must exist and be writable before we start.
for dir in "$(dirname "$AC_NODE_STORE")" "$AC_NODE_WORKSPACE_ROOT" "${HOME:-/var/lib/agentconsistency/node/home}"; do
	mkdir -p "$dir" 2>/dev/null || die "cannot create state directory: $dir"
	[[ -w "$dir" ]] || die "state directory is not writable: $dir"
done

# ---------------------------------------------------------------------------
# Node protocol token: per-node mode, this is the node's OWN token for
# AC_NODE_ID (the coordinator holds the nodeId -> token map). Legacy shared
# mode reuses the same token on both sides. Export AC_NODE_TOKEN (read by
# node.runner / CoordinatorHttpClient); never put the value in argv or logs.
# ---------------------------------------------------------------------------
trim_token() {
	local value="$1"
	value="${value#"${value%%[![:space:]]*}"}"
	value="${value%"${value##*[![:space:]]}"}"
	printf '%s' "$value"
}

AC_NODE_TOKEN_FILE="${AC_NODE_TOKEN_FILE:-/run/secrets/node_token}"
node_token_source="none"
if [[ -n "${AC_NODE_TOKEN:-}" ]]; then
	AC_NODE_TOKEN="$(trim_token "$AC_NODE_TOKEN")"
	if [[ -n "$AC_NODE_TOKEN" ]]; then
		node_token_source="environment"
	fi
fi
if [[ -z "${AC_NODE_TOKEN:-}" && -e "$AC_NODE_TOKEN_FILE" ]]; then
	[[ -r "$AC_NODE_TOKEN_FILE" ]] || die "node protocol token secret is not readable: $AC_NODE_TOKEN_FILE"
	AC_NODE_TOKEN="$(trim_token "$(<"$AC_NODE_TOKEN_FILE")")"
	[[ -n "$AC_NODE_TOKEN" ]] || die "node protocol token secret is empty: $AC_NODE_TOKEN_FILE"
	node_token_source="Docker secret"
fi
if [[ -n "${AC_NODE_TOKEN:-}" ]]; then
	if [[ "$AC_NODE_TOKEN" == *$'\n'* || "$AC_NODE_TOKEN" == *$'\r'* ]]; then
		die "node protocol token must be a single line without CR/LF"
	fi
	if [[ "$AC_NODE_TOKEN" == *","* ]]; then
		die "node protocol token must be a single token (comma lists are coordinator-only rotation config)"
	fi
	export AC_NODE_TOKEN
	log "node protocol token: configured (source: ${node_token_source}; value not printed)"
else
	log "warning: no node protocol token configured (missing ${AC_NODE_TOKEN_FILE}); a coordinator with per-node or shared token auth will reject node protocol calls"
fi

case "$AC_NODE_HARNESS" in
	codex)
		command -v codex >/dev/null 2>&1 || die "codex CLI is not installed in this image; rebuild deploy/node/Dockerfile or set AC_NODE_HARNESS"
		if [[ -z "${OPENAI_API_KEY:-}" && ! -s "${HOME:-}/.codex/auth.json" ]]; then
			log "warning: no OPENAI_API_KEY and no \$HOME/.codex/auth.json; Codex turns will fail until credentials are configured"
		fi
		;;
	claude)
		command -v claude >/dev/null 2>&1 || die "claude CLI is not installed in this image; rebuild deploy/node/Dockerfile or set AC_NODE_HARNESS"
		if [[ -z "${ANTHROPIC_API_KEY:-}" && -z "${ANTHROPIC_AUTH_TOKEN:-}" && ! -s "${HOME:-}/.claude/.credentials.json" && -z "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]]; then
			log "warning: no ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, CLAUDE_CODE_OAUTH_TOKEN or \$HOME/.claude/.credentials.json; Claude turns will fail until credentials are configured"
		fi
		;;
	*)
		die "unsupported AC_NODE_HARNESS: $AC_NODE_HARNESS (expected codex or claude)"
		;;
esac

runner_args=(
	-m node.runner
	--coordinator "$AC_COORDINATOR_URL"
	--node-id "$AC_NODE_ID"
	--project-id "$AC_NODE_PROJECT_ID"
	--capability-ref "$AC_NODE_CAPABILITY_REF"
	--source "$AC_NODE_SOURCE_DIR"
	--workspace-root "$AC_NODE_WORKSPACE_ROOT"
	--store "$AC_NODE_STORE"
	--harness "$AC_NODE_HARNESS"
	--poll-seconds "$AC_NODE_POLL_SECONDS"
	--heartbeat-seconds "$AC_NODE_HEARTBEAT_SECONDS"
	--turn-timeout "$AC_NODE_TURN_TIMEOUT"
	--approval-ttl-seconds "$AC_NODE_APPROVAL_TTL_SECONDS"
)
for pack in "${packs[@]}"; do
	runner_args+=(--assertion-pack "$pack")
done
if [[ -n "$AC_NODE_MODEL" ]]; then
	runner_args+=(--model "$AC_NODE_MODEL")
fi
case "$AC_NODE_HARNESS" in
	codex)
		runner_args+=(
			--codex-sandbox "$AC_NODE_CODEX_SANDBOX"
			--codex-approval-policy "$AC_NODE_CODEX_APPROVAL_POLICY"
		)
		;;
	claude)
		runner_args+=(--claude-permission-mode "$AC_NODE_CLAUDE_PERMISSION_MODE")
		;;
esac

log "starting node ${AC_NODE_ID} in project ${AC_NODE_PROJECT_ID} (harness ${AC_NODE_HARNESS}, capability ${AC_NODE_CAPABILITY_REF})"
log "source=${AC_NODE_SOURCE_DIR} workspace_root=${AC_NODE_WORKSPACE_ROOT} assertion_packs=${#packs[@]}"
exec python3 "${runner_args[@]}" "$@"
