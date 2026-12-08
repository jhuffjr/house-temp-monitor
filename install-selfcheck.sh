#!/usr/bin/env bash
# Adds the self-check timer and keeps system logs across reboots. Safe to run more than once.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
chmod +x "$DIR/house-temp-check.sh"
command -v curl >/dev/null || sudo apt-get install -y curl

echo "==> Refreshing the monitor's service file (raises the open-file limit)"
sed -e "s#__USER__#$(id -un)#g" -e "s#__DIR__#$DIR#g" "$DIR/house-temp.service" | sudo tee /etc/systemd/system/house-temp.service >/dev/null

echo "==> Installing the self-check (every 2 minutes)"
sed -e "s#__DIR__#$DIR#g" "$DIR/house-temp-check.service" | sudo tee /etc/systemd/system/house-temp-check.service >/dev/null
sudo cp "$DIR/house-temp-check.timer" /etc/systemd/system/house-temp-check.timer
sudo systemctl daemon-reload
sudo systemctl enable --now house-temp-check.timer

echo "==> Keeping logs across reboots"
sudo mkdir -p /var/log/journal
sudo systemd-tmpfiles --create --prefix /var/log/journal >/dev/null 2>&1 || true
sudo systemctl restart systemd-journald

echo "==> Restarting the monitor with the new code"
sudo systemctl restart house-temp
sleep 8
PORT=$(grep -oP -- "--port\s+\K[0-9]+" /etc/systemd/system/house-temp.service || echo 8088)
if curl -s -m 10 "http://127.0.0.1:$PORT/healthz"; then echo; echo "Health check OK."; else echo "Health check did not answer yet - give it a minute, then: curl http://127.0.0.1:$PORT/healthz"; fi
systemctl list-timers house-temp-check.timer --no-pager | head -3
echo "Self-check log:  journalctl -u house-temp-check --no-pager | tail"
