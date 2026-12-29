# Phase-1 coordinator image. The coordinator has no third-party Python
# dependencies (stdlib only), so the image needs no package installation and
# can be built from a locally mirrored python:3.12-slim base.
ARG PYTHON_BASE_IMAGE=python:3.12-slim
FROM ${PYTHON_BASE_IMAGE}

ARG APP_UID=10001
ARG APP_GID=10001

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --gid "${APP_GID}" ac \
 && useradd --uid "${APP_UID}" --gid ac --home-dir /home/ac --create-home --shell /usr/sbin/nologin ac \
 && mkdir -p /var/lib/agentconsistency/coordinator \
 && chown -R ac:ac /var/lib/agentconsistency

WORKDIR /app
COPY --chown=ac:ac services /app/services
# Built-in SOP definitions are loaded at startup from contracts/sop/v1 (the
# read-only Stage 2 SOP/Plan/Evidence projection). They are immutable data, not
# secrets; the image fails closed if the directory is missing.
COPY --chown=ac:ac contracts/sop /app/contracts/sop
COPY --chown=ac:ac contracts/acceptance/v1/boundary.schema.json /app/contracts/acceptance/v1/
COPY --chown=ac:ac contracts/policy/v1/goal.schema.json /app/contracts/policy/v1/
COPY --chown=ac:ac contracts/delivery_profiles /app/contracts/delivery_profiles
# The coordinator reuses the language-neutral task state machine from
# node/core/domain (stdlib only). Copy just that pure-domain package.
COPY --chown=ac:ac node/__init__.py /app/node/__init__.py
COPY --chown=ac:ac node/core/__init__.py /app/node/core/__init__.py
COPY --chown=ac:ac node/core/domain /app/node/core/domain
COPY --chown=ac:ac deploy/coordinator/entrypoint.py /usr/local/bin/coordinator-entrypoint.py

USER ac
ENV AC_COORDINATOR_HOST=0.0.0.0 \
    AC_COORDINATOR_PORT=8080
EXPOSE 8080
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/v1/health', timeout=3).status == 200 else 1)"]

CMD ["python", "/usr/local/bin/coordinator-entrypoint.py"]
