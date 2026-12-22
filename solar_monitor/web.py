"""A small read-only page for phones: what powers the house right now.

The browser never talks to InfluxDB. This server holds a read-only token and
exposes two summaries per inverter.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from datetime import date as Date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .usb import MEASUREMENT as LIVE

CLOUD = "inverter"
ROOT = Path(__file__).resolve().parent.parent / "web"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon.png": ("icon.png", "image/png"),
    "/manrope.woff2": ("manrope.woff2", "font/woff2"),
}
# Shared by every phone, so more viewers do not mean more queries.
CACHE_NOW_S = 4
CACHE_DAY_S = 60
CACHE_PAST_S = 3600  # a finished day only changes if late cloud data arrives
HISTORY_DAYS = 7  # today and the six days before it

SUN_W = 20  # below this the panels count as off
BATTERY_W = 50  # below this the battery counts as resting
INVERTER_STATE = 3
# Bypass: the inverter passes the grid straight to the house, for example with no battery.
GRID_MODES = frozenset({"mains", "bypass mode"})
WINDOW_S = 300

log = logging.getLogger("solar_monitor")


class UnknownDay(LookupError):
    """A date the page does not offer."""


class Database:
    def __init__(self, url, org, bucket, token, *, opener=urllib.request.urlopen):
        self._url = f"{url.rstrip('/')}/api/v2/query?{urllib.parse.urlencode({'org': org})}"
        self._token = token
        self._opener = opener
        self.bucket = bucket

    def query(self, flux: str) -> list[dict]:
        request = urllib.request.Request(
            self._url,
            data=f'from(bucket: "{self.bucket}")\n{flux}'.encode(),
            headers={
                "Authorization": f"Token {self._token}",
                "Content-Type": "application/vnd.flux",
                "Accept": "application/csv",
            },
        )
        with self._opener(request, timeout=10) as reply:
            return parse_csv(reply.read().decode())


def parse_csv(text: str) -> list[dict]:
    rows, header = [], None
    for line in csv.reader(io.StringIO(text)):
        if not any(line):
            header = None
        elif header is None:
            header = line
        else:
            row = dict(zip(header, line))
            if "_time" in row:
                moment = datetime.fromisoformat(row["_time"][:19]).replace(tzinfo=timezone.utc)
                row["_time"] = int(moment.timestamp())
            rows.append(row)
    return rows


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def on_grid(fields: dict) -> bool:
    """Whether the inverter passes the grid through to the house."""
    if "machine_state" in fields:
        # Other states than "inverter" were not seen yet; a house with power must be on grid.
        running = number(fields["machine_state"]) == INVERTER_STATE
        return not running and (number(fields.get("load_power_w")) or 0) > 0
    return fields.get("operating_mode") in GRID_MODES


def summarize_now(rows: list[dict], now: float) -> dict | None:
    """Describe the newest source alone; mixing two would compare different moments."""
    sources = {}
    for row in rows:
        source = sources.setdefault(row["_measurement"], {"fields": {}, "time": None})
        source["fields"][row["_field"]] = row["_value"]
        if row["_field"] == "load_power_w":
            source["time"] = row["_time"]
    usable = {name: s for name, s in sources.items() if s["time"] is not None}
    if not usable:
        return None
    name = max(usable, key=lambda key: usable[key]["time"])
    fields = usable[name]["fields"]

    def get(field, default=None, digits=0):
        value = number(fields.get(field))
        return default if value is None else round(value, digits)

    house, solar = get("load_power_w", 0), get("pv_power_w", 0)
    volts, amps = get("battery_voltage_v", digits=1), get("battery_current_a", digits=1)
    battery = round(volts * amps) if volts is not None and amps is not None else 0
    grid_on = on_grid(fields)
    measured = get("grid_power_w")
    grid = max(0, measured) if measured is not None else (house if grid_on else 0)
    sun = solar >= SUN_W
    if measured is not None and grid_on and sun:
        state = "sun_grid" if grid >= SUN_W else "sun"
    elif grid_on:
        state = "grid"
    elif house <= 0 and number(fields.get("machine_state", INVERTER_STATE)) != INVERTER_STATE:
        state = "off"
    elif not sun:
        state = "battery"
    else:
        state = "sun_battery" if battery > BATTERY_W else "sun"
    return {
        "state": state,
        "source": "usb" if name == LIVE else "cloud",
        "age_s": max(0, int(now - usable[name]["time"])),
        "house_w": house,
        "solar_w": solar,
        "grid_w": grid,
        "battery_w": battery,
        "battery_v": volts,
        "soc_percent": get("battery_soc_percent"),
        "limit_low_v": get("setting_battery_to_grid_v", digits=1),
        "limit_high_v": get("setting_grid_to_battery_v", digits=1),
        "line1_w": get("load_l1_power_w"),
        "line2_w": get("load_l2_power_w"),
        "temperatures": {
            "solar": get("pv_temperature_c"),
            "inverter": get("inverter_temperature_c"),
            "transformer": get("transformer_temperature_c"),
        },
    }


def split(fields: dict) -> tuple[float, float, float] | None:
    """Divide the house power among sun, battery and grid."""
    house, solar = number(fields.get("load_power_w")), number(fields.get("pv_power_w"))
    if house is None or solar is None:
        return None
    measured = number(fields.get("grid_power_w"))
    if on_grid(fields):
        if measured is None:
            return 0.0, 0.0, house
        # The meters do not match exactly; the panels cannot give more than they produce.
        sun = min(solar, max(0.0, house - max(0.0, measured)))
        return sun, 0.0, house - sun
    sun = min(solar, house) if solar >= SUN_W else 0.0
    return sun, house - sun, 0.0


def summarize_day(rows: list[dict], counters: list[dict], midnight: int, now: float) -> dict:
    windows = {}
    for row in rows:
        source = windows.setdefault(row["_time"], {}).setdefault(row["_measurement"], {})
        source[row["_field"]] = row["_value"]
    hours = [[] for _ in range(24)]
    for moment, sources in windows.items():
        for name in (LIVE, CLOUD):
            parts = split(sources.get(name, {}))
            hour = (moment - midnight) // 3600
            if parts and 0 <= hour < 24:
                hours[hour].append((*parts, number(sources[name]["pv_power_w"])))
                break
    means = [[sum(c) / len(samples) for c in zip(*samples)] if samples else None for samples in hours]

    energy = {row["_field"]: number(row["_value"]) for row in counters}
    elapsed = [min(1.0, max(0.0, (now - midnight) / 3600 - hour)) for hour in range(24)]

    def kwh(counter, pick):
        if energy.get(counter) is not None:
            return round(energy[counter], 1)
        return round(sum(pick(m) * e for m, e in zip(means, elapsed) if m) / 1000, 1)

    return {
        "hours": [
            {"sun": round(m[0]), "battery": round(m[1]), "grid": round(m[2])} if m else None
            for m in means
        ],
        "solar_kwh": kwh("pv_energy_total_kwh", lambda m: m[3]),
        "house_kwh": kwh("load_energy_total_kwh", lambda m: sum(m[:3])),
        "grid_kwh": kwh("load_grid_energy_total_kwh", lambda m: m[2]),
    }


def local_midnight(now: float, zone) -> int:
    local = datetime.fromtimestamp(now, zone)
    return int(local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


class App:
    def __init__(self, database, devices: list[str], zone, *, clock=time.time):
        self._database = database
        self.devices = devices
        self._zone = zone
        self._clock = clock
        self._cache = {}
        self._lock = threading.Lock()

    def now(self, device: str):
        # Ages must be right even when the answer comes from the cache.
        rows = self._cached(("now", device), CACHE_NOW_S, lambda: self._now_rows(device))
        return summarize_now(rows, self._clock())

    def day(self, device: str, date: str | None = None):
        """One day by hours. Without a date, today so far; otherwise one of the last HISTORY_DAYS.

        Raises UnknownDay for any other date."""
        today = self._today()
        wanted = today if date is None else self._history_date(date, today)
        if wanted == today:
            key, seconds, end = ("day", device), CACHE_DAY_S, None
        else:
            key, seconds, end = ("day", device, wanted), CACHE_PAST_S, self._midnight(wanted + timedelta(days=1))
        return self._cached(key, seconds, lambda: self._day(device, wanted, end))

    def days(self, device: str):
        """Daily totals for the last HISTORY_DAYS, oldest first, today last."""
        today = self._today()
        dates = [today - timedelta(days=back) for back in range(HISTORY_DAYS - 1, -1, -1)]
        totals = []
        for date in dates:
            day = self.day(device, None if date == today else date.isoformat())
            totals.append({key: day[key] for key in ("date", "solar_kwh", "house_kwh", "grid_kwh")})
        return totals

    def _today(self) -> Date:
        return datetime.fromtimestamp(self._clock(), self._zone).date()

    def _midnight(self, date: Date) -> int:
        return int(datetime(date.year, date.month, date.day, tzinfo=self._zone).timestamp())

    @staticmethod
    def _history_date(text: str, today: Date) -> Date:
        try:
            date = datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError:
            raise UnknownDay(text) from None
        # strptime also accepts 2027-1-3; only the exact form is a valid address.
        if date.isoformat() != text or not 0 <= (today - date).days < HISTORY_DAYS:
            raise UnknownDay(text)
        return date

    def _cached(self, key, seconds, load):
        with self._lock:
            expires, value = self._cache.get(key, (0, None))
            if self._clock() >= expires:
                value = load()
                self._cache[key] = (self._clock() + seconds, value)
            return value

    def _now_rows(self, device):
        return self._database.query(
            f"""  |> range(start: -1d)
  |> filter(fn: (r) => r._measurement == "{CLOUD}" or r._measurement == "{LIVE}")
  |> filter(fn: (r) => r.device == "{device}")
  |> last()
  |> toString()
  |> keep(columns: ["_time", "_measurement", "_field", "_value"])"""
        )

    def _day(self, device, date: Date, end: int | None):
        now = self._clock() if end is None else end
        midnight = self._midnight(date)
        stop = "" if end is None else f", stop: {end}"
        source = f"""  |> range(start: {midnight}{stop})
  |> filter(fn: (r) => r._measurement == "{CLOUD}" or r._measurement == "{LIVE}")
  |> filter(fn: (r) => r.device == "{device}")
