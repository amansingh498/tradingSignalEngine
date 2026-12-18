"""
FastAPI Server & Real-time WebSocket Hub for Trading Signal Engine.
Coordinates data feeds, indicator calculations, confluence analysis, backtesting,
and real-time streaming to the interactive frontend dashboard.
"""
import asyncio
import json
from contextlib import asynccontextmanager
from typing import Dict, List, Set, Any, Optional

from fastapi import Depends, FastAPI, Request, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from engine.indicators import compute_all_indicators
from engine.confluence import ConfluenceEngine, ConfluenceConfig, SignalDetail
from engine.data_feed import DataFeedManager, WATCHLIST_DEFAULTS
from engine.backtester import StrategyBacktester
from intel.api import IntelRuntime, get_intel_runtime, router as intel_router, set_intel_runtime
from intel.equity_feed import DEFAULT_NSE_WATCHLIST, NSE_SEED_PRICES, normalize_nse_symbol
from intel.models import LiveDataUnavailableError
from intel.observability import configure_logging, metrics_registry
from intel.pubsub import RedisEventBus
from intel.security import backtest_rate_limiter, mutating_rate_limiter, require_admin
from intel.settings import get_settings

configure_logging()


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


async def broadcast_event(message: dict) -> None:
    metrics_registry.ws_broadcasts_total += 1
    await ws_manager.broadcast(message)
    if redis_bus.enabled:
        try:
            await redis_bus.publish(message)
        except Exception:
            pass


# Core state
_settings = get_settings()
data_feed = DataFeedManager(exchange_id=_settings.crypto_exchange_id)
confluence_config = ConfluenceConfig()
confluence_engine = ConfluenceEngine(confluence_config)
backtester = StrategyBacktester(confluence_engine)
ws_manager = ConnectionManager()
redis_bus = RedisEventBus()
latest_signals: Dict[str, Dict[str, Any]] = {}
background_task: Optional[asyncio.Task] = None


