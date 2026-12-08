#!/usr/bin/env bash
# House Temp status: prints each check and one verdict at the end.  Usage: ./status.sh
PORT="$(grep -oP -- '--port\s+\K[0-9]+' /etc/systemd/system/house-temp.service 2>/dev/null || echo 8088)"
PROBLEMS=(); WARNS=()
line() { printf '  %-14s %s\n' "$1" "$2"; }

echo "House Temp status  ($(date '+%a %b %-d, %-I:%M %p'))"

# program
if [ "$(systemctl is-active house-temp)" = "active" ]; then
  line "Program" "running since $(systemctl show house-temp -p ActiveEnterTimestamp --value)"
else
  line "Program" "NOT running"; PROBLEMS+=("the monitor program is not running (sudo systemctl restart house-temp)")
fi
if [ "$(systemctl is-enabled house-temp 2>/dev/null)" != "enabled" ]; then PROBLEMS+=("the monitor will not start after a reboot (sudo systemctl enable house-temp)"); fi

# self-check timer
if [ "$(systemctl is-active house-temp-check.timer 2>/dev/null)" = "active" ]; then
  line "Self-check" "on (every 2 min)"
else
  line "Self-check" "OFF"; WARNS+=("self-check is not installed or not running (./install-selfcheck.sh)")
fi

# health
H="$(curl -s -m 5 "http://127.0.0.1:$PORT/healthz" 2>/dev/null)"
if [ -z "$H" ]; then
  line "Dashboard" "no answer on port $PORT"; PROBLEMS+=("the dashboard is not answering")
else
  eval "$(python3 - "$H" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
print(f"OK={'1' if d.get('ok') else '0'}; LOG={d.get('logger_s','?')}; OPEN={d.get('open_files','?')}; LIM={d.get('file_limit','?')}")
for k, v in (d.get('last_ok_s') or {}).items():
    print(f"T_{k.replace('-','_')}={v}")
PY
)"
  line "Dashboard" "answering on port $PORT"
  line "Logger" "last cycle ${LOG}s ago"
  [ "$OK" = "1" ] || PROBLEMS+=("health check reports a problem (logger stalled or too many open files)")
  line "Open files" "$OPEN of $LIM"
  for v in $(compgen -v T_); do
    n="${v#T_}"; s="${!v}"
    if [ "$s" -le 180 ]; then line "$n" "good reading ${s}s ago"
    else line "$n" "last good reading ${s}s ago"; PROBLEMS+=("thermostat '$n' has not given a good reading for $((s/60)) min"); fi
  done
  [ -z "$(compgen -v T_)" ] && WARNS+=("no thermostat readings yet (normal for the first minute after a restart)")
fi

# self-check restarts in last 24h
R=$(journalctl -u house-temp-check --since "24 hours ago" --no-pager 2>/dev/null | grep -c FAILED)
line "Auto-restarts" "$R in the last 24 h"
[ "$R" -gt 0 ] && WARNS+=("the self-check restarted the monitor $R time(s) in 24 h (journalctl -u house-temp-check | tail)")

# logging errors, last hour
START=$(date -d "$(systemctl show house-temp -p ActiveEnterTimestamp --value)" +%s 2>/dev/null || echo 0)
HOURAGO=$(date -d "1 hour ago" +%s)
SINCE=$(( START > HOURAGO ? START : HOURAGO ))
E=$(journalctl -u house-temp --since "$(date -d @$SINCE '+%F %T')" --no-pager 2>/dev/null | grep -c '\[log\]')
line "Log errors" "$E in the last hour (this run only)"
[ "$E" -gt 5 ] && PROBLEMS+=("$E logging errors in the last hour (journalctl -u house-temp -n 30)")

# data freshness straight from the database
DB="${HT_DB:-}"
if [ -z "$DB" ]; then
  MP="$(systemctl show -p MainPID --value house-temp 2>/dev/null)"
  DB="$(ps -o args= -p "$MP" 2>/dev/null | grep -oP -- '--db\s+\K\S+')"
  [ -n "$DB" ] || DB="$(eval echo "~$(systemctl show -p User --value house-temp 2>/dev/null)")/house-temp/house_temp.db"
fi
if [ -r "$DB" ] && command -v sqlite3 >/dev/null; then
  AGE=$(sqlite3 "$DB" "select strftime('%s','now')-max(ts) from thermostat" 2>/dev/null)
  ROWS=$(sqlite3 "$DB" "select count(*) from thermostat" 2>/dev/null)
  if [ -n "$AGE" ]; then
    line "Database" "$ROWS rows, newest ${AGE}s old, $(du -h "$DB" | cut -f1)"
    [ "$AGE" -gt 300 ] && PROBLEMS+=("newest saved reading is $((AGE/60)) min old")
  fi
fi

# disk, memory, network
DISK=$(df --output=pcent ~ | tail -1 | tr -dc 0-9); line "Disk" "${DISK}% used"; [ "$DISK" -ge 90 ] && PROBLEMS+=("disk is ${DISK}% full")
MEM=$(free | awk '/Mem:/ {printf "%d", $3/$2*100}'); line "Memory" "${MEM}% used"; [ "$MEM" -ge 90 ] && WARNS+=("memory is ${MEM}% used")
IPS="$(hostname -I | tr -s ' ' | sed 's/ $//')"; line "Address" "$IPS"
echo "$IPS" | grep -qF "${EXPECT_IP:-192.168.1.194}" || WARNS+=("address is no longer ${EXPECT_IP:-192.168.1.194}; update your phone shortcut, and reserve the address in your router")

echo
if [ ${#PROBLEMS[@]} -eq 0 ] && [ ${#WARNS[@]} -eq 0 ]; then
  echo "VERDICT: ALL GOOD"
elif [ ${#PROBLEMS[@]} -eq 0 ]; then
  echo "VERDICT: WORKING, with notes:"; for w in "${WARNS[@]}"; do echo "  - $w"; done
else
  echo "VERDICT: PROBLEM"; for p in "${PROBLEMS[@]}"; do echo "  - $p"; done; for w in "${WARNS[@]}"; do echo "  - (note) $w"; done
fi
[ ${#PROBLEMS[@]} -eq 0 ]
