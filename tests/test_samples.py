import unittest
from zoneinfo import ZoneInfo

from solar_monitor.api import Device
from solar_monitor.samples import UnknownDevice, parse_day, to_line

ZONE = ZoneInfo("America/Guayaquil")
HOME = Device("S1", "P1", 2376, 1, "Solar Home")
NICKO = Device("S2", "P2", 2548, 1, "SolarNicko")


def payload(titles, *rows):
    return {"title": [{"title": t} for t in titles], "row": [{"field": list(r)} for r in rows]}


class ParseDayTest(unittest.TestCase):
    def test_local_time_becomes_utc(self):
        data = payload(["Timestamp", "PV Power"], ["2026-12-16 14:53:24", "231"])
        sample = parse_day(data, HOME, "2026-12-16", ZONE).samples[0]
        self.assertEqual(sample.timestamp, 1797450804)  # 2026-12-16T19:53:24Z
        self.assertEqual(sample.fields, {"pv_power_w": 231.0})

    def test_missing_or_invalid_values_stay_absent_and_real_zero_is_kept(self):
        data = payload(
            ["Timestamp", "PV Power", "Grid Power", "Grid Voltage", "Load Percent"],
            ["2026-12-16 00:00:00", "0", "", "nan", "-"],
        )
        parsed = parse_day(data, HOME, "2026-12-16", ZONE)
        self.assertEqual(parsed.samples[0].fields, {"pv_power_w": 0.0})
        self.assertIn("Output Active Power", parsed.missing_titles)

    def test_modes_are_normalized_across_models(self):
        nicko = payload(
            ["Timestamp", "The current state of the machine"], ["2026-12-16 00:00:00", "contravariant"]
        )
        home = payload(["Timestamp", "Operating mode"], ["2026-12-16 00:00:00", "Mains Mode"])
        self.assertEqual(
            parse_day(nicko, NICKO, "2026-12-16", ZONE).samples[0].fields["operating_mode"], "inverter"
        )
        self.assertEqual(
            parse_day(home, HOME, "2026-12-16", ZONE).samples[0].fields["operating_mode"], "mains"
        )

    def test_battery_current_is_negative_while_charging_on_every_model(self):
        # Devcode 2376 reports charging as positive; devcode 2548 already uses the stored sign.
        home = payload(["Timestamp", "Battery Current"],
                       ["2026-12-18 11:20:00", "48.3"], ["2026-12-18 11:21:00", "0.0"])
        nicko = payload(["Timestamp", "Battery current"], ["2026-12-18 11:20:00", "-16.1"])
        samples = parse_day(home, HOME, "2026-12-18", ZONE).samples
        self.assertEqual([s.fields["battery_current_a"] for s in samples], [-48.3, 0.0])
        self.assertEqual(to_line("inverter", {}, samples[1].fields, 1), "inverter battery_current_a=0.0 1")
        self.assertEqual(
            parse_day(nicko, NICKO, "2026-12-18", ZONE).samples[0].fields["battery_current_a"], -16.1
        )

    def test_rows_are_sorted_deduplicated_and_limited_to_the_day(self):
        data = payload(
            ["Timestamp", "PV Power"],
            ["2026-12-16 00:05:00", "2"],
            ["2026-12-16 00:00:00", "1"],
            ["2026-12-16 00:05:00", "3"],
            ["2026-12-15 23:59:00", "9"],
            ["2026-12-16 00:10:00"],
        )
        samples = parse_day(data, HOME, "2026-12-16", ZONE).samples
        self.assertEqual([s.fields["pv_power_w"] for s in samples], [1.0, 3.0])

    def test_empty_day_and_unknown_model(self):
        self.assertEqual(parse_day({}, HOME, "2026-12-16", ZONE).samples, [])
        with self.assertRaises(UnknownDevice):
            parse_day({}, Device("S", "P", 1, 1, "X"), "2026-12-16", ZONE)


class LineProtocolTest(unittest.TestCase):
    def test_tags_strings_and_types_are_encoded(self):
        line = to_line("m", {"device": "Solar Home"}, {"a": 1, "b": 'x "y"', "c": True}, 5)
        self.assertEqual(line, 'm,device=Solar\\ Home a=1.0,b="x \\"y\\"",c=true 5')
