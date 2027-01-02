# Assessment & Engineering Reports

Engineering assessments, execution plans, and load-test evidence for
`SwarmGuard-AI`.

| Report | Contents |
|---|---|
| [`01-PROJECT-ORIENTATION.md`](01-PROJECT-ORIENTATION.md) | Baseline orientation from 2026-09-20/21 (`06b21ca`). |
| [`02-TASK-UNDERSTANDING.md`](02-TASK-UNDERSTANDING.md) | Initial audit scope, method, and evidence log. |
| [`03-PRODUCTION-ROADMAP.md`](03-PRODUCTION-ROADMAP.md) | Full phased roadmap (Phases 0, 0b, 1, 2, 3, and 4 status). |
| [`04-PHASE0B-EXECUTION-PLAN.md`](04-PHASE0B-EXECUTION-PLAN.md) | Phase 0b correctness and deployment blocker fixes. |
| [`05-PHASE1-3-EXECUTION-PLAN.md`](05-PHASE1-3-EXECUTION-PLAN.md) | Phases 1–3 plan (TLS, secrets, backups, observability, hardening). |
| [`06-LOAD-TEST-RESULTS.md`](06-LOAD-TEST-RESULTS.md) | Measured capacity, deadlock root cause, clock-reorder & stale-rejection results (`loadtest/`). |
| [`07-PHASE4-EXECUTION-PLAN.md`](07-PHASE4-EXECUTION-PLAN.md) | Phase 4 completion record (4.1–4.9) and remaining owner-side operations. |

## Current status

Phases 0 through 4 code items are implemented and merged on `main`, with TLS,
secrets-as-files, 6-hourly backups + CI restore rehearsal, Prometheus metrics
and `/ready`, multi-worker support, stale-telemetry `503` shedding, single-use
WebSocket tickets, MAVLink scoring, user administration API, and optional mTLS
on port `8443`.

Still waiting on owner/operator actions: rotating the five exposed seed accounts
and running `scripts/purge-db-history.sh`, provisioning production TLS/host/DSN/
alerting, and enabling `DEVICE_MTLS_REQUIRED=true` once the fleet has certs.
