import struct
import unittest

from solar_monitor import usb
from solar_monitor.influx import WriteError

LIVE = {
    0x0100: 90, 0x0101: 567, 0x0102: 65375, 0x0107: 2709, 0x0108: 55, 0x0109: 1512, 0x010B: 2,
    0x0210: 3, 0x0213: 1239, 0x0214: 0, 0x0215: 6000, 0x0216: 1198, 0x0219: 46, 0x021B: 422,
    0x021C: 565, 0x021F: 13, 0x0220: 400, 0x0221: 486, 0x0222: 499,
    0x022A: 1249, 0x022C: 1201, 0x0230: 7, 0x0232: 52, 0x0234: 91, 0x0236: 2,
    0xF02D: 56, 0xF02E: 25, 0xF02F: 50, 0xF030: 23, 0xF034: 8362, 0xF036: 3363,
    0xF038: 137, 0xF03A: 21554, 0xF048: 21390, 0xE01B: 109, 0xE022: 144,
}


class FakePort:
    """Answers Modbus reads from a register table and records every request."""

    def __init__(self, registers=LIVE, corrupt=0, silent=()):
        self.registers, self.corrupt, self.silent = registers, corrupt, silent
        self.requests, self.reply = [], b""

    def reset_input_buffer(self):
        self.reply = b""

    def write(self, frame):
        self.requests.append(frame)
        unit, function, start, count = struct.unpack(">BBHH", frame[:6])
        if start in self.silent:
            return
        data = b"".join(
            struct.pack(">H", self.registers.get(start + i, 0)) for i in range(count)
        )
        body = bytes([unit, function, len(data)]) + data
        self.reply = body + usb.crc(body)
        if self.corrupt:
            self.corrupt -= 1
            self.reply = self.reply[:-1] + bytes([self.reply[-1] ^ 0xFF])

    def flush(self):
        pass

    def read(self, size):
        chunk, self.reply = self.reply[:size], self.reply[size:]
        return chunk

    def close(self):
        pass


class FakeWriter:
    def __init__(self):
        self.error, self.batches = None, []

    def write(self, lines):
        if self.error:
            raise self.error
        self.batches.append(list(lines))


class InverterTest(unittest.TestCase):
    def inverter(self, port):
        return usb.Inverter(port, sleep=lambda s: None)

    def test_known_request_frame(self):
        self.assertEqual(usb.crc(bytes.fromhex("010300000001")), bytes.fromhex("840a"))

    def test_scales_signs_and_sums_both_lines(self):
        fields = self.inverter(FakePort()).read(usb.FAST)
        self.assertAlmostEqual(fields["battery_voltage_v"], 56.7)
        self.assertAlmostEqual(fields["battery_current_a"], -16.1)
        self.assertEqual(fields["load_l1_power_w"], 422)
        self.assertEqual(fields["load_l2_power_w"], 52)
        self.assertEqual(fields["load_power_w"], 474)
        self.assertEqual(fields["pv_power_w"], 1512)

    def test_counters_temperatures_and_settings(self):
        fields = self.inverter(FakePort()).read(usb.SLOW + usb.SETTINGS)
        self.assertAlmostEqual(fields["load_energy_total_kwh"], 2155.4)
        self.assertAlmostEqual(fields["load_grid_energy_total_kwh"], 2139.0)
        self.assertAlmostEqual(fields["transformer_temperature_c"], 49.9)
        self.assertAlmostEqual(fields["setting_battery_to_grid_v"], 43.6)
        self.assertAlmostEqual(fields["setting_grid_to_battery_v"], 57.6)

    def test_counter_uses_both_words(self):
        fields = self.inverter(FakePort({**LIVE, 0xF03A: 1, 0xF03B: 1})).read(usb.SLOW)
        self.assertAlmostEqual(fields["load_energy_total_kwh"], 6553.7)

    def test_only_the_read_function_is_ever_sent(self):
        port = FakePort()
        self.inverter(port).read(usb.FAST + usb.SLOW + usb.SETTINGS)
        self.assertEqual({frame[1] for frame in port.requests}, {3})

    def test_corrupt_reply_is_retried(self):
        fields = self.inverter(FakePort(corrupt=1)).read(usb.FAST)
        self.assertAlmostEqual(fields["battery_voltage_v"], 56.7)

    def test_pauses_before_every_request(self):
        port, pauses = FakePort(), []
        usb.Inverter(port, sleep=pauses.append).read(usb.FAST)
        self.assertEqual(pauses, [usb.PAUSE_S] * len(port.requests))

    def test_failed_block_is_absent_not_zero(self):
        fields = self.inverter(FakePort(silent=(0x022A,))).read(usb.FAST)
        self.assertIn("battery_voltage_v", fields)
        self.assertNotIn("load_l2_power_w", fields)
        self.assertNotIn("load_power_w", fields)


