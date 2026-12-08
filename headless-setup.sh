#!/usr/bin/env bash
# Makes the AceMagic safe to run headless (no monitor, nobody logged in).
# Safe to run more than once.
set -uo pipefail
ok(){ echo "  [ok]  $*"; }
warn(){ echo "  [!!]  $*"; }

echo "==> House Temp service"
if systemctl is-enabled house-temp >/dev/null 2>&1; then ok "house-temp starts at boot (no login needed)"; else
  sudo systemctl enable house-temp && ok "enabled house-temp at boot"; fi
# make sure the installed unit never gives up retrying
UNIT=/etc/systemd/system/house-temp.service
if [ -f "$UNIT" ] && ! grep -q StartLimitIntervalSec "$UNIT"; then
  sudo sed -i 's/^Wants=network-online.target/Wants=network-online.target\nStartLimitIntervalSec=0/' "$UNIT"
  sudo systemctl daemon-reload && ok "service set to retry forever"
fi

echo "==> Sleep / suspend"
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target >/dev/null 2>&1 \
  && ok "sleep, suspend and hibernate disabled"
# don't suspend when a laptop-style lid switch or power key is reported
sudo mkdir -p /etc/systemd/logind.conf.d
printf '[Login]\nHandleLidSwitch=ignore\nHandleLidSwitchExternalPower=ignore\nIdleAction=ignore\n' \
  | sudo tee /etc/systemd/logind.conf.d/house-temp-headless.conf >/dev/null && ok "idle/lid actions ignored"

echo "==> Network at boot (before anyone logs in)"
if command -v nmcli >/dev/null; then
  sudo systemctl enable NetworkManager-wait-online.service >/dev/null 2>&1 && ok "boot waits for the network"
  while IFS=: read -r name type; do
    case "$type" in
      802-11-wireless)
        perms=$(nmcli -g connection.permissions con show "$name" 2>/dev/null)
        if [ -n "$perms" ]; then
          sudo nmcli con modify "$name" connection.permissions "" && ok "Wi-Fi '$name' now available to all users"
        else ok "Wi-Fi '$name' is available to all users"; fi
        flags=$(nmcli -g 802-11-wireless-security.psk-flags con show "$name" 2>/dev/null)
        if [ "$flags" = "1" ]; then
          warn "Wi-Fi '$name' password is stored in your login keyring, so it won't connect until you log in."
          echo "        Fix:  sudo nmcli con modify \"$name\" wifi-sec.psk-flags 0 wifi-sec.psk 'YOUR-WIFI-PASSWORD'"
        fi
        sudo nmcli con modify "$name" connection.autoconnect yes >/dev/null 2>&1 ;;
      802-3-ethernet) ok "Ethernet '$name' found (best choice for a headless box)" ;;
    esac
  done < <(nmcli -t -f NAME,TYPE con show)
else
  warn "NetworkManager not found; make sure your network comes up without logging in."
fi

echo "==> Data folder"
if [ -d "$HOME/.ecryptfs" ] || mount | grep -q "ecryptfs.*$HOME"; then
  warn "Your home folder is encrypted and only unlocks at login; the service can't reach it after a reboot."
else ok "home folder is readable at boot"; fi

echo
echo "Done. Also set the BIOS so the PC powers back on after a power cut:"
echo "  reboot, press Del (or F2/F7) for setup, find 'Restore on AC Power Loss' / 'State After G3' -> Power On."
echo
echo "Test: sudo reboot, don't log in, wait ~2 minutes, then open the dashboard on your iPhone."
