# House Temp Monitor

Logs your ecobee Smart Thermostat Premium (and its SmartSensors) every minute on your AceMagic Linux box, using [ecobee-local](https://github.com/addition-official/ecobee-local) over local HomeKit (no cloud, no API key). It serves a dashboard you open in Safari on your iPhone and iPad and add to the Home Screen.

What it tracks: indoor temperature, humidity, setpoint (or heat/cool range in Auto), mode, heating/cooling on or off, Home/Sleep/Away, and every SmartSensor's temperature, occupancy and battery. Air quality is not available over HomeKit, so it isn't tracked.

The dashboard is read-only. It never changes the thermostat.

## Before you start

The Premium can be paired to only one HomeKit "home" at a time. If it's in Apple Home today, pairing it here removes it from Apple Home (and Siri/Home app control). The ecobee app keeps working because it uses ecobee's cloud.

## Install (about 10 minutes)

1. Copy this folder to the AceMagic, for example `~/house-temp-monitor`. A USB stick works, or from Windows PowerShell:
   ```powershell
   scp -r .\house-temp-monitor you@acemagic.local:~/
   ```
2. On the thermostat: **Menu → Settings → HomeKit → Reset HomeKit**. Leave the 8-digit HomeKit code on screen.
3. On the AceMagic (Linux terminal):
   ```bash
   cd ~/house-temp-monitor
   ./install.sh
   ```
   It installs Python packages, runs the pairing wizard (pick the thermostat, label it `main`, enter the code), checks it can read the thermostat, and starts a background service that survives reboots.
4. It prints an address like `http://192.168.1.40:8088`. Open that in Safari on your iPhone and iPad, then **Share → Add to Home Screen**. `http://<hostname>.local:8088` also works on most Ubuntu installs.

Tip: give the AceMagic a reserved (DHCP reservation) IP in your router so the address never changes.

## Adding another thermostat

1. On the new thermostat: **Menu → Settings → HomeKit → Reset HomeKit** (only needed if it's in Apple Home).
2. On the AceMagic, from this folder:
   ```bash
   .venv/bin/ecobee-pair          # pick the new one, label e.g. upstairs, enter its 8-digit code
   .venv/bin/ecobee-hub --status  # should list both thermostats
   sudo systemctl restart house-temp
   ```
The monitor picks up every pairing file in `~/ecobee-local` when it starts. Existing history is kept.

Each thermostat gets its own separate dashboard: its own current card, rooms, temperature, room, humidity and daily charts. Switch between them with the buttons at the top, which also show each one's current temperature. The rooms chart and the room tiles always include the thermostat's own temperature as "<Name> (thermostat)", alongside each SmartSensor, so a thermostat with two sensors shows three lines. If a thermostat doesn't report its own built-in sensor, the line is drawn from its main reading instead. The CSV download covers the thermostat you're viewing.

To give each thermostat its own Home Screen icon, open it in Safari with `?t=<label>` (for example `http://192.168.1.194:8088/?t=upstairs`), then Share → Add to Home Screen and name it. Do the same for `?t=downstairs`.

## Zooming the charts

Pinch any time chart to zoom in. The temperature, rooms and humidity charts zoom together so they stay lined up. Drag with two fingers to pan. Drag one finger along a chart to read exact values, which appear in a line above the chart. Swipe up or down to scroll the page as usual. Zooming in loads minute-by-minute detail. Double-tap a chart or tap **Reset zoom** to go back. On a computer, use the mouse wheel to zoom and hover to read values. The page doesn't auto-refresh the charts while you're zoomed in.

## Running headless (no monitor)

The service is a system service. It starts at boot without anyone logging in and restarts itself if it ever crashes. If a thermostat is offline at boot, the monitor keeps retrying every 30 seconds and picks it up when it's back. Run this once to remove the things that commonly break a headless box:

```bash
./headless-setup.sh
```

It turns off sleep and suspend, makes the network come up before login (and warns you if the Wi-Fi password is stored only in your login keyring), and checks the home folder isn't encrypted. Ethernet is the most reliable connection. In the BIOS, set **Restore on AC Power Loss** (or **State After G3**) to **Power On** so it comes back after a power cut.

Test it: `sudo reboot`, don't log in, wait about 2 minutes, then open the dashboard on your iPhone.

### Checking status

Run `./status.sh` in the house-temp-monitor folder. It checks the program, self-check timer, dashboard, both thermostats, open files, saved data, disk, memory and address, then ends with one line: `VERDICT: ALL GOOD`, `WORKING, with notes`, or `PROBLEM` with what to do. It exits with an error code only on PROBLEM.

### Self-check and remote access

`install-selfcheck.sh` (run automatically by `install.sh`) adds a check every 2 minutes. If the dashboard doesn't answer twice in a row, or the logger has stopped, it restarts the monitor and writes the reason to the log. A thermostat that's offline does not trigger a restart, because restarting can't fix that. It also keeps system logs across reboots.

- Health check by hand: `curl http://localhost:8088/healthz`
- What the self-check did: `journalctl -u house-temp-check --no-pager | tail`
- The monitor writes an "[ok] running" line every hour: `journalctl -u house-temp --since today | grep ok`

To log in from another computer (Tera Term, or `ssh` in PowerShell), install the SSH server once: `sudo apt install -y openssh-server && sudo systemctl enable --now ssh`. In your router, reserve the AceMagic's IP address (often called DHCP reservation or a fixed IP), so the address never changes.

## See it away from home (optional)

Install [Tailscale](https://tailscale.com) on the AceMagic (`curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up`) and the Tailscale app on your iPhone and iPad, signed into the same account. Then use `http://<tailscale-name>:8088`. Nothing is exposed to the internet. Don't port-forward 8088 on your router.

## Day to day

| Task | Command (on the AceMagic) |
|--|--|
| Is it running? | `systemctl status house-temp` |
| Live log | `journalctl -u house-temp -f` |
| Restart | `sudo systemctl restart house-temp` |
| Quick thermostat check | `~/house-temp-monitor/.venv/bin/ecobee-hub --status` |
| Back up data | `cp ~/house-temp/house_temp.db ~/house_temp_backup_$(date +%F).db` |

Data lives in `~/house-temp/house_temp.db` (SQLite). At one row per minute it stays well under 100 MB a year. The dashboard footer also has a CSV download for Excel.

## Try it without the thermostat

```bash
.venv/bin/python monitor.py --demo --port 8099
```
This uses 30 days of fake data in a separate `house_temp_demo.db`. Add `--demo-thermostats 2` to preview two thermostats.

## Troubleshooting

- **Pairing can't find the thermostat:** make sure HomeKit was reset on it and the AceMagic is on the same network (not a guest Wi-Fi). Wired Ethernet on the AceMagic is best.
- **Dashboard says "not answering":** the thermostat dropped off Wi-Fi or was re-paired elsewhere. Run `ecobee-hub --status`. If it says unpaired, run `.venv/bin/ecobee-pair` again, then `sudo systemctl restart house-temp`.
- **Page dead after hours, log full of "unable to open database file":** the program ran out of open files. Fixed in the 2026-12-07 update (connections are now always closed). Check with `curl localhost:8088/healthz`; `open_files` should stay small and flat.
- **iPhone can't open the page but ping works:** check the address still belongs to the AceMagic (router device list, or `ip -4 addr` on the AceMagic). Then run `curl -m 5 http://localhost:8088/healthz` on it, and `journalctl -u house-temp -n 50`.
- **iPhone can't open the page:** check you're on home Wi-Fi (or Tailscale is on). If `ufw` is enabled, run `sudo ufw allow 8088/tcp`.
- **Values look stale after using the ecobee app:** that's a known ecobee behavior. HomeKit state can lag changes made in the ecobee app.

## Files

- `monitor.py`: logger and web server (Python standard library + ecobee-local)
- `static/`: dashboard page, charts (Chart.js + zoom plugin bundled, works offline), icons
- `house-temp.service`: systemd unit (install.sh fills in your user and path)
- `install.sh`: one-step installer
- `status.sh`: one-command status with a single verdict
- `install-selfcheck.sh`, `house-temp-check.sh`, `house-temp-check.service`, `house-temp-check.timer`: the 2-minute self-check
- `headless-setup.sh`: disables sleep and checks network-at-boot for headless use
