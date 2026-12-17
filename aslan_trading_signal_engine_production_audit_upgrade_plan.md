# Aslan Trading Signal Engine — Bug Audit & Production-Grade Architecture Plan

> **Note:** This audit is based on the project README and architecture description. For line-by-line runtime bugs, inspect `main.py`, `intel/db.py`, `engine/data_feed.py`, and `intel/api.py` directly.

## 1. Bugs & Production Failures Identified

### 1. Synthetic Fallback Silently Polluting Live Signals
* **Issue:** Both `engine/data_feed.py` and `intel/equity_feed.py` automatically fall back to synthetic OHLCV data when offline.
* **Risk:** In a trading signal engine, serving fake candles, RSI/MACD signals, or `1D`/`1W`/`2W` verdicts without a hard `STALE`/`SIMULATED` circuit breaker (or refusing to emit verdicts) is a critical data-integrity bug.
* **Fix:** Gate synthetic fallback behind `ALLOW_SYNTHETIC_FALLBACK=false` in production and return HTTP `503` / `STALE` status when live feeds fail.

### 2. Unauthenticated Mutating & CPU-Heavy Endpoints
* **Issue:** `POST /api/strategy/config`, `POST /api/intel/config`, `POST /api/intel/ingest`, and both `/api/backtest` endpoints have no authentication, RBAC, or rate limiting described.
* **Risk:** Anyone with access can overwrite live `weights.yaml`/`thresholds.yaml`, inject fake filings to manipulate scores, or trigger CPU-heavy walk-forward backtests to DoS the server.
* **Fix:** Protect mutating and compute-heavy endpoints with JWT/API-key auth (admin role) and rate limiting (`slowapi` or proxy-level).

### 3. Single-Process Event-Loop Blocking & Duplicate Loops
* **Issue:** Running FastAPI, the `/ws` WebSocket hub, the CCXT crypto streaming loop, `intel/pipeline/scheduler.py`, `pdfplumber` PDF parsing, and `ReplayEngine` backtests inside one process.
* **Risk:**
  * CPU-bound backtests, Pandas/NumPy loops, or large PDF parses freeze the `asyncio` event loop and drop WebSocket connections.
  * Running more than one Uvicorn worker (`--workers 2+`) spawns duplicate crypto loops and duplicate ingestion schedulers, doubling API hits and colliding on writes.
* **Fix:** Split into separate processes (API/WS Gateway, Market Streamer, Ingestion Scheduler, Backtest/PDF Worker) communicating via Redis and PostgreSQL.

### 4. SQLite (`aiosqlite`) Write-Lock & Ephemeral Storage Risk
* **Issue:** Defaulting to `sqlite+aiosqlite:///intel/intel.db`.
* **Risk:** Simultaneous writes from the scheduler, crypto/equity feeds, and `POST /api/intel/ingest` frequently trigger `database is locked` errors. On cloud platforms, local SQLite files are also wiped on redeploys unless mounted to persistent storage.
* **Fix:** Use PostgreSQL (`postgresql+asyncpg://...`) / TimescaleDB in production with Alembic migrations.

### 5. X API v2 Pay-Per-Use Cost Trap (`X_BEARER_TOKEN`)
* **Issue:** X discontinued its free tier on February 6, 2026 and migrated new and legacy accounts (Basic/Pro deprecated by June–September 2026) to pay-per-use credits (**$0.005 per post read** and **$0.010 per user read**).
* **Risk:** Polling `policy_map.yaml` handles without strict UTC-day deduplication, `since_id` cursors, and a hard monthly spend cap can drain credits unexpectedly.
* **Fix:** Add UTC-day deduplication, `since_id` checkpointing, and a hard daily read counter/budget ceiling before enabling `X_BEARER_TOKEN`.

### 6. Cloud Bot-Blocking on NSE/BSE Adapters
* **Issue:** Official endpoints (`nse_corp_ann`, `nse_data`, `bse_ann`) often block cloud datacenter IPs and require rotating session cookies/headers.
* **Risk:** Scrapers that work smoothly locally frequently return `403` or empty HTML once deployed to a VPS or PaaS.
* **Fix:** Isolate ingestion in a worker supporting per-source session cookie jars/proxies and verify adapters from your target cloud IP.

### 7. Unbounded `pdfplumber` Parsing & Memory Spikes
* **Issue:** Parsing external `company_ir` PDFs inside the API/scheduler process.
* **Risk:** Without strict file-size caps, page limits, and subprocess timeouts, malformed PDFs can cause OOM kills or hung workers.
* **Fix:** Parse PDFs in an isolated subprocess/worker with strict size, page-count, and timeout limits.

### 8. Packaging, Docs & Health Check Gaps
* **Issue:** Design spec link contains an odd space (`intel )`), local commands are Windows-only (`.\.venv\Scripts\uvicorn.exe`), there is no `Dockerfile`/`docker-compose.yml` or Alembic setup, and only `/api/intel/health` exists (no root `/healthz` + `/readyz` split).

