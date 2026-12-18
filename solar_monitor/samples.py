"""Turn a one-day payload into typed samples and InfluxDB line protocol."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .api import Device
from .mapping import BY_DEVCODE, INVERTED, OPERATING_MODES, TEXT_FIELDS


class UnknownDevice(Exception):
    """No column mapping exists for this device model."""


@dataclass(frozen=True)
class Sample:
    timestamp: int
    fields: dict


@dataclass(frozen=True)
class ParsedDay:
    samples: list[Sample]
    missing_titles: list[str]


def parse_day(payload: dict, device: Device, day: str, zone: ZoneInfo) -> ParsedDay:
    """Parse rows, keeping absent or invalid values absent instead of zero."""
    mapping = BY_DEVCODE.get(device.devcode)
    if mapping is None:
        raise UnknownDevice(f"no mapping for devcode {device.devcode}")
    rows = payload.get("row") or []
    if not rows:
        return ParsedDay([], [])

    titles = [item.get("title") for item in payload.get("title") or []]
    if "Timestamp" not in titles:
        raise ValueError("payload has no Timestamp column")
    time_index = titles.index("Timestamp")
    inverted = INVERTED.get(device.devcode, frozenset())
    # Some titles repeat; index() keeps the first, as the portal does.
    columns = {
        name: titles.index(title) for title, name in mapping.items() if title in titles
    }
    samples = {}
    for row in rows:
        values = row.get("field") or []
        if len(values) != len(titles) or not values[time_index].startswith(day):
            continue
        local = datetime.strptime(values[time_index], "%Y-%m-%d %H:%M:%S")
        timestamp = int(local.replace(tzinfo=zone).astimezone(timezone.utc).timestamp())
        fields = {}
        for name, index in columns.items():
            value = convert(name, values[index])
            if value is not None and name in inverted:
                value = -value or 0.0  # no negative zero
            if value is not None:
                fields[name] = value
        if fields:
            samples[timestamp] = Sample(timestamp, fields)
    return ParsedDay(
        [samples[key] for key in sorted(samples)],
        sorted(title for title in mapping if title not in titles),
    )


def convert(name: str, raw):
    text = "" if raw is None else str(raw).strip()
    if not text:
        return None
    if name in TEXT_FIELDS:
        if name == "operating_mode":
            return OPERATING_MODES.get(text.lower(), text.lower())
        return text
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def to_line(measurement: str, tags: dict, fields: dict, timestamp: int) -> str:
    tag_text = "".join(
        f",{escape_key(key)}={escape_key(value)}" for key, value in sorted(tags.items())
    )
    field_text = ",".join(
        f"{escape_key(key)}={format_field(value)}" for key, value in sorted(fields.items())
    )
    return f"{measurement}{tag_text} {field_text} {timestamp}"


def escape_key(text: str) -> str:
    for character in ("\\", ",", "=", " "):
        text = text.replace(character, "\\" + character)
    return text


def format_field(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(float(value))
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'