class BufferTest(unittest.TestCase):
    def test_keeps_points_through_an_outage_and_sends_them_in_order(self):
        writer, buffer = FakeWriter(), None
        buffer = usb.Buffer(writer, limit=10)
        writer.error = WriteError("down")
        self.assertFalse(buffer.add("a"))
        self.assertFalse(buffer.add("b"))
        writer.error = None
        self.assertTrue(buffer.add("c"))
        self.assertEqual(writer.batches, [["a", "b", "c"]])
        self.assertEqual(len(buffer), 0)

    def test_full_buffer_drops_the_oldest(self):
        writer = FakeWriter()
        buffer = usb.Buffer(writer, limit=2)
        writer.error = WriteError("down")
        for line in "abc":
            buffer.add(line)
        writer.error = None
        buffer.flush()
        self.assertEqual(writer.batches, [["b", "c"]])

    def test_rejected_points_do_not_block_later_ones(self):
        writer = FakeWriter()
        buffer = usb.Buffer(writer, limit=10)
        writer.error = WriteError("bad", status=400)
        buffer.add("a")
        self.assertEqual(len(buffer), 0)
        writer.error = WriteError("token", status=401)
        buffer.add("b")
        self.assertEqual(len(buffer), 1)


class ServiceTest(unittest.TestCase):
    def service(self, opener, synced=lambda: True):
        self.writer, self.now = FakeWriter(), 1000.0

        def sleep(seconds):
            self.now += seconds

        return usb.Service(
            opener, usb.Buffer(self.writer), "SolarNicko",
            clock=lambda: self.now, sleep=sleep, synced=synced,
        )

    def test_fast_every_ten_seconds_and_slow_every_minute(self):
        self.service(FakePort).run(cycles=8)
        lines = [line for batch in self.writer.batches for line in batch]
        self.assertTrue(all(l.startswith("inverter_live,device=SolarNicko ") for l in lines))
        times = [int(line.rsplit(" ", 1)[1]) for line in lines]
        self.assertEqual({b - a for a, b in zip(times, times[1:])}, {10})
        self.assertEqual(sum("pv_temperature_c" in line for line in lines), 2)
        self.assertEqual(sum("setting_battery_to_grid_v" in line for line in lines), 1)

    def test_reopens_the_port_after_the_cable_is_unplugged(self):
        attempts = []

        def opener():
            attempts.append(1)
            if len(attempts) == 1:
                raise OSError("unplugged")
            return FakePort()

        self.service(opener).run(cycles=2)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(sum(map(len, self.writer.batches)), 1)

    def test_silent_inverter_stores_nothing(self):
        silent = tuple(block for block, _ in usb.BLOCKS)
        self.service(lambda: FakePort(silent=silent)).run(cycles=2)
        self.assertEqual(self.writer.batches, [])

    def test_stores_nothing_until_the_clock_is_right(self):
        self.service(FakePort, synced=lambda: False).run(cycles=2)
        self.assertEqual(self.writer.batches, [])


if __name__ == "__main__":
    unittest.main()
