# Node runner image: Python node runtime + Codex CLI + Claude Code CLI.
#
# The CLI versions default to the versions exercised by the opt-in real-model
# tests in node/tests/test_real_harness.py (codex-cli 0.179.0, Claude Code
# 2.1.355). Override CODEX_CLI_VERSION / CLAUDE_CODE_VERSION at build time to
# match the versions approved for the pilot.
#
# The Node.js runtime is copied from the official node image into the Python
# slim image (both Debian bookworm, same platform) so the build needs no
# apt-get/Debian mirror access; it only downloads the two npm packages. Both
# base images are multi-arch; for a local/air-gapped build override
# AC_NODE_BASE_IMAGE and AC_PYTHON_BASE_IMAGE with registry mirrors that match
# the same CPU architecture.
#
# Deliberately not included: git. The node runtime copies workspaces and runs
# verification itself; if a harness workflow needs git, extend this image or
# mount/install it for the pilot.
ARG NODE_BASE_IMAGE=node:22-bookworm-slim
ARG PYTHON_BASE_IMAGE=python:3.12-slim

FROM ${NODE_BASE_IMAGE} AS node_runtime

FROM ${PYTHON_BASE_IMAGE}

ARG APP_UID=10001
ARG APP_GID=10001
ARG CODEX_CLI_VERSION=0.179.0
ARG CLAUDE_CODE_VERSION=2.1.355

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FUND=false \
    NPM_CONFIG_AUDIT=false

# Node.js runtime + npm from the official node image. python:3.12-slim already
# provides the matching glibc/libstdc++/libgcc, CA certificates and tar.
# COPY dereferences symlinks, so the npm/npx/corepack entry points are linked
# explicitly against the copied node_modules tree.
COPY --from=node_runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node_runtime /usr/local/lib/node_modules /usr/local/lib/node_modules

RUN ln -sf ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -sf ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && ln -sf ../lib/node_modules/corepack/dist/corepack.js /usr/local/bin/corepack \
 && npm install -g --no-audit --no-fund \
      "@openai/codex@${CODEX_CLI_VERSION}" \
      "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force \
 && node --version \
 && npm --version \
 && codex --version \
 && claude --version

RUN groupadd --gid "${APP_GID}" ac \
 && useradd --uid "${APP_UID}" --gid ac --home-dir /home/ac --create-home --shell /usr/sbin/nologin ac \
 && mkdir -p /var/lib/agentconsistency/node/home \
             /var/lib/agentconsistency/workspaces \
             /srv/source \
 && chown -R ac:ac /var/lib/agentconsistency /srv/source

WORKDIR /app
COPY --chown=ac:ac node /app/node
# Adapter discovery validates the built-in manifests before parsing runner flags.
COPY --chown=ac:ac contracts/harness/v1/capability-manifest.schema.json /app/contracts/harness/v1/
COPY --chown=ac:ac contracts/delivery_profiles /app/contracts/delivery_profiles
COPY --chown=ac:ac deploy/node/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY --chown=ac:ac deploy/node/healthcheck.py /usr/local/bin/healthcheck.py
RUN chmod 0755 /usr/local/bin/entrypoint.sh /usr/local/bin/healthcheck.py

USER ac
ENV HOME=/var/lib/agentconsistency/node/home
RUN python3 -m node.runner --help > /dev/null
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python3", "/usr/local/bin/healthcheck.py"]

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
