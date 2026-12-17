"""
FastAPI Server & Real-time WebSocket Hub for Trading Signal Engine.
Coordinates data feeds, indicator calculations, confluence analysis, backtesting,
and real-time streaming to the interactive frontend dashboard.
"""
import asyncio
import json
from contextlib import asynccontextmanager
from typing import Dict, List, Set, Any, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from engine.indicators import compute_all_indicators
from engine.confluence import ConfluenceEngine, ConfluenceConfig, SignalDetail
from engine.data_feed import DataFeedManager, WATCHLIST_DEFAULTS
from engine.backtester import StrategyBacktester
from intel.api import IntelRuntime, get_intel_runtime, router as intel_router, set_intel_runtime
from intel.equity_feed import DEFAULT_NSE_WATCHLIST, NSE_SEED_PRICES, normalize_nse_symbol


class BacktestRequest(BaseModel):
    symbol: str = "RELIANCE"
    timeframe: str = "1d"
    candles_count: int = 250
    initial_capital: float = 100000.0
    risk_per_trade_pct: float = 2.0


class ConfigUpdateRequest(BaseModel):
    weight_ema_cross: Optional[float] = None
    weight_macro_trend: Optional[float] = None
    weight_supertrend: Optional[float] = None
    weight_rsi: Optional[float] = None
    weight_macd: Optional[float] = None
    weight_bollinger: Optional[float] = None
    weight_volume: Optional[float] = None
    atr_sl_multiplier: Optional[float] = None
    rr_tp1_multiplier: Optional[float] = None
    rr_tp2_multiplier: Optional[float] = None


