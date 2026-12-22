# Solar monitoring

Objective: reliable photovoltaic status from two inverters in the existing homelab Grafana.
Delivery: `main`. Tests: `python3 -m unittest`.

## Specs

- S1: Read both inverters from DessMonitor with read-only calls; recover from API and host outages.
- S2: Store in a dedicated InfluxDB bucket without expiry, using a token limited to that bucket.
- S3: Run on a timer; moving from 5 minutes to 1 minute is a configuration change.
- S4: Manage Grafana dashboards as code, separate from the network dashboards.
- S5: Alert on low battery, overload, stale data and a full homelab outage.
- S6: Back up the metrics container weekly.
- Acceptance: over 7 days, at least 99% of the samples published by DessMonitor are stored, and a forced 2-hour outage recovers without manual work.

## Tasks

- [x] T1 (S1) Collector, tests and live dry run.
- [x] T2 (S3) systemd units and documentation.
- [x] T3 (S2, S3) Deploy the bucket, the write-only token and the five-minute timer. The DessMonitor password change is postponed.
- [ ] T4 (S1) History loaded from 2026-10-01. Comparison with the app and older history pending.
- [x] T5 (S4) One dashboard per inverter in the `Solar` folder (5a1e82b, d363f20, e51e08a, 5cd802b, 196f26d); every query checked against real data. The user reviewed the panels and asked for the last changes on 2026-12-17.
- [x] T6 (S5, S6) Grafana alerts to ntfy deployed. The user declined a separate homelab-outage check because the network is already monitored. Weekly container backup scheduled; the first one was checked for integrity and content, a full restore was not tested.
- [ ] T7 (S1) Local reading of SolarNicko over USB, read only. Steps 1 to 5 done (6eca6dc, 27e7ea3); step 6 in progress.
  1. User: USB-A to USB-B cable, a 5 V 2.5 A supply for the Raspberry Pi 3B, and its Wi-Fi configured while still wired.
  2. Confirm that the undervoltage flag is clear and Wi-Fi is stable, then move the Pi next to the inverter.
  3. Confirm that the inverter has the USB-B port and that the Pi detects it as a serial port.
  4. Get the SRNE register table for the exact model. Read battery voltage alone and compare it with the inverter screen.
  5. Read the remaining values every 5 to 10 seconds, with a local buffer for network outages.
  6. Compare with DessMonitor for several days; keep DessMonitor as the fallback.
- [x] T8 (S4) Phone page with live energy flow (9ed33dc, f908c2d). Read only, no login, home network and VPN only. Grid states were only checked with simulated data.
- [x] T9 (S4) Phone page history: the last 7 days by house energy, any of them by hours; header fixed on the day total, legend shows the picked hour. Inline route; mockup reviewed by the user on 2026-12-21.
- [x] T10 (S4) Phone page scene, option A of four mockups: sky by hour, energy as dots scaled logarithmically by power, glowing panels, battery wave. Inline route.

## Log

- 2026-12-16: Live dry runs read 8 inverter-days each in 22-28 s with no missing columns. Private details and the original request are kept out of this public file.
- 2026-12-16: First scheduled runs stored data; rereading a day kept the same sample count.
- 2026-12-16: One inverter has no samples from 2026-12-10 19:00 to 2026-12-11 19:00 local time, exactly one UTC day. The gap is in DessMonitor.
- 2026-12-16: SolarNicko reports grid energy but no grid power in its detailed data. Daily grid and savings use the measured counters; only grid watts are calculated.
- 2026-12-16: Battery power is voltage times current. It matches load minus solar plus about 60 W of inverter consumption.
- 2026-12-16: User review found a text panel showing "No data" and daily bars hiding each other; both fixed.
- 2026-12-16: Loaded 2026-10-01 to 2026-12-08: 69 days per inverter, no errors. DessMonitor has fewer samples on 2026-10-01, 10-04 to 10-09 and 11-02.
- 2026-12-16: The ASF split-phase manual (V2.9, sibling model) documents a USB-B port that reads and changes parameters. The protocol and register table are not confirmed yet.
- 2026-12-16: Alert limits were tested against history since 2026-10-01. Requiring two consecutive samples cut overload episodes above 90% from 47 to 11. A test alert reached ntfy.
- 2026-12-16: The user confirmed phone notifications at both priorities with the phone locked. In the history, only the night of 2026-12-16, before the limit was raised, would have fired the battery alerts. The first night with the new limit is still to be checked.
- 2026-12-17: The night never left the battery (minimum 47.7 V, about 75 Ah), so it did not test parameter 04.
- 2026-12-17: The Raspberry Pi reads SolarNicko over USB (CH340, Modbus RTU, 9600 baud, unit 1). Counters match DessMonitor. About half of the requests failed without a pause between them; 0.15 s fixed it.
- 2026-12-17: Parameter 04 reads 43.6 V, the factory value. The user confirmed on the screen that a higher value does not stay saved. Cause unknown; the manual documents no dependency on the alarm voltage.
- 2026-12-17: Dashboard refresh is 10 s; all its queries together take about 1 s. Grid current registers and the machine state on grid are still unconfirmed.
- 2026-12-17: Phone page deployed and checked with live data from both inverters. Solar Home shows its measured grid power; its data comes from the cloud and is minutes old. A remaining-battery-time estimate was left out until several nights are recorded over USB.
- 2026-12-17: Prices per kWh taken from the November 2026 bills; the tariff tiers reproduce both bills to the cent. Solar Home got savings panels. From 2026-10-23 to 2026-11-23 the SolarNicko inverter supplied about 94 kWh of the 448 kWh billed, so most of that house is not connected to it.
- 2026-12-17: Correction: the rest was mainly one large load on a bypass, because at full power it took the inverter to 104% of capacity. At reduced power the inverter ran at 52 to 58% per line. It has not been seen yet with solar and battery first.
- 2026-12-17: At the user's request, one manual write tried to set parameter 04 (register 0xE01B) to 47.2 V. The inverter refused it with exception 0x0B, "permission denied" in SRNE protocol 1.96, and nothing changed. Register 0x0211 reads 0, "users have not entered password"; the battery type is gel. No password was tried. The USB reader stays read only.
- 2026-12-17: The same document gives machine state 2 as grid and 3 as inverter for split-phase models, and 0x0214 as grid current. Still to be seen on real grid.
- 2026-12-17: Days under the former one-minute DessMonitor plan return about 1,700 samples through the API, against about 300 without it.
- 2026-12-17: The plan is active again for Solar Home (a sample every 50 to 60 seconds since 14:16). The timer runs every minute, with SolarNicko still read every five. Its overload alert now needs more than five minutes above the limit, as before the change.
- 2026-12-21: Phone page history added (T9): `/api/days` and `/api/day?date=` for the last 7 days, finished days cached for an hour. The per-source day split is scaled to the measured house total, so the grid share can differ slightly from the grid counter.
- 2026-12-18: The user set parameter 04 to 47.2 V on the inverter; the USB reading shows the change at 17:25 local time. The alert limits already assume 47.2 V. The USB reading of this setting sometimes returns one wrong value (1.2 to 52) for a single sample.
- 2026-12-21: Scene options mocked (polished scene, flow diagram, isometric house, ring); the user chose the polished scene. A linear speed scale looked too violent at 3.9 kW, so speed and spacing follow log2(1 + W / 250).
- Decided: parameter 04 is 47.2 V (it was 43.6 V until 2026-12-18) and the user checks the battery daily. No fast-discharge alert for now.
- Next: confirm the grid registers while on grid, and compare USB with DessMonitor over several days (T7 step 6).
