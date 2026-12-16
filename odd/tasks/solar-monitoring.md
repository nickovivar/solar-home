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
- [ ] T4 (S1) Seven days loaded. Compare them with the app, then load the remaining history.
- [ ] T5 (S4) Dashboard deployed and every query checked against real data. Visual review pending.
- [ ] T6 (S5, S6) Alerts and backup. After the data is validated.

## Log

- 2026-12-16: Live dry runs read 8 inverter-days each in 22-28 s with no missing columns. Private details and the original request are kept out of this public file.
- 2026-12-16: First scheduled runs stored data; rereading a day kept the same sample count.
- 2026-12-16: One inverter has no samples from 2026-12-10 19:00 to 2026-12-11 19:00 local time, exactly one UTC day. The gap is in DessMonitor.
