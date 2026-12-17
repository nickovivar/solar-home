"""Read an SRNE inverter over its USB port and stream the values to InfluxDB.

Only Modbus function 3 (read registers) is implemented, so this module cannot
change an inverter setting.
"""

from __future__ import annotations

import logging
import struct
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .influx import BATCH_SIZE, WriteError
from .samples import to_line

MEASUREMENT = "inverter_live"
READ_REGISTERS = 3
UNIT = 1
BAUD = 9600
ATTEMPTS = 3
# Without a pause the inverter ignores about half of the requests.
PAUSE_S = 0.15

PERIOD_S = 10
SLOW_EVERY = 6  # cycles: one minute
SETTINGS_EVERY = 60  # cycles: ten minutes
# About three days of points, kept in memory to spare the SD card.
BUFFER_LIMIT = 3 * 86400 // PERIOD_S
RETRY_WRITE_S = 30

TIME_SYNC_FILE = Path("/run/systemd/timesync/synchronized")

log = logging.getLogger("solar_monitor")


@dataclass(frozen=True)
class Field:
    name: str
    register: int
    scale: float = 1.0
    signed: bool = False
    words: int = 1  # two-word counters store the low word first


# Registers checked against DessMonitor on an ASF4880U200-H, except the ones marked
# "unconfirmed". battery_current_a is negative when charging, as in DessMonitor.
FAST = (
    Field("battery_soc_percent", 0x0100),
    Field("battery_voltage_v", 0x0101, 0.1),
    Field("battery_current_a", 0x0102, 0.1, signed=True),
    Field("pv1_voltage_v", 0x0107, 0.1),
    Field("pv1_current_a", 0x0108, 0.1),
    Field("pv_power_w", 0x0109),
    Field("charge_state", 0x010B),  # unconfirmed codes
    Field("machine_state", 0x0210),  # 3 = inverter; other codes unconfirmed
    Field("grid_voltage_v", 0x0213, 0.1),
    Field("grid_current_a", 0x0214, 0.1),  # unconfirmed until seen on grid
    Field("grid_frequency_hz", 0x0215, 0.01),
    Field("output_voltage_v", 0x0216, 0.1),
    Field("load_l1_current_a", 0x0219, 0.1),
    Field("load_l1_power_w", 0x021B),
    Field("load_l1_apparent_va", 0x021C),
    Field("load_percent", 0x021F),
    Field("grid_l2_voltage_v", 0x022A, 0.1),
    Field("output_l2_voltage_v", 0x022C, 0.1),
    Field("load_l2_current_a", 0x0230, 0.1),
    Field("load_l2_power_w", 0x0232),
    Field("load_l2_apparent_va", 0x0234),
    Field("load_l2_percent", 0x0236),
    Field("grid_l2_current_a", 0x0238, 0.1),  # unconfirmed until seen on grid
)
SLOW = (
    Field("pv_temperature_c", 0x0220, 0.1, signed=True),
    Field("inverter_temperature_c", 0x0221, 0.1, signed=True),
    Field("transformer_temperature_c", 0x0222, 0.1, signed=True),
    Field("battery_charge_today_ah", 0xF02D),
    Field("battery_discharge_today_ah", 0xF02E),
    Field("pv_energy_today_kwh", 0xF02F, 0.1),
    Field("load_energy_today_kwh", 0xF030, 0.1),
    Field("battery_charge_total_ah", 0xF034, words=2),
    Field("battery_discharge_total_ah", 0xF036, words=2),
    Field("pv_energy_total_kwh", 0xF038, 0.1, words=2),
    Field("load_energy_total_kwh", 0xF03A, 0.1, words=2),
    Field("load_grid_energy_today_kwh", 0xF03D, 0.1),
    Field("load_grid_energy_total_kwh", 0xF048, 0.1, words=2),
)
# Voltages are stored for a 12 V battery; this is a 48 V one.
SETTINGS = (
    Field("setting_battery_to_grid_v", 0xE01B, 0.4),  # screen parameter 04
    Field("setting_grid_to_battery_v", 0xE022, 0.4),  # screen parameter 05
)

BLOCKS = (
    (0x0100, 12),
    (0x0210, 19),
    (0x022A, 15),
    (0xF02D, 17),
    (0xF048, 2),
    (0xE01B, 1),
    (0xE022, 1),
)


class NoReply(Exception):
    """The inverter sent nothing usable."""


def crc(data: bytes) -> bytes:
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0xA001 if value & 1 else value >> 1
    return struct.pack("<H", value)


