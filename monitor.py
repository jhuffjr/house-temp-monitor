#!/usr/bin/env python3
"""
House Temp Monitor
------------------
Logs an ecobee thermostat (and its remote SmartSensors) to SQLite using the
ecobee-local library (local HomeKit, no cloud), and serves a small dashboard
you can open on an iPhone/iPad and "Add to Home Screen".

    python3 monitor.py                 # real thermostat(s), port 8088
    python3 monitor.py --demo          # fake data, for trying the dashboard
    python3 monitor.py --demo --demo-thermostats 2
    python3 monitor.py --port 9000 --interval 60 --db ~/house_temp.db

The dashboard is read-only: it never changes the thermostat.
"""
import argparse
import contextlib
import csv
import io
import json
import math
import os
import random
import sqlite3
import sys
import threading
import time
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")

MODE_NAMES = {0: "off", 1: "heat", 2: "cool", 3: "auto"}
RUN_NAMES = {0: "idle", 1: "heating", 2: "cooling"}


def c_to_f(c):
    return None if c is None else round(c * 9 / 5 + 32, 1)


def num(v):
    """ecobee-local uses '--' for unknown/unsupported; map that to None."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class WallKalman:
    """1D Kalman filter for smoothing implied wall temperature when no built-in
    sensor is exposed over HomeKit."""
    def __init__(self, initial_x=None, q=0.004, r=0.12):
        self.q = q  # process variance (°F^2 per step)
        self.r = r  # measurement variance (°F^2)
        self.x = initial_x
        self.p = 0.05 if initial_x is not None else 1.0

    def update(self, z):
        if self.x is None:
            self.x = z
            return round(self.x, 1)
        # Predict
        self.p += self.q
        # Gate sudden schedule-exclusion spikes (>3°F jump in 1 min)
        if abs(z - self.x) > 3.0:
            self.p += self.q * 5
            return round(self.x, 1)
        # Update
        k = self.p / (self.p + self.r)
        self.x = self.x + k * (z - self.x)
        self.p = (1.0 - k) * self.p
        return round(self.x, 1)


# --------------------------------------------------------------------- storage
SCHEMA = """
CREATE TABLE IF NOT EXISTS thermostat (
    ts INTEGER NOT NULL, label TEXT NOT NULL, name TEXT,
    online INTEGER, temp_f REAL, humidity REAL,
    target_f REAL, heat_f REAL, cool_f REAL, target_humidity REAL,
    mode TEXT, running TEXT, fan TEXT, comfort TEXT
);
CREATE INDEX IF NOT EXISTS ix_thermostat_ts ON thermostat(ts);
CREATE TABLE IF NOT EXISTS sensor (
    ts INTEGER NOT NULL, label TEXT NOT NULL, name TEXT NOT NULL,
    builtin INTEGER, temp_f REAL, occupied INTEGER, battery INTEGER,
    low_battery INTEGER
);
CREATE INDEX IF NOT EXISTS ix_sensor_ts ON sensor(ts);
"""


# Runtime = real time spent heating/cooling: each reading counts until the next
# one, capped at 15 min so gaps (Acer off, thermostat offline) aren't counted.
MAX_GAP = 900


class Store:
    def __init__(self, path, interval=60):
        self.path = path
        self.interval = interval
        self.lock = threading.Lock()
        self.filters = {}
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)
            # Seed Kalman filters from the most recent estimated wall reading per label
            for r in c.execute("""SELECT s.label, s.temp_f FROM sensor s
                    JOIN (SELECT label, MAX(ts) m FROM sensor WHERE name='Built-in (est.)' GROUP BY label) x
                    ON s.label=x.label AND s.ts=x.m WHERE s.name='Built-in (est.)' AND s.temp_f IS NOT NULL"""):
                self.filters[r["label"]] = WallKalman(initial_x=r["temp_f"])

    @contextlib.contextmanager
    def conn(self):
        """Open a connection, commit on success, and ALWAYS close it.
        (sqlite3's own `with` only commits; it never closes, which leaked a file handle per call.)"""
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def write(self, ts, label, name, st):
        sensors = list(st.get("sensors") or [])
        mode = num(st.get("mode"))
        run = num(st.get("running_state"))
        fan = num(st.get("target_fan"))
        avg_f = c_to_f(st.get("current_temp_c"))

        # Only estimate + Kalman-filter if no actual built-in sensor reading exists
        has_builtin = any(s.get("builtin") and num(s.get("temperature_c")) is not None for s in sensors)
        if not has_builtin and avg_f is not None:
            remote_temps_f = [
                c_to_f(s.get("temperature_c"))
                for s in sensors
                if not s.get("builtin") and num(s.get("temperature_c")) is not None
            ]
            if remote_temps_f:
                n = len(remote_temps_f) + 1
                raw_wall_f = n * avg_f - sum(remote_temps_f)
                kf = self.filters.setdefault(label, WallKalman())
                est_wall_f = kf.update(raw_wall_f)
                est_wall_c = (est_wall_f - 32) * 5 / 9
                sensors.insert(0, {
                    "name": "Built-in (est.)",
                    "builtin": True,
                    "temperature_c": est_wall_c,
                    "occupancy": None,
                    "battery": None,
                    "low_battery": None,
                })

        row = (
            ts, label, name, 1 if st.get("online") else 0,
            avg_f, num(st.get("humidity")),
            c_to_f(st.get("target_temp_c")) if mode != 3 else None,
            c_to_f(st.get("heat_threshold_c")) if mode == 3 else None,
            c_to_f(st.get("cool_threshold_c")) if mode == 3 else None,
            num(st.get("target_humidity")),
            MODE_NAMES.get(mode), RUN_NAMES.get(run),
            None if fan is None else ("auto" if fan == 0 else "on"),
            st.get("comfort_mode") if st.get("comfort_mode") not in (None, "--") else None,
        )
        with self.lock, self.conn() as c:
            c.execute("INSERT INTO thermostat VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
            for s in sensors:
                temp = s.get("temperature_c")
                c.execute("INSERT INTO sensor VALUES (?,?,?,?,?,?,?,?)", (
                    ts, label, s.get("name") or "Sensor", 1 if s.get("builtin") else 0,
                    c_to_f(temp),
                    None if s.get("occupancy") is None else int(bool(s["occupancy"])),
                    s.get("battery"),
                    None if s.get("low_battery") is None else int(bool(s["low_battery"])),
                ))

    # ---- queries
    def current(self):
        with self.conn() as c:
            out = []
            for r in c.execute("""SELECT t.* FROM thermostat t JOIN
                    (SELECT label, MAX(ts) m FROM thermostat GROUP BY label) x
                    ON t.label=x.label AND t.ts=x.m ORDER BY t.label"""):
                d = dict(r)
                d["sensors"] = [dict(s) for s in c.execute(
                    "SELECT * FROM sensor WHERE label=? AND ts=? ORDER BY builtin DESC, name",
                    (d["label"], d["ts"]))]
                # today's stats (local midnight is computed by the client; here last 24h)
                since = int(time.time()) - 86400
                agg = c.execute("""WITH r AS (SELECT ts, temp_f, running,
                        MIN(COALESCE(LEAD(ts) OVER (ORDER BY ts) - ts, ?), ?) dur
                        FROM thermostat WHERE label=? AND ts>=? AND online=1)
                    SELECT MIN(temp_f) lo, MAX(temp_f) hi, MIN(ts) first,
                        SUM(CASE WHEN running='heating' THEN dur ELSE 0 END)/3600.0 heat_h,
                        SUM(CASE WHEN running='cooling' THEN dur ELSE 0 END)/3600.0 cool_h
                    FROM r""", (self.interval, MAX_GAP, d["label"], since)).fetchone()
                d["last24"] = dict(agg)
                out.append(d)
            return out

    def history(self, hours, start=None, end=None, visible=None, label=None):
        """Bucketed history so 30 days still draws quickly on a phone.
        start/end (epoch seconds) request a zoomed-in window at finer detail."""
        now = int(time.time())
        hours = max(1, min(int(hours), 24 * 400))
        since = int(start) if start else now - hours * 3600
        until = int(end) if end else now + 60
        span_h = max(1, (int(visible) if visible else until - since) / 3600)
        bucket = 60 if span_h <= 6 else 300 if span_h <= 48 else 1800 if span_h <= 24 * 14 else 3600
        lf, la = (" AND label=?", (label,)) if label else ("", ())
        with self.conn() as c:
            th = [dict(r) for r in c.execute(f"""
                SELECT label, (ts/{bucket})*{bucket} t,
                    ROUND(AVG(temp_f),1) temp_f, ROUND(AVG(humidity),1) humidity,
                    ROUND(AVG(target_f),1) target_f, ROUND(AVG(heat_f),1) heat_f,
                    ROUND(AVG(cool_f),1) cool_f,
                    AVG(CASE WHEN running='heating' THEN 1.0 ELSE 0 END) heat_frac,
                    AVG(CASE WHEN running='cooling' THEN 1.0 ELSE 0 END) cool_frac
                FROM thermostat WHERE ts>=? AND ts<=? AND online=1{lf}
                GROUP BY label, t ORDER BY t""", (since, until) + la)]
            se = [dict(r) for r in c.execute(f"""
                SELECT label, name, (ts/{bucket})*{bucket} t,
                    ROUND(AVG(temp_f),1) temp_f, MAX(occupied) occupied, MAX(builtin) builtin
                FROM sensor WHERE ts>=? AND ts<=?{lf} GROUP BY label, name, t ORDER BY t""", (since, until) + la)]
            days = [dict(r) for r in c.execute(f"""
                WITH r AS (SELECT label, ts, temp_f, running,
                    MIN(COALESCE(LEAD(ts) OVER (PARTITION BY label ORDER BY ts) - ts, ?), ?) dur
                    FROM thermostat WHERE ts>=? AND online=1{lf})
                SELECT label, date(ts,'unixepoch','localtime') day,
                    ROUND(MIN(temp_f),1) lo, ROUND(MAX(temp_f),1) hi, ROUND(AVG(temp_f),1) avg,
                    ROUND(SUM(CASE WHEN running='heating' THEN dur ELSE 0 END)/3600.0,2) heat_h,
                    ROUND(SUM(CASE WHEN running='cooling' THEN dur ELSE 0 END)/3600.0,2) cool_h
                FROM r GROUP BY label, day ORDER BY day""",
                (self.interval, MAX_GAP, min(now - hours * 3600, now - 7 * 86400)) + la)]
        return {"bucket": bucket, "thermostat": th, "sensors": se, "daily": days}

    def csv(self, hours, label=None):
        lf, la = (" AND label=?", (label,)) if label else ("", ())
        since = int(time.time()) - max(1, int(hours)) * 3600
        buf = io.StringIO()
        w = csv.writer(buf)
        with self.conn() as c:
            w.writerow(["local_time", "thermostat", "temp_f", "humidity", "target_f",
                        "heat_f", "cool_f", "mode", "running", "comfort"])
            for r in c.execute(f"""SELECT datetime(ts,'unixepoch','localtime') lt, name,
                    temp_f, humidity, target_f, heat_f, cool_f, mode, running, comfort
                    FROM thermostat WHERE ts>=?{lf} ORDER BY ts""", (since,) + la):
                w.writerow(list(r))
            w.writerow([])
            w.writerow(["local_time", "thermostat", "sensor", "temp_f", "occupied", "battery"])
            for r in c.execute(f"""SELECT datetime(ts,'unixepoch','localtime') lt, label, name,
                    temp_f, occupied, battery FROM sensor WHERE ts>=?{lf} ORDER BY ts""", (since,) + la):
                w.writerow(list(r))
        return buf.getvalue()


# --------------------------------------------------------------------- sources
class FakeController:
    """Synthetic thermostats + SmartSensors, for --demo."""
    UNITS = [("downstairs", "Downstairs", 0.0, ["Bedroom", "Office", "Living Room"]),
             ("upstairs", "Upstairs", 1.8, ["Kids Room", "Guest Room"])]

    def __init__(self, count=1):
        self.units = self.UNITS[:max(1, min(count, len(self.UNITS)))]
        self.labels = [u[0] for u in self.units]

    def list_thermostats(self):
        return [{"label": l, "name": n, "online": True} for l, n, _, _ in self.units]

    def status_at(self, t, label):
        _, _, warm, rooms = next(u for u in self.units if u[0] == label)
        hr = time.localtime(t).tm_hour + time.localtime(t).tm_min / 60
        base = 69.5 + warm + 1.6 * math.sin((hr - 9) / 24 * 2 * math.pi)
        temp_f = base + random.uniform(-0.3, 0.3)
        sleep = hr >= 22 or hr < 6
        target_f = (66 if sleep else 70) + (1 if warm else 0)
        heating = temp_f < target_f - 0.2 and random.random() < 0.7
        f2c = lambda f: (f - 32) * 5 / 9
        offs = [-1.4, 1.1, 0.4]
        sensors = [("Built-in", True, 0)] + [(n, False, offs[i % 3]) for i, n in enumerate(rooms)]
        return {
            "online": True, "current_temp_c": f2c(temp_f),
            "humidity": round(39 - warm + 2 * math.sin(t / 86400 * 2 * math.pi / 3) + 1.5 * math.sin((hr - 6) / 24 * 2 * math.pi)),
            "target_temp_c": f2c(target_f), "mode": 1, "running_state": 1 if heating else 0,
            "target_fan": 0, "target_humidity": 40, "comfort_mode": "sleep" if sleep else "home",
            "sensors": [{"name": n, "builtin": b, "temperature_c": f2c(temp_f + off + random.uniform(-.3, .3)),
                         "occupancy": (random.random() < (0.2 if sleep else 0.5)),
                         "battery": None if b else 87, "low_battery": None if b else False}
                        for n, b, off in sensors],
        }

    def get_status(self, label):
        return self.status_at(time.time(), label)


def seed_demo(store, fake, days=30, step=300):
    now = int(time.time())
    for ts in range(now - days * 86400, now, step):
        for t in fake.list_thermostats():
            store.write(ts, t["label"], t["name"], fake.status_at(ts, t["label"]))


def open_controller(folder):
    try:
        from ecobee_local import EcobeeController
    except ImportError:
        sys.exit("ecobee-local is not installed. Run: pip install ecobee-local")
    ec = EcobeeController.from_folder(folder) if folder else EcobeeController.from_folder()
    if not ec.labels:
        sys.exit("No pairing files found. Run `ecobee-pair` first.")
    ec.start()
    ec.wait_ready(timeout=60)
    return ec


HEALTH = {"started": time.time(), "loop": time.time(), "last_ok": {}}


def logger_loop(ec, store, interval, stop):
    names = {t["label"]: t["name"] for t in ec.list_thermostats()}
    next_note = 0
    while not stop.is_set():
        ts = int(time.time())
        HEALTH["loop"] = time.time()
        for label in names:
            try:
                st = ec.get_status(label)
                # stale reading (no push/refresh for 15 min) -> record as offline
                upd = st.get("updated_at")
                if upd and ts - upd > 900:
                    st["online"] = False
                store.write(ts, label, names[label], st)
                if st.get("online"):
                    HEALTH["last_ok"][label] = time.time()
            except Exception as e:  # keep logging no matter what
                print(f"[log] {label}: {e}", file=sys.stderr, flush=True)
        if ts >= next_note:   # one status line an hour, so the log shows it was alive
            next_note = ts + 3600
            ages = {l: (f"{ts - int(HEALTH['last_ok'][l])}s ago" if l in HEALTH["last_ok"] else "never")
                    for l in names}
            print(f"[ok] running; last good reading: {ages}", flush=True)
        stop.wait(interval)


# --------------------------------------------------------------------- web
def make_handler(store):
    class H(SimpleHTTPRequestHandler):
        # a phone that opens a connection and goes quiet gets dropped after 20 s
        timeout = 20

        def __init__(self, *a, **kw):
            super().__init__(*a, directory=STATIC, **kw)

        def log_message(self, *a):
            pass

        def end_headers(self):
            # always re-check page files so updates show up without clearing Safari's cache
            if not self.path.startswith("/api/"):
                self.send_header("Cache-Control", "no-cache")
            super().end_headers()

        def _send(self, body, ctype, code=200, extra=None):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            try:
                hours = int((q.get("hours") or ["24"])[0])
            except ValueError:
                hours = 24
            if u.path == "/healthz":
                # answers only if the web server works; 503 if the logger thread stopped
                age = time.time() - HEALTH["loop"]
                try:
                    nfd = len(os.listdir("/proc/self/fd"))
                    import resource
                    lim = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
                except Exception:
                    nfd, lim = 0, 1024
                ok = age < max(300, 5 * store.interval) and nfd < 0.8 * lim
                return self._send(json.dumps({"ok": ok, "logger_s": int(age), "open_files": nfd, "file_limit": lim,
                    "last_ok_s": {l: int(time.time() - t) for l, t in HEALTH["last_ok"].items()}}),
                    "application/json", 200 if ok else 503)
            try:
                if u.path == "/api/current":
                    return self._send(json.dumps({"now": int(time.time()),
                                                  "thermostats": store.current()}), "application/json")
                if u.path == "/api/history":
                    return self._send(json.dumps(store.history(
                        hours, (q.get("start") or [None])[0], (q.get("end") or [None])[0],
                        (q.get("visible") or [None])[0], (q.get("t") or [None])[0])), "application/json")
                if u.path == "/api/export.csv":
                    return self._send(store.csv(hours, (q.get("t") or [None])[0]), "text/csv", extra={
                        "Content-Disposition": "attachment; filename=house-temp.csv"})
            except Exception as e:
                return self._send(json.dumps({"error": str(e)}), "application/json", 500)
            if u.path == "/":
                self.path = "/index.html"
            return super().do_GET()
    return H


def main():
    p = argparse.ArgumentParser(description="ecobee logger + iPhone/iPad dashboard")
    p.add_argument("--db", default=os.path.expanduser("~/house-temp/house_temp.db"))
    p.add_argument("--port", type=int, default=8088)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--interval", type=int, default=60, help="seconds between log rows")
    p.add_argument("--folder", default=None, help="ecobee-local pairing folder")
    p.add_argument("--demo", action="store_true", help="use fake data (no thermostat)")
    p.add_argument("--demo-thermostats", type=int, default=1, help="how many fake thermostats (1-2)")
    a = p.parse_args()

    stop = threading.Event()
    if a.demo:
        a.db = a.db.replace(".db", "_demo.db")
        store = Store(a.db, a.interval)
        with store.conn() as c:
            empty = c.execute("SELECT COUNT(*) FROM thermostat").fetchone()[0] == 0
        if empty:
            print("seeding 30 days of demo data...", flush=True)
            seed_demo(store, FakeController(a.demo_thermostats))
        ec = FakeController(a.demo_thermostats)
    else:
        store = Store(a.db, a.interval)
        ec = open_controller(a.folder)

    threading.Thread(target=logger_loop, args=(ec, store, a.interval, stop), daemon=True).start()
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store))
    print(f"logging to {a.db} every {a.interval}s; dashboard on http://{a.host}:{a.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if hasattr(ec, "stop"):
            ec.stop()


if __name__ == "__main__":
    main()
