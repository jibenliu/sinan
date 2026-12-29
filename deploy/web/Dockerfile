# Web client image: static PWA shell and same-origin /api proxy.
# Identity mode is configured at runtime by compose.yaml
# (AC_WEB_IDENTITY_MODE=trusted-header, AC_WEB_IDENTITY_HEADER=X-Authenticated-Subject).
# The image default stays dev so running it without compose never silently
# trusts an upstream identity header.
ARG PYTHON_BASE_IMAGE=python:3.12-slim
FROM ${PYTHON_BASE_IMAGE}

ARG APP_UID=10001
ARG APP_GID=10001

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AC_WEB_HOST=0.0.0.0 \
    AC_WEB_PORT=8081 \
    AC_COORDINATOR_URL=http://coordinator:8080

RUN groupadd --gid "${APP_GID}" ac \
 && useradd --uid "${APP_UID}" --gid ac --home-dir /home/ac --create-home --shell /usr/sbin/nologin ac

WORKDIR /app
COPY --chown=ac:ac clients /app/clients
COPY --chown=ac:ac contracts/delivery_profiles /app/contracts/delivery_profiles
# Optional immutable material snapshot store (AC_WEB_MATERIAL_STORE).
COPY --chown=ac:ac node/__init__.py /app/node/__init__.py
COPY --chown=ac:ac node/materials.py /app/node/materials.py
# Local requirement preview uses the same pure planner as the coordinator.
COPY --chown=ac:ac node/core/__init__.py /app/node/core/__init__.py
COPY --chown=ac:ac node/core/domain /app/node/core/domain

USER ac
EXPOSE 8081
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8081/healthz', timeout=3).status == 200 else 1)"]

CMD ["python", "-m", "clients.web.server"]
