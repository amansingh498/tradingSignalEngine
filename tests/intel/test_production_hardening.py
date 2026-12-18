"""
Production Hardening Tests:
  - ALLOW_SYNTHETIC_FALLBACK=false returns HTTP 503 + STALE data quality
  - Admin bearer auth fail-closed in ENV=prod, 401/403 enforcement, and 429 rate limiting
  - Immutable config_versions snapshots (no YAML disk mutation) + restart restore
  - X API v2 since_id checkpointing, UTC-day rollover, and budget cap enforcement
  - Isolated PDF subprocess size & error guards
  - /healthz, /readyz, /metrics probes
  - Alembic upgrade head against a clean SQLite database
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from intel.equity_feed import EquityFeedManager
from intel.models import LiveDataUnavailableError
from intel.security import backtest_rate_limiter, mutating_rate_limiter
from intel.sources.company_ir import extract_text_isolated
from intel.sources.x_accounts import XAccountsAdapter


@pytest.mark.asyncio
async def test_synthetic_fallback_gate_raises_when_disabled():
    eq = EquityFeedManager(allow_live=False, allow_synthetic_fallback=False)
    with pytest.raises(LiveDataUnavailableError):
        await eq.get_candles("RELIANCE", timeframe="1d", limit=60)
    assert eq.get_symbol_quality("RELIANCE") == "STALE"


def test_prod_auth_rate_limit_probes_and_immutable_config(tmp_path: Path, monkeypatch):
    mutating_rate_limiter.reset()
    backtest_rate_limiter.reset()

    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'prod_hardening.db').as_posix()}"
    monkeypatch.setenv("INTEL_DATABASE_URL", db_url)
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("ALLOW_SYNTHETIC_FALLBACK", "false")
    monkeypatch.setenv("WORKER_MODE", "api")  # Avoid background CCXT/yfinance loops in unit test
    monkeypatch.delenv("ADMIN_API_KEY", raising=False)

    import main

    weights_path = Path("intel/config/weights.yaml")
    weights_before = weights_path.read_text(encoding="utf-8")

    with TestClient(main.app) as client:
        # 1. Probes
        r_hz = client.get("/healthz")
        assert r_hz.status_code == 200
        assert r_hz.json()["status"] == "alive"

        r_rz = client.get("/readyz")
        assert r_rz.status_code == 200
        assert r_rz.json()["status"] == "ready"

        r_met = client.get("/metrics")
        assert r_met.status_code == 200
        assert "aslan_ws_clients" in r_met.text

        # 2. Live feed unavailable + ALLOW_SYNTHETIC_FALLBACK=false -> 503 STALE
        main.data_feed.is_synthetic_mode = True
        main.data_feed._get_equity_feed().clear_cache()
        main.data_feed._get_equity_feed().is_synthetic_mode = True
        r_stale = client.get("/api/candles?symbol=RELIANCE&timeframe=1d&limit=60")
        assert r_stale.status_code == 503
        assert r_stale.json()["data_quality"] == "STALE"

        # 3. Fail closed when ADMIN_API_KEY is unset in ENV=prod
        r_no_cfg = client.post("/api/intel/ingest", json={"title": "Test", "body": "Test"})
        assert r_no_cfg.status_code == 503

        # 4. Enforce bearer auth when ADMIN_API_KEY is set
        monkeypatch.setenv("ADMIN_API_KEY", "prod-secret-token")
        assert client.post("/api/intel/ingest", json={"title": "T", "body": "B"}).status_code == 401
        assert (
            client.post(
                "/api/intel/ingest",
                headers={"Authorization": "Bearer wrong-token"},
                json={"title": "T", "body": "B"},
            ).status_code
            == 403
        )

        # 5. Valid bearer auth updates config immutably without touching weights.yaml on disk
        r_cfg = client.post(
            "/api/intel/config",
            headers={"Authorization": "Bearer prod-secret-token"},
            json={
                "horizon_weights": {
                    "1D": {
                        "CE": 0.40,
                        "FU": 0.05,
                        "FL": 0.10,
                        "SP": 0.10,
                        "MI": 0.05,
                        "GL": 0.10,
                        "SE": 0.05,
                        "TE": 0.15,
                    }
                },
                "persist": True,  # Even with persist=True, ENV=prod refuses local YAML mutation
            },
        )
        assert r_cfg.status_code == 200
        new_hash = r_cfg.json()["config_hash"]
        assert weights_path.read_text(encoding="utf-8") == weights_before

        # 6. Rate limiting triggers 429
        monkeypatch.setenv("RATE_LIMIT_PER_MIN", "2")
        mutating_rate_limiter.reset()
        headers = {"Authorization": "Bearer prod-secret-token"}
        assert client.post("/api/strategy/config", headers=headers, json={"weight_rsi": 16}).status_code == 200
        assert client.post("/api/strategy/config", headers=headers, json={"weight_rsi": 17}).status_code == 200
        assert client.post("/api/strategy/config", headers=headers, json={"weight_rsi": 18}).status_code == 429

    # 7. Restarting against same DB restores immutable config snapshot
    mutating_rate_limiter.reset()
    with TestClient(main.app) as client2:
        r_restored = client2.get("/api/intel/config")
        assert r_restored.status_code == 200
        assert r_restored.json()["config_hash"] == new_hash


def test_x_accounts_since_id_and_budget_caps():
    x_adp = XAccountsAdapter(handles=["FinMinIndia"], enabled=True, daily_read_cap=2, monthly_spend_cap_usd=1.0)
    x_adp.enabled = True
    payload = {
        "data": [
            {"id": "100", "author_id": "1", "created_at": "2026-12-17T05:00:00Z", "text": "Tweet 1"},
            {"id": "105", "author_id": "1", "created_at": "2026-12-17T05:05:00Z", "text": "Tweet 2"},
        ],
        "includes": {"users": [{"id": "1", "username": "FinMinIndia"}]},
    }
    docs = x_adp.parse_raw(payload)
    assert len(docs) == 2
    assert x_adp.since_id == "105"
    assert x_adp.daily_reads == 2
    assert x_adp.monthly_spend_usd == pytest.approx(2 * 0.005 + 0.010, rel=1e-4)
    assert not x_adp.can_poll()
    assert x_adp.get_health()["status"] == "BUDGET_CAPPED"

    # Next UTC day resets daily_reads
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    assert x_adp.can_poll(now=tomorrow)
    assert x_adp.daily_reads == 0


@pytest.mark.asyncio
async def test_isolated_pdf_size_cap():
    oversized = b"%PDF-1.4 " + (b"0" * 2048)
    with pytest.raises(ValueError, match="exceeds max allowed size"):
        await extract_text_isolated(oversized, max_bytes=1024)


def test_alembic_upgrade_head_on_clean_sqlite(tmp_path: Path):
    db_file = tmp_path / "alembic_test.db"
    env = dict(os.environ)
    env["INTEL_DATABASE_URL"] = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    res = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Alembic failed: {res.stderr}"
    assert db_file.exists()


@pytest.mark.asyncio
async def test_long_url_ingest_deduper_hydration_and_calendar_idempotency(tmp_path: Path):
    from sqlalchemy import select
    from intel.config_loader import IntelConfigBundle
    from intel.db import CalendarEventRow, IntelDatabase, RawDocumentRow, ScorecardRow
    from intel.models import CalendarEvent, RawDocument
    from intel.pipeline.scheduler import IntelPipelineCoordinator
    from intel.api import IntelRuntime

    db = IntelDatabase(url=f"sqlite+aiosqlite:///{(tmp_path / 'ingest_cal.db').as_posix()}")
    eq = EquityFeedManager(allow_live=False)
    rt = IntelRuntime(config=IntelConfigBundle(), db=db, equity_feed=eq, allow_live_network=False)
    await rt.startup(start_scheduler=False, initial_sync=False)

    # 1. Three distinct articles sharing the same 72-char RSS URL prefix must all persist cleanly
    prefix = "https://www.moneycontrol.com/news/business/markets/long-identical-prefix-segment/"
    now = datetime.now(timezone.utc)
    docs = [
        RawDocument(
            source_id="moneycontrol",
            external_id=f"{prefix}article-{i}-reliance-beats-estimates.html",
            url=f"{prefix}article-{i}.html",
            title=f"RELIANCE Q{i} PAT beats estimates by {10 + i}%",
            body="Reliance quarterly earnings ahead of expectations.",
            published_at_utc=now - timedelta(minutes=i),
        )
        for i in (1, 2, 3)
    ]
    events = await rt.coordinator.ingest_documents(docs)
    assert len(events) == 3

    async with db.session_factory() as session:
        rows = (await session.execute(select(RawDocumentRow))).scalars().all()
        assert len(rows) == 3

    # Hydrating a fresh coordinator must deduplicate those 3 already-ingested documents
    coord2 = IntelPipelineCoordinator(config=rt.config, db=db, allow_live_network=False)
    loaded = await coord2.hydrate_deduper()
    assert loaded == 3
    events_dup = await coord2.ingest_documents(docs)
    assert len(events_dup) == 0

    # 2. Legacy cal_* rows are cleaned up and baseline_* rows do not duplicate across syncs
    async with db.session_factory() as session:
        session.add(
            CalendarEventRow(
                id="cal_FNO_EXPIRY_2099-01-01",
                date=datetime(2099, 1, 1).date(),
                scope="market",
                type="FNO_EXPIRY",
                importance=2,
                source="econ_calendar",
                title="Legacy expiry",
            )
        )
        await session.commit()
    await rt.coordinator.sync_calendar_baseline()
    await rt.coordinator.sync_calendar_baseline()
    async with db.session_factory() as session:
        cal_ids = [r.id for r in (await session.execute(select(CalendarEventRow))).scalars().all()]
    assert not any(cid.startswith("cal_") for cid in cal_ids)
    assert "baseline_fno_expiry" in cal_ids

    # 3. Single-horizon explain must not wipe other horizons, and unchanged recomputes avoid DB bloat
    await rt.compute_and_store_scorecards("RELIANCE")
    await rt.compute_and_store_scorecards("RELIANCE", horizons=["1D"])
    assert set(rt.latest_scorecards["RELIANCE"].keys()) == {"1D", "1W", "2W"}

    async with db.session_factory() as session:
        before_cnt = len((await session.execute(select(ScorecardRow))).scalars().all())
    await rt.compute_and_store_scorecards("RELIANCE")
    async with db.session_factory() as session:
        after_cnt = len((await session.execute(select(ScorecardRow))).scalars().all())
    assert after_cnt == before_cnt

    await rt.shutdown()


@pytest.mark.asyncio
async def test_bse_rss_fallback_tmpv_alias_cooldown_and_favicon(tmp_path: Path, monkeypatch):
    from intel.equity_feed import normalize_nse_symbol
    from intel.sources.bse import BseAnnouncementsAdapter

    assert normalize_nse_symbol("TATAMOTORS") == "TMPV"
    req_txt = Path("requirements.txt").read_text(encoding="utf-8")
    assert "beautifulsoup4" in req_txt and "lxml" in req_txt

    bse = BseAnnouncementsAdapter()
    rss_xml = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel><title>BSE Notices</title>
    <item><title>Enhanced Surveillance Measure (ESM)</title>
    <link>https://www.bseindia.com/downloads/UploadDocs/Notices/test.pdf</link>
    <pubDate>Fri, 18 Dec 2026 14:04:09 GMT</pubDate></item>
    </channel></rss>"""
    docs = bse.parse_raw(rss_xml)
    assert len(docs) == 1
    assert "Surveillance" in docs[0].title

    # EquityFeedManager uses per-symbol cooldown instead of permanent lockout
    eq = EquityFeedManager(allow_live=True, failure_cooldown_seconds=10.0)
    monkeypatch.setattr(eq, "_fetch_yfinance_sync", lambda *a, **k: None)
    df1 = await eq.get_candles("RELIANCE", timeframe="1d", limit=30)
    assert len(df1) == 30
    assert "RELIANCE" in eq._failed_cooldowns
    assert not eq.is_synthetic_mode

    # Single failure in Base HTTP does not double-count fail_count
    async def _fail_get(*args, **kwargs):
        raise RuntimeError("403 Forbidden")

    bse.http_get = _fail_get  # type: ignore[method-assign]
    bse._prefer_rss_fallback = True
    await bse.fetch()
    assert bse.fail_count == 1

    # /favicon.ico and Redis pubsub state warmup work cleanly
    monkeypatch.setenv("INTEL_DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'fav_test.db').as_posix()}")
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("WORKER_MODE", "api")
    import main

    with TestClient(main.app) as client:
        assert client.get("/favicon.ico").status_code == 200
        await main._handle_pubsub_message({"type": "TICK", "symbol": "RELIANCE", "price": 1350.5, "signal": {"verdict": "BUY", "score": 35}})
        assert main.latest_signals["RELIANCE"]["verdict"] == "BUY"
        assert main.data_feed.live_prices["RELIANCE"] == 1350.5