class ConnectionManager:
    def __init__(self):
        self.active_connections: Set[WebSocket] = set()

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.add(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.discard(websocket)

    async def broadcast(self, message: dict):
        if not self.active_connections:
            return
        dead = []
        for connection in self.active_connections:
            try:
                await connection.send_text(json.dumps(message))
            except Exception:
                dead.append(connection)
        for d in dead:
            self.active_connections.discard(d)


# Core state
data_feed = DataFeedManager(exchange_id="binance")
confluence_config = ConfluenceConfig()
confluence_engine = ConfluenceEngine(confluence_config)
backtester = StrategyBacktester(confluence_engine)
ws_manager = ConnectionManager()
latest_signals: Dict[str, Dict[str, Any]] = {}
background_task: Optional[asyncio.Task] = None


async def _evaluate_and_broadcast_tick(symbol: str, timeframe: str, limit: int, market: str, advance_tick: bool = False):
    df = await data_feed.get_candles(symbol, timeframe=timeframe, limit=limit, advance_tick=advance_tick)
    df_with_ind = compute_all_indicators(df)
    sig = confluence_engine.evaluate(df_with_ind, symbol=symbol, timeframe=timeframe)
    if not sig:
        return
    sig_dict = sig.model_dump()
    latest_signals[symbol] = sig_dict
    last_candle = df_with_ind.iloc[-1].to_dict()
    broadcast_payload = {
        "type": "TICK",
        "market": market,
        "symbol": symbol,
        "timeframe": timeframe,
        "price": sig_dict["price"],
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
        "signal": sig_dict,
    }
    await ws_manager.broadcast(broadcast_payload)


async def market_streaming_loop():
    """Background engine loop updating NSE equities & crypto signals every 2 seconds."""
    crypto_symbols = list(WATCHLIST_DEFAULTS.keys())
    nse_symbols = list(DEFAULT_NSE_WATCHLIST)
    tick_cycle = 0
    print("[Engine] Background streaming loop started (NSE Equities + Crypto).")

    while True:
        try:
            for sym in nse_symbols:
                await _evaluate_and_broadcast_tick(sym, timeframe="1d", limit=160, market="NSE", advance_tick=True)

            for sym in crypto_symbols:
                await _evaluate_and_broadcast_tick(sym, timeframe="15m", limit=120, market="CRYPTO", advance_tick=False)

            # Periodically refresh NSE Intel scorecards and emit intel_score_update on shifts
            tick_cycle += 1
            if tick_cycle % 15 == 0:
                try:
                    rt = get_intel_runtime()
                    for sym in nse_symbols:
                        prev_1d = rt.latest_scorecards.get(sym, {}).get("1D")
                        cards = await rt.compute_and_store_scorecards(sym)
                        new_1d = cards.get("1D")
                        if new_1d and (prev_1d is None or abs(new_1d.score - prev_1d.score) >= 5 or new_1d.verdict != prev_1d.verdict):
                            await ws_manager.broadcast({
                                "type": "intel_score_update",
                                "symbol": sym,
                                "delta_1d": (new_1d.score - prev_1d.score) if prev_1d else 0,
                                "scorecards": {h: c.model_dump(mode="json") for h, c in cards.items()},
                            })
                except Exception:
                    pass

            await asyncio.sleep(2.0)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"[Engine] Streaming loop error: {e}")
            await asyncio.sleep(2.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Share the EquityFeedManager instance between DataFeedManager and IntelRuntime
    shared_equity_feed = data_feed._get_equity_feed()

    # Initialize Stock Intelligence Engine (intel/)
    intel_rt = IntelRuntime(
        confluence_engine=confluence_engine,
        equity_feed=shared_equity_feed,
        ws_broadcast=ws_manager.broadcast,
        allow_live_network=True,
    )
    set_intel_runtime(intel_rt)
    await intel_rt.startup(start_scheduler=True, initial_sync=True)

    # Preload initial NSE equity candles & initial scorecards
    for sym in DEFAULT_NSE_WATCHLIST:
        df = await data_feed.get_candles(sym, timeframe="1d", limit=160)
        df_ind = compute_all_indicators(df)
        sig = confluence_engine.evaluate(df_ind, symbol=sym, timeframe="1d")
        if sig:
            latest_signals[sym] = sig.model_dump()
        await intel_rt.compute_and_store_scorecards(sym)

    # Preload initial crypto candles
    for sym in WATCHLIST_DEFAULTS.keys():
        await data_feed.get_candles(sym, timeframe="15m", limit=120)

    task = asyncio.create_task(market_streaming_loop())
    yield
    task.cancel()
    await intel_rt.shutdown()
    await data_feed.close()


app = FastAPI(title="Aslan Trading Signal Engine", version="1.0.0", lifespan=lifespan)
app.include_router(intel_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def root():
    return FileResponse("static/index.html")


@app.get("/api/markets")
async def get_markets(market: str = Query("nse")):
    """
    Returns watched markets. Defaults to Indian NSE equities ('nse');
    supports 'crypto' and 'all'.
    """
    mode = market.strip().lower()
    markets = []

    if mode in ("nse", "all"):
        try:
            rt = get_intel_runtime()
        except Exception:
            rt = None
        for sym in DEFAULT_NSE_WATCHLIST:
            df = await data_feed.get_candles(sym, timeframe="1d", limit=30)
            curr_price = float(df.iloc[-1]["close"]) if len(df) > 0 else NSE_SEED_PRICES.get(sym, 1000.0)
            prev_price = float(df.iloc[-2]["close"]) if len(df) > 1 else curr_price
            pct_change = round(((curr_price - prev_price) / prev_price) * 100.0, 2) if prev_price > 0 else 0.0

            sig = latest_signals.get(sym)
            verdict = sig["verdict"] if sig else "NEUTRAL"
            score = sig["score"] if sig else 0

            horizons = {}
            intel_1d = None
            if rt:
                cards = rt.latest_scorecards.get(sym)
                if not cards:
                    cards = await rt.compute_and_store_scorecards(sym)
                intel_1d = cards.get("1D")
                horizons = {
                    h: {
                        "score": cards[h].score,
                        "verdict": cards[h].base_verdict,
                        "full_verdict": cards[h].verdict,
                        "confidence": cards[h].confidence,
                    }
                    for h in ("1D", "1W", "2W")
                    if h in cards
                }

            comp = rt.config.companies.get(sym) if rt else None
            markets.append({
                "symbol": sym,
                "name": comp.name if comp else sym,
                "sector": comp.sector if comp else "",
                "market": "NSE",
                "currency": "INR",
                "price": round(curr_price, 2),
                "change_24h": pct_change,
                "verdict": intel_1d.base_verdict if intel_1d else verdict,
                "score": intel_1d.score if intel_1d else score,
                "tech_verdict": verdict,
                "tech_score": score,
                "intel_confidence": intel_1d.confidence if intel_1d else 0.0,
                "horizons": horizons,
            })

    if mode in ("crypto", "all"):
        for sym, base_price in WATCHLIST_DEFAULTS.items():
            curr_price = data_feed.live_prices.get(sym, base_price)
            pct_change = round(((curr_price - base_price) / base_price) * 100.0, 2)
            sig = latest_signals.get(sym)
            verdict = sig["verdict"] if sig else "NEUTRAL"
            score = sig["score"] if sig else 0

            markets.append({
                "symbol": sym,
                "name": sym,
                "sector": "Crypto",
                "market": "CRYPTO",
                "currency": "USD",
                "price": curr_price,
                "change_24h": pct_change,
                "verdict": verdict,
                "score": score,
            })

    return {"market": mode, "markets": markets}


@app.get("/api/candles")
async def get_candles(symbol: str = Query("RELIANCE"), timeframe: str = Query("1d"), limit: int = Query(150)):
    df = await data_feed.get_candles(symbol=symbol, timeframe=timeframe, limit=limit)
    df_ind = compute_all_indicators(df)
    
    sig = confluence_engine.evaluate(df_ind, symbol=symbol, timeframe=timeframe)
    if sig:
        latest_signals[symbol] = sig.model_dump()

    intel_cards = None
    if data_feed.is_equity_symbol(symbol):
        try:
            rt = get_intel_runtime()
            clean_sym = normalize_nse_symbol(symbol)
            if clean_sym in rt.config.companies:
                cards = rt.latest_scorecards.get(clean_sym)
                if not cards:
                    cards = await rt.compute_and_store_scorecards(clean_sym)
                intel_cards = {h: c.model_dump(mode="json") for h, c in cards.items()}
        except Exception:
            intel_cards = None

    candles_formatted = []
    for _, row in df_ind.iterrows():
        candles_formatted.append({
            "time": int(row['timestamp'] / 1000),  # seconds for TradingView Lightweight Charts
            "open": float(row['open']),
            "high": float(row['high']),
            "low": float(row['low']),
            "close": float(row['close']),
            "volume": float(row['volume']),
            "ema_9": float(row['ema_9']),
            "ema_21": float(row['ema_21']),
            "ema_50": float(row['ema_50']),
            "bb_upper": float(row['bb_upper']),
            "bb_mid": float(row['bb_mid']),
            "bb_lower": float(row['bb_lower']),
            "rsi": float(row['rsi_14']),
            "macd_hist": float(row['macd_hist'])
        })

    return {
        "symbol": symbol,
        "market": "NSE" if data_feed.is_equity_symbol(symbol) else "CRYPTO",
        "timeframe": timeframe,
        "candles": candles_formatted,
        "signal": sig.model_dump() if sig else None,
        "intel_scorecards": intel_cards,
    }


@app.get("/api/signals/latest")
async def get_latest_signals():
    return {"signals": latest_signals}


@app.post("/api/backtest")
async def run_backtest(req: BacktestRequest):
    df = await data_feed.get_candles(symbol=req.symbol, timeframe=req.timeframe, limit=req.candles_count)
    df_ind = compute_all_indicators(df)
    results = backtester.run(
        df_ind,
        symbol=req.symbol,
        timeframe=req.timeframe,
        initial_capital=req.initial_capital,
        risk_per_trade_pct=req.risk_per_trade_pct
    )
    return results


@app.get("/api/strategy/config")
async def get_config():
    return confluence_config.model_dump()


@app.post("/api/strategy/config")
async def update_config(req: ConfigUpdateRequest):
    global confluence_engine, backtester
    req_dict = req.model_dump(exclude_unset=True)
    for k, v in req_dict.items():
        if v is not None:
            setattr(confluence_config, k, v)
    confluence_engine = ConfluenceEngine(confluence_config)
    backtester = StrategyBacktester(confluence_engine)
    try:
        from intel.api import get_intel_runtime
        from intel.scoring.explain import ScorecardEngine

        rt = get_intel_runtime()
        rt.confluence_engine = confluence_engine
        rt.scorecard_engine = ScorecardEngine(rt.config, confluence_engine)
        rt.latest_scorecards.clear()
    except Exception:
        pass
    return {"status": "updated", "config": confluence_config.model_dump()}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await ws_manager.connect(websocket)
    try:
        intel_snapshot = {}
        try:
            rt = get_intel_runtime()
            intel_snapshot = {
                sym: {h: c.model_dump(mode="json") for h, c in cards.items()}
                for sym, cards in rt.latest_scorecards.items()
            }
        except Exception:
            pass
        # Send initial snapshot immediately upon connection
        await websocket.send_text(json.dumps({
            "type": "SNAPSHOT",
            "signals": latest_signals,
            "prices": data_feed.live_prices,
            "intel_scorecards": intel_snapshot,
        }))
        while True:
            # Keep listening for client commands if any (e.g. subscribe symbol)
            data = await websocket.receive_text()
            # client can ping or request immediate refresh
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception:
        ws_manager.disconnect(websocket)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
