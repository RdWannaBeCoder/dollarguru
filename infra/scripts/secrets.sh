#!/usr/bin/env bash
# Vault management on the host (docs/specs/M0.6.md §4.4, docs/runbooks/recovery-kit.md).
#   secrets.sh init                 new identity (Keychain / systemd credential) + vault; prints the recovery kit
#   secrets.sh import               store an identity from the recovery kit (stdin or prompt)
#   secrets.sh unlock               decrypt the vault into the RAM-only volume (again)
#   secrets.sh set NAME             value from stdin or a hidden prompt, never argv
#   secrets.sh unset NAME | list | check
#   secrets.sh rotate-db-password ROLE
#   secrets.sh rekey                new identity; prints the new recovery kit line
# Values never appear in argv, the environment or a file on disk.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_profile
VAULT=/vault/secrets.age

prompt_secret() { # $1 label; reads one line from a hidden prompt, or stdin when piped
  local v
  if [[ -t 0 ]]; then IFS= read -rs -p "$1: " v; echo >&2; else IFS= read -r v; fi
  [[ -n "$v" ]] || die "empty value"
  printf '%s\n' "$v"
}

relock_if_running() {
  if vault_running; then unlock_vault --force; say "running services see the new value after a restart (make prod-up)"; fi
}

cmd="${1:-}"; shift || true
case "$cmd" in
  init)
    [[ ! -e "$DG_DATA_DIR/vault/secrets.age" ]] || die "a vault already exists; use set, rekey or import"
    has_identity && die "an identity is already stored on this host; use import or rekey"
    [[ -n "${DG_IMAGE:-}" ]] || resolve_images
    install -d -m 0700 "$DG_DATA_DIR"
    ident="$(vault_cli keygen)"
    printf '%s\n' "$ident" | store_identity
    unset ident
    read_identity | vault_cli init --vault "$VAULT"
    ;;
  import)
    prompt_secret "vault identity (AGE-SECRET-KEY-1...)" | store_identity
    if [[ -f "$DG_DATA_DIR/vault/secrets.age" ]]; then
      [[ -n "${DG_IMAGE:-}" ]] || resolve_images
      read_identity | vault_cli list --vault "$VAULT" >/dev/null || die "that identity does not open $DG_DATA_DIR/vault"
    fi
    say "identity stored"
    ;;
  unlock) unlock_vault --force ;;
  list) read_identity | vault_cli list --vault "$VAULT" ;;
  check) read_identity | vault_cli check --vault "$VAULT" ;;
  set|unset)
    name="${1:?usage: secrets.sh $cmd NAME}"
    if [[ "$cmd" == set ]]; then
      value_line="$(prompt_secret "$name")"
      { read_identity; printf '%s\n' "$value_line"; } | vault_cli set "$name" --vault "$VAULT"
      unset value_line
    else
      read_identity | vault_cli unset "$name" --vault "$VAULT"
    fi
    relock_if_running
    ;;
  rotate-db-password)
    role="${1:?usage: secrets.sh rotate-db-password ROLE}"
    unlocked || die "the stack must be running (make prod-up)"
    # The new password goes vault -> psql over pipes only. If psql fails, the previous vault is
    # kept as secrets.age.prev for `cp` back.
    read_identity | vault_cli rotate-db-password "$role" --vault "$VAULT" \
      | prod exec -T -u postgres postgres psql -X -q -v ON_ERROR_STOP=1 -d dollarguru \
      || die "rotation failed; restore $DG_DATA_DIR/vault/secrets.age.prev if the vault changed"
    unlock_vault --force
    prod restart api worker dispatcher
    say "$role rotated"
    ;;
  rekey)
    new="$(vault_cli keygen)"
    { read_identity; printf '%s\n' "$new"; } | vault_cli rekey --vault "$VAULT"
    printf '%s\n' "$new" | store_identity
    printf 'New vault identity (replace it in your recovery kit; KEEP the old one too, older\nbackups still need it):\n  %s\n' "$new"
    unset new
    ;;
  *) sed -n '2,10p' "$0" >&2; exit 2 ;;
esac
