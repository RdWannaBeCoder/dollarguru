#!/usr/bin/env bash
# Fail on breaking changes to openapi/openapi.json against a base ref (default origin/main).
# oasdiff is pinned by version and fetched through the Go module proxy, which verifies it
# against the checksum database. A PR labelled `api-breaking` skips this gate in CI.
set -euo pipefail

OASDIFF_VERSION="v1.43.0"
BASE_REF="${1:-origin/main}"
cd "$(dirname "$0")/.."

if ! git rev-parse --verify --quiet "${BASE_REF}^{commit}" >/dev/null; then
  echo "openapi-breaking: base ref ${BASE_REF} not found (git fetch origin main?)" >&2
  exit 2
fi
base="$(mktemp)"
trap 'rm -f "$base"' EXIT
if ! git show "${BASE_REF}:openapi/openapi.json" >"$base" 2>/dev/null; then
  echo "openapi-breaking: ${BASE_REF} has no openapi/openapi.json; nothing to compare."
  exit 0
fi
go run "github.com/oasdiff/oasdiff@${OASDIFF_VERSION}" breaking "$base" openapi/openapi.json --fail-on ERR
