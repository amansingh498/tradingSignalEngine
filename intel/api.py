"""
FastAPI APIRouter for the Stock Intelligence Engine (/api/intel).
Implements all Section 10 endpoints plus runtime orchestration for DB,
scheduler, scoring cache, and WebSocket push notifications.
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, select

from engine.confluence import ConfluenceEngine
from intel.backtest.metrics import build_calibration_report
from intel.backtest.replay import ReplayEngine
from intel.backtest.tune import walk_forward_tune_horizon
from intel.config_loader import IntelConfigBundle
from intel.db import (
    BacktestResultRow,
    BacktestRunRow,
    CalendarEventRow,
    EventRow,
    FlowSnapshotRow,
    FundamentalsSnapshotRow,
    IntelDatabase,
    MacroZScoreRow,
    ScorecardRow,
    ContributionRow,
)
from intel.equity_feed import DEFAULT_NSE_WATCHLIST, EquityFeedManager, normalize_nse_symbol
from intel.models import (
    CalendarEvent,
    Event,
    FlowSnapshot,
    FundamentalsSnapshot,
    Horizon,
    LiveDataUnavailableError,
    MacroZScore,
    RawDocument,
    Scorecard,
)
from intel.observability import metrics_registry
from intel.pipeline.scheduler import IntelPipelineCoordinator
from intel.scoring.explain import ScorecardEngine
from intel.security import backtest_rate_limiter, mutating_rate_limiter, require_admin
from intel.sessions import ensure_utc
from intel.settings import get_settings


class IntelConfigUpdateRequest(BaseModel):
    horizon_weights: Optional[Dict[str, Dict[str, float]]] = None
    thresholds: Optional[Dict[str, Any]] = None
    persist: bool = False


class IntelBacktestRequest(BaseModel):
    symbols: List[str] = Field(default_factory=lambda: ["RELIANCE", "TCS", "HDFCBANK", "ONGC", "BPCL"])
    candles_count: int = 160
    horizons: List[Horizon] = Field(default_factory=lambda: ["1D", "1W", "2W"])
    run_walk_forward_tune: bool = False
    apply_tuned_weights: bool = False


class IntelIngestDocRequest(BaseModel):
    source_id: str = "nse_corp_ann"
    external_id: Optional[str] = None
    url: str = ""
    title: str
    body: str = ""
    published_at_utc: Optional[datetime] = None
    symbol_hint: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class IntelRuntime:
    """Holds initialized config, DB, feeds, pipeline, and scoring engine."""

    def __init__(
        self,
        config: Optional[IntelConfigBundle] = None,
        db: Optional[IntelDatabase] = None,
        equity_feed: Optional[EquityFeedManager] = None,
        confluence_engine: Optional[ConfluenceEngine] = None,
        ws_broadcast: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        allow_live_network: bool = True,
    ):
        self.config = config or IntelConfigBundle()
        self.db = db or IntelDatabase()
        self.equity_feed = equity_feed or EquityFeedManager(allow_live=allow_live_network)
        self.confluence_engine = confluence_engine or ConfluenceEngine()
        self.scorecard_engine = ScorecardEngine(self.config, self.confluence_engine)
        self.ws_broadcast = ws_broadcast
        self.coordinator = IntelPipelineCoordinator(
            config=self.config,
            db=self.db,
            scoring_callback=self.compute_and_store_scorecards,
            ws_broadcast=self.ws_broadcast,
            allow_live_network=allow_live_network,
        )
        self.latest_scorecards: Dict[str, Dict[str, Scorecard]] = {}
        self.scorecard_cached_at: Dict[str, float] = {}
        self._last_persisted_sig: Dict[tuple[str, str], tuple[int, str, str, float]] = {}
        self.initialized = False

    async def startup(self, start_scheduler: bool = True, initial_sync: bool = True) -> None:
        await self.db.create_tables()
        await self.db.seed_master_data(self.config)
        restored_hash = await self.db.load_latest_config_snapshot(self.config)
        if restored_hash:
            self.scorecard_engine = ScorecardEngine(self.config, self.confluence_engine)
        await self.coordinator.hydrate_deduper()
        if initial_sync:
            await self.coordinator.run_initial_sync()
        if start_scheduler:
            self.coordinator.start()
        self.initialized = True

    async def shutdown(self) -> None:
        self.coordinator.stop()
        await self.db.close()

    async def _load_events(self, as_of: Optional[datetime] = None) -> List[Event]:
        async with self.db.session_factory() as session:
            stmt = select(EventRow).order_by(desc(EventRow.published_at)).limit(500)
            res = await session.execute(stmt)
            rows = res.scalars().all()
        events: List[Event] = []
        for r in rows:
            pub = ensure_utc(r.published_at)
            if as_of and pub > ensure_utc(as_of):
                continue
            events.append(
                Event(
                    event_id=r.id,
                    type=r.type,
                    group=r.group,  # type: ignore[arg-type]
                    scope=r.scope,  # type: ignore[arg-type]
                    symbol=r.symbol,
                    sector=r.sector,
                    direction=r.direction,
                    magnitude=r.magnitude,
                    numeric_fields=json.loads(r.fields_json or "{}"),
                    cluster_id=r.cluster_id,
                    tier=r.tier,  # type: ignore[arg-type]
                    n_sources=r.n_sources,
                    published_at=pub,
                    effective_at=ensure_utc(r.effective_at),
                    expires_at=ensure_utc(r.expires_at) if r.expires_at else None,
                    is_rumour=r.is_rumour,
                    source_url=r.source_url,
                    title=r.title,
                    classifier=r.classifier,
                    classifier_version=r.classifier_version,
                )
            )
        return events

    async def _load_calendar_events(self) -> List[CalendarEvent]:
        async with self.db.session_factory() as session:
            res = await session.execute(select(CalendarEventRow).order_by(CalendarEventRow.date))
            rows = res.scalars().all()
        return [
            CalendarEvent(
                id=r.id,
                date=r.date,
                time_ist=r.time_ist,
                scope=r.scope,  # type: ignore[arg-type]
                symbol=r.symbol,
                sector=r.sector,
                type=r.type,
                importance=r.importance,
                consensus=r.consensus,
                previous=r.previous,
                actual=r.actual,
                source=r.source,
                title=r.title,
            )
            for r in rows
        ]

    async def _load_latest_fundamentals(self, symbol: str) -> Optional[FundamentalsSnapshot]:
        async with self.db.session_factory() as session:
            res = await session.execute(
                select(FundamentalsSnapshotRow)
                .where(FundamentalsSnapshotRow.symbol == symbol.upper())
                .order_by(desc(FundamentalsSnapshotRow.filed_at))
                .limit(1)
            )
            row = res.scalar_one_or_none()
        if not row:
            return None
        return FundamentalsSnapshot(
            symbol=row.symbol,
            period=row.period,
            metrics=json.loads(row.metrics_json or "{}"),
            filed_at=ensure_utc(row.filed_at),
        )

    async def _load_latest_flow(self, symbol: str) -> Optional[FlowSnapshot]:
        async with self.db.session_factory() as session:
            res = await session.execute(
                select(FlowSnapshotRow)
                .where(FlowSnapshotRow.symbol == symbol.upper())
                .order_by(desc(FlowSnapshotRow.date))
                .limit(1)
            )
            row = res.scalar_one_or_none()
        if not row:
            return None
        return FlowSnapshot(
            symbol=row.symbol,
            date=row.date,
            delivery_pct=row.delivery_pct,
            delivery_20d_avg=row.delivery_20d_avg,
            oi=row.oi,
            oi_change_pct=row.oi_change_pct,
            price_change_pct=row.price_change_pct,
            pcr=row.pcr,
            fii_net_cr=row.fii_net_cr,
            dii_net_cr=row.dii_net_cr,
            promoter_pledge_pct=row.promoter_pledge_pct,
            extras=json.loads(row.extras_json or "{}"),
        )

    async def compute_and_store_scorecards(
        self,
        symbol: str,
        horizons: Optional[List[Horizon]] = None,
        as_of: Optional[datetime] = None,
        persist: bool = True,
        force_persist: bool = False,
    ) -> Dict[str, Scorecard]:
        sym = normalize_nse_symbol(symbol)
        if sym not in self.config.companies:
            raise HTTPException(status_code=404, detail=f"Symbol '{sym}' not found in companies.csv")

        eval_ts = ensure_utc(as_of or datetime.now(timezone.utc))
        try:
            candles_1h = await self.equity_feed.get_candles(sym, timeframe="1h", limit=120)
            candles_1d = await self.equity_feed.get_candles(sym, timeframe="1d", limit=160)
        except LiveDataUnavailableError as exc:
            raise HTTPException(
                status_code=503,
                detail={"message": str(exc), "symbol": sym, "data_quality": "STALE"},
            )

        data_quality = self.equity_feed.get_symbol_quality(sym)

        events = await self._load_events(as_of=eval_ts)
        cal_events = await self._load_calendar_events()
        fundamentals = await self._load_latest_fundamentals(sym)
        flows = await self._load_latest_flow(sym)
        macro_map = self.coordinator.macro_adapter.latest_zscores
        if not macro_map:
            await self.coordinator.refresh_macro()
            macro_map = self.coordinator.macro_adapter.latest_zscores

        cards = self.scorecard_engine.evaluate_all_horizons(
            symbol=sym,
            as_of=eval_ts,
            events=events,
            macro_zscores=macro_map,
            fundamentals=fundamentals,
            flows=flows,
            calendar_events=cal_events,
            candles_1h=candles_1h,
            candles_1d=candles_1d,
            horizons=horizons,
        )
        now_mono = time.monotonic()
        for card in cards.values():
            card.data_quality = data_quality  # type: ignore[assignment]
        self.latest_scorecards.setdefault(sym, {}).update(cards)
        self.scorecard_cached_at[sym] = now_mono

        # Persist changed snapshots (or >=300s heartbeat) to avoid unbounded DB write bloat
        if persist:
            to_store = []
            for h, card in cards.items():
                sig = (card.score, card.verdict, card.config_hash)
                prev = self._last_persisted_sig.get((sym, h))
                if force_persist or prev is None or prev[:3] != sig or (now_mono - prev[3]) >= 300.0:
                    to_store.append((h, card, sig))

            if to_store:
                async with self.db.session_factory() as session:
                    for h, card, sig in to_store:
                        sc_id = f"{sym}_{h}_{uuid.uuid4().hex[:10]}"
                        session.add(
                            ScorecardRow(
                                id=sc_id,
                                symbol=sym,
                                horizon=h,
                                as_of=card.as_of,
                                score=card.score,
                                verdict=card.verdict,
                                confidence=card.confidence,
                                json=card.model_dump_json(),
                                model_version=card.model_version,
                                config_hash=card.config_hash,
                            )
                        )
                        for c in card.contributions:
                            session.add(
                                ContributionRow(
                                    scorecard_id=sc_id,
                                    event_id=c.event_id,
                                    group=c.group,
                                    impact=c.impact,
                                    terms_json=c.model_dump_json(),
                                )
                            )
                        self._last_persisted_sig[(sym, h)] = (*sig, now_mono)
                    await session.commit()

        return cards


_runtime: Optional[IntelRuntime] = None


def set_intel_runtime(rt: IntelRuntime) -> None:
    global _runtime
    _runtime = rt


def get_intel_runtime() -> IntelRuntime:
    if _runtime is None:
        raise HTTPException(status_code=503, detail="Intel runtime not initialized")
    return _runtime


router = APIRouter(prefix="/api/intel", tags=["Stock Intelligence Engine"])


@router.get("/health")
async def intel_health():
    rt = get_intel_runtime()
    settings = get_settings()
    return {
        "status": "ok" if rt.initialized else "initializing",
        "env": settings.env,
        "allow_synthetic_fallback": settings.allow_synthetic_fallback,
        "config_hash": rt.config.config_hash,
        "companies_count": len(rt.config.companies),
        "holidays_count": len(rt.config.holidays),
        "scheduler_running": rt.coordinator.scheduler is not None,
        "sources_count": len(rt.coordinator.adapters),
    }


@router.get("/companies")
async def list_companies():
    rt = get_intel_runtime()
    out = []
    for sym, comp in rt.config.companies.items():
        cards = rt.latest_scorecards.get(sym, {})
        price = rt.equity_feed.live_prices.get(sym)
        out.append(
            {
                "symbol": sym,
                "name": comp.name,
                "sector": comp.sector,
                "is_bellwether": comp.is_bellwether,
                "price": price,
                "horizons": {
                    h: {
                        "score": cards[h].score,
                        "verdict": cards[h].base_verdict,
                        "confidence": cards[h].confidence,
                    }
                    for h in ("1D", "1W", "2W")
                    if h in cards
                },
            }
        )
    return {"companies": out, "count": len(out)}


@router.get("/watchlist")
async def intel_watchlist(symbols: Optional[str] = Query(None)):
    """Returns NSE watchlist with live/synthetic prices and 1D/1W/2W verdict chips."""
    rt = get_intel_runtime()
    target_syms = (
        [normalize_nse_symbol(s) for s in symbols.split(",") if s.strip()]
        if symbols
        else list(DEFAULT_NSE_WATCHLIST)
    )
    items = []
    for sym in target_syms:
        if sym not in rt.config.companies:
            continue
        cards = rt.latest_scorecards.get(sym)
        try:
            if not cards or len(cards) < 3:
                cards = await rt.compute_and_store_scorecards(sym, persist=False)
            df_1d = await rt.equity_feed.get_candles(sym, timeframe="1d", limit=30)
            price = float(df_1d.iloc[-1]["close"]) if len(df_1d) > 0 else rt.equity_feed.live_prices.get(sym, 0.0)
            prev = float(df_1d.iloc[-2]["close"]) if len(df_1d) > 1 else price
            chg_pct = round(((price - prev) / prev * 100.0) if prev > 0 else 0.0, 2)
            quality = rt.equity_feed.get_symbol_quality(sym)
        except (HTTPException, LiveDataUnavailableError):
            cards = rt.latest_scorecards.get(sym, {})
            price = rt.equity_feed.live_prices.get(sym, 0.0)
            chg_pct = 0.0
            quality = "STALE"

        items.append(
            {
                "symbol": sym,
                "name": rt.config.companies[sym].name,
                "sector": rt.config.companies[sym].sector,
                "data_quality": quality,
                "price": round(price, 2),
                "change_1d_pct": chg_pct,
                "horizons": {
                    h: {
                        "score": cards[h].score,
                        "verdict": cards[h].base_verdict,
                        "full_verdict": cards[h].verdict,
                        "confidence": cards[h].confidence,
                    }
                    for h in ("1D", "1W", "2W")
                    if h in cards
                },
            }
        )
    return {"watchlist": items}


@router.get("/stock/{symbol}")
async def get_stock_scorecards(
    symbol: str,
    horizons: str = Query("1D,1W,2W"),
    refresh: bool = Query(False),
):
    rt = get_intel_runtime()
    sym = normalize_nse_symbol(symbol)
    if sym not in rt.config.companies:
        raise HTTPException(status_code=404, detail=f"Symbol '{sym}' not found in companies.csv")
    requested: List[Horizon] = [
        h.strip().upper()  # type: ignore[misc]
        for h in horizons.split(",")
        if h.strip().upper() in ("1D", "1W", "2W")
    ] or ["1D", "1W", "2W"]

    cached = rt.latest_scorecards.get(sym, {})
    cache_age = time.monotonic() - rt.scorecard_cached_at.get(sym, 0.0)
    missing = [h for h in requested if h not in cached]
    if refresh or missing or cache_age >= 60.0:
        cards = await rt.compute_and_store_scorecards(sym, horizons=requested, persist=refresh)
    else:
        cards = {h: cached[h] for h in requested if h in cached}

    comp = rt.config.companies[sym]
    return {
        "symbol": sym,
        "company": comp.model_dump(),
        "price": rt.equity_feed.live_prices.get(sym),
        "scorecards": {h: c.model_dump(mode="json") for h, c in cards.items()},
    }


@router.get("/stock/{symbol}/explain")
async def explain_stock_score(
    symbol: str,
    horizon: Horizon = Query("1W"),
):
    rt = get_intel_runtime()
    sym = normalize_nse_symbol(symbol)
    if sym not in rt.config.companies:
        raise HTTPException(status_code=404, detail=f"Symbol '{sym}' not found in companies.csv")
    cards = rt.latest_scorecards.get(sym)
    cache_age = time.monotonic() - rt.scorecard_cached_at.get(sym, 0.0)
    if not cards or horizon not in cards or cache_age >= 60.0:
        cards = await rt.compute_and_store_scorecards(sym, horizons=[horizon], persist=False)
    card = cards[horizon]
    waterfall = [
        {
            "group": g,
            "score": card.group_scores.get(g),
            "weight": card.group_weights_effective.get(g, 0.0),
            "weighted_contribution": round(
                (card.group_scores[g] * card.group_weights_effective.get(g, 0.0))
                if card.group_scores.get(g) is not None
                else 0.0,
                2,
            ),
        }
        for g in ("CE", "FU", "FL", "SP", "MI", "GL", "SE", "TE")
    ]
    return {
        "symbol": sym,
        "horizon": horizon,
        "score": card.score,
        "verdict": card.verdict,
        "confidence": card.confidence,
        "config_hash": card.config_hash,
        "waterfall": waterfall,
        "contributions": [c.model_dump(mode="json") for c in card.contributions],
        "flags": card.flags.model_dump(),
        "disclaimer": card.disclaimer,
    }


@router.get("/stock/{symbol}/events")
async def get_stock_events(
    symbol: str,
    since: Optional[str] = Query(None),
    type: Optional[str] = Query(None),
):
    rt = get_intel_runtime()
    sym = normalize_nse_symbol(symbol)
    if sym not in rt.config.companies:
        raise HTTPException(status_code=404, detail=f"Unknown symbol '{sym}'")

    since_dt: Optional[datetime] = None
    if since:
        try:
            since_dt = ensure_utc(datetime.fromisoformat(since.replace("Z", "+00:00")))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid 'since' ISO timestamp")

    now = datetime.now(timezone.utc)
    all_events = await rt._load_events(as_of=now)
    filtered = []
    for ev in all_events:
        if since_dt and ensure_utc(ev.published_at) < since_dt:
            continue
        if type and ev.type != type:
            continue
        rel, relation = rt.scorecard_engine.fanout.relevance_for_symbol(ev, sym, now)
        if rel > 0:
            filtered.append({**ev.model_dump(mode="json"), "relevance": rel, "relation": relation})

    return {"symbol": sym, "events": filtered, "count": len(filtered)}


@router.get("/sector/{sector}")
async def get_sector_summary(sector: str):
    rt = get_intel_runtime()
    sector_stocks = [sym for sym, c in rt.config.companies.items() if c.sector.lower() == sector.lower()]
    if not sector_stocks:
        raise HTTPException(status_code=404, detail=f"Sector '{sector}' not found")

    canonical_sector = rt.config.companies[sector_stocks[0]].sector
    movers = []
    for sym in sector_stocks[:10]:
        cards = rt.latest_scorecards.get(sym)
        if not cards:
            cards = await rt.compute_and_store_scorecards(sym, horizons=["1D", "1W"])
        c1d = cards.get("1D")
        c1w = cards.get("1W")
        movers.append(
            {
                "symbol": sym,
                "name": rt.config.companies[sym].name,
                "score_1d": c1d.score if c1d else 0,
                "score_1w": c1w.score if c1w else 0,
                "verdict_1d": c1d.base_verdict if c1d else "NEUTRAL",
            }
        )

    movers.sort(key=lambda m: -abs(m["score_1d"]))
    avg_1d = round(sum(m["score_1d"] for m in movers) / len(movers), 2) if movers else 0.0
    avg_1w = round(sum(m["score_1w"] for m in movers) / len(movers), 2) if movers else 0.0

    all_events = await rt._load_events()
    policies = [
        ev.model_dump(mode="json")
        for ev in all_events
        if ev.type in ("SECTOR_POLICY", "GOV_STATEMENT")
        and (ev.sector == canonical_sector or canonical_sector in (ev.numeric_fields.get("sectors_affected") or []))
    ][:10]

    return {
        "sector": canonical_sector,
        "avg_score_1d": avg_1d,
        "avg_score_1w": avg_1w,
        "sensitivities": rt.config.sensitivities.sectors.get(canonical_sector, {}),
        "stocks": movers,
        "active_policies": policies,
    }


@router.get("/sectors/heatmap")
async def get_sectors_heatmap():
    """Returns summary score per sector for the UI sector heatmap."""
    rt = get_intel_runtime()
    sectors: Dict[str, List[str]] = {}
    for sym, comp in rt.config.companies.items():
        sectors.setdefault(comp.sector, []).append(sym)

    heatmap = []
    for sec_name, syms in sectors.items():
        scores = []
        for sym in syms[:3]:
            cards = rt.latest_scorecards.get(sym)
            if not cards:
                cards = await rt.compute_and_store_scorecards(sym, horizons=["1D"])
            if "1D" in cards:
                scores.append(cards["1D"].score)
        avg_s = round(sum(scores) / len(scores), 1) if scores else 0.0
        heatmap.append(
            {
                "sector": sec_name,
                "stock_count": len(syms),
                "avg_score_1d": avg_s,
                "representative": syms[0],
            }
        )
    heatmap.sort(key=lambda x: -x["avg_score_1d"])
    return {"sectors": heatmap}


@router.get("/macro")
async def get_macro_board():
    rt = get_intel_runtime()
    if not rt.coordinator.macro_adapter.latest_zscores:
        await rt.coordinator.refresh_macro()
    zmap = rt.coordinator.macro_adapter.latest_zscores
    tiles = []
    for var, mz in zmap.items():
        meta = rt.config.sensitivities.variables.get(var, {})
        affected = []
        for sec_name, betas in rt.config.sensitivities.sectors.items():
            b = float(betas.get(var, 0.0))
            if abs(b) >= 0.2:
                dir_sign = 1 if (b * mz.z_1d) >= 0 else -1
                affected.append(
                    {
                        "sector": sec_name,
                        "beta": b,
                        "impact_direction": "UP" if dir_sign > 0 else "DOWN",
                    }
                )
        affected.sort(key=lambda a: -abs(a["beta"]))
        tiles.append(
            {
                "variable": var,
                "label": meta.get("label", var),
                "unit": meta.get("unit", ""),
                "group": meta.get("group", "GL"),
                "value": mz.value,
                "delta_1d": mz.delta_1d,
                "delta_5d": mz.delta_5d,
                "z_1d": mz.z_1d,
                "z_5d": mz.z_5d,
                "ts": mz.ts.isoformat(),
                "affected_sectors": affected[:5],
            }
        )
    return {"macro": tiles}


@router.get("/calendar")
async def get_calendar_events(
    from_date: Optional[str] = Query(None, alias="from"),
    to_date: Optional[str] = Query(None, alias="to"),
    symbol: Optional[str] = Query(None),
):
    rt = get_intel_runtime()
    d_from = date.fromisoformat(from_date) if from_date else datetime.now(timezone.utc).date()
    d_to = date.fromisoformat(to_date) if to_date else (d_from + timedelta(days=14))
    sym = normalize_nse_symbol(symbol) if symbol else None
    sector = rt.config.companies[sym].sector if (sym and sym in rt.config.companies) else None

    cal_events = await rt._load_calendar_events()
    filtered = []
    for cev in cal_events:
        if not (d_from <= cev.date <= d_to):
            continue
        if sym:
            if cev.scope == "symbol" and (cev.symbol or "").upper() != sym:
                continue
            if cev.scope == "sector" and cev.sector != sector:
                continue
        filtered.append(cev.model_dump(mode="json"))

    return {"from": d_from.isoformat(), "to": d_to.isoformat(), "events": filtered}


@router.get("/feed")
async def get_live_feed(min_importance: int = Query(0), limit: int = Query(50)):
    rt = get_intel_runtime()
    events = await rt._load_events()
    items = []
    for ev in events:
        if ev.magnitude < min_importance:
            continue
        items.append(ev.model_dump(mode="json"))
        if len(items) >= limit:
            break
    return {"events": items, "count": len(items)}


@router.get("/sources/health")
async def get_sources_health():
    rt = get_intel_runtime()
    return {"sources": rt.coordinator.get_sources_health()}


@router.get("/config")
async def get_intel_config():
    rt = get_intel_runtime()
    return {
        "config_hash": rt.config.config_hash,
        "weights": rt.config.weights.model_dump(),
        "thresholds": rt.config.thresholds.model_dump(),
    }


@router.post("/config", dependencies=[Depends(require_admin), Depends(mutating_rate_limiter)])
async def update_intel_config(req: IntelConfigUpdateRequest):
    rt = get_intel_runtime()
    try:
        new_hash = rt.config.update_weights(
            horizon_weights=req.horizon_weights,
            thresholds_patch=req.thresholds,
            persist=req.persist,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    await rt.db.record_config_version(rt.config)
    rt.scorecard_engine = ScorecardEngine(rt.config, rt.confluence_engine)
    rt.latest_scorecards.clear()
    rt.scorecard_cached_at.clear()
    return {
        "status": "updated",
        "config_hash": new_hash,
        "weights": rt.config.weights.model_dump(),
        "thresholds": rt.config.thresholds.model_dump(),
    }


@router.post("/ingest", dependencies=[Depends(require_admin), Depends(mutating_rate_limiter)])
async def ingest_manual_document(req: IntelIngestDocRequest):
    rt = get_intel_runtime()
    now = datetime.now(timezone.utc)
    ext_id = req.external_id or f"manual_{uuid.uuid4().hex[:12]}"
    doc = RawDocument(
        source_id=req.source_id,
        external_id=ext_id,
        url=req.url,
        title=req.title,
        body=req.body,
        published_at_utc=req.published_at_utc or now,
        fetched_at=now,
        symbol_hint=req.symbol_hint,
        metadata=req.metadata,
    )
    events = await rt.coordinator.ingest_documents([doc])
    metrics_registry.intel_events_ingested_total += len(events)
    return {
        "ingested_events": [e.model_dump(mode="json") for e in events],
        "count": len(events),
    }


@router.post("/backtest", dependencies=[Depends(require_admin), Depends(backtest_rate_limiter)])
async def run_intel_backtest(req: IntelBacktestRequest):
    import asyncio

    rt = get_intel_runtime()
    replay = ReplayEngine(rt.config, rt.scorecard_engine)
    all_events = await rt._load_events()
    cal_events = await rt._load_calendar_events()
    try:
        bench_df = await rt.equity_feed.get_candles("^NSEI", timeframe="1d", limit=req.candles_count)
    except LiveDataUnavailableError as exc:
        raise HTTPException(status_code=503, detail={"message": str(exc), "data_quality": "STALE"})

    symbol_dfs = []
    for raw_sym in req.symbols:
        sym = normalize_nse_symbol(raw_sym)
        if sym not in rt.config.companies:
            continue
        try:
            df = await rt.equity_feed.get_candles(sym, timeframe="1d", limit=req.candles_count)
        except LiveDataUnavailableError as exc:
            raise HTTPException(status_code=503, detail={"message": str(exc), "data_quality": "STALE"})
        fund = await rt._load_latest_fundamentals(sym)
        symbol_dfs.append((sym, df, fund))

    def _compute_replay_sync():
        obs_acc = []
        for sym, df, fund in symbol_dfs:
            obs_acc.extend(
                replay.replay_symbol(
                    symbol=sym,
                    daily_df=df,
                    events=all_events,
                    benchmark_df=bench_df,
                    fundamentals=fund,
                    calendar_events=cal_events,
                    horizons=req.horizons,
                    step=2,
                )
            )
        rep = build_calibration_report(obs_acc, rt.config)
        t_map: Dict[str, Any] = {}
        if req.run_walk_forward_tune:
            for h in req.horizons:
                t_map[h] = walk_forward_tune_horizon(
                    obs_acc,
                    h,
                    rt.config,
                    apply_if_improved=req.apply_tuned_weights,
                )
        return obs_acc, rep, t_map

    all_obs, report, tuning = await asyncio.to_thread(_compute_replay_sync)
    if req.run_walk_forward_tune and req.apply_tuned_weights:
        await rt.db.record_config_version(rt.config)

    run_id = f"bt_{uuid.uuid4().hex[:12]}"
    async with rt.db.session_factory() as session:
        session.add(
            BacktestRunRow(
                id=run_id,
                created_at=datetime.now(timezone.utc),
                config_hash=rt.config.config_hash,
                params_json=req.model_dump_json(),
                summary_json=json.dumps(report),
            )
        )
        for o in all_obs[:300]:
            session.add(
                BacktestResultRow(
                    run_id=run_id,
                    symbol=o.symbol,
                    horizon=o.horizon,
                    as_of=o.as_of,
                    score=o.score,
                    confidence=o.confidence,
                    forward_return_pct=o.forward_return_pct,
                    excess_return_pct=o.excess_return_pct,
                )
            )
        await session.commit()

    return {
        "run_id": run_id,
        "report": report,
        "tuning": tuning,
    }
