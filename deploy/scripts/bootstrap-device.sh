#!/usr/bin/env bash
# Operator wrapper: run bootstrap_device.py on the internal coordinator network.
#
# Usage:
#   deploy/scripts/bootstrap-device.sh --subject alice@example.com --project P9
#   deploy/scripts/bootstrap-device.sh --compose-file compose.yaml \
#       --compose-file tests/smoke/compose.smoke.yaml --project-name sinan-smoke \
#       --subject alice@example.com --project P9
#
# The coordinator must be running. The script mounts deploy/scripts read-only
# into a one-off coordinator container and calls the internal coordinator API;
# it never goes through Caddy and never exposes pairing endpoints publicly.
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
COMPOSE_ARGS=()
TOOL_ARGS=()
DOCKER_BIN="${AC_DOCKER_BIN:-docker}"

usage() {
	sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
	case "$1" in
		--compose-file|-f)
			[[ $# -ge 2 ]] || { echo "error: $1 requires a value" >&2; exit 2; }
			file="$2"
			[[ "$file" = /* ]] || file="$PWD/$file"
			COMPOSE_ARGS+=(--file "$file")
			shift 2
			;;
		--env-file)
			[[ $# -ge 2 ]] || { echo "error: $1 requires a value" >&2; exit 2; }
			file="$2"
			[[ "$file" = /* ]] || file="$PWD/$file"
			COMPOSE_ARGS+=(--env-file "$file")
			shift 2
			;;
		--project-name|-p)
			[[ $# -ge 2 ]] || { echo "error: $1 requires a value" >&2; exit 2; }
			COMPOSE_ARGS+=(--project-name "$2")
			shift 2
			;;
		-h|--help)
			usage
			exit 0
			;;
		*)
			TOOL_ARGS+=("$1")
			shift
			;;
	esac
done

if [[ ${#COMPOSE_ARGS[@]} -eq 0 ]]; then
	COMPOSE_ARGS+=(--file "$DEPLOY_DIR/compose.yaml")
fi

if ! command -v "$DOCKER_BIN" >/dev/null 2>&1; then
	echo "error: docker executable not found: $DOCKER_BIN" >&2
	exit 1
fi

cd "$DEPLOY_DIR"
exec "$DOCKER_BIN" compose "${COMPOSE_ARGS[@]}" run --rm --no-deps -T \
	--volume "$DEPLOY_DIR/scripts:/tools:ro" \
	--entrypoint python3 \
	coordinator /tools/bootstrap_device.py "${TOOL_ARGS[@]}"
