# Production Deployment Guide

This repository supports two production deployment topologies:
1. **Docker Compose Multi-Service Stack** (recommended for VPS/VM/self-hosted servers)
2. **Single-Container PaaS** (Render, Railway, Cloud Run, Fly.io)

---

## 1. Environment Preparation

1. Copy `.env.example` to `.env`:
   ```bash
   cp .env.example .env
   ```
2. Generate strong secrets for `ADMIN_API_KEY` and `POSTGRES_PASSWORD`:
   ```bash
   python -c "import secrets; print('ADMIN_API_KEY=' + secrets.token_urlsafe(32))"
   python -c "import secrets; print('POSTGRES_PASSWORD=' + secrets.token_urlsafe(24))"
   ```
3. Set `CORS_ORIGINS` to your production domain (e.g., `https://signals.yourdomain.com`).
4. Keep `ALLOW_SYNTHETIC_FALLBACK=false` in `ENV=prod` so offline market feeds fail closed (`HTTP 503` / `STALE`) rather than serving simulated candles.

---

## 2. Option A — VPS / Docker Compose Stack

Architecture in `docker-compose.yml`:
- `postgres`: PostgreSQL 16 (bound to `127.0.0.1:5432`)
- `redis`: Redis 7 Pub/Sub backplane (bound to `127.0.0.1:6379`)
- `migrate`: Runs `python -m alembic upgrade head` once before services boot
- `api`: FastAPI + WebSocket gateway (`--workers 2 --proxy-headers`, `WORKER_MODE=api`)
- `streamer`: Background NSE + Crypto market feed publisher -> Redis
- `scheduler`: Scheduled T1/T2 ingestion + isolated `pdfplumber` worker -> Postgres + Redis

Start the stack:
```bash
docker compose up --build -d
docker compose ps
```

Verify production readiness inside the API container:
```bash
docker compose exec api python -m scripts.preflight
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/readyz
```

### HTTPS & WebSockets (`deploy/Caddyfile`)
1. Point your DNS A/AAAA record to the VPS.
2. Replace `signal.example.com` in `deploy/Caddyfile` with your domain and install Caddy (`caddy run --config deploy/Caddyfile`).
3. Caddy handles automatic Let's Encrypt TLS certificates and WebSocket (`wss://`) upgrades on `/ws`.

---

## 3. Option B — Single-Container PaaS (Render / Railway / Cloud Run)

- `render.yaml` configures a turnkey Blueprint with Managed PostgreSQL, Redis, and the Docker web service (`WORKER_MODE=all`, `/readyz` healthcheck).
- Standard `postgres://...` and `postgresql://...` connection strings (including `?sslmode=require`) injected via `INTEL_DATABASE_URL` or `DATABASE_URL` are automatically normalized to `postgresql+asyncpg://...` in `intel/settings.py`.
- `scripts/entrypoint.sh` automatically runs `alembic upgrade head` (when `RUN_MIGRATIONS=true`), binds `0.0.0.0:${PORT:-8000}`, and enables `--proxy-headers`.

---

## 4. Monitoring & Operations

- **Liveness**: `GET /healthz` (`200 OK` with `env`, `worker_mode`)
- **Readiness**: `GET /readyz` (`200 OK` when DB, optional Redis, and `intel` runtime are healthy; `503` otherwise)
- **Prometheus Metrics**: `GET /metrics` (`aslan_ws_clients`, `aslan_http_requests_total`, `aslan_data_quality_symbols`, `aslan_source_fail_count`, `aslan_source_lag_seconds`)
- **Admin UI Key**: In the web terminal, open **⚙️ Strategy Rules** and enter `ADMIN_API_KEY` (stored in browser `sessionStorage`) to unlock live weight tuning, manual filing ingest, and backtests.
