"""Command line entry point."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from . import usb, web
from .api import ApiError, Client, Unavailable
from .collector import Collector
from .influx import DryRunWriter, WriteError, Writer

# Ends a slow run before the next full one; systemd skips the runs in between.
RUN_DEADLINE_S = 240
BACKFILL_PAUSE_S = 3


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="solar_monitor", description="Read-only solar inverter collector for InfluxDB."
    )
    commands = root.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="read today and catch up unfinished days")
    backfill = commands.add_parser("backfill", help="read an explicit range of past days")
    backfill.add_argument("--from", dest="first", type=date.fromisoformat, required=True)
    backfill.add_argument("--to", dest="last", type=date.fromisoformat, required=True)
    for command in (collect, backfill):
        command.add_argument(
            "--dry-run", action="store_true", help="read and parse, but do not write to InfluxDB"
        )
    live = commands.add_parser("usb", help="read one inverter over USB every ten seconds")
    live.add_argument(
        "--once", action="store_true", help="print one reading and exit, without storing it"
    )
    page = commands.add_parser("web", help="serve the phone page")
    page.add_argument("--host", default="0.0.0.0")
    page.add_argument("--port", type=int, default=8090)
    return root


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"missing environment variable: {name}")
    return value


def run_usb(once: bool) -> int:
    path = required("USB_PORT")
    if once:
        values = usb.Inverter(usb.open_port(path)).read(usb.FAST + usb.SLOW + usb.SETTINGS)
        for name, value in sorted(values.items()):
            print(f"{name} {value:g}")
        return 0 if values else 1
    # One short attempt: the service keeps the points and tries again later.
    writer = Writer(
        required("INFLUX_URL"),
        required("INFLUX_ORG"),
        required("INFLUX_BUCKET"),
        required("INFLUX_TOKEN"),
        attempts=1,
        timeout=5,
    )
    usb.Service(
        lambda: usb.open_port(path), usb.Buffer(writer), required("USB_DEVICE_NAME")
    ).run()
    return 0


def run_web(host: str, port: int) -> int:
    database = web.Database(
        required("INFLUX_URL"),
        required("INFLUX_ORG"),
        required("INFLUX_BUCKET"),
        required("INFLUX_TOKEN"),
    )
    devices = [name.strip() for name in required("WEB_DEVICES").split(",")]
    zone = ZoneInfo(os.environ.get("DEVICE_TIMEZONE", "America/Guayaquil"))
    web.make_server(web.App(database, devices, zone), host, port).serve_forever()
    return 0


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if args.command == "backfill" and args.first > args.last:
        raise SystemExit("--from must not be after --to")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("solar_monitor")
    if args.command == "usb":
        return run_usb(args.once)
    if args.command == "web":
        return run_web(args.host, args.port)

    client = Client(
        required("DESS_USER"),
        required("DESS_PASSWORD"),
        required("DESS_COMPANY_KEY"),
        deadline=time.time() + RUN_DEADLINE_S if args.command == "collect" else None,
    )
    if args.dry_run:
        writer = DryRunWriter()
    else:
        writer = Writer(
            required("INFLUX_URL"),
            required("INFLUX_ORG"),
            required("INFLUX_BUCKET"),
            required("INFLUX_TOKEN"),
        )
    state_path = Path(os.environ.get("STATE_DIRECTORY", "state")) / "state.json"
    if args.dry_run:
        # Progress must only advance when points were really stored.
        state_path = state_path.with_name("dry-run.json")
    zone = ZoneInfo(os.environ.get("DEVICE_TIMEZONE", "America/Guayaquil"))
    fast = [name.strip() for name in os.environ.get("FAST_DEVICES", "").split(",") if name.strip()]
    collector = Collector(client, writer, state_path, zone, fast=fast)
    try:
        if args.command == "collect":
            results = collector.collect()
        else:
            results = collector.backfill(
                args.first, args.last, lambda: time.sleep(BACKFILL_PAUSE_S)
            )
    except (ApiError, Unavailable, WriteError) as error:
        log.error("run failed: %s", error)
        return 1
    finally:
        client.close()

    for item in results:
        if item.error:
            log.error("%s %s %s", item.device.alias, item.day, item.error)
        else:
            log.info("%s %s samples=%d", item.device.alias, item.day, item.samples)
        if item.missing_titles:
            log.warning("%s columns missing: %s", item.device.alias, ", ".join(item.missing_titles))
    log.info("failed connection attempts: %d", client.failed_attempts)
    return 1 if any(item.error for item in results) else 0


if __name__ == "__main__":
    sys.exit(main())
