import stat
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from solar_monitor import state
from solar_monitor.api import ApiError, Device, Session, Unavailable
from solar_monitor.collector import INITIAL_DAYS, PENDING_PER_RUN, Collector
from solar_monitor.influx import DryRunWriter, WriteError

ZONE = ZoneInfo("America/Guayaquil")
HOME = Device("S1", "P1", 2376, 1, "Solar Home")
NICKO = Device("S2", "P2", 2548, 1, "SolarNicko")
COLUMNS = {2376: "PV Power", 2548: "Solar total panel power"}


class FakeClient:
    def __init__(self, devices=(HOME,)):
        self.devices = tuple(devices)
        self.logins = 0
        self.calls = []
        self.failures = {}
        self.failed_attempts = 0
        self.levels = []
        self.level = 64.0
        self.settings = {"bat_eybond_ctrl_71": 44.0, "bat_eybond_ctrl_73": 42.0}
        self.setting_calls = []

    def login(self):
        self.logins += 1
        return Session(f"T{self.logins}", "S", 4e9, self.devices)

    def day(self, session, device, day):
        self.calls.append((device.sn, day))
        errors = self.failures.get((device.sn, day)) or self.failures.get(device.sn)
        if errors:
            raise errors.pop(0)
        return {
            "title": [{"title": "Timestamp"}, {"title": COLUMNS[device.devcode]}],
            "row": [{"field": [f"{day} 00:00:00", "5"]}],
        }

    def battery_level(self, session, device):
        self.levels.append(device.sn)
        if isinstance(self.level, Exception):
            raise self.level
        return self.level

    def setting(self, session, device, field_id):
        self.setting_calls.append((device.sn, field_id))
        value = self.settings.get(field_id)
        if isinstance(value, Exception):
            raise value
        return value


class CollectorTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "state.json"
        self.client = FakeClient()
        self.writer = DryRunWriter()

    def run_at(self, text, writer=None):
        now = datetime.fromisoformat(text).replace(tzinfo=ZONE)
        collector = Collector(self.client, writer or self.writer, self.path, ZONE, lambda: now)
        self.client.calls.clear()
        return collector.collect()

    def test_battery_level_is_stored_only_for_models_without_it(self):
        self.client = FakeClient((HOME, NICKO))
        self.run_at("2026-12-18T11:30:00")
        self.assertEqual(self.client.levels, ["S1"])
        levels = [line for line in self.writer.lines if "battery_soc_percent" in line]
        self.assertEqual(levels, ["inverter,device=Solar\\ Home,sn=S1 battery_soc_percent=64.0 1797611400"])

    def test_battery_limits_are_stored_on_full_runs_only(self):
        self.client.devices = (HOME, NICKO)
        self.run_fast("2026-12-18T11:30:00")
        self.assertEqual(
            self.client.setting_calls, [("S1", "bat_eybond_ctrl_71"), ("S1", "bat_eybond_ctrl_73")]
        )
        limits = [line for line in self.writer.lines if "setting_" in line]
        self.assertEqual(limits, [
            "inverter,device=Solar\\ Home,sn=S1 "
            "setting_battery_cutoff_v=42.0,setting_battery_to_grid_v=44.0 1797611400"
        ])
        self.client.setting_calls.clear()
        self.run_fast("2026-12-18T11:31:00")
        self.assertEqual(self.client.setting_calls, [])

    def test_one_missing_limit_keeps_the_other(self):
        self.client.settings["bat_eybond_ctrl_71"] = Unavailable("down")
        results = self.run_at("2026-12-18T11:30:00")
        self.assertTrue(results and all(result.error is None for result in results))
        limits = [line for line in self.writer.lines if "setting_" in line]
        self.assertEqual(len(limits), 1)
        self.assertIn(" setting_battery_cutoff_v=42.0 ", limits[0])

    def test_missing_battery_level_does_not_fail_the_run(self):
        self.client.level = Unavailable("down")
        results = self.run_at("2026-12-18T11:30:00")
        self.assertTrue(results and all(result.error is None for result in results))
        self.assertFalse([line for line in self.writer.lines if "battery_soc_percent" in line])

    def finished(self):
        return state.load(self.path).get("finished", {}).get("S1")

    def set_finished(self, day):
        data = state.load(self.path)
        data["finished"] = {"S1": day}
        state.save(self.path, data)

    def days(self):
        return [day for _, day in self.client.calls]

    def test_first_run_reads_today_then_starts_the_initial_window(self):
        self.run_at("2026-12-16T12:00:00")
        self.assertEqual(self.days(), ["2026-12-16", "2026-12-09", "2026-12-10", "2026-12-11"])
        self.assertEqual((INITIAL_DAYS, PENDING_PER_RUN), (7, 3))

    def test_yesterday_is_reread_until_it_settles(self):
        self.set_finished("2026-12-14")
        self.run_at("2026-12-16T05:59:00")
        self.assertEqual(self.days(), ["2026-12-16", "2026-12-15"])
        self.assertEqual(self.finished(), "2026-12-14")
        self.run_at("2026-12-16T06:00:00")
        self.assertEqual(self.finished(), "2026-12-15")
        self.run_at("2026-12-16T06:05:00")
        self.assertEqual(self.days(), ["2026-12-16"])

    def test_long_outage_is_caught_up_over_several_runs(self):
        self.set_finished("2026-12-10")
        self.run_at("2026-12-16T12:00:00")
        self.run_at("2026-12-16T12:05:00")
        self.assertEqual(self.finished(), "2026-12-15")

    def test_failed_day_stays_pending(self):
        self.set_finished("2026-12-13")
        self.client.failures[("S1", "2026-12-14")] = [Unavailable("down")]
        results = self.run_at("2026-12-16T12:00:00")
        self.assertTrue(any(item.error for item in results))
        self.assertEqual(self.finished(), "2026-12-13")
        self.assertIn("ok=false", self.writer.lines[-1])

    def test_unsaved_points_do_not_advance_progress(self):
        class Broken(DryRunWriter):
            def write(self, lines):
                raise WriteError("down")

        self.set_finished("2026-12-14")
        with self.assertRaises(WriteError):
            self.run_at("2026-12-16T12:00:00", Broken())
        self.assertEqual(self.finished(), "2026-12-14")

    def test_one_device_failing_does_not_stop_the_other(self):
        self.client = FakeClient([HOME, NICKO])
        self.client.failures["S1"] = [Unavailable("down") for _ in range(9)]
        self.run_at("2026-12-16T12:00:00")
        points = [line for line in self.writer.lines if line.startswith("inverter")]
        self.assertTrue(points)
        self.assertTrue(all("device=SolarNicko" in line for line in points))

    def run_fast(self, text):
        now = datetime.fromisoformat(text).replace(tzinfo=ZONE)
        collector = Collector(
            self.client, self.writer, self.path, ZONE, lambda: now, fast=("Solar Home",)
        )
        self.client.calls.clear()
        self.writer.lines.clear()
        return collector.collect()

    def test_fast_devices_are_read_every_run_and_the_rest_every_five_minutes(self):
        self.client.devices = (HOME, NICKO)
        state.save(self.path, {"finished": {"S1": "2026-12-14", "S2": "2026-12-14"}})
        today, yesterday = "2026-12-16", "2026-12-15"
        everything = [("S1", today), ("S2", today), ("S1", yesterday), ("S2", yesterday)]
        self.run_fast("2026-12-16T03:00:02")
        self.assertEqual(self.client.calls, everything)
        for minute in (1, 2, 3, 4):
            self.run_fast(f"2026-12-16T03:0{minute}:00")
            self.assertEqual(self.client.calls, [("S1", today)])
            health = [line for line in self.writer.lines if line.startswith("collector_run")]
            self.assertEqual(len(health), 1)
            self.assertIn("Solar\\ Home", health[0])
        self.run_fast("2026-12-16T03:05:00")
        self.assertEqual(self.client.calls, everything)

    def test_fast_runs_store_only_the_last_hour(self):
        def day(session, device, text):
            rows = [{"field": [f"{text} {hour:02}:30:00", "5"]} for hour in range(12)]
            return {"title": [{"title": "Timestamp"}, {"title": "PV Power"}], "row": rows}

        self.client.day = day
        self.client.level = None
        self.client.settings = {}
        self.set_finished("2026-12-15")
        stored = lambda: sum(line.startswith("inverter") for line in self.writer.lines)
        self.run_fast("2026-12-16T11:35:00")
        self.assertEqual(stored(), 12)
        results = self.run_fast("2026-12-16T11:36:00")
        self.assertEqual(stored(), 2)
        self.assertEqual(results[0].samples, 12)

    def test_session_is_cached_and_renewed_once_on_api_error(self):
        self.set_finished("2026-12-15")
        self.run_at("2026-12-16T12:00:00")
        self.run_at("2026-12-16T12:05:00")
        self.assertEqual(self.client.logins, 1)
        self.client.failures["S1"] = [ApiError("day", 10, "expired")]
        results = self.run_at("2026-12-16T12:10:00")
        self.assertEqual(self.client.logins, 2)
        self.assertIsNone(results[0].error)

    def test_health_reports_sample_age_and_state_is_private(self):
        self.set_finished("2026-12-15")
        self.run_at("2026-12-16T00:10:00")
        health = self.writer.lines[-1]
        self.assertIn("sample_age_s=600.0", health)
        self.assertIn("ok=true", health)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_backfill_reads_the_range_and_leaves_progress_alone(self):
        self.set_finished("2026-12-15")
        Collector(self.client, self.writer, self.path, ZONE).backfill(
            date(2026, 1, 1), date(2026, 1, 3), lambda: None
        )
        self.assertEqual(self.days(), ["2026-01-01", "2026-01-02", "2026-01-03"])
        self.assertEqual(self.finished(), "2026-12-15")
