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
- [ ] T3 (S2, S3) Deploy. Waiting for the DessMonitor password change.
- [ ] T4 (S1) Load and validate 7 days, then the remaining history.
- [ ] T5 (S4) Dashboards.
- [ ] T6 (S5, S6) Alerts and backup. After the data is validated.

## Log

- 2026-12-16: Live dry runs read 8 inverter-days each in 22-28 s with no missing columns. Private details and the original request are kept out of this public file.
