import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from solar_monitor import web

NOW = 1_800_000_000
LIVE = {
    "load_power_w": 474, "pv_power_w": 1512, "battery_voltage_v": 56.7, "battery_current_a": -16.1,
    "battery_soc_percent": 90, "machine_state": 3, "load_l1_power_w": 422, "load_l2_power_w": 52,
    "setting_battery_to_grid_v": 43.6, "setting_grid_to_battery_v": 57.6,
    "inverter_temperature_c": 48.1,
}
HOME = {
    "load_power_w": 501, "pv_power_w": 372, "grid_power_w": 138, "battery_voltage_v": 53.9,
    "battery_current_a": 0, "operating_mode": "mains",
}


def rows(measurement, fields, age=4):
    return [
        {"_measurement": measurement, "_field": k, "_value": str(v), "_time": NOW - age}
        for k, v in fields.items()
    ]


class NowTest(unittest.TestCase):
    def test_sun_powers_the_house_and_charges_the_battery(self):
        result = web.summarize_now(rows("inverter_live", LIVE), NOW)
        self.assertEqual((result["state"], result["source"], result["age_s"]), ("sun", "usb", 4))
        self.assertEqual((result["house_w"], result["solar_w"], result["grid_w"]), (474, 1512, 0))
        self.assertEqual(result["battery_w"], -913)
        self.assertEqual(result["limit_low_v"], 43.6)

    def test_battery_and_mixed_states(self):
        night = {**LIVE, "pv_power_w": 0, "battery_current_a": 16.5, "battery_voltage_v": 50.0}
        self.assertEqual(web.summarize_now(rows("inverter_live", night), NOW)["state"], "battery")
        dusk = {**LIVE, "pv_power_w": 200, "battery_current_a": 6}
        self.assertEqual(web.summarize_now(rows("inverter_live", dusk), NOW)["state"], "sun_battery")

    def test_grid_carries_the_whole_house_even_with_sun(self):
        result = web.summarize_now(rows("inverter_live", {**LIVE, "machine_state": 2}), NOW)
        self.assertEqual((result["state"], result["grid_w"]), ("grid", 474))

    def test_no_output_is_not_reported_as_grid(self):
        off = {**LIVE, "machine_state": 1, "load_power_w": 0}
        result = web.summarize_now(rows("inverter_live", off), NOW)
        self.assertEqual((result["state"], result["grid_w"]), ("off", 0))

    def test_newest_source_wins_without_mixing_values(self):
        cloud = {**LIVE, "load_power_w": 300, "operating_mode": "mains"}
        cloud.pop("machine_state")
        both = rows("inverter_live", LIVE, age=900) + rows("inverter", cloud, age=400)
        result = web.summarize_now(both, NOW)
        self.assertEqual((result["source"], result["age_s"]), ("cloud", 400))
        self.assertEqual((result["state"], result["house_w"]), ("grid", 300))

    def test_measured_grid_power_is_used_when_available(self):
        result = web.summarize_now(rows("inverter", HOME), NOW)
        self.assertEqual((result["state"], result["grid_w"]), ("sun_grid", 138))
        self.assertIsNone(result["soc_percent"])

    def test_bypass_counts_as_grid(self):
        # Seen on Solar Home once its battery disconnected: the grid goes straight to the house.
        bypass = {**HOME, "operating_mode": "bypass mode", "pv_power_w": 0, "grid_power_w": 452,
                  "load_power_w": 459, "battery_voltage_v": 12.0}
        result = web.summarize_now(rows("inverter", bypass), NOW)
        self.assertEqual((result["state"], result["grid_w"]), ("grid", 452))
        self.assertEqual(web.split(bypass), (0.0, 0.0, 459.0))

    def test_no_data(self):
        self.assertIsNone(web.summarize_now([], NOW))


