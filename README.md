# Aslan Trading Signal Engine ⚡

An institutional-grade, multi-indicator quantitative trading signal engine and NSE/BSE **Stock Intelligence Engine (`intel/`)** with an interactive dark-themed web terminal built with **FastAPI**, **Pandas/NumPy**, **SQLAlchemy 2.0**, **CCXT**, **yfinance**, and **TradingView Lightweight Charts**.

---

## 🚀 Key Features

### 1. Technical Confluence Engine (`engine/`)
* **Vectorized Indicators (`engine/indicators.py`)**: EMA (`9`, `21`, `50`, `200`), SMA (`20`, `50`), Wilder's RSI (`14`), MACD (`12/26/9`), Bollinger Bands (`20`, `2.0` std dev, Bandwidth, `%B`), ATR (`14`), Supertrend (`10`, `3.0`), Stochastic (`14/3`), and 20-period Volume SMA / Relative Volume.
* **Confluence Evaluator (`engine/confluence.py`)**: Scores trend, momentum, volatility, and volume into a normalized **Confluence Score (`-100` to `+100`)** with verdicts (`STRONG_BUY`, `BUY`, `NEUTRAL`, `SELL`, `STRONG_SELL`), transparent trigger reasons, and ATR-based Stop-Loss / TP1 (`1.5R`) / TP2 (`2.5R`).
* **Market Data & Streaming Hub (`engine/data_feed.py` & `main.py`)**: Streams crypto pairs via CCXT (`BTC/USDT`, `ETH/USDT`, `SOL/USDT`, `BNB/USDT`, `XRP/USDT`, `DOGE/USDT`) and routes NSE equity symbols to `intel/equity_feed.py`, with automatic synthetic fallback when offline.
* **Technical Strategy Backtester (`engine/backtester.py`)**: Simulates historical trades with risk-based position sizing, win rate, profit factor, max drawdown, equity curve, and trade logs.

### 2. Stock Intelligence Engine (`intel/`) — NSE/BSE Equities
Designed per [Stock Intelligence Engine (intel ) - Design Spec v1.md](Stock%20Intelligence%20Engine%20(intel%20)%20-%20Design%20Spec%20v1.md):
* **Deterministic & Explainable**: Text becomes structured events (`classify_rules.py`, optional schema-validated `classify_llm.py`); scores across **1D**, **1W**, and **2W** NSE sessions (`09:15–15:30 IST`, `375 min/session`) are computed purely from stored events, market data, and versioned YAML/CSV config (`config_hash`).
* **Multi-Tier Ingestion & Normalization (`intel/sources/`, `intel/pipeline/`)**:
  * **T1 Official**: `nse_corp_ann`, `nse_data` (bhavcopy delivery %, option chain OI/PCR, FII/DII flows, board meetings, F&O ban), `bse_ann`, `company_ir` (HTML + `pdfplumber` PDF parsing), `pib`, `rbi`, `sebi`, `mospi_gst`.
  * **T2 Media/Macro/Calendar**: `moneycontrol` & `news_general` RSS (headline + short snippet + URL only), `global_macro` (Brent, USDINR, DXY, US10Y, S&P 500, Nasdaq, India VIX, Nifty 50, Gold, Copper), `econ_calendar`, and `x_accounts` (official X API v2 gated on `X_BEARER_TOKEN`; never scraped).
  * Rate limiting, ETag/`If-Modified-Since` caching, exponential backoff with jitter, circuit breakers, Indian number extraction (`₹ crore/lakh`, `%`, `bps`), exact + Jaccard (`≥ 0.8`) corroboration clustering, word-boundary entity resolution, and impact-graph fan-out.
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
├── main.py                      # FastAPI app, WebSocket hub, crypto loop & /api/intel mount
├── engine/                      # Technical indicators, confluence, data feed, backtester
├── intel/
│   ├── config/                  # Versioned YAML/CSV config (50 NSE stocks, holidays, weights, taxonomy)
│   ├── sources/                 # T1/T2 source adapters with circuit breakers & fixture parsers
│   ├── pipeline/                # Normalization, number extraction, dedupe, entities, rules/LLM, fanout, scheduler
│   ├── scoring/                 # 8 factor groups, aggregation, confidence/bands, overrides, explainability
│   ├── backtest/                # Zero-look-ahead replay, Spearman IC/bucket/ablation metrics, walk-forward tuner
│   ├── api.py                   # /api/intel APIRouter & IntelRuntime
│   ├── config_loader.py         # Pydantic config validation & SHA-256 config_hash
│   ├── db.py                    # SQLAlchemy 2.0 async ORM (SQLite default, Postgres-ready)
│   ├── equity_feed.py           # NSE/BSE OHLCV feed via yfinance with synthetic fallback
│   ├── models.py                # Pydantic v2 domain models
│   └── sessions.py              # NSE 09:15–15:30 IST trading session & holiday calendar
├── static/                      # Web terminal frontend (index.html, styles.css, app.js, lightweight-charts.js)
├── tests/intel/                 # Pytest verification suite & offline recorded fixtures
├── pytest.ini
└── requirements.txt
```

---

## 🛠️ Quick Start

### 1. Install Dependencies & Run Server

```powershell
# Activate virtual environment
.\.venv\Scripts\Activate.ps1

