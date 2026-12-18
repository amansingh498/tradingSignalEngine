# Aslan Trading Signal Engine ⚡

An institutional-grade, multi-indicator quantitative trading signal engine and NSE/BSE **Stock Intelligence Engine (`intel/`)** with an interactive dark-themed web terminal built with **FastAPI**, **Pandas/NumPy**, **SQLAlchemy 2.0**, **CCXT**, **yfinance**, and **TradingView Lightweight Charts**.

---

## 🚀 Key Features

### 1. Technical Confluence Engine (`engine/`)
* **Vectorized Indicators (`engine/indicators.py`)**: EMA (`9`, `21`, `50`, `200`), SMA (`20`, `50`), Wilder's RSI (`14`), MACD (`12/26/9`), Bollinger Bands (`20`, `2.0` std dev, Bandwidth, `%B`), ATR (`14`), Supertrend (`10`, `3.0`), Stochastic (`14/3`), and 20-period Volume SMA / Relative Volume.
* **Confluence Evaluator (`engine/confluence.py`)**: Scores trend, momentum, volatility, and volume into a normalized **Confluence Score (`-100` to `+100`)** with verdicts (`STRONG_BUY`, `BUY`, `NEUTRAL`, `SELL`, `STRONG_SELL`), transparent trigger reasons, and ATR-based Stop-Loss / TP1 (`1.5R`) / TP2 (`2.5R`).
* **Market Data & Streaming Hub (`engine/data_feed.py` & `main.py`)**: Streams crypto pairs via CCXT (`BTC/USDT`, `ETH/USDT`, `SOL/USDT`, `BNB/USDT`, `XRP/USDT`, `DOGE/USDT`) with live OHLCV TTL caching (`15s`) and routes NSE equity symbols to `intel/equity_feed.py`, with cooldown auto-recovery and `ALLOW_SYNTHETIC_FALLBACK`-gated offline mode (`LIVE`, `SIMULATED`, or `STALE` circuit breaker).
* **Technical Strategy Backtester (`engine/backtester.py`)**: Simulates historical trades with risk-based position sizing, win rate, profit factor, max drawdown, equity curve, and trade logs.

### 2. Stock Intelligence Engine (`intel/`) — NSE/BSE Equities
Designed per [Stock Intelligence Engine (intel ) - Design Spec v1.md](Stock%20Intelligence%20Engine%20(intel%20)%20-%20Design%20Spec%20v1.md):
* **Deterministic & Explainable**: Text becomes structured events (`classify_rules.py`, optional schema-validated `classify_llm.py`); scores across **1D**, **1W**, and **2W** NSE sessions (`09:15–15:30 IST`, `375 min/session`) are computed purely from stored events, market data, and versioned YAML/CSV config (`config_hash`).
* **Multi-Tier Ingestion & Normalization (`intel/sources/`, `intel/pipeline/`)**:
  * **T1 Official**: `nse_corp_ann` & `nse_data` (via `nseindia.in` with `nseindia.com` fallback; bhavcopy delivery %, option chain OI/PCR, FII/DII flows, board meetings, F&O ban), `bse_ann` (corporate announcements API with automatic fallback to official BSE XML notices RSS), `company_ir` (HTML + subprocess-isolated `pdfplumber` PDF parsing with byte/page/timeout caps), `pib`, `rbi`, `sebi`, `mospi_gst`.
  * **T2 Media/Macro/Calendar**: `moneycontrol` & `news_general` RSS (headline + short snippet + URL only), `global_macro` (Brent, USDINR, DXY, US10Y, S&P 500, Nasdaq, India VIX, Nifty 50, Gold, Copper), `econ_calendar` (stable baseline checkpoints + NSE holidays), and `x_accounts` (official X API v2 gated on `X_BEARER_TOKEN` with `since_id` + daily/monthly spend caps; never scraped).
  * Per-URL ETag/`If-Modified-Since` caching, rate limiting, exponential backoff with jitter, circuit breakers, latency tracking (`avg_lag_seconds`), Indian number extraction (`₹ crore/lakh`, `%`, `bps`), SHA-256 document IDs + DB-hydrated Jaccard (`≥ 0.8`) corroboration clustering, word-boundary entity resolution (`TATAMOTORS` auto-mapped to `TMPV`), and impact-graph fan-out.