class DayTest(unittest.TestCase):
    ZONE = ZoneInfo("America/Guayaquil")
    MIDNIGHT = int(datetime(2026, 12, 17, 5, tzinfo=timezone.utc).timestamp())

    def window(self, hour, minute, fields, measurement="inverter"):
        at = self.MIDNIGHT + hour * 3600 + minute * 60
        return [
            {"_measurement": measurement, "_field": k, "_value": str(v), "_time": at}
            for k, v in fields.items()
        ]

    def test_splits_each_hour_by_source(self):
        data = (
            self.window(0, 0, {"load_power_w": 100, "pv_power_w": 0, "operating_mode": "inverter"})
            + self.window(1, 0, {"load_power_w": 90, "pv_power_w": 500, "operating_mode": "mains"})
            + self.window(2, 0, {"load_power_w": 400, "pv_power_w": 300, "machine_state": 3},
                          "inverter_live")
        )
        day = web.summarize_day(data, [], self.MIDNIGHT, self.MIDNIGHT + 3 * 3600)
        self.assertEqual(day["hours"][0], {"sun": 0, "battery": 100, "grid": 0})
        self.assertEqual(day["hours"][1], {"sun": 0, "battery": 0, "grid": 90})
        self.assertEqual(day["hours"][2], {"sun": 300, "battery": 100, "grid": 0})
        self.assertIsNone(day["hours"][3])
        self.assertEqual(len(day["hours"]), 24)

    def test_live_window_replaces_the_cloud_one(self):
        data = self.window(0, 0, {"load_power_w": 100, "pv_power_w": 0, "operating_mode": "inverter"})
        data += self.window(0, 0, {"load_power_w": 200, "pv_power_w": 0, "machine_state": 3},
                            "inverter_live")
        day = web.summarize_day(data, [], self.MIDNIGHT, self.MIDNIGHT + 3600)
        self.assertEqual(day["hours"][0]["battery"], 200)

    def test_meter_mismatch_at_night_is_not_counted_as_sun(self):
        night = {"load_power_w": 900, "pv_power_w": 0, "grid_power_w": 810, "operating_mode": "mains"}
        day = web.summarize_day(self.window(3, 0, night), [], self.MIDNIGHT, self.MIDNIGHT + 14400)
        self.assertEqual(day["hours"][3], {"sun": 0, "battery": 0, "grid": 900})

    def test_energy_comes_from_counters_when_they_exist(self):
        counters = [
            {"_field": "load_energy_total_kwh", "_value": "2.3"},
            {"_field": "load_grid_energy_total_kwh", "_value": "0"},
            {"_field": "pv_energy_total_kwh", "_value": "5.1"},
        ]
        day = web.summarize_day([], counters, self.MIDNIGHT, self.MIDNIGHT + 60)
        self.assertEqual((day["house_kwh"], day["grid_kwh"], day["solar_kwh"]), (2.3, 0, 5.1))

    def test_energy_is_integrated_without_counters(self):
        data = []
        for hour in range(2):
            data += self.window(hour, 0, {"load_power_w": 600, "pv_power_w": 400,
                                          "grid_power_w": 200, "operating_mode": "mains"})
        day = web.summarize_day(data, [], self.MIDNIGHT, self.MIDNIGHT + 5400)
        self.assertEqual(day["hours"][0], {"sun": 400, "battery": 0, "grid": 200})
        self.assertEqual((day["house_kwh"], day["grid_kwh"], day["solar_kwh"]), (0.9, 0.3, 0.6))

    def test_midnight_is_local(self):
        self.assertEqual(web.local_midnight(self.MIDNIGHT + 3600, self.ZONE), self.MIDNIGHT)
        self.assertEqual(web.local_midnight(self.MIDNIGHT - 1, self.ZONE), self.MIDNIGHT - 86400)


