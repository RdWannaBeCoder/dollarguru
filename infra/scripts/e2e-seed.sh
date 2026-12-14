#!/usr/bin/env bash
# CI stack test only: load the synthetic Rivera household (two variants, so isolation checks have
# two households) into the prod-shaped test stack, as the owner role, from inside the db network.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
[[ "${DG_ENV_TEST:-}" == "1" ]] || die "e2e-seed.sh is for the CI stack test only"
load_profile
for args in "" "--variant b --no-platform"; do
  # shellcheck disable=SC2086
  docker run --rm --network dollarguru-prod_db --read-only --tmpfs /tmp --cap-drop ALL \
    --mount type=volume,src=dollarguru-prod_dg-secrets,dst=/run/dg-secrets,ro,volume-subpath=migrate \
    -v "$DG_REPO/seed:/repo/seed:ro" -v "$DG_REPO/docs/schema:/repo/docs/schema:ro" \
    --entrypoint sh "$DG_IMAGE" -c \
    'python /repo/seed/tools/check_rivera.py --skip-if-loaded --dsn "postgresql://dg_owner:$(cat /run/dg-secrets/dg_owner_password)@postgres/dollarguru" '"$args"
done