class Inverter:
    def __init__(self, port, *, sleep=time.sleep):
        self._port = port
        self._sleep = sleep

    def read(self, fields) -> dict:
        """Return the fields that could be read; a failed block is left out."""
        registers = {}
        for start, count in BLOCKS:
            if any(start <= field.register < start + count for field in fields):
                try:
                    values = self._block(start, count)
                except NoReply as error:
                    log.debug("block %#06x: %s", start, error)
                    continue
                registers.update(zip(range(start, start + count), values))
        result = {}
        for field in fields:
            words = [registers.get(field.register + i) for i in range(field.words)]
            if None in words:
                continue
            value = sum(word << (16 * i) for i, word in enumerate(words))
            if field.signed and value >= 0x8000:
                value -= 0x10000
            result[field.name] = round(value * field.scale, 2)
        if "load_l1_power_w" in result and "load_l2_power_w" in result:
            result["load_power_w"] = result["load_l1_power_w"] + result["load_l2_power_w"]
        return result

    def close(self) -> None:
        self._port.close()

    def _block(self, start: int, count: int):
        error = None
        for _ in range(ATTEMPTS):
            self._sleep(PAUSE_S)
            try:
                return self._request(start, count)
            except NoReply as caught:
                error = caught
        raise error

    def _request(self, start: int, count: int):
        request = struct.pack(">BBHH", UNIT, READ_REGISTERS, start, count)
        self._port.reset_input_buffer()
        self._port.write(request + crc(request))
        self._port.flush()
        size = 5 + 2 * count
        reply = self._port.read(size)
        if len(reply) != size:
            raise NoReply(f"{len(reply)} of {size} bytes")
        if reply[:3] != bytes([UNIT, READ_REGISTERS, 2 * count]) or crc(reply[:-2]) != reply[-2:]:
            raise NoReply("damaged reply")
        return struct.unpack(f">{count}H", reply[3:-2])


class Buffer:
    """Holds points while InfluxDB or the network is down."""

    def __init__(self, writer, limit: int = BUFFER_LIMIT):
        self._writer = writer
        self._lines = deque(maxlen=limit)
        self._failing = False

    def __len__(self):
        return len(self._lines)

    def add(self, line: str) -> bool:
        self._lines.append(line)
        return self.flush()

    def hold(self, line: str) -> None:
        self._lines.append(line)

    def flush(self) -> bool:
        while self._lines:
            batch = [self._lines[i] for i in range(min(BATCH_SIZE, len(self._lines)))]
            try:
                self._writer.write(batch)
            except WriteError as error:
                if error.status in (400, 422):
                    log.error("InfluxDB rejected %d points, dropped: %s", len(batch), error)
                else:
                    if not self._failing:
                        log.warning("keeping points in memory: %s", error)
                    self._failing = True
                    return False
            for _ in batch:
                self._lines.popleft()
        if self._failing:
            log.info("InfluxDB is back, pending points sent")
        self._failing = False
        return True


class Service:
    """Reads on a fixed schedule and logs only when something changes."""

    def __init__(
        self,
        opener,
        buffer: Buffer,
        device: str,
        *,
        clock=time.time,
        sleep=time.sleep,
        synced=TIME_SYNC_FILE.exists,
    ):
        self._opener = opener
        self._buffer = buffer
        self._tags = {"device": device}
        self._clock = clock
        self._sleep = sleep
        self._synced = synced
        self._inverter = None
        self._status = None
        self._retry_at = 0.0

    def run(self, cycles: int | None = None) -> None:
        done = 0
        while cycles is None or done < cycles:
            self._sleep(PERIOD_S - self._clock() % PERIOD_S)
            self._cycle(done)
            done += 1

    def _cycle(self, number: int) -> None:
        # The Raspberry Pi has no clock battery: its time is wrong until it syncs.
        if not self._synced():
            self._report("waiting for the clock to synchronize")
            return
        timestamp = int(self._clock())
        fields = FAST
        if number % SLOW_EVERY == 0:
            fields += SLOW
        if number % SETTINGS_EVERY == 0:
            fields += SETTINGS
        try:
            if self._inverter is None:
                self._inverter = Inverter(self._opener(), sleep=self._sleep)
            values = self._inverter.read(fields)
        except OSError as error:  # includes serial.SerialException
            self._report(f"USB port unavailable: {type(error).__name__}")
            if self._inverter:
                self._inverter.close()
                self._inverter = None
            return
        if not values:
            self._report("the inverter does not answer")
            return
        self._report("reading the inverter")
        line = to_line(MEASUREMENT, self._tags, values, timestamp)
        if self._clock() < self._retry_at:
            self._buffer.hold(line)
        elif not self._buffer.add(line):
            self._retry_at = self._clock() + RETRY_WRITE_S

    def _report(self, status: str) -> None:
        if status != self._status:
            log.info(status)
            self._status = status


def open_port(path: str):
    import serial  # only this command needs the third-party package

    return serial.Serial(path, BAUD, timeout=1.0, write_timeout=1.0, exclusive=True)