class FakeDatabase:
    def __init__(self):
        self.queries, self.error = [], None

    def query(self, text):
        self.queries.append(text)
        if self.error:
            raise self.error
        return rows("inverter_live", LIVE)


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.database = FakeDatabase()
        self.clock = [NOW]
        app = web.App(self.database, ["SolarNicko", "Solar Home"], DayTest.ZONE, clock=lambda: self.clock[0])
        self.server = web.make_server(app, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def get(self, path, method="GET"):
        request = urllib.request.Request(self.base + path, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as reply:
                return reply.status, reply.headers, reply.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.headers, error.read()

    def test_serves_the_page_and_every_file_it_names(self):
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        for name in web.FILES:
            self.assertEqual(self.get(name)[0], 200, name)

    def test_now_and_devices(self):
        status, _, body = self.get("/api/now?device=SolarNicko")
        self.assertEqual((status, json.loads(body)["house_w"]), (200, 474))
        self.assertEqual(json.loads(self.get("/api/devices")[2]), ["SolarNicko", "Solar Home"])

    def test_many_phones_share_one_query(self):
        for _ in range(5):
            self.get("/api/now?device=SolarNicko")
        self.assertEqual(len(self.database.queries), 1)

    def test_rejects_unknown_devices_paths_and_writes(self):
        self.assertEqual(self.get("/api/now?device=x%22)")[0], 404)
        self.assertEqual(self.get("/../solar_monitor/web.py")[0], 404)
        self.assertEqual(self.get("/", method="POST")[0], 501)
        self.assertEqual(self.database.queries, [])

    def test_day_of_a_past_date_queries_only_that_day(self):
        # NOW is 2027-01-15 03:00 in Guayaquil; 2027-01-13 runs from 05:00 UTC to 05:00 UTC the next day.
        status, _, body = self.get("/api/day?device=SolarNicko&date=2027-01-13")
        self.assertEqual(status, 200)
        day = json.loads(body)
        self.assertEqual((day["date"], len(day["hours"])), ("2027-01-13", 24))
        start = int(datetime(2027, 1, 13, 5, tzinfo=timezone.utc).timestamp())
        self.assertTrue(self.database.queries)
        for query in self.database.queries:
            self.assertIn(f"range(start: {start}, stop: {start + 86400})", query)

    def test_day_without_date_is_still_today(self):
        status, _, body = self.get("/api/day?device=SolarNicko")
        self.assertEqual((status, json.loads(body)["date"]), (200, "2027-01-15"))
        start = int(datetime(2027, 1, 15, 5, tzinfo=timezone.utc).timestamp())
        self.assertIn(f"range(start: {start})", self.database.queries[0])

    def test_day_outside_the_last_seven_days_is_rejected(self):
        for date in ("2027-01-08", "2027-01-16", "2027-1-13", "13/01/2027", "x"):
            self.assertEqual(self.get(f"/api/day?device=SolarNicko&date={date}")[0], 404, date)
        self.assertEqual(self.get("/api/day?device=SolarNicko&date=2027-01-09")[0], 200)
        self.assertEqual(len({q.split("range(")[1].split(")")[0] for q in self.database.queries}), 1)

    def test_days_lists_the_last_seven_totals_oldest_first(self):
        status, _, body = self.get("/api/days?device=SolarNicko")
        self.assertEqual(status, 200)
        days = json.loads(body)
        self.assertEqual([d["date"] for d in days], [f"2027-01-{n:02d}" for n in range(9, 16)])
        self.assertEqual(set(days[0]), {"date", "solar_kwh", "house_kwh", "grid_kwh"})

    def test_finished_days_are_cached_longer_than_today(self):
        self.get("/api/days?device=SolarNicko")
        first = len(self.database.queries)
        self.clock[0] += web.CACHE_DAY_S + 1
        self.get("/api/days?device=SolarNicko")
        self.assertEqual(len(self.database.queries) - first, first // 7)

    def test_database_outage_is_reported_without_details(self):
        self.database.error = OSError("secret host")
        status, _, body = self.get("/api/now?device=SolarNicko")
        self.assertEqual(status, 503)
        self.assertNotIn(b"secret", body)


if __name__ == "__main__":
    unittest.main()
