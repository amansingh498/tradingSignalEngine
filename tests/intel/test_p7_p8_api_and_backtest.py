"""
P7-P8 Tests:
  - FastAPI /api/intel/* endpoints with isolated SQLite DB (no live network)
  - Zero-look-ahead ReplayEngine verification
  - Calibration metrics (Spearman IC, 5-bucket table, ablation) & walk-forward tuner
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.confluence import ConfluenceEngine
from intel.api import IntelRuntime, router as intel_router, set_intel_runtime
from intel.backtest.metrics import build_calibration_report
from intel.backtest.replay import ReplayEngine
from intel.backtest.tune import walk_forward_tune_horizon
from intel.config_loader import IntelConfigBundle
from intel.db import IntelDatabase
from intel.equity_feed import EquityFeedManager
from intel.models import Event


def _build_test_app(tmp_path: Path) -> FastAPI:
    cfg = IntelConfigBundle()
    db = IntelDatabase(url=f"sqlite+aiosqlite:///{(tmp_path / 'api_test.db').as_posix()}")
    eq = EquityFeedManager(allow_live=False)
    rt = IntelRuntime(
        config=cfg,
        db=db,
        equity_feed=eq,
        confluence_engine=ConfluenceEngine(),
        allow_live_network=False,
    )
    set_intel_runtime(rt)

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await rt.startup(start_scheduler=False, initial_sync=True)
        yield
        await rt.shutdown()

    app = FastAPI(lifespan=lifespan)
    app.include_router(intel_router)
    return app


def test_api_intel_endpoints_end_to_end(tmp_path: Path):
    app = _build_test_app(tmp_path)
    with TestClient(app) as client:
        r_health = client.get("/api/intel/health")
        assert r_health.status_code == 200
        assert r_health.json()["companies_count"] == 50

        r_watch = client.get("/api/intel/watchlist?symbols=RELIANCE,TCS")
        assert r_watch.status_code == 200
        assert len(r_watch.json()["watchlist"]) == 2

        r_ingest = client.post(
            "/api/intel/ingest",
            json={
                "source_id": "nse_corp_ann",
                "title": "RELIANCE: Q3 PAT beats estimates by 16%",
                "body": "Consolidated PAT beats consensus by 16%.",
                "symbol_hint": "RELIANCE",
            },
        )
        assert r_ingest.status_code == 200
        assert r_ingest.json()["count"] == 1

        r_stock = client.get("/api/intel/stock/RELIANCE")
        assert r_stock.status_code == 200
        sc_1d = r_stock.json()["scorecards"]["1D"]
        assert sc_1d["group_scores"]["CE"] > 0

        r_explain = client.get("/api/intel/stock/RELIANCE/explain?horizon=1D")
        assert r_explain.status_code == 200
        assert len(r_explain.json()["waterfall"]) == 8

        r_events = client.get("/api/intel/stock/RELIANCE/events")
        assert r_events.status_code == 200
        assert r_events.json()["count"] >= 1

        r_macro = client.get("/api/intel/macro")
        assert r_macro.status_code == 200
        assert len(r_macro.json()["macro"]) >= 8

        r_cal = client.get("/api/intel/calendar?symbol=RELIANCE")
        assert r_cal.status_code == 200

        r_sec = client.get("/api/intel/sector/IT")
        assert r_sec.status_code == 200

        r_cfg = client.get("/api/intel/config")
        assert r_cfg.status_code == 200

        r_bt = client.post(
            "/api/intel/backtest",
            json={"symbols": ["RELIANCE", "TCS"], "candles_count": 90, "horizons": ["1D", "1W"]},
        )
        assert r_bt.status_code == 200
        assert "report" in r_bt.json()


def test_replay_zero_look_ahead_and_calibration():
    cfg = IntelConfigBundle()
    eq = EquityFeedManager(allow_live=False)
    df = eq.generate_synthetic_history("RELIANCE", "1d", 100)
    bench = eq.generate_synthetic_history("^NSEI", "1d", 100)

    # Event published far in the future must NOT affect replay observations before it
    far_future = datetime.fromtimestamp(int(df.iloc[-1]["timestamp"]) / 1000.0, tz=timezone.utc) + timedelta(days=30)
    future_ev = Event(
        event_id="future_only",
        type="AUDITOR_FRAUD_DEFAULT",
        group="CE",
        scope="symbol",
        symbol="RELIANCE",
        sector="Upstream oil/gas",
        direction=-1,
        magnitude=90.0,
        tier="T1",
        published_at=far_future,
        effective_at=far_future,
        title="Future fraud event",
    )

    replay = ReplayEngine(cfg)
    obs_no_ev = replay.replay_symbol("RELIANCE", df, events=[], benchmark_df=bench, horizons=["1D", "1W"], step=2)
    obs_with_future = replay.replay_symbol("RELIANCE", df, events=[future_ev], benchmark_df=bench, horizons=["1D", "1W"], step=2)

    assert len(obs_no_ev) > 20
    assert [(o.score, o.confidence) for o in obs_no_ev] == [(o.score, o.confidence) for o in obs_with_future]

    report = build_calibration_report(obs_no_ev, cfg)
    assert report["horizons"]["1W"]["count"] > 10
    assert len(report["horizons"]["1W"]["buckets"]) == 5

    tune_res = walk_forward_tune_horizon(obs_no_ev, "1W", cfg, apply_if_improved=False)
    assert "baseline_oos_ic" in tune_res and "tuned_oos_ic" in tune_res


def test_main_app_mounts_intel_and_serves_ui(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("INTEL_DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'main_test.db').as_posix()}")
    import main

    main.data_feed.is_synthetic_mode = True
    main.data_feed._get_equity_feed().allow_live = False
    main.data_feed._get_equity_feed().is_synthetic_mode = True
    with TestClient(main.app) as client:
        r_root = client.get("/")
        assert r_root.status_code == 200
        assert "Stock Intel (NSE)" in r_root.text
        assert "NSE Stock Intel Signal" in r_root.text

        # Default /api/markets returns Indian NSE equities with Intel horizon chips
        r_markets = client.get("/api/markets")
        assert r_markets.status_code == 200
        m_data = r_markets.json()
        assert m_data["market"] == "nse"
        assert len(m_data["markets"]) == 12
        assert m_data["markets"][0]["market"] == "NSE"
        assert "1D" in m_data["markets"][0]["horizons"]

        r_crypto = client.get("/api/markets?market=crypto")
        assert r_crypto.status_code == 200
        assert len(r_crypto.json()["markets"]) == 6
        assert r_crypto.json()["markets"][0]["market"] == "CRYPTO"

        r_all = client.get("/api/markets?market=all")
        assert r_all.status_code == 200
        assert len(r_all.json()["markets"]) == 18

        r_eq = client.get("/api/candles?symbol=RELIANCE&timeframe=1d&limit=60")
        assert r_eq.status_code == 200
        eq_json = r_eq.json()
        assert eq_json["market"] == "NSE"
        assert len(eq_json["candles"]) == 60
        assert "1D" in eq_json["intel_scorecards"]

        r_ih = client.get("/api/intel/health")
        assert r_ih.status_code == 200
        assert r_ih.json()["status"] == "ok"

