#!/usr/bin/env bash
# House Temp Monitor installer for Ubuntu/Debian-style Linux (e.g. AceMagic mini PC)
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
USER_NAME="$(id -un)"

echo "==> Installing system packages (python3-venv, sqlite3)"
sudo apt-get update -qq
sudo apt-get install -y python3 python3-venv python3-pip sqlite3

echo "==> Creating Python environment in $DIR/.venv"
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --upgrade pip
"$DIR/.venv/bin/pip" install -q ecobee-local

if ! ls "$HOME/ecobee-local/"*.json >/dev/null 2>&1; then
  echo
  echo "==> Pairing with your ecobee (one time)"
  echo "    On the thermostat: Menu > Settings > HomeKit > Reset HomeKit (if it was in Apple Home)."
  echo "    Then keep the 8-digit HomeKit code on the thermostat screen handy."
  read -rp "    Press Enter when ready..."
  "$DIR/.venv/bin/ecobee-pair"
fi

echo "==> Checking the thermostat answers"
"$DIR/.venv/bin/ecobee-hub" --status || { echo "Thermostat check failed - see README troubleshooting."; exit 1; }

echo "==> Installing the background service"
sed -e "s#__USER__#$USER_NAME#g" -e "s#__DIR__#$DIR#g" "$DIR/house-temp.service" \
  | sudo tee /etc/systemd/system/house-temp.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now house-temp.service
"$DIR/install-selfcheck.sh"

# open the port if ufw firewall is active
if command -v ufw >/dev/null && sudo ufw status | grep -q "Status: active"; then
  sudo ufw allow 8088/tcp
fi

IP="$(hostname -I | awk '{print $1}')"
echo
echo "Done. On your iPhone/iPad (same Wi-Fi) open:  http://$IP:8088"
echo "Then Share > Add to Home Screen."
echo "Logs:  journalctl -u house-temp -f"
