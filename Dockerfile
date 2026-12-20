# syntax=docker/dockerfile:1.7
# DollarGuru images (docs/specs/M0.6.md §4.1). Two targets from one file:
#   app  the API, worker, dispatcher, migrations and the vault CLI (one Python package)
#   ops  app + restic, for backups, restores and the restore drill (never a long-lived service)
# Multi-arch: docker buildx build --platform linux/arm64,linux/amd64 --target app .
# Base images are pinned by multi-arch index digest; Dependabot bumps them.

ARG PYTHON_IMAGE=python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76
ARG GO_IMAGE=golang:1.27.5-trixie@sha256:9e90ede802d84ae4c908cea5ebd9751386bd5c925d94e51c45b38844341e4e50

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

# restic, built from its release source tarball (checked against the release's SHA256SUMS) with a
# patched Go toolchain and golang.org/x/net. restic 0.20.0's own binaries are built with Go 1.27.4
# and x/net v0.62.0, which carry High advisories (GO-2026-7037/7038/7051/7052); drop the x/net
# bump and go back to the release binaries once a restic release ships with fixed versions.
# Module downloads are checked against go.sum and the Go checksum database.
FROM --platform=${BUILDPLATFORM} ${GO_IMAGE} AS restic
ARG TARGETOS
ARG TARGETARCH
ARG RESTIC_VERSION=0.20.0
ARG RESTIC_SRC_SHA256=7def5bbe05e62640f7b030b865b6f304701fd876f7836f5a6a603b56e1f4e30a
ARG XNET_VERSION=v0.64.0
ADD https://github.com/restic/restic/releases/download/v${RESTIC_VERSION}/restic-${RESTIC_VERSION}.tar.gz /tmp/restic.tar.gz
WORKDIR /tmp/restic-${RESTIC_VERSION}
RUN --mount=type=secret,id=build_ca,required=false \
    set -eu; \
    if [ -s /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi; \
    echo "${RESTIC_SRC_SHA256}  /tmp/restic.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/restic.tar.gz -C /tmp; \
    go get "golang.org/x/net@${XNET_VERSION}"; \
    go mod tidy; \
    CGO_ENABLED=0 GOOS="${TARGETOS}" GOARCH="${TARGETARCH}" \
      go build -trimpath -ldflags "-s -w" -o /out/restic ./cmd/restic; \
    go version -m /out/restic | grep -E "^/out/restic: go|golang.org/x/net"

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
COPY --from=restic /out/restic /usr/local/bin/restic
RUN ["/usr/local/bin/restic", "version"]
# Mount points for the restore and restic-cache volumes, owned by the ops user so new volumes are.
USER 0:0
RUN mkdir -p /restore /cache && chown 10001:10001 /restore /cache
USER 10001:10001
ENV RESTIC_CACHE_DIR=/cache
