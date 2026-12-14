# syntax=docker/dockerfile:1.7
# DollarGuru images (docs/specs/M0.6.md §4.1). Two targets from one file:
#   app  the API, worker, dispatcher, migrations and the vault CLI (one Python package)
#   ops  app + restic, for backups, restores and the restore drill (never a long-lived service)
# Multi-arch: docker buildx build --platform linux/arm64,linux/amd64 --target app .
# Base images are pinned by multi-arch index digest; Dependabot bumps them.

ARG PYTHON_IMAGE=python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

# ------------------------------------------------------------------------------ build
FROM ${PYTHON_IMAGE} AS build
ARG UV_VERSION=0.11.32
# The venv is built where it runs (/app/.venv): console scripts (alembic, uvicorn) hard-code its path.
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
# An optional extra CA (`--secret id=build_ca,src=...`) for builds behind a TLS-inspecting proxy;
# it is a build secret, so it never lands in a layer.
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi; \
    pip install --no-cache-dir "uv==${UV_VERSION}"
WORKDIR /src
# Dependencies first (cached until the lock changes), then the package itself, non-editable.
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/pyproject.toml
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi; \
    uv sync --locked --no-dev --no-install-workspace --package dollarguru
COPY backend/src backend/src
COPY README.md ./
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi; \
    uv sync --locked --no-dev --no-editable --package dollarguru

# restic, pinned and checked against the release's SHA256SUMS.
FROM ${PYTHON_IMAGE} AS restic
ARG TARGETARCH
ARG RESTIC_VERSION=0.20.0
ARG RESTIC_SHA256_amd64=0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7
ARG RESTIC_SHA256_arm64=1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef
ADD https://github.com/restic/restic/releases/download/v${RESTIC_VERSION}/restic_${RESTIC_VERSION}_linux_${TARGETARCH}.bz2 /tmp/restic.bz2
RUN set -eu; \
    case "${TARGETARCH}" in amd64) sum="${RESTIC_SHA256_amd64}";; arm64) sum="${RESTIC_SHA256_arm64}";; *) exit 1;; esac; \
    echo "${sum}  /tmp/restic.bz2" | sha256sum -c -; \
    python -c "import bz2,shutil; shutil.copyfileobj(bz2.open('/tmp/restic.bz2'), open('/usr/local/bin/restic','wb'))"; \
    chmod 0755 /usr/local/bin/restic; /usr/local/bin/restic version

# ------------------------------------------------------------------------------ app
FROM ${PYTHON_IMAGE} AS app
ARG GIT_COMMIT=unknown
LABEL org.opencontainers.image.title="dollarguru" \
      org.opencontainers.image.description="DollarGuru backend (read-only personal finance; never moves money)" \
      org.opencontainers.image.source="https://github.com/RdWannaBeCoder/dollarguru" \
      org.opencontainers.image.revision="${GIT_COMMIT}"
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DG_ENV=prod DG_SECRET_STORE=files DG_SECRET_DIR=/run/dg-secrets DG_IMAGE_REVISION=${GIT_COMMIT}
RUN groupadd --system --gid 10001 dollarguru \
 && useradd --system --uid 10001 --gid 10001 --home-dir /app --shell /usr/sbin/nologin dollarguru \
 && mkdir -p /blobs && chown 10001:10001 /blobs  # a new `blobs` volume inherits this owner
COPY --from=build --chown=root:root /app/.venv /app/.venv
COPY --chown=root:root backend/alembic.ini /app/backend/alembic.ini
COPY --chown=root:root backend/migrations /app/backend/migrations
WORKDIR /app/backend
USER 10001:10001
EXPOSE 8000
# Each Compose service names its own command; the default is the API.
CMD ["uvicorn", "--factory", "dollarguru.entrypoints.api:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]

# ------------------------------------------------------------------------------ ops
FROM app AS ops
COPY --from=restic /usr/local/bin/restic /usr/local/bin/restic
# Mount points for the restore and restic-cache volumes, owned by the ops user so new volumes are.
USER 0:0
RUN mkdir -p /restore /cache && chown 10001:10001 /restore /cache
USER 10001:10001
ENV RESTIC_CACHE_DIR=/cache