* **8 Factor Groups & Risk Controls (`intel/scoring/`)**:
  * **CE** (Company Events), **FU** (Fundamentals), **FL** (Ownership & Flows), **SP** (Sector & Policy), **MI** (India Macro), **GL** (Global), **SE** (News Sentiment clamped to `[-50, +50]`), and **TE** (Technical via `engine/confluence.py` without double counting).
  * Session decay, `priced_in` dampening, calendar `event_risk` confidence penalty & expected-move band widening, and hard overrides (trading halts, auditor/fraud cap `≤ -40`, ASM/T2T liquidity penalty, F&O ban, circuit limits, staleness).
* **Zero-Look-Ahead Replay & Calibration (`intel/backtest/`)**: Chronological `ReplayEngine`, Spearman IC per horizon, 5-bucket monotonicity table, confidence calibration, group ablation, and walk-forward weight tuning (`±30%` of seed).

### 3. Interactive Web Terminal (`static/`)
* **Live Terminal**: TradingView Lightweight Charts candlesticks, EMA 9/21, Bollinger Bands, volume bars, SL/TP lines, confluence gauge, and combined Crypto + NSE watchlist with `1D`/`1W`/`2W` verdict chips.
* **Stock Intel (NSE)**: 3-horizon scorecards, expected-move bands, risk flags, 14-day calendar strip, 8-group **Why Waterfall** + top 15 formula audit links, chronological event timeline (tier/rumour/priced-in badges), and interactive filing ingest tester.
* **Macro & Sources**: Global/India macro z-score board with sector transmission arrows, interactive NSE sector heatmap, source adapter health table, and live event feed.
* **Backtesting Lab & Live Tuning**: Technical strategy simulator, zero-look-ahead Intel Calibration & IC runner, Web Audio alert chimes, and live tuning sliders for both technical confluence and `weights.yaml`.

---

## 📁 Project Structure

```text
tradingSignalEngine/
├── main.py                      # FastAPI gateway, probes (/healthz, /readyz, /metrics), WebSocket hub
├── workers.py                   # Standalone `streamer` and `scheduler` background processes
├── alembic/                     # Versioned async SQLAlchemy migrations (SQLite & PostgreSQL)
├── Dockerfile                   # Multi-stage Linux container image (entrypoint + $PORT support)
├── docker-compose.yml           # Postgres + Redis + migrate + api (2 workers) + streamer + scheduler
├── render.yaml                  # Render Free Docker backend blueprint (pair with free Neon Postgres)
├── vercel.json                  # Vercel static frontend + API_BASE_URL config generator
├── .env.example                 # Production environment variable template
├── scripts/
│   ├── build-vercel.mjs         # Builds dist/ frontend & injects Render API_BASE_URL
│   ├── entrypoint.sh            # Runs Alembic migrations & starts proxy-aware Uvicorn
│   └── preflight.py             # Deployment readiness check (secrets, config, DB, Redis)
├── deploy/
│   ├── Caddyfile                # Production HTTPS + WebSocket reverse-proxy config
│   └── DEPLOYMENT.md            # Step-by-step VPS & PaaS deployment runbook
├── engine/                      # Technical indicators, confluence, CCXT/equity data feed, backtester
├── intel/
│   ├── config/                  # Versioned YAML/CSV config (50 NSE stocks incl. TMPV, holidays, weights, taxonomy)
│   ├── sources/                 # T1/T2 source adapters, circuit breakers, per-URL ETag & pdf_worker.py
│   ├── pipeline/                # Normalization, number extraction, DB-hydrated dedupe, entities, rules/LLM, fanout, scheduler
│   ├── scoring/                 # 8 factor groups, aggregation, confidence/bands, overrides, explainability
│   ├── backtest/                # Zero-look-ahead replay, Spearman IC/bucket/ablation metrics, walk-forward tuner
│   ├── api.py                   # /api/intel APIRouter, IntelRuntime & scorecard caching
│   ├── config_loader.py         # Pydantic config validation, SHA-256 config_hash & immutable DB snapshots
│   ├── db.py                    # SQLAlchemy 2.0 async ORM + Postgres advisory lock seeding
│   ├── equity_feed.py           # NSE/BSE OHLCV feed via yfinance with cooldown recovery & synthetic gate
│   ├── models.py                # Pydantic v2 domain models
│   ├── observability.py         # Structured logging (text/JSON) & Prometheus metrics registry
│   ├── pubsub.py                # Redis Pub/Sub event bus for multi-worker WebSocket & state sync
│   ├── security.py              # Admin Bearer / X-API-Key guard & sliding-window rate limiters
│   ├── sessions.py              # NSE 09:15–15:30 IST trading session & holiday calendar
│   └── settings.py              # Environment-driven configuration with fail-closed ENV=prod guards
├── static/                      # Web terminal frontend (index.html, styles.css, app.js, lightweight-charts.js)
├── tests/intel/                 # Pytest suite (scaffolding, factors, replay, API, production hardening) & fixtures
├── CONTRIBUTING.md              # Contribution workflow, coding guardrails, CI & testing guide
├── LICENSE                      # MIT License (Copyright Aslan Industries)
├── alembic.ini
├── pytest.ini
└── requirements.txt
```

