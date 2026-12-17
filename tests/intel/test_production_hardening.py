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