"""

        def windows(names, function):
            wanted = " or ".join(f'r._field == "{name}"' for name in names)
            return self._database.query(
                f"""{source}  |> filter(fn: (r) => {wanted})
  |> aggregateWindow(every: {WINDOW_S}s, fn: {function}, timeSrc: "_start", createEmpty: false)
  |> toString()
  |> keep(columns: ["_time", "_measurement", "_field", "_value"])"""
            )

        rows = windows(("load_power_w", "pv_power_w", "grid_power_w"), "mean")
        rows += windows(("operating_mode", "machine_state"), "last")
        counters = self._database.query(
            f"""{source}  |> filter(fn: (r) => r._field =~ /^(load|load_grid|pv)_energy_total_kwh$/)
  |> group(columns: ["_field"])
  |> spread()
  |> keep(columns: ["_field", "_value"])"""
        )
        return {"date": date.isoformat(), **summarize_day(rows, counters, midnight, now)}


class Handler(BaseHTTPRequestHandler):
    app: App
    timeout = 20

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path in FILES:
            name, kind = FILES[url.path]
            return self._send(200, (ROOT / name).read_bytes(), kind)
        if url.path == "/api/devices":
            return self._json(200, self.app.devices)
        query = urllib.parse.parse_qs(url.query)
        device = query.get("device", [""])[0]
        date = query.get("date", [None])[0]
        actions = {
            "/api/now": lambda: self.app.now(device),
            "/api/day": lambda: self.app.day(device, date),
            "/api/days": lambda: self.app.days(device),
        }
        action = actions.get(url.path)
        if action is None or device not in self.app.devices:
            return self._json(404, {"error": "not found"})
        try:
            result = action()
        except UnknownDay:
            return self._json(404, {"error": "not found"})
        except (OSError, ValueError) as error:
            log.warning("query failed: %s", type(error).__name__)
            return self._json(503, {"error": "database unavailable"})
        return self._json(200 if result else 503, result or {"error": "no data"})

    def _json(self, status, value):
        self._send(status, json.dumps(value).encode(), "application/json")

    def _send(self, status, body, kind):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache" if status == 200 else "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        """Every phone polls, so requests are not logged."""


def make_server(app: App, host: str, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), type("BoundHandler", (Handler,), {"app": app}))
    server.daemon_threads = True
    return server
