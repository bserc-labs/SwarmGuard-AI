# SwarmGuard AI

[![CI](https://github.com/bserc-labs/SwarmGuard-AI/actions/workflows/ci.yml/badge.svg)](https://github.com/bserc-labs/SwarmGuard-AI/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

Real-time anomaly detection for autonomous UAV swarms. SwarmGuard ingests MAVLink
telemetry, scores it against a model trained on real PX4 flight logs, and raises
explainable incidents to an operator dashboard.

The detection target is **GPS spoofing** — an attack where a UAV's reported
position is manipulated while the airframe's own sensors continue reporting
normally. The system catches it by deriving ground speed from successive
position fixes and comparing it against the speed the airframe reports; a
spoofed position jumps, so the two diverge.

---

## Status

| Subsystem | State |
|---|---|
| Telemetry ingest (REST + MAVLink), both scored by detection | Working |
| Refusing telemetry too late to rate (503 before storage) | Working, on by default |
| Tier 1 detection — kinematic guard | Working, **live** |
| Tier 2 detection — ML anomaly model | Trained, **disabled** — see Results |
| Explainable incidents | Working |
| WebSocket live feed (single-use tickets) | Working |
| Multi-tenant isolation (RBAC + org scoping) | Working |
| Device identity by client certificate (mTLS, port 8443) | Built, **off** until a device CA is mounted |
| User administration (role, disable, delete) | API working; the dashboard lists users only |
| Operator dashboard (11 screens) | Working |
| Ping DoS / jamming classification by the ML model | Not implemented — see Scope. The guard flags satellite loss and the heartbeat monitor flags a silent drone |

---

## Detection: two tiers

### Tier 1 — kinematic guard (authoritative)

Deterministic physical-plausibility checks. A UAV cannot travel 5 km in 1.5
seconds, cannot climb at 200 m/s, and its GNSS-derived ground speed cannot
disagree with its airframe-reported speed by two orders of magnitude unless one
of them is lying — and the accelerometers are far harder to spoof than the GNSS
receiver.

| Check | Default limit |
|---|---|
| `gps_implied_speed` | 60 m/s |
| `gps_airframe_speed_mismatch` | 25 m/s |
| `vertical_speed` | 25 m/s |
| `satellite_loss` | below 6, having previously held lock |

Thresholds come from the airframe's envelope with margin, not from a dataset.
Every alert carries the observed value, the threshold crossed, and the
exceedance factor, so an analyst can verify the arithmetic:

> *GPS track implies 3,706 m/s but the airframe reports 18.0 m/s — a 3,688 m/s
> disagreement.*

This is the floor, not the ceiling: it catches gross manipulation, not subtle
drift. But it is deterministic, has no false positives on physically valid
flight, requires no training data, and does not degrade when deployed somewhere
that looks nothing like the training set.

Rates are divided by the drone's own sample clock (`sample_time_ms`), not by
when packets happened to arrive. A packet delivered so late that neither clock
gives a trustworthy interval gets **no verdict** rather than a false alarm,
and is counted in `swarmguard_guard_declined_total`. Ingest asks the same
question first and refuses such a packet with **503 and `Retry-After`**, so an
overloaded link shows up at the sender instead of as a detector that has
quietly stopped rating ([`reports/06-LOAD-TEST-RESULTS.md`](reports/06-LOAD-TEST-RESULTS.md),
section 7).

### Tier 2 — ML anomaly model (disabled by default)

Trained on the **Live GPS Spoofing and Jamming** dataset — real PX4 ULog flight
recordings, not simulation. It is shipped but `AI_INCIDENTS_ENABLED=false`,
because it does not generalize. The numbers are below.

---

## Model results

### Validation protocol

The headline number is **leave-one-flight-out (LOFO)**: the model is trained on
every flight but one and tested on the held-out flight, repeated across all
flights.

This matters because in this dataset `attack_type` is 1:1 with `flight_id` —
each flight is entirely one attack type. A conventional random row split puts
rows from the *same flight* in both train and test, so the model can memorise
flight identity instead of learning attack behaviour, and the reported score
becomes meaningless.

### The result: it does not generalize

Binary GPS Spoofing vs Normal, 39,441 rows across 9 flights, RandomForest:

| Validation | Precision | Recall | F1 | FPR |
|---|---|---|---|---|
| **LOFO (honest)** | 0.074 | 0.102 | **0.086** | **0.862** |
| Row-level stratified (leaky) | 0.562 | 0.841 | 0.673 | — |

Mean per-flight accuracy: **12.7%** (std 12.2%). An **8× gap** between the
number a naive split reports and the number that survives honest validation.

Read the failure mode, not just the number: the model flags 86% of *normal*
rows as attacks while catching 10% of *actual* attacks. It is systematically
inverted — it learned flight-specific idiosyncrasies that anti-correlate on
unseen flights. Per-flight accuracy ranges from 0.3% to 35.5%, so it is not
uniformly weak; it is confidently wrong in a flight-dependent way.

Two interventions were measured, and both point the same direction:

| Change | LOFO F1 | Row-level F1 |
|---|---|---|
| Baseline (unbounded trees, 9 features) | 0.041 | 0.586 |
| + depth cap at 12 | 0.086 | 0.673 |
| + drop absolute features (`altitude`, `yaw`) | **0.145** | 0.612 |

Depth-capping matters because unbounded trees split until every leaf is pure,
which *is* memorisation — the mechanism behind the collapse. It also shrank the
artifact from 327 MB to 7.8 MB.

Dropping `altitude` and `yaw` matters more. Both cleared the ICC screen
individually, but ICC is a *per-feature* test: two weakly flight-specific
features can still encode flight identity jointly. Removing them lifted LOFO F1
by 69% while *lowering* the leaky ceiling — exactly the signature of removing a
shortcut rather than removing signal.

Reproduce the ablation:
```bash
SWARMGUARD_FEATURE_SET=deltas python model_train/scripts/train_deployable_v2.py
```

The trend is real and the direction is clear, but 0.145 is still not a
detector. The conclusion holds: **the features computable from live telemetry
do not support cross-flight generalization on this dataset.** What the ablation
tells us is *where to push next* — removing flight-identity leakage helps, so
per-flight normalisation is the highest-value next experiment.

That is why Tier 1 is the live detector and Tier 2 ships disabled. A detector
with a 0.862 false-positive rate does not degrade gracefully — it trains
operators to ignore the dashboard, which is worse than having no dashboard.

### Why the honest number is so much lower

An ICC (intraclass correlation) analysis on flight identity found several
features acting as flight-identity shortcuts:

| Feature | ICC | Action |
|---|---|---|
| `battery` | 0.77 | Dropped |
| `link_data_rate` | 0.67 | Dropped |
| `pitch` | 0.65 | Dropped (`pitch_change` retained, ICC ≈ 0) |
| `speed` | 0.54 | Dropped (`speed_change` retained, ICC ≈ 0) |
| `heartbeat_time` | 0.26 | Dropped (`heartbeat_gap` retained) |

Per-flight *differences* of the same signals came back at ICC ≈ 0 — they
describe instantaneous behaviour rather than which flight you are looking at,
so they are what the deployed model uses.

Reproduce:
```bash
python model_train/diagnostics/15_icc_confound_check.py   # confound analysis
python model_train/diagnostics/16_apply_confound_fixes.py # produces v2 dataset
python model_train/scripts/train_deployable_v2.py         # LOFO + train + register
```

### Features

The deployed model uses only features that are **both** confound-clean **and**
computable from a live `TelemetryPacket`:

```
altitude              yaw                    speed_change
yaw_change            time_delta             vertical_speed
gps_acceleration      gps_speed_error_abs    gps_speed_error_ratio
```

Feature definitions are shared between training
(`model_train/scripts/feature_engineering.py`) and serving
(`backend/models_ml/preprocess.py`) — including an identical haversine
implementation — so there is no train/serve skew.

### Scope

**Ping DoS and jamming are deliberately out of scope for this model version.**
Their signal lives entirely in MAVLink link statistics — `heartbeat_gap`,
`heartbeat_lost`, `link_data_rate` — which the current ingest schema does not
carry. Training on them would produce a model that scores well offline and
cannot run on the live feed at all. Extending `TelemetryPacket` to carry link
telemetry is the next milestone.

`latitude` / `longitude` are also excluded. Their ICC was low, but they are
absolute position: a model trained only on flights near (43.94, −78.89) would
carry that geography into its decision boundary.

---

## Architecture

```
REST via nginx :443 (device key), or :8443 (device key + client certificate)
        │
        ▼
/telemetry/ingest ── too late to rate? ──▶ 503 Retry-After, not stored
        │
        ▼
TimescaleDB  ◀── MAVLink receiver
        │
        └─▶ detection_pipeline (background, for both paths)
                                     │
                                     ├─▶ Tier 1: KinematicGuard      ── fires ──┐
                                     │      (deterministic physics)             │
                                     │                                          │
                                     ├─▶ Tier 2: AIInferenceService             │
                                     │      + ExplainabilityEngine (TreeSHAP)   │
                                     │      [disabled by default]               │
                                     │                                          ▼
                                     ├─▶ IncidentEngine (severity, priority, suppression)
                                     └─▶ WebSocket broadcast (org-scoped)
```

Detection runs **after** the ingest transaction commits and **off** the request
path. Rolling features are defined against preceding packets, so the detector
reads its window back from the database rather than scoring a packet in
isolation.

Full documentation: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md),
[`docs/API_REFERENCE.md`](docs/API_REFERENCE.md),
[`docs/SECURITY.md`](docs/SECURITY.md),
[`docs/DATABASE_SCHEMA.md`](docs/DATABASE_SCHEMA.md),
[`docs/OPERATIONS.md`](docs/OPERATIONS.md).

## Tech Stack

- **Frontend**: React 19, TypeScript, Vite, TanStack Router/Query, Tailwind 4, Leaflet, Recharts
- **Backend**: Python 3.12, FastAPI, SQLAlchemy 2, Pydantic v2, Alembic
- **ML**: scikit-learn, SHAP, pandas, NumPy
- **Data**: TimescaleDB (PostgreSQL 16), Redis
- **Infra**: Docker Compose, GitHub Actions

---

## Security

- **Multi-tenant isolation** — `organization_id` on every table; tenant identity
  is derived server-side from the JWT and never read from client input
- **RBAC** — five roles, permission checks declared at router level
- **Session revocation** — a `token_version` claim is embedded in each JWT and
  compared per request, so a password or role change invalidates every
  outstanding session with a single `UPDATE`
- **Device authentication** — `/telemetry/ingest` requires both an operator
  bearer token and a device key: one per drone, stored as a digest, revocable on
  its own; the shared fleet key can be switched off once no drone uses it
- **Device certificates (mTLS)** — port 8443 accepts ingest only from a drone
  holding an unrevoked certificate from the device CA (`scripts/device-ca.sh`),
  refused by nginx before the API sees the request; the API refuses a
  certificate presented for another drone, and `DEVICE_MTLS_REQUIRED` makes a
  device key alone insufficient ([`docs/OPERATIONS.md`](docs/OPERATIONS.md#device-certificates-mtls-on-port-8443))
- **WebSocket tickets** — the live feed is opened with a single-use ticket from
  `POST /auth/ws-ticket` that expires in 30 seconds; the session token never
  appears in a URL
- **User administration** — `PATCH`/`DELETE /users/{id}` change a role, disable
  or delete an account, revoke its sessions, and are audited; an organization
  cannot lock itself out
- **Password rotation** — `backend/scripts/rotate_passwords.py` sets a new
  random password on named accounts on the server that holds them, ends their
  sessions and audits it; there is deliberately no API route for setting
  someone else's password
- **Secrets as files** — mounted at `/run/secrets`, never container environment
  variables; startup fails on absent, short, or publicly-known secrets
  (`backend/config.py`)
- **CI gates** — Trivy secret scanning blocks merges; `pip-audit`, `npm audit`,
  Ruff and Mypy run on every PR
- **Backups** — a 6-hourly `pg_dump` sidecar, a TimescaleDB-aware restore, and a
  restore rehearsal that CI runs on every push
- **Error tracking** — optional Sentry-compatible reporting, credentials scrubbed
  before an event leaves the process
- **Metrics** — Prometheus exposition on `/metrics`: requests by route template,
  ingest and detection outcomes, incidents by tier, pool usage, sockets, and the
  supervised loops; `docker compose --profile observability up` adds a Prometheus
  with the first alert rules ([`docs/OPERATIONS.md`](docs/OPERATIONS.md#metrics))
- **Readiness** — `/ready` probes postgres, Redis and the three supervised background
  loops and answers 503 when one is down or stalled; the container health check and
  the deploy smoke test use it, `/health` stays a bare liveness answer
- **Releases** — every push to `main` builds, scans and publishes images tagged
  with the commit SHA; `scripts/deploy.sh` deploys one, smoke-tests it, and rolls
  back by itself if that fails

---

## Setup

### Docker (recommended)

```bash
cp .env.example .env          # settings: POSTGRES_USER, ADMIN_USERNAME, tuning
scripts/init-secrets.sh       # secrets: one file each under ./secrets/
docker compose up --build -d
```

**Settings live in `.env`; secrets do not.** `SECRET_KEY`, `DRONE_API_KEY`, the
database password and the optional first-admin password are files under
`./secrets/` (gitignored), mounted read-only at `/run/secrets`. As environment
variables they were printed by `docker inspect` to anyone with Docker access.
`init-secrets.sh` generates what is missing, never overwrites, and on an
existing deployment takes the current values from `.env` so the database volume
and every issued login keep working. `scripts/init-secrets.sh --check` verifies
without changing anything. The backend refuses to start on a missing, short or
publicly known secret, wherever it came from.

Running natively, without Docker, there is no `/run/secrets`: set the same names
as environment variables or in `.env`, as before. The environment always wins
over a file.

Start-up order, the secret files, and how to rotate each key without an outage:
[`docs/OPERATIONS.md`](docs/OPERATIONS.md).

`docker compose up` first runs a one-shot **`migrate`** job (schema migrations,
then the optional admin) and starts the API only once it has exited 0. The API
itself never migrates: it checks that the database is at the revision the build
ships and refuses to start if it is behind, because two replicas migrating on
start ran the same DDL at the same time. To migrate by hand:
`docker compose run --rm migrate`.

The application is served over **HTTPS on `:443`** (`https://localhost`). Port 80
only redirects. With no certificate in `./certs` the container generates a
self-signed one, so expect a browser warning locally; `scripts/make-dev-cert.sh`
makes that certificate stable, and a real deployment mounts its own
([`docs/OPERATIONS.md`](docs/OPERATIONS.md#tls)). Port **8443** is telemetry
ingest for drones with a client certificate; until a device CA is mounted
(`scripts/device-ca.sh init`, then `SWARMGUARD_DEVICE_TRUST_DIR`) it admits no
one, and drones ingest over 443 with their device keys. The API is published on loopback only —
`http://localhost:8000` (OpenAPI docs at `/docs`) — for the local demo and
scripts; everything else reaches it through nginx at `/api`. Every variable in
`.env` is passed to the backend container; the compose file overrides
`DATABASE_URL` and `REDIS_URL` with the in-network values.

### Local development

```bash
# Backend
cd backend
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
uvicorn main:app --reload --port 8000

# Frontend
cd frontend && npm install && npm run dev
```

## Demo

With the stack running, drive 12 simulated drones and inject attacks:

```bash
export SWARMGUARD_USER=admin
export SWARMGUARD_PASSWORD=...      # the ADMIN_PASSWORD you configured
export DRONE_API_KEY=...            # must match the backend's
python simulate_attack.py
```

The simulator authenticates, streams nominal telemetry, and every 20 seconds
injects a GPS spoof or jamming event into a random drone. Incidents appear on
the dashboard in real time via WebSocket.

## Testing

```bash
cd backend && pytest                 # requires a running TimescaleDB and Redis
cd frontend && npm run test
```

A few tests skip unless their tool is present: the live security suite needs a
running server with `ADMIN_PASSWORD` set (CI runs it), and the history-purge
test needs `git-filter-repo`.

Load testing: `scripts/loadtest.py` drives a fleet with per-drone keys against
a running stack and records ingest, detection and WebSocket delivery; results
and method are in [`reports/06-LOAD-TEST-RESULTS.md`](reports/06-LOAD-TEST-RESULTS.md).

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GUARD_ENABLED` | `true` | Tier 1 kinematic guard |
| `GUARD_MAX_SPEED_MPS` | `60` | Airframe speed envelope |
| `GUARD_MAX_CLIMB_MPS` | `25` | Airframe climb/descent envelope |
| `GUARD_GPS_SPEED_ERROR_MPS` | `25` | Tolerated GNSS/airframe speed disagreement |
| `GUARD_MIN_SATELLITES` | `6` | Satellite-loss floor |
| `GUARD_DEVICE_CLOCK_MAX_LEAD_S` | `10` | How far the device sample clock (`sample_time_ms`) may exceed packet arrival spacing before it is disbelieved for that pair |
| `GUARD_DEVICE_CLOCK_MAX_REORDER_S` | `10` | How far behind the rest of the window a late packet's device clock may be and still be rated against its neighbour, rather than taken for a reboot |
| `GUARD_MIN_RESET_GAP_S` | `1` | The shortest arrival gap that could contain a device-clock reset. Closer together than this, a backwards clock is a late packet rather than a reboot, and the guard declines to rate instead of dividing by milliseconds. A clock showing more uptime than has passed since the last delivery is also read as late, not reset |
| `INGEST_REJECT_STALE` | `true` | Answer 503 with `Retry-After` to a packet too far behind the drone's recent ones for the guard to rate, instead of storing it ([`docs/OPERATIONS.md`](docs/OPERATIONS.md#stale-telemetry)) |
| `AI_INCIDENTS_ENABLED` | `false` | Let Tier 2 raise incidents — see Model results before enabling |
| `MODEL_VERSION` | `v2` | Active model in the registry |
| `MAVLINK_ENABLED` | `false` | Enable the MAVLink receiver |
| `MAVLINK_ORGANIZATION_ID` | — | Required when MAVLink is enabled; telemetry without it is invisible to every tenant |
| `WEBSOCKET_INTERVAL` | `0.1` | Broadcast interval (10 Hz) |
| `REDIS_URL` | — | Holds WebSocket tickets and background-pass claims; required for multi-worker deployments |
| `LOGIN_RATE_LIMIT` | `5/minute` | Login attempts per client address; raise only for an ephemeral test deployment |
| `INGEST_RATE_LIMIT` | `50/second` | Telemetry packets **per device credential**, so drones behind one uplink do not divide one allowance. A drone still using the shared fleet key is limited per client address instead; see [`reports/06-LOAD-TEST-RESULTS.md`](reports/06-LOAD-TEST-RESULTS.md) |
| `HTTP_MAX_IN_FLIGHT` | `40` | Requests inside the API at once; the rest wait at the door ([Admission](docs/OPERATIONS.md#metrics)) |
| `HTTP_ADMISSION_WAIT_S` | `5` | How long a request waits for a slot before a 503 with `Retry-After` |
| `BACKGROUND_THREADS` | `12` | Threads for detection, MAVLink persistence and background loops |
| `DB_POOL_RESERVE` | `4` | Connections kept outside both bounds. The three above plus this must fit in `DB_POOL_SIZE + DB_MAX_OVERFLOW`, or the API refuses to start |
| `UVICORN_WORKERS` | `1` | Worker processes. One serves about 200 packets/second; two hold 400/s. Above one, metrics aggregate through `PROMETHEUS_MULTIPROC_DIR` and background passes are claimed in Redis so they run once |
| `DB_SERVER_MAX_CONNECTIONS` | `100` | PostgreSQL's `max_connections`. `UVICORN_WORKERS × (DB_POOL_SIZE + DB_MAX_OVERFLOW)` must fit inside it, or the API refuses to start |
| `SWARMGUARD_TAG` / `SWARMGUARD_IMAGE_PREFIX` | — / `ghcr.io/bserc-labs` | With `docker-compose.prod.yml`: which published image to run. `scripts/deploy.sh` sets the tag; see [`docs/OPERATIONS.md`](docs/OPERATIONS.md#releases-and-deploys) |
| `BACKUP_INTERVAL_S` / `BACKUP_RETAIN_DAYS` | `21600` / `14` | Dump every 6 h (the RPO), keep 14 days. Restore and rehearsal: [`docs/OPERATIONS.md`](docs/OPERATIONS.md#backups-and-restore) |
| `SWARMGUARD_BACKUP_DIR` | `backups` volume | Where dumps go. Point it at a directory that is copied off the host |
| `BACKEND_MEMORY_LIMIT` / `BACKEND_CPUS` | `1g` / `2.0` | Container limits. Measured: 270 MiB with the model and SHAP loaded |
| `POSTGRES_MEMORY_LIMIT` / `POSTGRES_SHARED_BUFFERS` / `POSTGRES_EFFECTIVE_CACHE_SIZE` | `2g` / `512MB` / `1536MB` | Change together: 25% and 75% of the limit. The image tunes postgres to the *host* otherwise |
| `REDIS_MEMORY_LIMIT` / `REDIS_MAXMEMORY` | `256m` / `192mb` | `maxmemory` stays below the limit so redis evicts rather than being OOM-killed |
| `FRONTEND_MEMORY_LIMIT` | `128m` | nginx |
| `SWARMGUARD_CERTS_DIR` | `./certs` | Host directory with `tls.crt` and `tls.key`. Empty means a self-signed certificate is generated at start |
| `SWARMGUARD_HOSTNAME` | `localhost` | Subject of the self-signed fallback only |
| `SWARMGUARD_ACME_DIR` | `./acme` | Let's Encrypt HTTP-01 webroot, served over plain HTTP on port 80 |
| `CORS_ALLOWED_ORIGINS` | localhost, http and https | Comma-separated browser origins allowed to call the API with credentials. The deployed frontend is same-origin and needs no entry. `*` is refused |
| `SWARMGUARD_SECRETS_DIR` | `./secrets` | Host directory holding the secret files compose mounts. Point it outside the checkout for anything real |
| `SECRET_KEY_PREVIOUS` | — | The key `SECRET_KEY` replaced. Tokens are signed with the current key and verified against both, so a rotation logs nobody out. Managed by `scripts/rotate-secret-key.sh` |
| `DATABASE_PASSWORD` | — | Joined into a `DATABASE_URL` that carries no password. Under compose it is the `database_password` secret file |
| `SECRETS_DIR` | `/run/secrets` | Where the backend looks for secret files; used only if the directory exists |
| telemetry retention | 3 days | A TimescaleDB policy on one-day chunks, not a setting: change it with `alter_job` ([`docs/OPERATIONS.md`](docs/OPERATIONS.md#telemetry-retention)) |
| `AUDIT_RETENTION_DAYS` | `365` | Audit rows older than this are deleted daily through the append-only table's maintenance flag. `0` keeps everything |
| `DEVICE_SHARED_KEY_ENABLED` | `true` | Accept the shared `DRONE_API_KEY` on ingest alongside per-device keys. Turn off once `swarmguard_device_auth_total{method="shared_key"}` stops moving ([`docs/OPERATIONS.md`](docs/OPERATIONS.md#device-credentials-and-retiring-drone_api_key)) |
| `DEVICE_MTLS_REQUIRED` | `false` | Refuse ingest that did not come through port 8443 with this drone's client certificate. Turn on once `swarmguard_device_certificate_total{outcome="absent"}` stops moving |
| `SWARMGUARD_DEVICE_TRUST_DIR` | `./device-ca/trust` | Host directory with the device CA's `ca.crt` and `crl.pem` (public; the CA key stays off the server). Empty, port 8443 admits no one. Republish the CRL monthly: nginx refuses every certificate once it expires |
| `SENTRY_DSN` | — | Error tracking. Unset, off. Under compose it is the secret file `sentry_dsn` |
| `SWARMGUARD_ENV` / `SWARMGUARD_RELEASE` | `development` / image tag | Tags on every error and metric; `deploy.sh` sets the release |
| `METRICS_TOKEN` | — | Bearer token required on `/metrics`. Unset, the endpoint relies on not being proxied and on the API port being loopback-only |
| `READINESS_REQUIRES_REDIS` | `true` | `/ready` answers 503 when Redis is down. Set `false` behind a load balancer with several replicas, where a Redis outage should degrade rather than take every replica out |
| `READINESS_TIMEOUT_S` | `3` | Per-dependency deadline for `/ready` |
| `REQUIRE_SCHEMA_AT_HEAD` | `true` | The API refuses to start against a database that is behind the build's migrations. A database that is *ahead* (a rollback) only warns |
| `RUN_MIGRATIONS_ON_START` | `false` | Image only: migrate before serving, for a single container run by hand. Under compose the `migrate` job does this once |
| `SWARMGUARD_TAG` | `local` | Tag of the backend image shared by the `migrate` job and the API |
| `FORWARDED_ALLOW_IPS` | nginx container (compose) / `127.0.0.1` (image) | Peers whose `X-Forwarded-For` uvicorn honours. Set by compose; not overridable from `.env` |
| `SWARMGUARD_SUBNET` / `SWARMGUARD_PROXY_IP` | `172.28.0.0/24` / `172.28.0.10` | Compose network and the frontend's static address. Change only on a subnet collision, then `docker compose down` once |

## Roadmap

Ordered by what the measurements say matters:

1. **Per-flight normalisation.** The LOFO collapse is the central open problem.
   Normalising each feature against the flight's own early-window baseline is
   the most direct attack on flight-identity leakage.
2. **More flights.** Nine flights is thin for flight-level cross-validation;
   with `attack_type` 1:1 with `flight_id`, every fold is single-class.
3. **Extend `TelemetryPacket` with MAVLink link statistics**, then retrain to
   cover jamming and Ping DoS.
4. Widen the kinematic guard: IMU/GNSS cross-checks, geofence-rate limits.
5. Model drift monitoring and scheduled retraining.
6. Dashboard controls for user administration (the API exists).
7. Operations before the next milestone: rotate the five seed accounts whose
   password hashes are in git history, then purge the committed databases
   with `scripts/purge-db-history.sh` (prepared; the force-push is the owner's
   call). Production and platform status: [`reports/03-PRODUCTION-ROADMAP.md`](reports/03-PRODUCTION-ROADMAP.md).

## License

See [LICENSE](LICENSE).
