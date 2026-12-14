#!/usr/bin/env bash
# One-time Mac setup (docs/runbooks/mac-server-setup.md): checks, data folder, LaunchAgents.
#   host-setup.sh            install      host-setup.sh --disable     remove the LaunchAgents
source "$(dirname "$0")/../../scripts/lib.sh"
load_profile
AGENTS="$HOME/Library/LaunchAgents"
LOGS="$HOME/Library/Logs/DollarGuru"
labels=(ca.dollarguru.stack ca.dollarguru.backup ca.dollarguru.drill ca.dollarguru.backup-copy)

if [[ "${1:-}" == "--disable" ]]; then
  for l in "${labels[@]}"; do
    launchctl bootout "gui/$(id -u)/$l" 2>/dev/null || true
    rm -f "$AGENTS/$l.plist"
  done
  say "LaunchAgents removed; the stack and data are untouched (make prod-stop, make host-wipe)"
  exit 0
fi

[[ "$(uname -s)" == Darwin ]] || die "this is the macOS setup; on Linux use infra/hosts/linux/host-setup.sh"
fdesetup status | grep -q "FileVault is On" || die "turn FileVault on first (System Settings > Privacy & Security)"
/usr/libexec/ApplicationFirewall/socketfilterfw --getglobalstate | grep -q enabled \
  || say "WARNING: the macOS firewall is off (System Settings > Network > Firewall). Nothing listens on the LAN anyway."
docker info >/dev/null 2>&1 || die "start Docker Desktop (and set it to start at login)"
# launchd jobs cannot read the privacy-protected folders without a Full Disk Access grant, so
# the login start and nightly backup would fail there (docs/runbooks/mac-server-setup.md §2).
case "$DG_REPO/" in
  "$HOME/Documents/"*|"$HOME/Desktop/"*|"$HOME/Downloads/"*|"$HOME/Library/Mobile Documents/"*)
    say "WARNING: the repo is in a privacy-protected folder ($DG_REPO); launchd jobs may get 'Operation not permitted'. Move it to ~/src/dollarguru (docs/runbooks/mac-server-setup.md §2)" ;;
esac
install -d -m 0700 "$DG_DATA_DIR" "$DG_BACKUP_DIR" "$LOGS"
echo "$HOST" > "$DG_REPO/.dg-host"

for l in "${labels[@]}"; do
  if [[ "$l" == ca.dollarguru.backup-copy && -z "${DG_BACKUP_DRIVE:-}" ]]; then continue; fi
  sed -e "s#@REPO@#$DG_REPO#g" -e "s#@HOST@#$HOST#g" -e "s#@LOGS@#$LOGS#g" \
    "$DG_REPO/infra/hosts/macos/$l.plist" > "$AGENTS/$l.plist"
  plutil -lint "$AGENTS/$l.plist" >/dev/null
  launchctl bootout "gui/$(id -u)/$l" 2>/dev/null || true
  # The stack agent runs at load; skip that until a deploy exists.
  if [[ "$l" == ca.dollarguru.stack && ! -f "$DG_DATA_DIR/deploy/current" ]]; then
    say "installed $l (starts at next login; first run make prod-deploy)"
    continue
  fi
  launchctl bootstrap "gui/$(id -u)" "$AGENTS/$l.plist"
  say "installed $l"
done

cat >&2 <<MSG

Mac ready for DollarGuru ($HOST). Things this script does not change:
  * Sleep: this is a laptop. Missed 03:30 backups run when it wakes; the worker catches up.
    Current power settings (pmset -g):
$(pmset -g 2>/dev/null | sed 's/^/      /' | head -20)
  * FileVault disables automatic login, so after a power cut the stack waits until you log in
    (the Healthchecks.io heartbeat tells you). For planned restarts use: sudo fdesetup authrestart
Next: make secrets-init, then make prod-deploy (docs/runbooks/mac-server-setup.md).
MSG
