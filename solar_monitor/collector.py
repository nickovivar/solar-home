"""Collection rules: what to fetch, when a day is finished, how failures isolate."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import state
from .api import ApiError, Client, Device, Session, Unavailable
from .influx import WriteError
from .mapping import LEVEL_FROM_LIVE_VIEW, SETTINGS_FROM_PORTAL
from .samples import UnknownDevice, parse_day, to_line

log = logging.getLogger("solar_monitor")

# A finished day is read once more after this hour, so late uploads are kept.
SETTLE_HOUR = 6
INITIAL_DAYS = 7
PENDING_PER_RUN = 3
SESSION_MARGIN = 3600
# With fast devices, the rest and the unfinished days wait for a full run. The
# margin below five minutes absorbs the timer's jitter.
FULL_EVERY_S = 290
# A fast run stores only these last seconds of the day; a full run stores it all.
RECENT_S = 3600
DEVICE_ERRORS = (ApiError, Unavailable, UnknownDevice, WriteError, ValueError, KeyError)


@dataclass
class Result:
    device: Device
    day: str
    samples: int = 0
    newest: int | None = None
    missing_titles: tuple[str, ...] = ()
    error: str | None = None


class Collector:
    def __init__(
        self, client: Client, writer, state_path: Path, zone: ZoneInfo, now=None, fast=()
    ):
        self._client = client
        self._writer = writer
        self._path = state_path
        self._zone = zone
        self._now = now or (lambda: datetime.now(zone))
        self._state = state.load(state_path)
        self._session: Session | None = None
        self._cached = False
        self._fast = frozenset(fast)

    def collect(self) -> list[Result]:
        """Read today for every device first, then catch up unfinished days.

        With fast devices, the runs between two full ones read only those.
        """
        started = self._now()
        today = started.date()
        devices = self._open_session().devices
        full = self._is_full_run(started)
        if not full:
            devices = tuple(device for device in devices if device.alias in self._fast)
        results = [self._collect_day(device, today, recent=not full) for device in devices]
        # A device whose day just failed is skipped: its retries already spent the time.
        working = [r.device for r in results if not r.error]
        self._write_levels(working, started)
        if full:
            self._write_settings(working, started)
        for device in devices if full else ():
            for day in self._pending_days(device, today)[:PENDING_PER_RUN]:
                result = self._collect_day(device, day)
                results.append(result)
                if result.error:
                    break
                if self._is_settled(day):
                    self._mark_finished(device, day)
        self._write_health(devices, results, today, started)
        return results

    def backfill(self, first: date, last: date, pause) -> list[Result]:
        """Read an explicit range without touching the daily progress."""
        results = []
        for device in self._open_session().devices:
            day = first
            while day <= last:
                result = self._collect_day(device, day)
                results.append(result)
                log.info(
                    "%s %s samples=%d %s", device.alias, day, result.samples, result.error or "ok"
                )
                pause()
                day += timedelta(days=1)
        return results

    def _open_session(self, force: bool = False) -> Session:
        cached = None if force else self._state.get("session")
        if cached:
            try:
                session = Session.from_dict(cached)
            except (KeyError, TypeError, ValueError):
                session = None
            if session and session.expires_at - SESSION_MARGIN > self._now().timestamp():
                self._session, self._cached = session, True
                return session
        self._session, self._cached = self._client.login(), False
        self._state["session"] = self._session.to_dict()
        state.save(self._path, self._state)
        return self._session

    def _fetch(self, device: Device, day: str) -> dict:
        try:
            return self._client.day(self._session, device, day)
        except ApiError:
            # The docs do not say which code means "expired", so any API error
            # on a cached session earns exactly one fresh login.
            if not self._cached:
                raise
            self._open_session(force=True)
            return self._client.day(self._session, device, day)

    def _is_full_run(self, started: datetime) -> bool:
        if not self._fast:
            return True
        if 0 <= started.timestamp() - self._state.get("full_run", 0) < FULL_EVERY_S:
            return False
        self._state["full_run"] = int(started.timestamp())
        state.save(self._path, self._state)
        return True

    def _collect_day(self, device: Device, day: date, recent: bool = False) -> Result:
        text = day.isoformat()
        result = Result(device, text)
        try:
            parsed = parse_day(self._fetch(device, text), device, text, self._zone)
            tags = {"device": device.alias, "sn": device.sn}
            samples = parsed.samples
            if recent and samples:
                samples = [
                    s for s in samples if s.timestamp >= samples[-1].timestamp - RECENT_S
                ]
            self._writer.write([to_line("inverter", tags, s.fields, s.timestamp) for s in samples])
        except DEVICE_ERRORS as error:
            result.error = f"{type(error).__name__}: {error}"
            return result
        result.samples = len(parsed.samples)
        result.newest = parsed.samples[-1].timestamp if parsed.samples else None
        result.missing_titles = tuple(parsed.missing_titles)
        return result

    def _write_levels(self, devices, started: datetime) -> None:
        """Store the live charge level of models whose day data lacks it."""
        for device in devices:
            if device.devcode not in LEVEL_FROM_LIVE_VIEW:
                continue
            try:
                level = self._client.battery_level(self._session, device)
                if level is not None:
                    tags = {"device": device.alias, "sn": device.sn}
                    fields = {"battery_soc_percent": level}
                    self._writer.write([to_line("inverter", tags, fields, int(started.timestamp()))])
            except DEVICE_ERRORS as error:
                log.warning("%s: no battery level: %s", device.alias, type(error).__name__)

    def _write_settings(self, devices, started: datetime) -> None:
        """Store the battery limits of models that only expose them as settings."""
        for device in devices:
            fields = {}
            for field_id, name in SETTINGS_FROM_PORTAL.get(device.devcode, {}).items():
                try:
                    value = self._client.setting(self._session, device, field_id)
                except DEVICE_ERRORS as error:
                    log.warning("%s: no %s: %s", device.alias, name, type(error).__name__)
                    continue
                if value is not None:
                    fields[name] = value
            if fields:
                tags = {"device": device.alias, "sn": device.sn}
                try:
                    self._writer.write([to_line("inverter", tags, fields, int(started.timestamp()))])
                except WriteError as error:
                    log.warning("%s: limits not stored: %s", device.alias, error)

    def _pending_days(self, device: Device, today: date) -> list[date]:
        saved = self._state.get("finished", {}).get(device.sn)
        finished = (
            date.fromisoformat(saved) if saved else today - timedelta(days=INITIAL_DAYS + 1)
        )
        return [
            finished + timedelta(days=offset)
            for offset in range(1, (today - finished).days)
        ]

    def _is_settled(self, day: date) -> bool:
        settled = datetime.combine(day + timedelta(days=1), time(SETTLE_HOUR), self._zone)
        return self._now() >= settled

    def _mark_finished(self, device: Device, day: date) -> None:
        self._state.setdefault("finished", {})[device.sn] = day.isoformat()
        state.save(self._path, self._state)

    def _write_health(self, devices, results, today: date, started: datetime) -> None:
        """Record each run so dashboards and alerts can tell stale from fine."""
        now = self._now()
        lines = []
        for device in devices:
            own = [item for item in results if item.device.sn == device.sn]
            current = next(item for item in own if item.day == today.isoformat())
            fields = {
                "ok": not any(item.error for item in own),
                "samples_today": current.samples,
                "missing_columns": len(current.missing_titles),
                "failed_attempts": self._client.failed_attempts,
                "duration_s": (now - started).total_seconds(),
            }
            if current.newest is not None:
                fields["sample_age_s"] = now.timestamp() - current.newest
            tags = {"device": device.alias, "sn": device.sn}
            lines.append(to_line("collector_run", tags, fields, int(now.timestamp())))
        self._writer.write(lines)
