#!/usr/bin/env bash
# House Temp self-check: runs every 2 minutes (house-temp-check.timer).
# If the dashboard doesn't answer twice in a row, restart the monitor and say why in the log.
PORT="${1:-$(grep -oP -- '--port\s+\K[0-9]+' /etc/systemd/system/house-temp.service 2>/dev/null || echo 8088)}"
URL="http://127.0.0.1:$PORT/healthz"
SVC=house-temp

# leave it alone while it's stopped on purpose or still starting up
[ "$(systemctl is-enabled $SVC 2>/dev/null)" = "enabled" ] || exit 0
if [ "$(systemctl is-active $SVC)" = "active" ]; then
  PID=$(systemctl show -p MainPID --value $SVC)
  UP=$(ps -o etimes= -p "$PID" 2>/dev/null | tr -d ' ')
  [ -n "$UP" ] && [ "$UP" -lt "${GRACE:-120}" ] && exit 0
fi

check() { curl -s -o /tmp/house-temp-health.json -w '%{http_code}' -m 10 "$URL" 2>/dev/null; }
CODE=$(check)
[ "$CODE" = "200" ] && exit 0
sleep 15
CODE=$(check)
[ "$CODE" = "200" ] && exit 0

case "$CODE" in
  000) WHY="no answer on port $PORT (not running, or frozen)";;
  503) WHY="web page answers but the logger stopped: $(cat /tmp/house-temp-health.json 2>/dev/null)";;
  *)   WHY="health check returned HTTP $CODE";;
esac
echo "house-temp self-check FAILED: $WHY - restarting $SVC (state was $(systemctl is-active $SVC))"
logger -t house-temp-check "FAILED: $WHY - restarting $SVC"
systemctl restart $SVC
