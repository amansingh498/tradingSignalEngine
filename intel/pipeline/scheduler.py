"""
Ingestion Scheduler & Pipeline Coordinator.
Polls enabled source adapters via APScheduler (or direct run_cycle / ingest_documents),
normalizes, dedupes, resolves entities, classifies events, fans out dirty symbols,
persists to DB, and triggers score recomputation + WebSocket alerts.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from intel.config_loader import IntelConfigBundle
from intel.db import EventRow, IntelDatabase, RawDocumentRow, SourceRow, SourceCursorRow, CalendarEventRow, MacroZScoreRow, FlowSnapshotRow
from intel.models import CalendarEvent, Event, MacroZScore, RawDocument, Scorecard
from intel.pipeline.classify_rules import classify_document_rules
from intel.pipeline.dedupe import DocumentDeduplicator
from intel.pipeline.entities import EntityResolver
from intel.pipeline.fanout import EventFanoutEngine
from intel.pipeline.normalize import normalize_document
from intel.sources.base import SourceAdapter
from intel.sources.bse import BseAnnouncementsAdapter
from intel.sources.calendar import CalendarAdapter
from intel.sources.company_ir import CompanyIrAdapter
from intel.sources.macro import GlobalMacroAdapter, MospiGstAdapter
from intel.sources.moneycontrol import GeneralNewsRssAdapter, MoneycontrolRssAdapter
from intel.sources.nse import NseCorpAnnouncementsAdapter, NseMarketDataAdapter
from intel.sources.pib import PibRssAdapter
from intel.sources.rbi import RbiRssAdapter
from intel.sources.sebi import SebiRssAdapter
from intel.sources.x_accounts import XAccountsAdapter

logger = logging.getLogger("intel.scheduler")


class IntelPipelineCoordinator:
    """Coordinates adapters -> normalization -> dedupe -> classification -> DB -> rescore -> WS."""

    def __init__(
        self,
        config: IntelConfigBundle,
        db: IntelDatabase,
        scoring_callback: Optional[Callable[[str], Awaitable[Dict[str, Scorecard]]]] = None,
        ws_broadcast: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        allow_live_network: bool = True,
    ):
        self.config = config
        self.db = db
        self.scoring_callback = scoring_callback
        self.ws_broadcast = ws_broadcast
        self.allow_live_network = allow_live_network

        self.deduper = DocumentDeduplicator(
            jaccard_threshold=float(config.thresholds.reliability.get("dedupe_jaccard_threshold", 0.8)),
            window_hours=int(config.thresholds.reliability.get("dedupe_window_hours", 24)),
        )
        self.resolver = EntityResolver(config)
        self.fanout = EventFanoutEngine(config)

        bse_map = {c.bse_code: sym for sym, c in config.companies.items() if c.bse_code}
        all_handles = [h for a in config.policy_map.authorities for h in a.handles]

        self.macro_adapter = GlobalMacroAdapter(allow_live=allow_live_network)
        self.calendar_adapter = CalendarAdapter(config=config)
        self.adapters: Dict[str, SourceAdapter] = {
            "nse_corp_ann": NseCorpAnnouncementsAdapter(),
            "nse_data": NseMarketDataAdapter(),
            "bse_ann": BseAnnouncementsAdapter(bse_to_symbol=bse_map),
            "company_ir": CompanyIrAdapter(),
            "moneycontrol": MoneycontrolRssAdapter(),
            "news_general": GeneralNewsRssAdapter(),
            "pib": PibRssAdapter(),
            "rbi": RbiRssAdapter(),
            "sebi": SebiRssAdapter(),
            "mospi_gst": MospiGstAdapter(),
            "x_accounts": XAccountsAdapter(handles=all_handles),
            "global_macro": self.macro_adapter,
            "econ_calendar": self.calendar_adapter,
        }
        self._apply_source_config()
        self.scheduler: Optional[AsyncIOScheduler] = None
        self._bg_sync_task: Optional[asyncio.Task] = None
        self.last_scores_1d: Dict[str, tuple[int, str]] = {}

    def _apply_source_config(self) -> None:
        for src_def in self.config.sources.sources:
            if src_def.id in self.adapters:
                adapter = self.adapters[src_def.id]
                if src_def.id == "x_accounts":
                    # X remains disabled unless X_BEARER_TOKEN is present
                    adapter.enabled = adapter.enabled and src_def.enabled
                else:
                    adapter.enabled = src_def.enabled
                adapter.rate_limit_per_min = src_def.rate_limit_per_min

    async def hydrate_deduper(self, limit: int = 2000) -> int:
        """Preloads recent raw_documents into the in-memory deduplicator across restarts."""
        from sqlalchemy import desc

        async with self.db.session_factory() as session:
            res = await session.execute(
                select(
                    RawDocumentRow.source_id,
                    RawDocumentRow.external_id,
                    RawDocumentRow.raw_hash,
                    RawDocumentRow.cluster_id,
                    RawDocumentRow.title,
                    RawDocumentRow.published_at,
                )
                .order_by(desc(RawDocumentRow.published_at))
                .limit(limit)
            )
            rows = res.all()
        self.deduper.preload([(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows])
        return len(rows)

    async def sync_calendar_baseline(self) -> List[CalendarEvent]:
        from sqlalchemy import delete

        events = self.calendar_adapter.build_baseline_calendar()
        async with self.db.session_factory() as session:
            # Remove legacy shifting cal_* duplicate rows if present
            await session.execute(
                delete(CalendarEventRow).where(CalendarEventRow.id.like("cal_%"))
            )
            for ev in events:
                existing = await session.get(CalendarEventRow, ev.id)
                if existing:
                    existing.date = ev.date
                    existing.time_ist = ev.time_ist
                    existing.importance = ev.importance
                    existing.title = ev.title
                else:
                    session.add(
                        CalendarEventRow(
                            id=ev.id,
                            date=ev.date,
                            time_ist=ev.time_ist,
                            scope=ev.scope,
                            symbol=ev.symbol,
                            sector=ev.sector,
                            type=ev.type,
                            importance=ev.importance,
                            consensus=ev.consensus,
                            previous=ev.previous,
                            actual=ev.actual,
                            source=ev.source,
                            title=ev.title,
                        )
                    )
            await session.commit()
        return events

    async def refresh_macro(self) -> None:
        zmap = await self.macro_adapter.refresh_zscores(
            lookback=int(self.config.weights.macro_transmission.get("lookback_sessions", 60)),
            z_clamp=float(self.config.weights.macro_transmission.get("z_clamp", 3.0)),
        )
        async with self.db.session_factory() as session:
            for var, mz in zmap.items():
                session.add(
                    MacroZScoreRow(
                        variable=var,
                        ts=mz.ts,
                        value=mz.value,
                        delta_1d=mz.delta_1d,
                        delta_5d=mz.delta_5d,
                        z_1d=mz.z_1d,
                        z_5d=mz.z_5d,
                    )
                )
            await session.commit()

    async def ingest_documents(self, raw_docs: List[RawDocument]) -> List[Event]:
        """Normalizes, dedupes, resolves entities, classifies, persists, and rescores affected symbols."""
        created_events: List[Event] = []
        eager_dirty_symbols: Set[str] = set()
        watchlist_set = set(list(self.config.companies.keys())[:15])

        seen_batch_doc_ids: Set[str] = set()
        seen_batch_event_ids: Set[str] = set()

        async with self.db.session_factory() as session:
            for raw in raw_docs:
                doc, numbers = normalize_document(raw)
                src_def = self.config.get_source(doc.source_id)
                tier = (src_def.tier if src_def else "T2")  # type: ignore[assignment]

                is_dup, cluster_id, n_sources, best_tier, promoted = self.deduper.register(doc, tier)
                if is_dup:
                    continue

                ext_key = doc.external_id[:250]
                # Deterministic collision-free PK <= 64 chars even for long RSS/circular URLs
                id_digest = hashlib.sha256(f"{doc.source_id}:{doc.external_id}".encode("utf-8", errors="ignore")).hexdigest()[:32]
                doc_id = f"{doc.source_id[:24]}:{id_digest}"
                if doc_id in seen_batch_doc_ids:
                    continue

                # Check DB uniqueness on (source_id, external_id) or doc_id
                exists_q = await session.execute(
                    select(RawDocumentRow.id).where(
                        RawDocumentRow.source_id == doc.source_id,
                        RawDocumentRow.external_id == ext_key,
                    )
                )
                if exists_q.scalar_one_or_none() or await session.get(RawDocumentRow, doc_id):
                    continue

                seen_batch_doc_ids.add(doc_id)
                session.add(
                    RawDocumentRow(
                        id=doc_id,
                        source_id=doc.source_id,
                        external_id=ext_key,
                        url=doc.url,
                        title=doc.title,
                        body=doc.body,
                        published_at=doc.published_at_utc,
                        fetched_at=doc.fetched_at,
                        lang=doc.lang,
                        raw_hash=doc.raw_hash,
                        symbol_hint=doc.symbol_hint,
                        cluster_id=cluster_id,
                    )
                )

                res = self.resolver.resolve(doc)
                event = classify_document_rules(
                    doc=doc,
                    numbers=numbers,
                    res=res,
                    config=self.config,
                    tier=best_tier,
                    n_sources=n_sources,
                    cluster_id=cluster_id,
                    promoted_confirmed=promoted,
                )

                if event.event_id not in seen_batch_event_ids:
                    existing_ev = await session.get(EventRow, event.event_id)
                    if not existing_ev:
                        import json

                        seen_batch_event_ids.add(event.event_id)
                        session.add(
                            EventRow(
                                id=event.event_id,
                                type=event.type,
                                group=event.group,
                                scope=event.scope,
                                symbol=event.symbol,
                                sector=event.sector,
                                direction=event.direction,
                                magnitude=event.magnitude,
                                fields_json=json.dumps(event.numeric_fields),
                                cluster_id=event.cluster_id,
                                tier=event.tier,
                                n_sources=event.n_sources,
                                published_at=event.published_at,
                                effective_at=event.effective_at,
                                expires_at=event.expires_at,
                                is_rumour=event.is_rumour,
                                source_url=event.source_url,
                                title=event.title,
                                classifier=event.classifier,
                                classifier_version=event.classifier_version,
                            )
                        )
                        created_events.append(event)

                for target in self.fanout.affected_symbols(event):
                    if target.relation != "market" or target.symbol in watchlist_set:
                        eager_dirty_symbols.add(target.symbol)

            await session.commit()

        # Coalesced WebSocket broadcast to prevent UI polling storms on large batches
        if self.ws_broadcast and created_events:
            if len(created_events) == 1:
                await self.ws_broadcast(
                    {
                        "type": "intel_event",
                        "event": created_events[0].model_dump(mode="json"),
                    }
                )
            else:
                await self.ws_broadcast(
                    {
                        "type": "intel_events_batch",
                        "count": len(created_events),
                        "symbols": sorted(eager_dirty_symbols)[:20],
                        "latest": created_events[0].model_dump(mode="json"),
                    }
                )

        if self.scoring_callback and eager_dirty_symbols:
            delta_thresh = float(self.config.thresholds.alerts.get("score_delta_threshold", 10.0))
            for sym in sorted(eager_dirty_symbols):
                try:
                    cards = await self.scoring_callback(sym)
                    card_1d = cards.get("1D")
                    if card_1d and self.ws_broadcast:
                        prev_score, prev_verdict = self.last_scores_1d.get(sym, (0, "NEUTRAL"))
                        delta = card_1d.score - prev_score
                        if abs(delta) >= delta_thresh or card_1d.verdict != prev_verdict:
                            await self.ws_broadcast(
                                {
                                    "type": "intel_score_update",
                                    "symbol": sym,
                                    "delta_1d": delta,
                                    "scorecards": {h: c.model_dump(mode="json") for h, c in cards.items()},
                                }
                            )
                        self.last_scores_1d[sym] = (card_1d.score, card_1d.verdict)
                except Exception as exc:
                    logger.warning("Failed rescoring %s: %s", sym, exc)

        return created_events

    async def run_source_poll(self, source_id: str) -> int:
        adapter = self.adapters.get(source_id)
        if not adapter or not adapter.enabled:
            return 0
        if source_id == "global_macro":
            await self.refresh_macro()
            return 0
        if source_id == "econ_calendar":
            await self.sync_calendar_baseline()
            return 0

        if isinstance(adapter, XAccountsAdapter):
            async with self.db.session_factory() as session:
                cur_row = await session.get(SourceCursorRow, source_id)
                if cur_row:
                    adapter.load_cursor_state(
                        since_id=cur_row.since_id,
                        daily_reads=cur_row.daily_reads,
                        daily_reset_date=cur_row.daily_reset_date,
                        monthly_spend_usd=cur_row.monthly_spend_usd,
                        month_key=cur_row.month_key,
                    )

        docs = await adapter.fetch()
        async with self.db.session_factory() as session:
            src_row = await session.get(SourceRow, source_id)
            if src_row:
                src_row.last_ok = adapter.last_ok
                src_row.last_error = adapter.last_error
                src_row.fail_count = adapter.fail_count
                src_row.avg_lag_seconds = adapter.avg_lag_seconds

            if isinstance(adapter, XAccountsAdapter):
                cur_row = await session.get(SourceCursorRow, source_id)
                now_ts = datetime.now(timezone.utc)
                if cur_row:
                    cur_row.since_id = adapter.since_id
                    cur_row.daily_reads = adapter.daily_reads
                    cur_row.daily_reset_date = adapter.daily_reset_date
                    cur_row.monthly_spend_usd = adapter.monthly_spend_usd
                    cur_row.month_key = adapter.month_key
                    cur_row.updated_at = now_ts
                else:
                    session.add(
                        SourceCursorRow(
                            source_id=source_id,
                            since_id=adapter.since_id,
                            daily_reads=adapter.daily_reads,
                            daily_reset_date=adapter.daily_reset_date,
                            monthly_spend_usd=adapter.monthly_spend_usd,
                            month_key=adapter.month_key,
                            updated_at=now_ts,
                        )
                    )

            if isinstance(adapter, NseMarketDataAdapter):
                for cev in adapter.latest_board_meetings:
                    if cev.symbol and cev.symbol in self.config.companies:
                        existing_bm = await session.get(CalendarEventRow, cev.id)
                        if not existing_bm:
                            session.add(
                                CalendarEventRow(
                                    id=cev.id,
                                    date=cev.date,
                                    time_ist=cev.time_ist,
                                    scope=cev.scope,
                                    symbol=cev.symbol,
                                    sector=cev.sector,
                                    type=cev.type,
                                    importance=cev.importance,
                                    source=cev.source,
                                    title=cev.title,
                                )
                            )
                if adapter.latest_fii_dii:
                    fii_cr = float(adapter.latest_fii_dii.get("fii_net_cr", 0.0))
                    dii_cr = float(adapter.latest_fii_dii.get("dii_net_cr", 0.0))
                    now_ts = datetime.now(timezone.utc)
                    z_fii = max(-3.0, min(3.0, fii_cr / 2500.0))
                    self.macro_adapter.latest_zscores["fii_flow"] = MacroZScore(
                        variable="fii_flow",
                        ts=now_ts,
                        value=fii_cr,
                        delta_1d=fii_cr,
                        delta_5d=fii_cr,
                        z_1d=round(z_fii, 4),
                        z_5d=round(z_fii, 4),
                    )
                    today_d = now_ts.date()
                    for sym in list(self.config.companies.keys())[:15]:
                        existing_flow = await session.execute(
                            select(FlowSnapshotRow).where(
                                FlowSnapshotRow.symbol == sym,
                                FlowSnapshotRow.date == today_d,
                            )
                        )
                        f_row = existing_flow.scalar_one_or_none()
                        if f_row:
                            f_row.fii_net_cr = fii_cr
                            f_row.dii_net_cr = dii_cr
                        else:
                            session.add(
                                FlowSnapshotRow(
                                    symbol=sym,
                                    date=today_d,
                                    fii_net_cr=fii_cr,
                                    dii_net_cr=dii_cr,
                                )
                            )

            await session.commit()
        events = await self.ingest_documents(docs)
        return len(events)

    async def run_initial_sync(self) -> None:
        await self.sync_calendar_baseline()
        # Seed immediate baseline macro zscores offline-fast so startup never stalls,
        # then refresh live macro + NSE/regulatory/RSS sources asynchronously in background.
        if not self.macro_adapter.latest_zscores:
            prev_live = self.macro_adapter.allow_live
            self.macro_adapter.allow_live = False
            await self.refresh_macro()
            self.macro_adapter.allow_live = prev_live

        if self.allow_live_network:
            async def _bg_sync() -> None:
                try:
                    await self.refresh_macro()
                except Exception as exc:
                    logger.debug("Background macro refresh error: %s", exc)
                for src_id in (
                    "nse_corp_ann",
                    "bse_ann",
                    "nse_data",
                    "pib",
                    "rbi",
                    "sebi",
                    "moneycontrol",
                    "news_general",
                ):
                    try:
                        await self.run_source_poll(src_id)
                    except Exception as exc:
                        logger.debug("Initial poll %s skipped: %s", src_id, exc)

            self._bg_sync_task = asyncio.create_task(_bg_sync())

    def start(self) -> None:
        if self.scheduler is not None:
            return
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        for src_def in self.config.sources.sources:
            if src_def.id not in self.adapters:
                continue
            adapter = self.adapters[src_def.id]
            if not adapter.enabled:
                continue
            interval = max(60, int(src_def.poll_seconds_market))
            self.scheduler.add_job(
                self.run_source_poll,
                "interval",
                seconds=interval,
                args=[src_def.id],
                id=f"poll_{src_def.id}",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=60,
            )
        self.scheduler.start()

    def stop(self) -> None:
        if self._bg_sync_task is not None and not self._bg_sync_task.done():
            self._bg_sync_task.cancel()
            self._bg_sync_task = None
        if self.scheduler is not None:
            self.scheduler.shutdown(wait=False)
            self.scheduler = None

    def get_sources_health(self) -> List[Dict[str, Any]]:
        return [adapter.get_health() for adapter in self.adapters.values()]