async def _evaluate_and_broadcast_tick(symbol: str, timeframe: str, limit: int, market: str, advance_tick: bool = False):
    try:
        df = await data_feed.get_candles(symbol, timeframe=timeframe, limit=limit, advance_tick=advance_tick)
    except LiveDataUnavailableError:
        return
    df_with_ind = compute_all_indicators(df)
    sig = confluence_engine.evaluate(df_with_ind, symbol=symbol, timeframe=timeframe)
    if not sig:
        return
    sig_dict = sig.model_dump()
    sig_dict["data_quality"] = data_feed.get_symbol_quality(symbol)
    latest_signals[symbol] = sig_dict
    last_candle = df_with_ind.iloc[-1].to_dict()
    broadcast_payload = {
        "type": "TICK",
        "market": market,
        "data_quality": data_feed.get_symbol_quality(symbol),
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
    await broadcast_event(broadcast_payload)


async def _warmup_initial_markets() -> None:
    """Concurrently preloads NSE watchlist & crypto caches after Uvicorn binds $PORT."""
    sem = asyncio.Semaphore(4)
    try:
        rt = get_intel_runtime()
    except Exception:
        rt = None

    async def _warm_nse(sym: str) -> None:
        async with sem:
            try:
                df = await data_feed.get_candles(sym, timeframe="1d", limit=160)
                df_ind = compute_all_indicators(df)
                sig = confluence_engine.evaluate(df_ind, symbol=sym, timeframe="1d")
                if sig:
                    sig_dict = sig.model_dump()
                    sig_dict["data_quality"] = data_feed.get_symbol_quality(sym)
                    latest_signals[sym] = sig_dict
                if rt is not None:
                    await rt.compute_and_store_scorecards(sym, persist=False)
            except Exception:
                pass

    async def _warm_crypto(sym: str) -> None:
        async with sem:
            try:
                await data_feed.get_candles(sym, timeframe="15m", limit=120)
            except Exception:
                pass

    await asyncio.gather(
        *[_warm_nse(s) for s in DEFAULT_NSE_WATCHLIST],
        *[_warm_crypto(s) for s in WATCHLIST_DEFAULTS.keys()],
        return_exceptions=True,
    )


async def market_streaming_loop():
    """Background engine loop updating NSE equities & crypto signals every 2 seconds."""
    crypto_symbols = list(WATCHLIST_DEFAULTS.keys())
    nse_symbols = list(DEFAULT_NSE_WATCHLIST)
    tick_cycle = 0
    print("[Engine] Background streaming loop started (NSE Equities + Crypto).")
    await _warmup_initial_markets()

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
                            await broadcast_event({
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


async def _handle_pubsub_message(message: dict) -> None:
    """Keeps API worker caches warm from Redis Pub/Sub events before WS fan-out."""
    msg_type = message.get("type")
    if msg_type == "TICK":
        sym = message.get("symbol")
        if sym:
            if message.get("price") is not None:
                data_feed.live_prices[sym] = float(message["price"])
            if message.get("signal"):
                latest_signals[sym] = message["signal"]
    await ws_manager.broadcast(message)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    shared_equity_feed = data_feed._get_equity_feed()

    run_local_scheduler = settings.worker_mode in ("all", "scheduler")
    run_local_streamer = settings.worker_mode in ("all", "streamer")

    # Initialize Stock Intelligence Engine (intel/)
    intel_rt = IntelRuntime(
        confluence_engine=confluence_engine,
        equity_feed=shared_equity_feed,
        ws_broadcast=broadcast_event,
        allow_live_network=True,
    )
    set_intel_runtime(intel_rt)
    await intel_rt.startup(start_scheduler=run_local_scheduler, initial_sync=run_local_scheduler)

    if settings.worker_mode == "api" and redis_bus.enabled:
        await redis_bus.start_subscriber(_handle_pubsub_message)

    task = None
    if run_local_streamer:
        task = asyncio.create_task(market_streaming_loop())

    yield
    if task is not None:
        task.cancel()
    await redis_bus.close()
    await intel_rt.shutdown()
    await data_feed.close()


app = FastAPI(title="Aslan Trading Signal Engine", version="1.0.0", lifespan=lifespan)
app.include_router(intel_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_settings.cors_origins,
    allow_origin_regex=_settings.cors_origin_regex or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def count_http_requests(request: Request, call_next):
    metrics_registry.http_requests_total += 1
    return await call_next(request)


@app.exception_handler(LiveDataUnavailableError)
async def live_data_unavailable_handler(request: Request, exc: LiveDataUnavailableError):
    return JSONResponse(
        status_code=503,
        content={"detail": str(exc), "data_quality": "STALE"},
    )


@app.get("/healthz")
async def healthz():
    settings = get_settings()
    return {
        "status": "alive",
        "env": settings.env,
        "worker_mode": settings.worker_mode,
    }


@app.get("/readyz")
async def readyz():
    db_ok = False
    redis_ok = True
    intel_ok = False
    try:
        rt = get_intel_runtime()
        intel_ok = rt.initialized
        db_ok = await rt.db.ping()
    except Exception:
        db_ok = False
    if redis_bus.enabled:
        try:
            redis_ok = await redis_bus.ping()
        except Exception:
            redis_ok = False

    ready = db_ok and redis_ok and intel_ok
    payload = {
        "status": "ready" if ready else "not_ready",
        "db": db_ok,
        "redis": redis_ok if redis_bus.enabled else "disabled",
        "intel": intel_ok,
    }
    return JSONResponse(status_code=200 if ready else 503, content=payload)


@app.get("/metrics", response_class=PlainTextResponse)
async def prometheus_metrics():
    sources_health = []
    symbol_quality: Dict[str, str] = {}
    try:
        rt = get_intel_runtime()
        sources_health = rt.coordinator.get_sources_health()
        symbol_quality.update(rt.equity_feed.symbol_quality)
    except Exception:
        pass
    symbol_quality.update(data_feed.symbol_quality)
    return metrics_registry.render_prometheus(
        ws_clients=len(ws_manager.active_connections),
        sources_health=sources_health,
        symbol_quality=symbol_quality,
    )

app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def root():
    return FileResponse("static/index.html")


_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="7" fill="#06b6d4"/>'
    '<path d="M18 4L8 18h7l-2 10 11-14h-7z" fill="#080c14"/>'
    '</svg>'
)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(content=_FAVICON_SVG, media_type="image/svg+xml")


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
            quality = data_feed.get_symbol_quality(sym)
            try:
                df = await data_feed.get_candles(sym, timeframe="1d", limit=30)
                curr_price = float(df.iloc[-1]["close"]) if len(df) > 0 else NSE_SEED_PRICES.get(sym, 1000.0)
                prev_price = float(df.iloc[-2]["close"]) if len(df) > 1 else curr_price
                pct_change = round(((curr_price - prev_price) / prev_price) * 100.0, 2) if prev_price > 0 else 0.0
                quality = data_feed.get_symbol_quality(sym)
            except LiveDataUnavailableError:
                curr_price = data_feed.live_prices.get(sym, NSE_SEED_PRICES.get(sym, 1000.0))
                pct_change = 0.0
                quality = "STALE"

            sig = latest_signals.get(sym)
            verdict = sig["verdict"] if sig else "NEUTRAL"
            score = sig["score"] if sig else 0

            horizons = {}
            intel_1d = None
            if rt and quality != "STALE":
                try:
                    cards = rt.latest_scorecards.get(sym)
                    if not cards:
                        cards = await rt.compute_and_store_scorecards(sym, persist=False)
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
                except Exception:
                    horizons = {}

            comp = rt.config.companies.get(sym) if rt else None
            markets.append({
                "symbol": sym,
                "name": comp.name if comp else sym,
                "sector": comp.sector if comp else "",
                "market": "NSE",
                "currency": "INR",
                "data_quality": quality,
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
                "data_quality": data_feed.get_symbol_quality(sym),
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
                if not cards or len(cards) < 3:
                    cards = await rt.compute_and_store_scorecards(clean_sym, persist=False)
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
        "data_quality": data_feed.get_symbol_quality(symbol),
        "timeframe": timeframe,
        "candles": candles_formatted,
        "signal": sig.model_dump() if sig else None,
        "intel_scorecards": intel_cards,
    }


@app.get("/api/signals/latest")
async def get_latest_signals():
    return {"signals": latest_signals}


@app.post("/api/backtest", dependencies=[Depends(require_admin), Depends(backtest_rate_limiter)])
async def run_backtest(req: BacktestRequest):
    df = await data_feed.get_candles(symbol=req.symbol, timeframe=req.timeframe, limit=req.candles_count)
    df_ind = compute_all_indicators(df)
    results = await asyncio.to_thread(
        backtester.run,
        df_ind,
        symbol=req.symbol,
        timeframe=req.timeframe,
        initial_capital=req.initial_capital,
        risk_per_trade_pct=req.risk_per_trade_pct,
    )
    results["data_quality"] = data_feed.get_symbol_quality(req.symbol)
    return results


@app.get("/api/strategy/config")
async def get_config():
    return confluence_config.model_dump()


@app.post("/api/strategy/config", dependencies=[Depends(require_admin), Depends(mutating_rate_limiter)])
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
        rt.scorecard_cached_at.clear()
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