# Install dependencies (if setting up fresh)
pip install -r requirements.txt

# Run the FastAPI server
.\.venv\Scripts\uvicorn.exe main:app --host 127.0.0.1 --port 8000 --reload
```

Or run `python main.py` directly, then open:

```text
http://127.0.0.1:8000
```

### Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `ENV` | `dev` | Runtime mode (`dev` or `prod`); `prod` disables synthetic fallback, enforces `ADMIN_API_KEY`, and enables JSON logs |
| `ALLOW_SYNTHETIC_FALLBACK` | `true` (`dev`) / `false` (`prod`) | Gates offline synthetic candle fallback; when `false`, offline feeds return HTTP `503` (`STALE`) |
| `ADMIN_API_KEY` | unset (`dev`) / required (`prod`) | Bearer / `X-API-Key` token protecting `POST /*/config`, `POST /api/intel/ingest`, and backtest triggers |
| `CORS_ORIGINS` | `*` (`dev`) / explicit (`prod`) | Comma-separated CORS allowlist |
| `INTEL_DATABASE_URL` | `sqlite+aiosqlite:///intel/intel.db` | Async SQLAlchemy DB URL (PostgreSQL in prod: `postgresql+asyncpg://...`) |
| `REDIS_URL` | unset | Enables Redis Pub/Sub event bus for multi-worker API + dedicated worker fan-out |
| `WORKER_MODE` | `all` | Process role (`all` for local single-process, `api` for horizontally scaled gateway) |
| `X_BEARER_TOKEN` | unset (disabled) | Enables official X API v2 polling (`since_id` + `X_DAILY_READ_CAP` + `X_MONTHLY_SPEND_CAP_USD`) |
| `GEMINI_API_KEY` / `OPENAI_API_KEY` | unset (disabled) | Enables optional temperature-0 schema-validated LLM parser in `classify_llm.py` |

### Production Deployment (Docker Compose: Postgres + Redis + Workers)

```bash
# Run database migrations and start Postgres, Redis, API gateway (2 workers), streamer, and scheduler
docker compose up --build -d
```

The production stack includes:
* `migrate` (`alembic upgrade head` against PostgreSQL)
* `api` (`uvicorn main:app --workers 2`, `WORKER_MODE=api` subscribing to Redis Pub/Sub)
* `streamer` (`python workers.py streamer` publishing CCXT/NSE ticks to Redis)
* `scheduler` (`python workers.py scheduler` running T1/T2 ingestion & isolated PDF parsing)
* Probes & metrics: `GET /healthz`, `GET /readyz`, `GET /metrics` (Prometheus)

---

## 📡 API Endpoints

### Core Terminal & Technical Engine

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Web Trading Terminal Dashboard |
| `GET` | `/api/markets?market=nse` | Watched symbols (`nse` default, `crypto`, or `all`) with prices, % change & Intel verdicts |
| `GET` | `/api/candles?symbol=RELIANCE&timeframe=1d` | Historical OHLCV candles, indicators, technical signal & NSE Intel scorecards |
| `GET` | `/api/signals/latest` | Latest technical confluence signals |
| `POST` | `/api/backtest` | Run historical technical strategy backtest |
| `GET` / `POST` | `/api/strategy/config` | Read or live-update technical confluence weights |
| `WS` | `/ws` | Real-time feed (`SNAPSHOT`, `TICK`, `intel_event`, `intel_score_update`) |

### Stock Intelligence Engine (`/api/intel`)

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/intel/health` | Engine status, `config_hash`, company & holiday counts |
| `GET` | `/api/intel/companies` | List all 50 configured NSE companies |
| `GET` | `/api/intel/watchlist` | NSE watchlist with prices and `1D`/`1W`/`2W` verdict chips |
| `GET` | `/api/intel/stock/{symbol}` | Multi-horizon scorecards (`1D`, `1W`, `2W`) |
| `GET` | `/api/intel/stock/{symbol}/explain` | Group waterfall and top 15 formula-audited contributions |
| `GET` | `/api/intel/stock/{symbol}/events` | Events impacting the stock (direct + sector/bellwether read-across) |
| `GET` | `/api/intel/sector/{sector}` | Sector aggregate score, constituents, sensitivities, and policies |
| `GET` | `/api/intel/sectors/heatmap` | 1D score summary across all NSE sectors |
| `GET` | `/api/intel/macro` | Global & India macro board with 1D/5D z-scores and sector arrows |
| `GET` | `/api/intel/calendar` | Upcoming 14-day corporate, macro, and holiday calendar |
| `GET` | `/api/intel/feed` | Live watchlist event feed |
| `GET` | `/api/intel/sources/health` | Adapter health, failure counts, and average lag |
| `GET` / `POST` | `/api/intel/config` | Read or hot-update `weights.yaml` / `thresholds.yaml` (creates config version) |
| `POST` | `/api/intel/ingest` | Ingest a filing/news document and rescore affected stocks |
| `POST` | `/api/intel/backtest` | Run zero-look-ahead replay, Spearman IC, bucket table, and walk-forward tuning |

---

## 🧪 Running Tests

```powershell
.\.venv\Scripts\pytest.exe tests/intel -v
```

> **Disclaimer:** Quantitative signal intelligence is provided for research and informational purposes only. Not investment advice.
