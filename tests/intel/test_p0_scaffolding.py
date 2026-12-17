"""
P0 Tests: Config validation, 50 NSE companies, holidays, SQLite DB seeding,
and equity candle feed returning DataFeedManager-compatible schema.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from engine.data_feed import DataFeedManager
from intel.config_loader import IntelConfigBundle
from intel.db import IntelDatabase
from intel.equity_feed import EquityFeedManager


def test_config_loads_50_companies_and_valid_weights():
    cfg = IntelConfigBundle()
    assert len(cfg.companies) == 50
    assert "RELIANCE" in cfg.companies
    assert "TCS" in cfg.companies
    assert len(cfg.holidays) >= 30
    assert len(cfg.config_hash) == 16

    for h, w_map in cfg.weights.horizon_weights.items():
        assert abs(sum(w_map.values()) - 1.0) < 1e-4, f"{h} weights must sum to 1"


@pytest.mark.asyncio
async def test_db_create_and_seed(tmp_path: Path):
    db_file = tmp_path / "test_intel.db"
    db = IntelDatabase(url=f"sqlite+aiosqlite:///{db_file.as_posix()}")
    cfg = IntelConfigBundle()
    await db.create_tables()
    await db.seed_master_data(cfg)
    await db.close()
    assert db_file.exists()


@pytest.mark.asyncio
async def test_equity_candles_load_for_5_nse_symbols():
    eq = EquityFeedManager(allow_live=False)
    for sym in ("RELIANCE", "TCS", "HDFCBANK", "ONGC", "BPCL"):
        df = await eq.get_candles(sym, timeframe="1d", limit=120)
        assert list(df.columns) == ["timestamp", "open", "high", "low", "close", "volume"]
        assert len(df) == 120
        assert (df["close"] > 0).all()

    # DataFeedManager integrates NSE symbols cleanly while preserving crypto
    dfm = DataFeedManager(exchange_id="binance")
    dfm.is_synthetic_mode = True
    dfm._get_equity_feed().allow_live = False
    dfm._get_equity_feed().is_synthetic_mode = True

    nse_df = await dfm.get_candles("RELIANCE", timeframe="1d", limit=60)
    crypto_df = await dfm.get_candles("BTC/USDT", timeframe="15m", limit=60)
    assert len(nse_df) == 60
    assert len(crypto_df) == 60
    await dfm.close()
