#!/usr/bin/env bash
# TEST-ONLY entrypoint wrapper used by run_real_model_smoke.sh.
#
# Stages opt-in model auth from Docker secrets, then execs the production node
# entrypoint unchanged. Auth contents are never printed.
#
#   codex_auth  -> copied to $HOME/.codex/auth.json (mode 0600) in the
#                  disposable node_data volume (Codex CLI auth file).
#   claude_auth -> dotenv-style allowlisted ANTHROPIC_*/CLAUDE_CODE_* keys,
#                  exported into the environment (Claude Code CLI reads them).
#
# Exactly one of the secrets is mounted by the test-only compose overrides.
# If the expected secret is missing the wrapper fails fast rather than starting
# a turn without credentials.
set -euo pipefail

staged=0

if [[ -s /run/secrets/codex_auth ]]; then
	mkdir -p "$HOME/.codex"
	chmod 700 "$HOME/.codex" 2>/dev/null || true
	install -m 600 /run/secrets/codex_auth "$HOME/.codex/auth.json"
	chmod 600 "$HOME/.codex/auth.json"
	echo "real-model-entrypoint: staged Codex auth from Docker secret into \$HOME/.codex/auth.json (contents not printed)"
	staged=1
fi

if [[ -s /run/secrets/claude_auth ]]; then
	count=0
	while IFS= read -r line || [[ -n "$line" ]]; do
		line="${line%$'\r'}"
		[[ -z "$line" || "$line" == \#* ]] && continue
		key="${line%%=*}"
		value="${line#*=}"
		case "$key" in
			ANTHROPIC_AUTH_TOKEN|ANTHROPIC_API_KEY|ANTHROPIC_BASE_URL|ANTHROPIC_MODEL|ANTHROPIC_DEFAULT_OPUS_MODEL|ANTHROPIC_DEFAULT_SONNET_MODEL|ANTHROPIC_DEFAULT_HAIKU_MODEL|ANTHROPIC_DEFAULT_FABLE_MODEL|ANTHROPIC_SMALL_FAST_MODEL|CLAUDE_CODE_OAUTH_TOKEN|CLAUDE_CODE_SUBAGENT_MODEL|CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC)
				if [[ -n "$value" ]]; then
					export "$key=$value"
					count=$((count + 1))
				fi
				;;
			*)
				echo "real-model-entrypoint: ERROR: unsupported key in Claude auth secret" >&2
				exit 1
				;;
		esac
	done < /run/secrets/claude_auth
	if [[ "$count" -eq 0 ]]; then
		echo "real-model-entrypoint: ERROR: Claude auth secret contained no usable variables" >&2
		exit 1
	fi
	echo "real-model-entrypoint: loaded ${count} Claude auth env variable(s) from Docker secret (values not printed)"
	staged=1
fi

if [[ "$staged" != "1" ]]; then
	echo "real-model-entrypoint: ERROR: no model auth Docker secret is mounted" >&2
	exit 1
fi

exec /usr/local/bin/entrypoint.sh "$@"
