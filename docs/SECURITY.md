# SwarmGuard AI — Security Architecture & Threat Mitigations

---

## 1. Authentication & Role-Based Access Control (RBAC)

SwarmGuard AI enforces **5-role RBAC** (`backend/middleware/rbac.py`), derived
server-side from the authenticated user's record and scoped to their
`organization_id`:

| Role | Summary |
|---|---|
| `admin` | Full tenant access, user administration, settings, audit logs, commands, geofences |
| `commander` | Tactical drone commands/approvals, geofences, settings, incident response |
| `analyst` | Incident triage/updates, forensic export, AI status/explain endpoints |
| `operator` | Telemetry ingestion, monitoring, viewing incidents/fleet |
| `observer` | Read-only monitoring and incident viewing |

Session revocation uses a per-user `token_version` claim plus `is_active`
checked on every HTTP request and WebSocket handshake. Purpose-scoped tokens
(e.g. `ws_ticket`) are rejected as HTTP bearer credentials.

---

## 2. Threat Mitigation Matrix

| Threat Vector | Control |
|---|---|
| **Rogue Drone Telemetry Spoofing** | `/telemetry/ingest` requires both an operator JWT and a device key (`x-drone-api-key`, SHA-256 hashed per drone and individually revocable; shared fleet key can be disabled). Optional mTLS on port `8443` verifies a device-CA client certificate and CRL before traffic reaches the API (`DEVICE_MTLS_REQUIRED`). |
| **Credential Exposure in WebSocket URLs** | `POST /auth/ws-ticket` mints a 30-second single-use ticket redeemed on connect; nginx and uvicorn suppress query-string token logging. |
| **Brute-Force & Noisy Neighbours** | Redis-backed `slowapi` rate limiting (`5/minute` per IP on `/auth/login`, `50/second` per device credential on `/telemetry/ingest`, failing open with health visibility if Redis drops). |
| **Cross-Tenant Data Leaks** | `organization_id` is `NOT NULL` on tenant tables and enforced across routes (`tests/test_route_tenancy.py`) and per-org Redis pub/sub channels (`swarmguard.org.<id>`). |
| **Transport & Browser Attacks** | TLS 1.2/1.3, HSTS, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and strict CSP (`connect-src 'self'`). |
| **Unauthorized Action Repudiation** | Append-only `audit_logs` enforced by PostgreSQL trigger `audit_logs_immutable` (blocks `UPDATE`; `DELETE` requires `SET LOCAL swarmguard.audit_maintenance = 'on'`). |
| **Secrets in Container Env** | Secrets mount at `/run/secrets/*` and compose explicitly blanks secret environment variables so `.env` leftovers cannot leak via `docker inspect`. |
| **Supply-Chain & Image Risk** | Blocking `pip-audit`, `npm audit --audit-level=high`, Trivy secret scan, and Trivy image scan before GHCR publish. Runtime images run as non-root (`appuser`, `nginxuser`) with `no-new-privileges` and `cap_drop: [ALL]`. |
| **Database Injection** | SQLAlchemy ORM parameterized queries. |
