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
- [ ] T5 (S4) One dashboard per inverter in the `Solar` folder (5a1e82b, d363f20, e51e08a, 5cd802b, 196f26d); every query checked against real data. Visual review of the latest fixes pending.
- [ ] T6 (S5, S6) Alerts and backup. After the data is validated.

## Log

- 2026-12-16: Live dry runs read 8 inverter-days each in 22-28 s with no missing columns. Private details and the original request are kept out of this public file.
- 2026-12-16: First scheduled runs stored data; rereading a day kept the same sample count.
- 2026-12-16: One inverter has no samples from 2026-12-10 19:00 to 2026-12-11 19:00 local time, exactly one UTC day. The gap is in DessMonitor.
- 2026-12-16: SolarNicko reports grid energy but no grid power in its detailed data. Daily grid and savings use the measured counters; only grid watts are calculated.
- 2026-12-16: Battery power is voltage times current. It matches load minus solar plus about 60 W of inverter consumption.
- 2026-12-16: User review found a text panel showing "No data" and daily bars hiding each other; both fixed.
- 2026-12-16: Loaded 2026-10-01 to 2026-12-08: 69 days per inverter, no errors. DessMonitor has fewer samples on 2026-10-01, 10-04 to 10-09 and 11-02.
