"""
Dedicated Background Worker Entrypoints for Horizontal Production Deployment:
  - `python workers.py streamer`  : CCXT + NSE market data loop -> Redis Pub/Sub
  - `python workers.py scheduler` : T1/T2 ingestion scheduler + isolated PDF -> Postgres + Redis Pub/Sub
"""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any, Dict

from engine.confluence import ConfluenceConfig, ConfluenceEngine
from engine.data_feed import DataFeedManager, WATCHLIST_DEFAULTS
from engine.indicators import compute_all_indicators
from intel.api import IntelRuntime, set_intel_runtime
from intel.equity_feed import DEFAULT_NSE_WATCHLIST
from intel.models import LiveDataUnavailableError
from intel.observability import configure_logging
from intel.pubsub import RedisEventBus

logger = logging.getLogger("aslan.workers")


async def run_streamer() -> None:
    configure_logging()
    bus = RedisEventBus()
    await bus.connect()
    data_feed = DataFeedManager(exchange_id="binance")
    confluence_engine = ConfluenceEngine(ConfluenceConfig())
    intel_rt = IntelRuntime(
        confluence_engine=confluence_engine,
        equity_feed=data_feed._get_equity_feed(),
        ws_broadcast=bus.publish,
        allow_live_network=True,
    )
    set_intel_runtime(intel_rt)
    await intel_rt.startup(start_scheduler=False, initial_sync=False)
    logger.info("Market streamer worker started (NSE + Crypto -> Redis Pub/Sub).")

    tick_cycle = 0
    try:
        while True:
            for sym in DEFAULT_NSE_WATCHLIST:
                try:
                    df = await data_feed.get_candles(sym, timeframe="1d", limit=160, advance_tick=True)
                    df_ind = compute_all_indicators(df)
                    sig = confluence_engine.evaluate(df_ind, symbol=sym, timeframe="1d")
                    if sig:
                        last_candle = df_ind.iloc[-1].to_dict()
                        await bus.publish({
                            "type": "TICK",
                            "market": "NSE",
                            "data_quality": data_feed.get_symbol_quality(sym),
                            "symbol": sym,
                            "timeframe": "1d",
                            "price": sig.price,
                            "candle": {
                                "time": int(last_candle["timestamp"] / 1000),
                                "open": float(last_candle["open"]),
                                "high": float(last_candle["high"]),
                                "low": float(last_candle["low"]),
                                "close": float(last_candle["close"]),
                                "volume": float(last_candle["volume"]),
                                "ema_9": float(last_candle.get("ema_9", last_candle["close"])),
                                "ema_21": float(last_candle.get("ema_21", last_candle["close"])),
                            },
                            "signal": sig.model_dump(),
                        })
                except LiveDataUnavailableError as exc:
                    logger.warning("NSE stream degraded for %s: %s", sym, exc)

            for sym in WATCHLIST_DEFAULTS.keys():
                try:
                    df = await data_feed.get_candles(sym, timeframe="15m", limit=120)
                    df_ind = compute_all_indicators(df)
                    sig = confluence_engine.evaluate(df_ind, symbol=sym, timeframe="15m")
                    if sig:
                        last_candle = df_ind.iloc[-1].to_dict()
                        await bus.publish({
                            "type": "TICK",
                            "market": "CRYPTO",
                            "data_quality": data_feed.get_symbol_quality(sym),
                            "symbol": sym,
                            "timeframe": "15m",
                            "price": sig.price,
                            "candle": {
                                "time": int(last_candle["timestamp"] / 1000),
                                "open": float(last_candle["open"]),
                                "high": float(last_candle["high"]),
                                "low": float(last_candle["low"]),
                                "close": float(last_candle["close"]),
                                "volume": float(last_candle["volume"]),
                                "ema_9": float(last_candle.get("ema_9", last_candle["close"])),
                                "ema_21": float(last_candle.get("ema_21", last_candle["close"])),
                            },
                            "signal": sig.model_dump(),
                        })
                except LiveDataUnavailableError as exc:
                    logger.warning("Crypto stream degraded for %s: %s", sym, exc)

            tick_cycle += 1
            if tick_cycle % 15 == 0:
                for sym in DEFAULT_NSE_WATCHLIST:
                    try:
                        prev_1d = intel_rt.latest_scorecards.get(sym, {}).get("1D")
                        cards = await intel_rt.compute_and_store_scorecards(sym)
                        new_1d = cards.get("1D")
                        await bus.publish({
                            "type": "intel_score_update",
                            "symbol": sym,
                            "delta_1d": (new_1d.score - prev_1d.score) if (prev_1d and new_1d) else 0,
                            "scorecards": {h: c.model_dump(mode="json") for h, c in cards.items()},
                        })
                    except Exception as exc:
                        logger.warning("Intel refresh error for %s: %s", sym, exc)

            await asyncio.sleep(2.0)
    finally:
        await intel_rt.shutdown()
        await data_feed.close()
        await bus.close()


async def run_scheduler() -> None:
    configure_logging()
    bus = RedisEventBus()
    await bus.connect()

    async def _broadcast(msg: Dict[str, Any]) -> None:
        await bus.publish(msg)

    intel_rt = IntelRuntime(
        ws_broadcast=_broadcast,
        allow_live_network=True,
    )
    set_intel_runtime(intel_rt)
    await intel_rt.startup(start_scheduler=True, initial_sync=True)
    logger.info("Intel ingestion scheduler worker started.")
    try:
        while True:
            await asyncio.sleep(30.0)
    finally:
        await intel_rt.shutdown()
        await bus.close()


def main() -> int:
    role = sys.argv[1].strip().lower() if len(sys.argv) > 1 else ""
    if role == "streamer":
        asyncio.run(run_streamer())
        return 0
    if role == "scheduler":
        asyncio.run(run_scheduler())
        return 0
    print("Usage: python workers.py [streamer|scheduler]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