---

## 🛠️ Quick Start

### 1. Install Dependencies & Run Server

**Windows (PowerShell):**
```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
.\.venv\Scripts\uvicorn.exe main:app --host 127.0.0.1 --port 8000
```

**Linux / macOS:**
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8000
```

Then open in your browser:

```text
http://127.0.0.1:8000
```

### Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `ENV` | `dev` | Runtime mode (`dev` or `prod`); `prod` disables synthetic fallback, enforces `ADMIN_API_KEY`, and enables JSON logs |
| `ALLOW_SYNTHETIC_FALLBACK` | `true` (`dev`) / `false` (`prod`) | Gates offline synthetic candle fallback; when `false`, offline feeds return HTTP `503` (`STALE`) |
| `ADMIN_API_KEY` | unset (`dev`) / required (`prod`) | Bearer / `X-API-Key` token protecting `POST /*/config`, `POST /api/intel/ingest`, and backtest triggers |
| `CORS_ORIGINS` / `CORS_ORIGIN_REGEX` | `*` (`dev`) / explicit (`prod`) | Comma-separated CORS allowlist + optional regex (e.g. Vercel previews) |
| `CRYPTO_EXCHANGE_ID` | `binance` | CCXT exchange ID (use `kucoin` / `kraken` if deploying in US regions) |
| `API_BASE_URL` *(Vercel)* | unset (same-origin) | Render backend URL injected at build time by `scripts/build-vercel.mjs` |
| `INTEL_DATABASE_URL` | `sqlite+aiosqlite:///intel/intel.db` | Async SQLAlchemy DB URL (PostgreSQL in prod: `postgresql+asyncpg://...`) |
| `REDIS_URL` | unset | Enables Redis Pub/Sub event bus for multi-worker API + dedicated worker fan-out |
| `WORKER_MODE` | `all` | Process role (`all` for local single-process, `api` for horizontally scaled gateway, `streamer`, `scheduler`) |
| `X_BEARER_TOKEN` | unset (disabled) | Enables official X API v2 polling (`since_id` + `X_DAILY_READ_CAP` + `X_MONTHLY_SPEND_CAP_USD`) |
| `RATE_LIMIT_PER_MIN` / `BACKTEST_RATE_LIMIT_PER_MIN` | `60` / `15` | Per-IP sliding-window rate limits for mutating routes & backtests |
| `PDF_MAX_BYTES` / `PDF_MAX_PAGES` / `PDF_TIMEOUT_SECONDS` | `10MB` / `12` / `15s` | Subprocess isolation caps (`pdf_worker.py`) for company IR PDF extraction |
| `GEMINI_API_KEY` / `OPENAI_API_KEY` | unset (disabled) | Enables optional temperature-0 schema-validated LLM parser in `classify_llm.py` |

### Production Deployment (Render + Vercel & Docker Compose)

See [deploy/DEPLOYMENT.md](deploy/DEPLOYMENT.md) for the **$0/month Free-Tier Render + Neon + Vercel** guide (`render.yaml` + `vercel.json`), as well as the VPS Docker Compose + Caddy TLS runbook.

```bash
# 1. Create production environment file from template
cp .env.example .env

# 2. Run database migrations and start Postgres, Redis, API gateway, streamer, and scheduler
docker compose up --build -d

# 3. Verify strict production configuration & live dependencies
docker compose exec api python -m scripts.preflight
```

The production stack includes:
* `migrate` (`alembic upgrade head` against PostgreSQL)
* `api` (`uvicorn main:app --workers 2 --proxy-headers`, `WORKER_MODE=api` subscribing to Redis Pub/Sub)
* `streamer` (`python workers.py streamer` with DB/Redis + heartbeat `healthcheck`)
* `scheduler` (`python workers.py scheduler` with T1/T2 ingestion, isolated PDF parsing & `healthcheck`)
* Probes & metrics: `GET /healthz`, `GET /readyz`, `GET /metrics` (Prometheus)
* CI workflow: `.github/workflows/ci.yml` (`pytest`, Alembic check, `preflight --allow-dev`, Docker build)

---

## 📡 API Endpoints

### Core Terminal & Technical Engine

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Web Trading Terminal Dashboard (plus `/favicon.ico`) |
| `GET` | `/healthz` / `/readyz` | Liveness and dependency readiness probes (DB + Redis + Intel runtime) |
| `GET` | `/metrics` | Prometheus text metrics (`ws_clients`, data quality counts, source fail counts & lag) |
| `GET` | `/api/markets?market=nse` | Watched symbols (`nse` default, `crypto`, or `all`) with prices, % change & Intel verdicts |
| `GET` | `/api/candles?symbol=RELIANCE&timeframe=1d` | Historical OHLCV candles, indicators, technical signal & NSE Intel scorecards (`503` on `STALE` feed when fallback disabled) |
| `GET` | `/api/signals/latest` | Latest technical confluence signals |
| `POST` | `/api/backtest` | Run historical technical strategy backtest *(admin auth in `prod`, rate-limited)* |
| `GET` / `POST` | `/api/strategy/config` | Read or live-update technical confluence weights *(POST admin-gated in `prod`, rate-limited)* |
| `WS` | `/ws` | Real-time feed (`SNAPSHOT`, `TICK`, `intel_event`, `intel_events_batch`, `intel_score_update`) |

### Stock Intelligence Engine (`/api/intel`)

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/intel/health` | Engine status, `config_hash`, company & holiday counts |
| `GET` | `/api/intel/companies` | List all 50 configured NSE companies (`TATAMOTORS` mapped to `TMPV`) |
| `GET` | `/api/intel/watchlist` | NSE watchlist with prices, `data_quality`, and `1D`/`1W`/`2W` verdict chips |
| `GET` | `/api/intel/stock/{symbol}` | Multi-horizon scorecards (`1D`, `1W`, `2W`; pass `?refresh=true` to bypass 60s cache) |
| `GET` | `/api/intel/stock/{symbol}/explain` | Group waterfall and top 15 formula-audited contributions |
| `GET` | `/api/intel/stock/{symbol}/events` | Events impacting the stock (direct + sector/bellwether read-across) |
| `GET` | `/api/intel/sector/{sector}` | Sector aggregate score, constituents, sensitivities, and policies |
| `GET` | `/api/intel/sectors/heatmap` | 1D score summary across all NSE sectors |
| `GET` | `/api/intel/macro` | Global & India macro board with 1D/5D z-scores and sector arrows |
| `GET` | `/api/intel/calendar` | Upcoming 14-day corporate, macro, and holiday calendar |
| `GET` | `/api/intel/feed` | Live watchlist event feed |
| `GET` | `/api/intel/sources/health` | Adapter health, failure counts, and average lag (`avg_lag_seconds`) |
| `GET` / `POST` | `/api/intel/config` | Read or update `weights.yaml` / `thresholds.yaml` via immutable DB `config_versions` *(POST admin-gated in `prod`, rate-limited)* |
| `POST` | `/api/intel/ingest` | Ingest a filing/news document and rescore affected stocks *(admin-gated in `prod`, rate-limited)* |
| `POST` | `/api/intel/backtest` | Run zero-look-ahead replay, Spearman IC, bucket table, and walk-forward tuning *(admin-gated in `prod`, rate-limited)* |

---

## 🧪 Running Tests

```powershell
# Run full suite (scaffolding, deterministic scoring, macro/calendar/flows, API/replay, hardening & deployment)
.\.venv\Scripts\pytest.exe -v
```

Or on Linux / macOS:

```bash
pytest -v
```

---

## 🤝 Contributing

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) for local setup, engineering guardrails, offline fixture expectations, CI verification commands, and commit conventions.

---

## 📄 License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.

---

> **Disclaimer:** Quantitative signal intelligence is provided for research and informational purposes only. Not investment advice.