@pytest.mark.asyncio
async def test_deployment_url_normalization_preflight_and_worker_health(tmp_path: Path, monkeypatch):
    from intel.db import IntelDatabase
    from intel.settings import get_settings, normalize_database_url
    from scripts.preflight import run_preflight
    import workers

    # 1. PaaS DATABASE_URL normalization (Neon/Render/Railway: postgres://, sslmode -> ssl, strip channel_binding)
    assert (
        normalize_database_url("postgres://u:p@host:5432/db?sslmode=require")
        == "postgresql+asyncpg://u:p@host:5432/db?ssl=require"
    )
    assert (
        normalize_database_url("postgresql://u:pw@ep-x.neon.tech/neondb?sslmode=require&channel_binding=require")
        == "postgresql+asyncpg://u:pw@ep-x.neon.tech/neondb?ssl=require"
    )
    assert (
        normalize_database_url("postgresql://u:p@host:5432/db")
        == "postgresql+asyncpg://u:p@host:5432/db"
    )
    pg_db = IntelDatabase("postgresql+asyncpg://u:p@host:5432/db?ssl=require")
    try:
        assert pg_db.engine.pool._pre_ping is True
        assert pg_db.engine.pool._recycle == 240
    finally:
        await pg_db.close()
    monkeypatch.delenv("INTEL_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@host:5432/db?sslmode=require")
    assert get_settings().database_url == "postgresql+asyncpg://u:p@host:5432/db?ssl=require"

    # 2. Production preflight fails on weak secret / synthetic fallback / wildcard CORS
    db_file = tmp_path / "preflight.db"
    monkeypatch.setenv("INTEL_DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("ALLOW_SYNTHETIC_FALLBACK", "true")
    monkeypatch.setenv("ADMIN_API_KEY", "change-me-in-prod")
    monkeypatch.setenv("CORS_ORIGINS", "*")
    monkeypatch.setenv("WORKER_MODE", "all")

    bad_errors = await run_preflight(allow_dev=False)
    assert any("ALLOW_SYNTHETIC_FALLBACK" in e for e in bad_errors)
    assert any("ADMIN_API_KEY" in e for e in bad_errors)
    assert any("CORS_ORIGINS" in e for e in bad_errors)

    # Strict preflight passes when cleanly configured
    monkeypatch.setenv("ALLOW_SYNTHETIC_FALLBACK", "false")
    monkeypatch.setenv("ADMIN_API_KEY", "a_very_strong_prod_secret_token_12345")
    monkeypatch.setenv("CORS_ORIGINS", "https://signals.example.com")
    ok_errors = await run_preflight(allow_dev=False)
    assert ok_errors == []

    monkeypatch.setenv("CORS_ORIGIN_REGEX", r"^https://.*\.vercel\.app$")
    monkeypatch.setenv("CRYPTO_EXCHANGE_ID", "kucoin")
    st_vercel = get_settings()
    assert st_vercel.cors_origin_regex == r"^https://.*\.vercel\.app$"
    assert st_vercel.crypto_exchange_id == "kucoin"

    # 3. Worker healthcheck verifies DB ping + heartbeat freshness
    hb_path = tmp_path / "hb"
    monkeypatch.setattr(workers, "HEARTBEAT_PATH", hb_path)
    workers._touch_heartbeat("streamer")
    assert await workers.check_worker_health(max_heartbeat_age_sec=60.0)
    hb_path.write_text("streamer:100.0", encoding="utf-8")
    assert not await workers.check_worker_health(max_heartbeat_age_sec=60.0)

    # 4. Deployment artifacts & LF entrypoint integrity
    for rel in (
        ".env.example",
        "Dockerfile",
        "docker-compose.yml",
        "render.yaml",
        "vercel.json",
        "scripts/build-vercel.mjs",
        "static/js/config.js",
        "deploy/Caddyfile",
        "deploy/DEPLOYMENT.md",
        ".github/workflows/ci.yml",
    ):
        assert Path(rel).exists(), f"Missing deployment artifact: {rel}"
    render_txt = Path("render.yaml").read_text(encoding="utf-8")
    assert "plan: free" in render_txt
    assert "basic-256mb" not in render_txt
    entrypoint_bytes = Path("scripts/entrypoint.sh").read_bytes()
    assert b"\r\n" not in entrypoint_bytes, "scripts/entrypoint.sh must use LF line endings"
