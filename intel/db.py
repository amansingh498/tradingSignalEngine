"""
SQLAlchemy 2.0 Async Database Layer for Stock Intelligence Engine.
SQLite default (via aiosqlite), Postgres-ready via INTEL_DATABASE_URL env var.
Implements all tables and indexes from Design Spec Section 9.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, date, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    select,
    delete,
)
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from intel.config_loader import IntelConfigBundle
from intel.settings import get_settings


DEFAULT_DB_PATH = Path(__file__).resolve().parent / "intel.db"


def get_database_url() -> str:
    return get_settings().database_url


class Base(DeclarativeBase):
    pass


class CompanyRow(Base):
    __tablename__ = "companies"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    isin: Mapped[str] = mapped_column(String(32), default="")
    bse_code: Mapped[str] = mapped_column(String(32), default="")
    name: Mapped[str] = mapped_column(String(256))
    sector: Mapped[str] = mapped_column(String(64), index=True)
    industry: Mapped[str] = mapped_column(String(128), default="")
    mcap_bucket: Mapped[str] = mapped_column(String(32), default="LARGE")
    promoter_group: Mapped[str] = mapped_column(String(128), default="")
    is_bellwether: Mapped[bool] = mapped_column(Boolean, default=False)
    fo_eligible: Mapped[bool] = mapped_column(Boolean, default=True)
    meta_json: Mapped[str] = mapped_column(Text, default="{}")


class SectorRow(Base):
    __tablename__ = "sectors"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    sensitivities_json: Mapped[str] = mapped_column(Text, default="{}")


class EdgeRow(Base):
    __tablename__ = "edges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    src_type: Mapped[str] = mapped_column(String(32), index=True)
    src_id: Mapped[str] = mapped_column(String(128), index=True)
    dst_type: Mapped[str] = mapped_column(String(32), index=True)
    dst_id: Mapped[str] = mapped_column(String(128), index=True)
    sign: Mapped[int] = mapped_column(Integer, default=1)
    beta: Mapped[float] = mapped_column(Float, default=0.5)
    lag_sessions: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(Text, default="")


class SourceRow(Base):
    __tablename__ = "sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tier: Mapped[str] = mapped_column(String(8), default="T2")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_ok: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    etag: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    last_modified: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    avg_lag_seconds: Mapped[float] = mapped_column(Float, default=0.0)


class RawDocumentRow(Base):
    __tablename__ = "raw_documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    external_id: Mapped[str] = mapped_column(String(256))
    url: Mapped[str] = mapped_column(Text, default="")
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lang: Mapped[str] = mapped_column(String(16), default="en")
    raw_hash: Mapped[str] = mapped_column(String(64), index=True)
    symbol_hint: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    cluster_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)

    __table_args__ = (
        UniqueConstraint("source_id", "external_id", name="uq_raw_source_ext"),
    )


class EventRow(Base):
    __tablename__ = "events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    type: Mapped[str] = mapped_column(String(64), index=True)
    group: Mapped[str] = mapped_column(String(8), index=True)
    scope: Mapped[str] = mapped_column(String(16), default="symbol")
    symbol: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    sector: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    direction: Mapped[int] = mapped_column(Integer, default=0)
    magnitude: Mapped[float] = mapped_column(Float, default=0.0)
    fields_json: Mapped[str] = mapped_column(Text, default="{}")
    cluster_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    tier: Mapped[str] = mapped_column(String(8), default="T2")
    n_sources: Mapped[int] = mapped_column(Integer, default=1)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    is_rumour: Mapped[bool] = mapped_column(Boolean, default=False)
    source_url: Mapped[str] = mapped_column(Text, default="")
    title: Mapped[str] = mapped_column(Text, default="")
    classifier: Mapped[str] = mapped_column(String(32), default="rules")
    classifier_version: Mapped[str] = mapped_column(String(32), default="1.0.0")

    __table_args__ = (
        Index("ix_events_symbol_published", "symbol", "published_at"),
    )


class CalendarEventRow(Base):
    __tablename__ = "calendar_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    time_ist: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    scope: Mapped[str] = mapped_column(String(16), default="market")
    symbol: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    sector: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    type: Mapped[str] = mapped_column(String(64), index=True)
    importance: Mapped[int] = mapped_column(Integer, default=2)
    consensus: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    previous: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    actual: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(64), default="")
    title: Mapped[str] = mapped_column(Text, default="")


class MacroSeriesRow(Base):
    __tablename__ = "macro_series"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    variable: Mapped[str] = mapped_column(String(64), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    value: Mapped[float] = mapped_column(Float)

    __table_args__ = (
        UniqueConstraint("variable", "ts", name="uq_macro_var_ts"),
    )


class MacroZScoreRow(Base):
    __tablename__ = "macro_zscores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    variable: Mapped[str] = mapped_column(String(64), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    value: Mapped[float] = mapped_column(Float)
    delta_1d: Mapped[float] = mapped_column(Float, default=0.0)
    delta_5d: Mapped[float] = mapped_column(Float, default=0.0)
    z_1d: Mapped[float] = mapped_column(Float, default=0.0)
    z_5d: Mapped[float] = mapped_column(Float, default=0.0)


class FundamentalsSnapshotRow(Base):
    __tablename__ = "fundamentals_snapshot"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    period: Mapped[str] = mapped_column(String(32))
    metrics_json: Mapped[str] = mapped_column(Text, default="{}")
    filed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class FlowSnapshotRow(Base):
    __tablename__ = "flow_snapshot"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    delivery_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    delivery_20d_avg: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    oi: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    oi_change_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    price_change_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    pcr: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    fii_net_cr: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    dii_net_cr: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    promoter_pledge_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    extras_json: Mapped[str] = mapped_column(Text, default="{}")

    __table_args__ = (
        UniqueConstraint("symbol", "date", name="uq_flow_symbol_date"),
    )


class ScorecardRow(Base):
    __tablename__ = "scorecards"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    horizon: Mapped[str] = mapped_column(String(8), index=True)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    score: Mapped[int] = mapped_column(Integer)
    verdict: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float)
    json: Mapped[str] = mapped_column(Text)
    model_version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    config_hash: Mapped[str] = mapped_column(String(32))

    __table_args__ = (
        Index("ix_scorecards_sym_hor_asof", "symbol", "horizon", "as_of"),
    )


class ContributionRow(Base):
    __tablename__ = "contributions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scorecard_id: Mapped[str] = mapped_column(String(64), index=True)
    event_id: Mapped[str] = mapped_column(String(64), index=True)
    group: Mapped[str] = mapped_column(String(8))
    impact: Mapped[float] = mapped_column(Float)
    terms_json: Mapped[str] = mapped_column(Text, default="{}")


class ConfigVersionRow(Base):
    __tablename__ = "config_versions"

    hash: Mapped[str] = mapped_column(String(32), primary_key=True)
    yaml_blob: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SourceCursorRow(Base):
    __tablename__ = "source_cursors"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    since_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    daily_reads: Mapped[int] = mapped_column(Integer, default=0)
    daily_reset_date: Mapped[str] = mapped_column(String(16), default="")
    monthly_spend_usd: Mapped[float] = mapped_column(Float, default=0.0)
    month_key: Mapped[str] = mapped_column(String(16), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BacktestRunRow(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    config_hash: Mapped[str] = mapped_column(String(32))
    params_json: Mapped[str] = mapped_column(Text, default="{}")
    summary_json: Mapped[str] = mapped_column(Text, default="{}")


class BacktestResultRow(Base):
    __tablename__ = "backtest_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    horizon: Mapped[str] = mapped_column(String(8))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    score: Mapped[int] = mapped_column(Integer)
    confidence: Mapped[float] = mapped_column(Float)
    forward_return_pct: Mapped[float] = mapped_column(Float)
    excess_return_pct: Mapped[float] = mapped_column(Float)


class IntelDatabase:
    """Async SQLAlchemy 2.0 database manager."""

    def __init__(self, url: Optional[str] = None):
        self.url = url or get_database_url()
        engine_kwargs: Dict[str, Any] = {"echo": False, "future": True, "pool_pre_ping": True}
        if "postgresql" in self.url:
            # Recycle pooled Postgres connections faster than serverless idle-suspend timeouts (e.g. Neon 5m)
            engine_kwargs["pool_recycle"] = 240
        self.engine: AsyncEngine = create_async_engine(self.url, **engine_kwargs)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)

    async def create_tables(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self.engine.dispose()

    async def seed_master_data(self, config: IntelConfigBundle) -> None:
        """Idempotently syncs companies, sectors, impact graph edges, sources, and config version."""
        from sqlalchemy import func, text

        async with self.session_factory() as session:
            if "postgresql" in self.url:
                # Serialize concurrent multi-worker / container startup seeding in Postgres
                await session.execute(text("SELECT pg_advisory_xact_lock(948271)"))

            # 1. Sectors
            for sector_name, betas in config.sensitivities.sectors.items():
                existing = await session.get(SectorRow, sector_name)
                blob = json.dumps(betas)
                if existing:
                    existing.sensitivities_json = blob
                else:
                    session.add(SectorRow(name=sector_name, sensitivities_json=blob))

            # 2. Companies (sync 1:1 with companies.csv, removing renamed/delisted symbols like TATAMOTORS)
            if config.companies:
                await session.execute(
                    delete(CompanyRow).where(CompanyRow.symbol.not_in(list(config.companies.keys())))
                )
            for sym, comp in config.companies.items():
                existing = await session.get(CompanyRow, sym)
                meta = comp.model_dump_json()
                if existing:
                    existing.isin = comp.isin
                    existing.bse_code = comp.bse_code
                    existing.name = comp.name
                    existing.sector = comp.sector
                    existing.industry = comp.industry
                    existing.mcap_bucket = comp.mcap_bucket
                    existing.promoter_group = comp.promoter_group
                    existing.is_bellwether = comp.is_bellwether
                    existing.fo_eligible = comp.fo_eligible
                    existing.meta_json = meta
                else:
                    session.add(
                        CompanyRow(
                            symbol=sym,
                            isin=comp.isin,
                            bse_code=comp.bse_code,
                            name=comp.name,
                            sector=comp.sector,
                            industry=comp.industry,
                            mcap_bucket=comp.mcap_bucket,
                            promoter_group=comp.promoter_group,
                            is_bellwether=comp.is_bellwether,
                            fo_eligible=comp.fo_eligible,
                            meta_json=meta,
                        )
                    )

            # 3. Rebuild static impact graph edges
            await session.execute(delete(EdgeRow))
            for sector_name, betas in config.sensitivities.sectors.items():
                for var, beta in betas.items():
                    if abs(beta) > 0:
                        session.add(
                            EdgeRow(
                                src_type="macro",
                                src_id=var,
                                dst_type="sector",
                                dst_id=sector_name,
                                sign=1 if beta >= 0 else -1,
                                beta=float(beta),
                                lag_sessions=0,
                                note=f"Sector sensitivity {sector_name} <- {var}",
                            )
                        )
            for sym, overrides in config.sensitivities.company_overrides.items():
                for var, beta in overrides.items():
                    session.add(
                        EdgeRow(
                            src_type="macro",
                            src_id=var,
                            dst_type="company",
                            dst_id=sym,
                            sign=1 if beta >= 0 else -1,
                            beta=float(beta),
                            lag_sessions=0,
                            note=f"Company override {sym} <- {var}",
                        )
                    )
            for auth in config.policy_map.authorities:
                for sector_name in auth.sectors:
                    session.add(
                        EdgeRow(
                            src_type="policy",
                            src_id=auth.id,
                            dst_type="sector",
                            dst_id=sector_name,
                            sign=1,
                            beta=0.7,
                            lag_sessions=0,
                            note=f"Authority {auth.name} -> {sector_name}",
                        )
                    )
            for sym, comp in config.companies.items():
                if comp.is_bellwether:
                    for peer in comp.peers:
                        session.add(
                            EdgeRow(
                                src_type="company",
                                src_id=sym,
                                dst_type="company",
                                dst_id=peer,
                                sign=1,
                                beta=float(config.thresholds.relevance.get("bellwether_read_across", 0.3)),
                                lag_sessions=int(config.thresholds.relevance.get("bellwether_lag_sessions", 3)),
                                note=f"Bellwether read-across {sym} -> {peer}",
                            )
                        )

            # 4. Sources
            for src in config.sources.sources:
                existing = await session.get(SourceRow, src.id)
                if existing:
                    existing.tier = src.tier
                    existing.enabled = src.enabled
                else:
                    session.add(SourceRow(id=src.id, tier=src.tier, enabled=src.enabled))

            # 5. Config version record
            existing_cfg = await session.get(ConfigVersionRow, config.config_hash)
            if not existing_cfg:
                session.add(
                    ConfigVersionRow(
                        hash=config.config_hash,
                        yaml_blob=config.yaml_blob,
                        created_at=datetime.now(timezone.utc),
                    )
                )

            try:
                await session.commit()
            except Exception:
                await session.rollback()

    async def record_config_version(self, config: IntelConfigBundle) -> None:
        async with self.session_factory() as session:
            existing = await session.get(ConfigVersionRow, config.config_hash)
            if not existing:
                session.add(
                    ConfigVersionRow(
                        hash=config.config_hash,
                        yaml_blob=config.yaml_blob,
                        created_at=datetime.now(timezone.utc),
                    )
                )
                await session.commit()

    async def ping(self) -> bool:
        from sqlalchemy import text

        async with self.session_factory() as session:
            await session.execute(text("SELECT 1"))
        return True

    async def load_latest_config_snapshot(self, config: IntelConfigBundle) -> Optional[str]:
        from sqlalchemy import desc

        async with self.session_factory() as session:
            res = await session.execute(
                select(ConfigVersionRow).order_by(desc(ConfigVersionRow.created_at)).limit(1)
            )
            row = res.scalar_one_or_none()
        if not row:
            return None
        return config.apply_snapshot_json(row.yaml_blob)