---

## 2. Production-Grade Architecture Upgrade

| Layer | Current Setup | Production-Grade Upgrade |
| :--- | :--- | :--- |
| **Database & Migrations** | Default `sqlite+aiosqlite` (`intel.db`), optional Postgres | **PostgreSQL + TimescaleDB** (hypertables for OHLCV ticks/candles) + **Alembic** migrations run before startup |
| **Process Separation** | Single FastAPI process handling WS, crypto loop, scheduler, ingest & backtests | **4 clean services:** (1) FastAPI API + WS Gateway, (2) Market Streamer Worker (CCXT/equity feeds → Redis Pub/Sub), (3) Ingestion/Scheduler Worker (ARQ/Celery + Redis), (4) Isolated Backtest/PDF Worker |
| **WebSocket Fan-Out** | In-memory WS hub in `main.py` | **Redis Pub/Sub** backplane so multiple FastAPI API workers broadcast `TICK`, `intel_event`, and `intel_score_update` cleanly without duplicate CCXT connections |
| **Data Integrity & Fallback** | Automatic synthetic fallback when offline | Explicit `data_quality` flag (`LIVE`, `DELAYED`, `STALE`, `SIMULATED`) on every candle/signal; **disable synthetic fallback in `ENV=prod`** and return HTTP `503` / `STALE` verdict instead |
| **Security & Auth** | Open config/ingest/backtest endpoints | API key / JWT auth + admin role required on `POST /*/config`, `POST /api/intel/ingest`, and backtest triggers; strict CORS allowlist and `slowapi` rate limiting |
| **Config Versioning** | Hot-updating `weights.yaml` / `thresholds.yaml` via API | Persist immutable config snapshots in Postgres (keyed by `config_hash`) instead of mutating local YAML files on disk |
| **External Scraping & Cost Control** | Direct `nse_corp_ann`, `bse_ann`, `x_accounts`, `pdfplumber` | Separate ingestion worker with per-source proxy/cookie jar support for NSE/BSE, `since_id` + daily budget caps on X API v2, and subprocess-isolated PDF parsing with max MB/page limits |
| **Observability & Health** | `/api/intel/health` + source lag table | Separate `/healthz` (process alive) and `/readyz` (Postgres + Redis reachable), structured JSON logs (`structlog`), Prometheus metrics (ingest lag, circuit-breaker state, WS clients), and Sentry |

---

## 3. Recommended Production Folder Structure

```text
tradingSignalEngine/
├── docker-compose.yml           # Local Postgres/TimescaleDB + Redis + API + Workers
├── Dockerfile                   # Multi-stage Linux image (no Windows-only paths)
├── alembic/                     # Versioned DB schema migrations
├── app/
│   ├── main.py                  # FastAPI API, /healthz, /readyz, Redis-backed WS hub
│   ├── core/                    # settings.py (Pydantic), auth.py, logging.py
│   ├── api/v1/                  # Versioned routes: markets, signals, intel, backtest
│   ├── engine/                  # Pure vectorized indicators, confluence, backtester
│   ├── intel/                   # Sources, pipeline, scoring, replay (DB-backed config)
│   └── workers/
│       ├── market_stream.py     # Single-instance CCXT + NSE feed publisher -> Redis
│       ├── ingest_worker.py     # Scheduled T1/T2 adapters + isolated PDF parsing
│       └── backtest_worker.py   # CPU-bound ReplayEngine & walk-forward tuning
├── static/                      # Web terminal (built/served cleanly, no hardcoded host)
└── tests/                       # pytest + async fixtures + CI (ruff, mypy, pytest)
```

---

## 4. Fastest Implementation Checklist (Priority Order)

- [ ] **1. Gate synthetic fallback** behind `ALLOW_SYNTHETIC_FALLBACK=false` in production so offline feeds never produce misleading live trading verdicts.
- [ ] **2. Lock down mutating endpoints** (`POST /api/strategy/config`, `POST /api/intel/config`, `POST /api/intel/ingest`) behind an admin bearer token and stop mutating YAML files on disk.
- [ ] **3. Separate background loops from `main.py`** by moving the CCXT loop, scheduler, and backtests into dedicated worker processes using Postgres + Redis.
- [ ] **4. Add `Dockerfile` + `docker-compose.yml`** (Postgres + Redis + app) and switch production to `postgresql+asyncpg://...` with Alembic migrations.
- [ ] **5. Add daily read caps & `since_id` checkpointing** on `x_accounts` before enabling `X_BEARER_TOKEN` in production.
- [ ] **6. Isolate `pdfplumber` parsing** with strict file-size, page-count, and timeout limits.
- [ ] **7. Split health endpoints** into `/healthz` and `/readyz` and verify NSE/BSE adapters from your target cloud deployment IP.