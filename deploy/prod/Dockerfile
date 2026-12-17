# syntax=docker/dockerfile:1
# Magister PRODUCTION image: the Control Room (`magister serve`) with the data pack.
#
# Not the demo image (deploy/Dockerfile): no generated identities, no socat, no demo scripts.
# What it does:
#   - installs from wheels built in the first stage (not editable, no source tree in the image);
#   - runs as a numeric non-root user and works with a read-only root filesystem: the only
#     writable places are /data (audit database) and /tmp (run workspaces), both volumes;
#   - drops pip, setuptools, apt and bash from the final image;
#   - carries no configuration and no secret: the server config and the audit key are mounted
#     at run time (docs/deploy-production.md);
#   - has OpenTelemetry off by default: the OTEL_* variables turn it on (docs/observability.md).
#
#   docker build -f deploy/prod/Dockerfile \
#     --build-arg VERSION=0.1.0b1 --build-arg REVISION=$(git rev-parse HEAD) .
#
# Packs: PACKS lists the packs/ folders to install next to the core. The `sdlc` pack runs
# approved code on the host it runs on: it is NOT in the default set.

# python:3.12.16-slim-trixie, pinned by the digest of its multi-platform index (2026-11-28).
ARG BASE=python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# ---------------------------------------------------------------- stage 1: wheels
FROM ${BASE} AS wheels
ARG PACKS="data"
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
COPY packs ./packs
RUN pip install build \
 && python -m build --wheel --outdir /wheels . \
 && for pack in ${PACKS}; do python -m build --wheel --outdir /wheels "packs/${pack}"; done \
 && ls -l /wheels

# ---------------------------------------------------------------- stage 2: virtual environment
FROM ${BASE} AS venv
ARG PACKS="data"
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
COPY --from=wheels /wheels /wheels
# Our wheels come from /wheels; their dependencies come from PyPI. There is no hash-locked
# requirements file yet: the SBOM and the scan in CI record what was resolved (see the docs).
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --find-links /wheels \
        "$(ls /wheels/magister-*.whl)[server,live]" \
        $(for pack in ${PACKS}; do ls /wheels/magister_${pack}-*.whl; done) \
        "opentelemetry-distro==0.67b2" \
        "opentelemetry-exporter-otlp-proto-http==1.46.2" \
 && /opt/venv/bin/python -m compileall -q /opt/venv/lib \
 && /opt/venv/bin/magister version \
 && /opt/venv/bin/pip uninstall -y pip setuptools wheel 2>/dev/null || true

# ---------------------------------------------------------------- stage 3: runtime
FROM ${BASE} AS runtime
ARG VERSION=0.0.0
ARG REVISION=unknown
ARG CREATED=unknown
ARG BASE

LABEL org.opencontainers.image.title="magister-control-room" \
      org.opencontainers.image.description="Magister Control Room: gates, audit and monitoring for factories of AI agents under human control" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}" \
      org.opencontainers.image.source="https://github.com/ViciusLio/Magister" \
      org.opencontainers.image.url="https://github.com/ViciusLio/Magister" \
      org.opencontainers.image.documentation="https://github.com/ViciusLio/Magister/blob/main/docs/deploy-production.md" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.vendor="Magister contributors" \
      org.opencontainers.image.base.name="${BASE}"

# A numeric uid/gid so that Kubernetes can check runAsNonRoot without resolving a name.
RUN groupadd --system --gid 10001 magister \
 && useradd --system --uid 10001 --gid magister --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin magister \
 && mkdir /data \
 && chown 10001:10001 /data \
 && chmod 700 /data

COPY --from=venv /opt/venv /opt/venv

# Remove what a running server never needs and an intruder would like to have: the Python
# package installers, apt, and bash. /bin/sh (dash) stays: Debian's base needs it and the
# approved-code tools of some packs call it. A distroless runtime is future work (docs).
RUN rm -rf /usr/local/lib/python3.12/site-packages/pip* \
           /usr/local/lib/python3.12/site-packages/setuptools* \
           /usr/local/lib/python3.12/site-packages/wheel* \
           /usr/local/bin/pip* /usr/local/bin/wheel \
           /usr/bin/apt* /usr/bin/bash /bin/bash /usr/bin/rbash /bin/rbash \
           /var/lib/apt/lists/* /var/cache/apt

ENV PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    TMPDIR=/tmp \
    OTEL_SERVICE_NAME=magister-control-room \
    OTEL_TRACES_EXPORTER=none \
    OTEL_METRICS_EXPORTER=none \
    OTEL_LOGS_EXPORTER=none

USER 10001:10001
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8000

# `healthz` answers without a token; the Host header Python sends (127.0.0.1:8000) is a
# loopback name, which the server always accepts. Needs a running server, so it only means
# something once the config is mounted.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

# The server binds all interfaces and refuses to unless the config has `public_origin: https://...`
# (the TLS-terminating proxy in front of it): see docs/deploy-production.md.
ENTRYPOINT ["opentelemetry-instrument", "magister"]
CMD ["serve", "--config", "/etc/magister/server.yaml", "--db", "/data/magister.db", \
     "--host", "0.0.0.0", "--port", "8000", "--allow-remote"]
