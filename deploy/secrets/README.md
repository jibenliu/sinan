# Secrets directory

Everything in this directory except this README and `*.example` is ignored by
git (`deploy/.gitignore`). Create real secret files here with `chmod 700` on
the directory and `chmod 600` on the files; never commit them, never paste
them into tickets or chat.

```bash
cd deploy
mkdir -p secrets && chmod 700 secrets

# OIDC client secret: the secret only, no trailing newline.
printf '%s' "$OIDC_CLIENT_SECRET" > secrets/oauth2-client-secret

# oauth2-proxy cookie secret: 16, 24 or 32 raw random bytes (no base64/newline).
openssl rand 32 > secrets/oauth2-cookie-secret

# Per-node protocol tokens (X-Node-Token, default per-node mode):
#   node-token  = this node-runner's own token for AC_NODE_ID (default N3)
#   node-tokens = JSON map nodeId -> token | [token, ...] for the coordinator
N3_TOKEN="$(openssl rand -hex 32)"
N10_TOKEN="$(openssl rand -hex 32)"
printf '%s\n' "$N3_TOKEN" > secrets/node-token
python3 - "$N3_TOKEN" "$N10_TOKEN" <<'PY'
import json, pathlib, sys
pathlib.Path("secrets/node-tokens").write_text(
    json.dumps({"N3": sys.argv[1], "N10": sys.argv[2]}) + "\n", encoding="utf-8"
)
PY

chmod 600 secrets/oauth2-client-secret secrets/oauth2-cookie-secret \
  secrets/node-token secrets/node-tokens
```

`compose.yaml` mounts the required files as Docker secrets:
`oauth2_client_secret` and `oauth2_cookie_secret` at
`/run/secrets/oauth2_client_secret` / `/run/secrets/oauth2_cookie_secret`
(read by oauth2-proxy with `--client-secret-file` and
`--cookie-secret-file`); `node_tokens` at `/run/secrets/node_tokens` **only in
the coordinator**; `node_token` at `/run/secrets/node_token` **only in the
node-runner** (default per-node mode).

### Per-node node protocol tokens (default)

- `secrets/node-tokens` is the coordinator's map. It must be a JSON object
  mapping each node id to either one token string or a rotation list of token
  strings (`{"N3": "<hex>", "N10": ["<old-hex>", "<new-hex>"]}`). Tokens must
  be unique across nodes; empty maps/ids/tokens, CR/LF, malformed JSON and
  duplicates fail fast at coordinator startup (values are never printed).
  The coordinator entrypoint (`AC_NODE_AUTH_MODE=per-node`) exposes it as
  `AC_NODE_TOKENS_FILE=/run/secrets/node_tokens`.
- `secrets/node-token` is the node-runner's **own** token for `AC_NODE_ID`
  (default `N3`); its entrypoint loads it into `AC_NODE_TOKEN` (never argv or
  logs). It must be a **single token**: one line, no commas, no spaces, at
  least 32 characters (`openssl rand -hex 32`). `preflight.py` enforces the
  format, checks that `AC_NODE_ID` is a key in `node-tokens`, and checks that
  `node-token` matches one of the tokens mapped to that id.
- To add a node, add its id/token to `node-tokens` and deploy a node-runner
  with `AC_NODE_ID=<id>` and its own `node_token` secret; this compose stack
  runs one node-runner service. Never reuse a token across nodes.
- The coordinator binds the token to the node target (heartbeat/pull/claim/
  receipt/run/task ownership and node-marked `X-Node-Id` must agree); missing
  tokens return `401 NODE_UNAUTHENTICATED`, wrong/foreign/cross-node/
  shared-only/mismatched-header tokens return `403 NODE_FORBIDDEN`. There is
  no shared-token fallback in per-node mode.

### Rotation (static tokens, no hot reload)

Secrets are read only at container start. To rotate node `N3` without a
mismatch window:

1. Add the new token alongside the old one in `secrets/node-tokens`:
   `"N3": ["<old>", "<new>"]`; recreate the coordinator.
2. Write `<new>` to `secrets/node-token`; recreate node-runner. Its heartbeat
   authenticates with the new token (both are accepted during overlap).
3. Remove `<old>` from `secrets/node-tokens`; recreate the coordinator again.

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env \
  up -d --force-recreate --wait coordinator node-runner
```

Repeat per node. Never put the same token in two nodes' entries; `preflight.py`
rejects duplicates. For a simple non-staged rotation you can replace the token
and recreate coordinator + node-runner, accepting a brief retry window.

### Legacy shared mode (migration/rollback only)

`compose.shared-node-token.yaml` is an explicit override for the old behavior:
it sets `AC_NODE_AUTH_MODE=shared` and mounts `node_token` into the coordinator
as well. The coordinator loads `secrets/node-token` into `AC_NODE_TOKEN` and
ignores `node-tokens`; the node-runner wiring is unchanged. Per-node isolation
and rotation lists are disabled in this mode.

```bash
docker compose -f deploy/compose.yaml \
  -f deploy/compose.shared-node-token.yaml \
  --env-file deploy/.env up -d --wait
```

Migration from shared to per-node is documented in
[deploy/README.md](../README.md#node-protocol-authentication-x-node-token).
In short: either cut over during a short node-runner stop (generate unique
per-node tokens, update the map and each node's token, switch coordinator to
per-node), or stage while still in shared mode by giving the coordinator a
comma-separated `AC_NODE_TOKEN` shared rotation list that includes every new
node token, roll nodes one by one, then switch the coordinator to per-node and
restart it. Per-node and shared tokens never mix on one coordinator.

### Backup

`node-token` and `node-tokens` are secrets and are **not** included in
`backup.py` archives (backup covers only the three application volumes). Keep
the secret files with the backup set; restoring volumes requires the same
node token configuration (or re-issue node tokens and update both sides). The
`node_data` archive excludes Codex's ephemeral `home/.codex/tmp` symlinks,
which point at image paths and are recreated on demand.

Node model credentials are **not** Docker secrets (the node may use either an
API key or a CLI login), so they are loaded separately:

## Optional files

- `node.env` — optional compose `env_file` for the node-runner container.
  Contains `OPENAI_API_KEY=...` and/or `ANTHROPIC_API_KEY=...`. Loaded only
  when present (`env_file.required: false`). Keep it mode `600`.
  Example: `secrets/node.env.example`.
- `oauth2-proxy.env` — optional compose `env_file` with extra
  `OAUTH2_PROXY_*` variables, for example
  `OAUTH2_PROXY_ALLOWED_GROUPS=...` or `OAUTH2_PROXY_COOKIE_REFRESH=1h`.
  Loaded only when present. Example: `secrets/oauth2-proxy.env.example`.

Instead of `node.env`, you can log the Codex/Claude CLI in inside the
persistent `node_data` volume (`$HOME` = `/var/lib/agentconsistency/node/home`):

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env \
  run --rm --no-deps node-runner codex login
docker compose -f deploy/compose.yaml --env-file deploy/.env \
  run --rm --no-deps node-runner claude setup-token
```

The login files then persist in the `node_data` volume across restarts.
Prefer one method per harness; do not put both a stale API key in `node.env`
and a different CLI login in the volume.
