#!/usr/bin/env bash
# launchd (ca.dollarguru.stack) at login: wait for Docker Desktop, then unlock and start the stack.
set -euo pipefail
for _ in $(seq 1 120); do docker info >/dev/null 2>&1 && break; sleep 5; done
docker info >/dev/null 2>&1 || { echo "Docker Desktop did not start within 10 minutes" >&2; exit 1; }
exec "$(dirname "$0")/../../scripts/prod.sh" up
