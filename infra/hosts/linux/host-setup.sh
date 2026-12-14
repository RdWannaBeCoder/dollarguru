#!/usr/bin/env bash
# One-time Linux host setup (Ubuntu 24.04 + Docker Engine + systemd). Run as a sudoer.
#   host-setup.sh            install units      host-setup.sh --disable     remove them
source "$(dirname "$0")/../../scripts/lib.sh"
load_profile
units=(dollarguru-stack.service dollarguru-backup.service dollarguru-backup.timer
       dollarguru-drill.service dollarguru-drill.timer)
if [[ "${1:-}" == "--disable" ]]; then
  sudo systemctl disable --now dollarguru-backup.timer dollarguru-drill.timer dollarguru-stack.service || true
  for u in "${units[@]}"; do sudo rm -f "/etc/systemd/system/$u"; done
  sudo systemctl daemon-reload
  exit 0
fi
command -v systemd-creds >/dev/null || die "systemd 250+ is needed (systemd-creds)"
docker info >/dev/null 2>&1 || die "Docker Engine is not running, or $(id -un) is not in the docker group"
# The units run as the user who runs this script (already in the docker group, which is
# root-equivalent anyway, so a separate service account would add no isolation).
sudo install -d -m 0700 -o "$(id -u)" -g "$(id -g)" "$DG_DATA_DIR"
sudo install -d -m 0700 -o 10001 -g 10001 "$DG_BACKUP_DIR"
sudo install -d -m 0700 /etc/dollarguru
echo "$HOST" > "$DG_REPO/.dg-host"
for u in "${units[@]}"; do
  sed -e "s#@REPO@#$DG_REPO#g" -e "s#@HOST@#$HOST#g" -e "s#@USER@#$(id -un)#g" \
    -e "s#@GROUP@#$(id -gn)#g" "$DG_REPO/infra/hosts/linux/$u" \
    | sudo tee "/etc/systemd/system/$u" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable dollarguru-stack.service dollarguru-backup.timer dollarguru-drill.timer
say "units installed. Next: make secrets-init (or secrets-import), make prod-deploy"
