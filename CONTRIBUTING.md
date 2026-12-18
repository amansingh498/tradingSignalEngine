# Contributing to Aslan Trading Signal Engine

Thank you for your interest in contributing! Whether you are fixing a bug, adding a technical indicator, expanding NSE/BSE source coverage, tightening tests, or improving documentation, your help is welcome.

---

## Ways to Contribute

- **Bug Reports**: Open an issue with reproduction steps, environment details (`ENV=dev` vs `ENV=prod`, OS, Python version), relevant logs, and the endpoint or UI view affected.
- **Feature & Adapter Proposals**: Before building large features (such as a new intelligence source adapter or factor rule), open an issue outlining the data source, reliability/rate-limit safeguards, and expected scoring impact.
- **Pull Requests**: Submit focused, well-tested pull requests targeting the `main` branch.

---

## Development Setup

### Prerequisites

- **Python 3.12+** (CI runs on Python 3.12; Windows, macOS, and Linux are supported)
- **Node.js 22+** (only needed if modifying or testing the Vercel static build via `scripts/build-vercel.mjs`)
- **Docker Desktop / Engine** (optional, for verifying container builds or running PostgreSQL + Redis locally)

### Setup & Run Locally

**Windows (PowerShell):**
```powershell
python -m venv .venv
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

If you need custom local settings, copy `.env.example` to `.env` (never commit `.env`).

---

## Repository Map

- `main.py` — FastAPI gateway, probes (`/healthz`, `/readyz`, `/metrics`), WebSocket hub (`/ws`), and market endpoints
- `workers.py` — Standalone `streamer` and `scheduler` worker entrypoints
- `engine/` — Vectorized technical indicators, confluence evaluation, CCXT/equity market feeds, and strategy backtester
- `intel/` — Stock Intelligence Engine (`config/`, `sources/`, `pipeline/`, `scoring/`, `backtest/`, `api.py`, `db.py`, `security.py`, `settings.py`)
- `static/` — Web terminal UI (`index.html`, `styles.css`, `js/config.js`, `js/app.js`)
- `alembic/` — Async SQLAlchemy schema migrations (compatible with SQLite and PostgreSQL)
- `scripts/` — `preflight.py`, `entrypoint.sh`, and `build-vercel.mjs`
- `tests/` — Offline pytest suite and XML/JSON/CSV fixtures in `tests/intel/fixtures/`

---

## Engineering Standards & Guardrails

Please preserve these core invariants when making changes:

1. **Deterministic Scoring & Zero Look-Ahead**
   - Changes to `intel/scoring/` and `intel/backtest/` must remain strictly deterministic from stored events, market data, and versioned configuration (`config_hash`).
   - Preserve point-in-time boundaries during replay (`ReplayEngine`) and keep hard risk overrides intact.
2. **Fail-Closed Security & Environment Gates**
   - Never bypass `ENV=prod` checks in `intel/settings.py`, `intel/security.py`, or `scripts/preflight.py`.
   - When `ALLOW_SYNTHETIC_FALLBACK=false`, offline feeds must fail closed (`503` / `STALE`) rather than synthesizing market candles.
   - Never hardcode secrets, tokens, or credentials.
3. **Compliant & Isolated Data Ingestion**
   - Use official RSS/API endpoints with ETag/`If-Modified-Since` caching, backoff, and circuit breakers. Do not add unauthorized web scrapers (for example, X/Twitter access is strictly gated through official X API v2 via `X_BEARER_TOKEN` with `since_id` and budget caps).
   - Keep untrusted PDF parsing isolated in `intel/sources/pdf_worker.py` with byte, page, and timeout limits.
4. **Offline Fixture Testing**
   - CI runs without live market credentials or brittle external network calls. Place sample payloads in `tests/intel/fixtures/` when adding or modifying parsers, source adapters, or scoring factors.
5. **Split-Origin Frontend Compatibility**
   - All frontend REST requests in `static/js/app.js` must go through `apiUrl(...)` and WebSockets through `wsEndpointUrl()` so same-origin (Docker/Render) and split-origin (Vercel + Render) deployments stay consistent.
6. **Database Migrations & File Formats**
   - Any schema change in `intel/db.py` requires a corresponding Alembic revision in `alembic/` tested against a clean database.
   - Follow `.gitattributes` rules (`LF` line endings for `*.py`, `*.sh`, `*.yml`, `*.yaml`, and `Dockerfile`).

---

## Verification Checklist Before Opening a PR

Run the same checks executed by `.github/workflows/ci.yml`:

### 1. Run the Test Suite
```bash
pytest -v
```
On Windows:
```powershell
.\.venv\Scripts\pytest.exe -v
```

### 2. Validate Clean SQLite Migrations & Preflight
On Linux / macOS:
```bash
INTEL_DATABASE_URL="sqlite+aiosqlite:///./ci_alembic_test.db" python -m alembic upgrade head
INTEL_DATABASE_URL="sqlite+aiosqlite:///./ci_alembic_test.db" python -m scripts.preflight --allow-dev
rm -f ci_alembic_test.db
```

On Windows (PowerShell):
```powershell
$env:INTEL_DATABASE_URL = "sqlite+aiosqlite:///./ci_alembic_test.db"
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m scripts.preflight --allow-dev
Remove-Item -Force ci_alembic_test.db
Remove-Item Env:INTEL_DATABASE_URL
```

### 3. Additional Checks (When Touching Frontend or Containers)
```bash
# Vercel static bundle check (clean dist/ afterward)
API_BASE_URL=https://example.onrender.com node scripts/build-vercel.mjs

# Docker Compose & image validation
docker compose config -q
docker build -t aslan-signal-engine:local .
```

---

## Commit & Pull Request Conventions

- Use **Conventional Commits** matching the repository history:
  - `feat(scope): ...` — new indicator, endpoint, source adapter, or UI feature
  - `fix(scope): ...` — bug fix or reliability hardening
  - `test(scope): ...` — new or expanded tests and fixtures
  - `docs(scope): ...` — documentation updates
  - `chore(scope): ...` / `refactor(scope): ...` — maintenance or internal cleanup
- Keep commits scoped logically and ensure `git status` contains no `.env` files, `dist/` build outputs, or local SQLite artifacts (`*.db`).
- In your PR description, summarize **what changed**, **why**, and **which tests/checks you ran**.

---

## License & Disclaimer

By contributing to this repository, you agree that your contributions will be licensed under the **MIT License** (see [LICENSE](LICENSE)).

> All signals, analytics, and backtest outputs generated by this software are strictly for research and educational purposes and do **not** constitute investment or financial advice.
