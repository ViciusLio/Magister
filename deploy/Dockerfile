# syntax=docker/dockerfile:1
# DEMO IMAGE, NOT A PRODUCTION IMAGE. It exists to run docs/demo.md on a laptop or in CI:
# generated demo identities, a socat forwarder, the OTel SDK pinned for the demo, no TLS, no
# image signing or SBOM, no release process. Do not deploy it to serve real users.
#
# Magister demo image: the core with the server and live extras, the data and SDLC packs, and
# the OpenTelemetry SDK. Built from this repository (docs/demo.md):
#
#   docker compose -f deploy/compose.yaml build
#
# No secrets are baked in: tokens and the audit key are created in the data volume at the first
# start (deploy/magister_demo.py); a model key comes only from the environment at run time.

# python:3.12.16-slim-trixie, pinned by the digest of its multi-platform index (2026-11-28).
FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# socat forwards the published port to the server, which binds 127.0.0.1 only (see compose.yaml).
RUN apt-get update \
 && apt-get install -y --no-install-recommends socat \
 && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 magister \
 && useradd --system --uid 10001 --gid magister --create-home --home-dir /home/magister \
    --shell /usr/sbin/nologin magister

WORKDIR /build
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
COPY packs/data ./packs/data
COPY packs/sdlc ./packs/sdlc
RUN pip install ".[server,live]" ./packs/data ./packs/sdlc \
        "opentelemetry-distro==0.67b2" \
        "opentelemetry-exporter-otlp-proto-http==1.46.2" \
 && cd / && rm -rf /build \
 && magister version

COPY --chmod=755 deploy/magister_demo.py /usr/local/bin/magister-demo
# The YAML-only document-triage line (ADR 0028), read-only for the server user.
COPY examples/document-triage /opt/magister/examples/document-triage

# The named volume mounted here starts as a copy of this folder, so it belongs to the user.
RUN mkdir -p /data && chown magister:magister /data && chmod 700 /data

USER magister
WORKDIR /home/magister
EXPOSE 8080
ENTRYPOINT ["magister"]
CMD ["--help"]
