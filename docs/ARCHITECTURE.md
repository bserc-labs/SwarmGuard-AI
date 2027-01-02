# SwarmGuard AI — System Architecture

This document reflects what actually runs on `main`. Components that are
prototype scaffolds or superseded designs live under `backend/experimental/` and
are **not** imported by the live application.

---

## Live vs. Experimental Components

| Component | Status | Location |
|---|---|---|
| REST telemetry ingest (`/api/telemetry/ingest`) | **Live** | `backend/routers/telemetry.py` |
| Stale-telemetry gate (`503` + `Retry-After`) | **Live** (default on) | `backend/services/ingest_staleness.py` |
| MAVLink receiver (scores through detection) | **Live** (default off) | `backend/services/mavlink_receiver.py` |
| Tier 1 kinematic guard (deterministic physics) | **Live** (default on) | `backend/services/kinematic_guard.py` |
| Tier 1b geofence engine (polygon & circle) | **Live** (runs when Tier 1 is quiet) | `backend/services/geofence_service.py` |
| Heartbeat silence monitor (`SIGNAL_LOSS_JAMMING`) | **Live** (supervised loop) | `backend/services/heartbeat_service.py` |
| Tier 2 ML model (RandomForest v2 + TreeSHAP) | **Trained, disabled by default** (`AI_INCIDENTS_ENABLED=false`) | `backend/services/ai_service.py`, `explanation_service.py` |
| Incident engine (suppression, escalation, advisory lock) | **Live** | `backend/services/incident_engine.py` |
| Multi-tenant isolation, 5-role RBAC, append-only audit log | **Live** | `backend/middleware/`, `services/audit_service.py` |
| Single-use WebSocket tickets (`POST /auth/ws-ticket`) | **Live** | `backend/services/ws_tickets.py`, `routers/websocket.py` |
| Per-device credentials & nginx mTLS (`:8443`) | **Live** (`DEVICE_MTLS_REQUIRED=false` until fleet certs exist) | `backend/services/device_credentials.py`, `device_certificates.py` |
| Sensor fusion, Kalman filter, kill-chain, threat strategy, swarm heuristic | **Experimental / not live** | `backend/experimental/` |

---

## Architecture Diagram and Trust Boundaries

```mermaid
flowchart LR
    subgraph External["Trust boundary: external"]
        UI["React 19 Operations Console"]
        HTTP_DRONE["Drone HTTP Client"]
        MAV_SRC["MAVLink Source (optional)"]
    end

    subgraph Gateway["Trust boundary: API & Gateway Layer"]
        NGINX_443["Nginx TLS 1.2/1.3 (:443)"]
        NGINX_8443["Nginx mTLS (:8443, device CA + CRL)"]
    end

    subgraph App["Trust boundary: FastAPI Backend (uvicorn workers)"]
        ADMIT["Admission Control & slowapi Limiter"]
        AUTH["JWT Auth (5-role RBAC + ws-ticket)"]
        INGEST["Ingest + Device Auth + Stale 503 Gate"]
        MAV["MAVLink Receiver"]
        GUARD["Tier 1: Kinematic Guard"]
        GEO["Tier 1b: Geofence Engine"]
        ML["Tier 2: ML v2 + TreeSHAP (disabled by default)"]
        ENGINE["Incident Engine (advisory lock + suppression)"]
        LOOPS["Supervised Loops: heartbeat, telemetry & audit retention"]
        WS["WebSocket Fan-Out (per-org)"]
    end

    subgraph Data["Trust boundary: Data & Storage Layer"]
        PG[("PostgreSQL 16 + TimescaleDB")]
        REDIS[("Redis (pub/sub, tickets, limiter, leader claims)")]
    end

    subgraph Obs["Observability (optional profile)"]
        PROM["Prometheus + Alert Rules"]
    end

    UI <-->|HTTPS /api & WSS /ws?ticket=...| NGINX_443
    HTTP_DRONE -->|HTTPS + JWT + Device Key| NGINX_443
    HTTP_DRONE -->|mTLS + JWT + Device Key| NGINX_8443
    NGINX_443 --> ADMIT
    NGINX_8443 -->|/api/telemetry/ingest only| ADMIT
    ADMIT --> AUTH
    AUTH --> INGEST
    AUTH --> WS
    MAV_SRC -.->|UDP/TCP (MAVLINK_ENABLED=true)| MAV
    INGEST --> PG
    MAV --> PG
    INGEST -->|post-commit| GUARD
    MAV -->|post-commit| GUARD
    GUARD -->|clean| GEO
    GEO -.->|if AI_INCIDENTS_ENABLED=true| ML
    GUARD -->|violation| ENGINE
    GEO -->|breach| ENGINE
    ML -.->|anomaly| ENGINE
    LOOPS --> ENGINE
    LOOPS --> PG
    ENGINE --> PG
    ENGINE --> WS
    WS <--> REDIS
    LOOPS <--> REDIS
    ADMIT <--> REDIS
    PROM -->|GET /metrics| App
```

### Updating this diagram

Update the Mermaid source in this file (`docs/ARCHITECTURE.md`) in the same pull
request whenever a service, port, background loop, trust boundary, or data flow
changes. Keep node labels consistent with the component table above, confirm the
diagram renders cleanly on GitHub before merging, and never include secrets,
private hostnames, or internal environment addresses.

---

## Core Processing Flow

1. **Ingress & Authentication**
   - Browser traffic enters via nginx `:443` (TLS 1.2/1.3, HSTS, strict CSP) and
     uses single-use 30-second tickets from `POST /auth/ws-ticket` to open
     `/ws/telemetry`.
   - HTTP telemetry enters via `:443` or mTLS `:8443` (enforcing client certs
     against the device CA and CRL), passes admission control, rate limiting
     (per device credential, or per address for the shared fleet key), JWT +
     device-key verification, and the stale-telemetry `503` check.
   - `MAVLink` ingest is disabled by default (`MAVLINK_ENABLED=false`) and
     requires `MAVLINK_ORGANIZATION_ID`.
2. **Detection (post-commit, off request path)**
   - **Tier 1 (`kinematic_guard.py`)**: deterministic checks on device sample
     clock (`sample_time_ms` / `time_boot_ms`) for implied ground speed,
     GNSS/airframe speed mismatch, climb rate, and satellite-count collapse.
   - **Tier 1b (`geofence_service.py`)**: runs only when Tier 1 is quiet, so
     spoofed coordinates do not generate duplicate airspace-breach incidents.
   - **Tier 2 (`ai_service.py`)**: disabled by default (`AI_INCIDENTS_ENABLED=false`)
     because RandomForest v2 scores **LOFO F1 0.086 / FPR 0.862** on 9 PX4
     flights (`backend/models_ml/v2/evaluation.json`).
3. **Incident Lifecycle & Delivery**
   - Every detector (including `heartbeat_service.py`) funnels through
     `incident_engine.record_detection()`, which serializes writes per
     `(organization_id, drone_id)` via `pg_advisory_xact_lock`, applies the 60s
     suppression window, escalates severity without downgrading, and persists
     structured evidence plus `recommended_action`.
   - Events fan out on per-organization Redis channels (`swarmguard.org.<id>`).
4. **Operational Guarantees**
   - PostgreSQL 16 + TimescaleDB (SQLite is refused at startup), 3-day native
     telemetry retention on 1-day chunks, append-only `audit_logs` enforced by a
     DB trigger, daily audit retention, 6-hourly backups, and `/ready` probing
     Postgres, Redis, and the three supervised background loops.
