# solar-home

Collects solar inverter data from DessMonitor and stores it in InfluxDB for Grafana.
It needs Python 3.11 or newer and no third-party packages. One inverter can also be read
directly [over USB](#live-readings-over-usb).

The collector only reads. The DessMonitor API can also shut an inverter down, so the
client refuses every action that is not on its read-only list.

## How it works

A full run reads the whole current day for each inverter, then catches up any earlier day
that is not finished. Each sample keeps its own timestamp, so reading a day twice
overwrites the same points instead of duplicating them.

| Situation | What happens |
|---|---|
| The API drops the connection | Retries up to 8 times within a 240 s run limit |
| The collector was down for days | Catches up 3 days per inverter on each run |
| Samples reach DessMonitor late | A day stays open until 06:00 the next morning |
| One inverter fails | The other one is still stored |
| A value is missing | The field is left out, never written as zero |
| InfluxDB is down | Progress does not advance, so the day is read again |

## Usage

Set the variables from `deploy/collector.env.example`, then:

```bash
python3 -m solar_monitor collect --dry-run   # read and parse, store nothing
python3 -m solar_monitor collect             # normal run
python3 -m solar_monitor backfill --from 2026-01-01 --to 2026-01-31
python3 -m unittest                          # tests, no network needed
```

The exit code is 1 when any inverter or day failed.

## Stored data

- `inverter`: one point per sample, tagged with `device` and `sn`. Field names include the
  unit, such as `pv_power_w`. The full list is in `solar_monitor/mapping.py`.
- `collector_run`: one point per inverter and run, with `ok`, `sample_age_s`,
  `samples_today`, `missing_columns`, `failed_attempts` and `duration_s`.

- `inverter_live`: one point every ten seconds from the USB reader, tagged with `device`. Shared
  values use the same field names as `inverter`.

Devcode 2376 has no charge level in its day data. Each run stores the live view's level as
`battery_soc_percent`, timed at the start of the run. Without a link to the battery's BMS the
inverter estimates that level from the battery voltage, so it reads high while charging.
Every full run also stores its battery limits from the portal settings:
`setting_battery_to_grid_v`, where SBU mode moves the house to the grid, and
`setting_battery_cutoff_v`, where the battery stops when there is no grid.

If the login fails there is no `collector_run` point, so alerts must also fire on missing data.

## DessMonitor API notes

| Action | Use |
|---|---|
| `authSource` | Log in; returns the token, secret and lifetime |
| `webQueryDeviceEs` | List inverters |
| `queryDeviceDataOneDay` | Every sample of one day, the main data source |
| `webQueryDeviceEnergyFlowEs` | Live view; only its battery level is used, for devcode 2376 |
| `queryDeviceCtrlValue` | Reads one setting; used for the battery limits of devcode 2376 |

Behavior observed in December 2026:

- Sample times are local to the inverter and carry no offset.
- `querySPDeviceLastData` is avoided. Its `gts` time was 13 hours behind for these
  inverters, and it omitted the total load power of one of them.
- The battery Wh totals of devcode 2548 are ampere-hours times the present voltage. They
  go down as well as up, so only the Ah counters are stored.
- Battery current: devcode 2548 reports it negative while charging, devcode 2376 positive.
  `battery_current_a` is stored negative while charging for both.

A new inverter model needs a column mapping in `solar_monitor/mapping.py`.

## Install as a service

As root on the host that runs InfluxDB:

```bash
git clone https://github.com/nickovivar/solar-home.git /opt/solar-home
install -d -m 700 /etc/solar-home
install -m 600 /opt/solar-home/deploy/collector.env.example /etc/solar-home/collector.env
# Edit /etc/solar-home/collector.env, then:
cp /opt/solar-home/deploy/solar-collector.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl start solar-collector.service
journalctl -u solar-collector.service -n 30
systemctl enable --now solar-collector.timer
```

The timer runs every minute. List the inverters that have the one-minute DessMonitor plan in
`FAST_DEVICES`: they are read on every run, and the rest every five minutes. Each request returns
the whole day, so this keeps the load on DessMonitor low.

## Live readings over USB

`solar_monitor usb` reads an SRNE inverter from a computer connected to its USB-B port. Power,
battery, grid and two settings are stored every ten seconds, temperatures and energy counters
every minute. DessMonitor keeps working and stays as the fallback.

It only implements Modbus function 3 (read), so it cannot change a setting. The register table
is in `solar_monitor/usb.py`, checked against DessMonitor on an ASF4880U200-H. Grid current is
not confirmed yet.

| Situation | What happens |
|---|---|
| InfluxDB or Wi-Fi is down | Keeps about three days of points in memory, lost on a restart |
| The USB cable is unplugged | Opens the port again on the next cycle |
| The clock has not synchronized after a boot | Waits, so no point gets a wrong time |
| A reply is damaged | Tries three times, then leaves those fields out |

On Debian, as root:

```bash
apt install python3-serial
install -d -m 700 /etc/solar-home
install -m 600 /opt/solar-home/deploy/usb.env.example /etc/solar-home/usb.env
# Edit /etc/solar-home/usb.env with a token that can only write to the bucket, then:
cp /opt/solar-home/deploy/solar-usb.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now solar-usb.service
```

Stop the service before running `python3 -m solar_monitor usb --once`, which prints one reading.

## How data reaches Grafana

Nothing is sent to Grafana. Both readers write to InfluxDB, and Grafana and the phone page query it.

```text
Inverter -- USB --> Raspberry Pi (solar-usb) ------+
                                                   +--> InfluxDB <-- queries -- Grafana, phone page
DessMonitor cloud --> server (solar-collector) ----+
```

Both use the same client, `solar_monitor/influx.py`: a plain HTTP request to the InfluxDB write
API, with no agent in between.

```http
POST /api/v2/write?org=<org>&bucket=<bucket>&precision=s
Authorization: Token <write-only token>
Content-Type: text/plain; charset=utf-8

inverter_live,device=SolarNicko battery_voltage_v=53.0,load_l1_power_w=589.0,pv_power_w=702.0 1797535200
```

The body is InfluxDB line protocol: measurement, tags, fields and a Unix time in seconds. The USB
reader sends one line per cycle with every field it could read; the example shows three.

| Answer | What the USB reader does |
|---|---|
| 2xx | Removes the points from its queue |
| No answer in 5 s, or any other error | Keeps the points and tries again every 30 s, up to 2,000 per request |
| 400 or 422 | Drops the points, because sending them again would fail the same way |

Sending a point twice is harmless: InfluxDB replaces a point that has the same measurement, tags
and time.

With an `http://` address the token travels unencrypted. Keep it on a trusted network, or put
InfluxDB behind HTTPS.

## Grafana

The savings panels multiply the grid energy avoided by the price at the top of the dashboard.
Grid energy avoided is house consumption minus grid consumption: from the energy counters on
SolarNicko, and from power readings on Solar Home. Battery wear is not deducted.

The price is what one kWh less takes off the bill, not the bill divided by its kWh. The tariff
rises with monthly consumption, so solar removes the most expensive kWh first. With the tariff
of the November 2026 bills:

| Monthly consumption | USD per kWh |
|---|---|
| 301 to 350 kWh | 0.103 |
| 351 to 500 kWh | 0.105 |
| 501 to 700 kWh | 0.1285 |

Add 20.57% for the two charges that grow with consumption (solidarity 10%, public lighting
10.57%). That gives about 0.125 for SolarNicko and 0.153 for Solar Home, whose avoided energy
falls mostly above 500 kWh. Review both when the tariff or the monthly consumption changes.

Grafana keeps the price in the page address (`var-price`), so an old tab or bookmark still shows
the previous one. Open the dashboard without it after changing the default.

The inverter only measures the circuits connected to it, so its totals can be well below the
electricity bill.

Dashboards live in `grafana/dashboards` and are read-only in the Grafana interface. Change
the JSON here, update `/opt/solar-home`, and Grafana reloads it within 30 seconds.

First-time setup, as root:

```bash
install -m 640 -g grafana grafana/datasource.yaml.example /etc/grafana/provisioning/datasources/solar.yaml
# Set a token that can only read the solar bucket, then:
install -m 644 grafana/dashboards.yaml /etc/grafana/provisioning/dashboards/solar.yaml
systemctl restart grafana-server
```

## Phone page

`solar_monitor web` serves one page that answers what powers the house right now, followed by the
day hour by hour. It refreshes every five seconds and can be added to the phone's home screen.

Below the day, the last seven days show the energy the house used on each one. Tapping a day shows
its hours; "Back to today" returns to the live day. Tapping an hour shows that hour's energy by
source in the legend, and tapping it again returns to the whole day. The day's split by source
comes from the hourly averages, scaled so it adds up to the inverter's measured total.

| Path | Answer |
|---|---|
| `/api/devices` | Inverter names |
| `/api/now?device=` | What powers the house now |
| `/api/day?device=` | Today by hours, with its totals |
| `/api/day?device=&date=YYYY-MM-DD` | One of the last seven days; any other date answers 404 |
| `/api/days?device=` | Totals for the last seven days, oldest first |

Finished days are cached for an hour, today for a minute.

The scene at the top follows the phone's clock (day, dusk and night skies) and shows energy as dots
that move faster, and closer together, with more power; the scale is logarithmic so a car charger does
not turn them into a stream. With reduced motion turned on in the phone, nothing moves.

It has no login, so anyone who reaches it can read the values: keep it on the home network or
behind a VPN. It only reads, and the InfluxDB token stays on the server.

The page always says how old the data is. Green means recent: under one minute over
USB, or under five minutes from the DessMonitor cloud. Yellow means older than that, and red
means no connection or older than 30 minutes.

As root, on the host that runs InfluxDB:

```bash
install -m 600 /opt/solar-home/deploy/web.env.example /etc/solar-home/web.env
# Edit /etc/solar-home/web.env, then:
cp /opt/solar-home/deploy/solar-web.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now solar-web.service
```

It listens on port 8090. Put a reverse proxy with HTTPS in front of it. The Manrope font is
included under the SIL Open Font License (`web/manrope-OFL.txt`).

## Alerts

Grafana evaluates the rules in `grafana/alerting/rules.yaml` every minute and sends them to ntfy:
low and critical battery voltage, grid outage, overload, data older than 30 minutes, and USB
readings older than 10 minutes. Battery limits use voltage because the reported charge percentage is unreliable. They depend on inverter
parameter 04, so update them together.

Copy `rules.yaml` and a filled-in `contact-point.yaml.example` to
`/etc/grafana/provisioning/alerting` (root:grafana, mode 640), then restart Grafana. Give ntfy a
token that can only write to its topic. To remove a rule, list it under `deleteRules`; deleting
it from the file is not enough. Alerts cannot leave the house while its internet is down.
