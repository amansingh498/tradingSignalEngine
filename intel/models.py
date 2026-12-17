"""
Pydantic v2 domain models for the Stock Intelligence Engine.
Covers companies, raw documents, events, macro/flows/fundamentals snapshots,
scorecard contributions, and final multi-horizon scorecards.
"""
from __future__ import annotations

from datetime import datetime, date, timezone
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


Horizon = Literal["1D", "1W", "2W"]
Tier = Literal["T1", "T2", "T3"]
GroupCode = Literal["CE", "FU", "FL", "SP", "MI", "GL", "SE", "TE"]
Scope = Literal["symbol", "sector", "market"]
DataQuality = Literal["LIVE", "DELAYED", "STALE", "SIMULATED"]


class LiveDataUnavailableError(RuntimeError):
    """Raised when live market data fails and ALLOW_SYNTHETIC_FALLBACK=false."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class CompanyInfo(BaseModel):
    symbol: str
    isin: str = ""
    bse_code: str = ""
    name: str
    aliases: List[str] = Field(default_factory=list)
    sector: str
    industry: str = ""
    mcap_bucket: str = "LARGE"
    promoter_group: str = ""
    subsidiaries: List[str] = Field(default_factory=list)
    key_people: List[str] = Field(default_factory=list)
    peers: List[str] = Field(default_factory=list)
    suppliers: List[str] = Field(default_factory=list)
    customers: List[str] = Field(default_factory=list)
    is_bellwether: bool = False
    revenue_mix_domestic_pct: float = 100.0
    revenue_mix_export_pct: float = 0.0
    revenue_mix_usd_pct: float = 0.0
    commodity_inputs: List[str] = Field(default_factory=list)
    commodity_outputs: List[str] = Field(default_factory=list)
    fo_eligible: bool = True
    index_membership: List[str] = Field(default_factory=list)


class RawDocument(BaseModel):
    source_id: str
    external_id: str
    url: str = ""
    title: str
    body: str = ""
    published_at_utc: datetime
    fetched_at: datetime = Field(default_factory=utc_now)
    lang: str = "en"
    raw_hash: str = ""
    symbol_hint: Optional[str] = None
    cluster_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class Event(BaseModel):
    event_id: str
    type: str
    group: GroupCode
    scope: Scope = "symbol"
    symbol: Optional[str] = None
    sector: Optional[str] = None
    direction: int = 0  # -1, 0, +1
    magnitude: float = 0.0  # [0, 100]
    numeric_fields: Dict[str, Any] = Field(default_factory=dict)
    cluster_id: str = ""
    tier: Tier = "T2"
    n_sources: int = 1
    published_at: datetime
    effective_at: datetime
    expires_at: Optional[datetime] = None
    is_rumour: bool = False
    source_url: str = ""
    title: str = ""
    classifier: str = "rules"
    classifier_version: str = "1.0.0"


class CalendarEvent(BaseModel):
    id: str
    date: date
    time_ist: Optional[str] = None
    scope: Scope = "market"
    symbol: Optional[str] = None
    sector: Optional[str] = None
    type: str
    importance: int = 2  # 1, 2, 3
    consensus: Optional[float] = None
    previous: Optional[float] = None
    actual: Optional[float] = None
    source: str = ""
    title: str = ""


class MacroZScore(BaseModel):
    variable: str
    ts: datetime
    value: float
    delta_1d: float = 0.0
    delta_5d: float = 0.0
    z_1d: float = 0.0
    z_5d: float = 0.0


class FundamentalsSnapshot(BaseModel):
    symbol: str
    period: str
    metrics: Dict[str, float] = Field(default_factory=dict)
    filed_at: datetime


class FlowSnapshot(BaseModel):
    symbol: str
    date: date
    delivery_pct: Optional[float] = None
    delivery_20d_avg: Optional[float] = None
    oi: Optional[float] = None
    oi_change_pct: Optional[float] = None
    price_change_pct: Optional[float] = None
    pcr: Optional[float] = None
    fii_net_cr: Optional[float] = None
    dii_net_cr: Optional[float] = None
    promoter_pledge_pct: Optional[float] = None
    extras: Dict[str, Any] = Field(default_factory=dict)


class Contribution(BaseModel):
    event_id: str
    type: str
    group: GroupCode
    impact: float
    raw: float
    rel: float
    rlb: float
    dec: float
    hm: float
    rem: float
    source_url: str = ""
    published_at: datetime
    title: str = ""
    note: str = ""


class ScorecardFlags(BaseModel):
    event_risk: bool = False
    liquidity_flag: bool = False
    circuit: bool = False
    rumour_present: bool = False
    fno_ban: bool = False
    expiry_day: bool = False
    untradable: bool = False
    auditor_override: bool = False
    market_closed: bool = False
    stale_groups: List[str] = Field(default_factory=list)


class UpcomingItem(BaseModel):
    date: date
    type: str
    importance: int
    scope: Scope
    title: str = ""


class Scorecard(BaseModel):
    symbol: str
    as_of: datetime
    as_of_ist: str
    model_version: str = "1.0.0"
    config_hash: str
    horizon: Horizon
    score: int  # -100 to +100
    verdict: str  # STRONG_BUY, BUY, NEUTRAL, SELL, STRONG_SELL, UNTRADABLE, or *_LOW_CONFIDENCE
    base_verdict: str = "NEUTRAL"
    confidence: float  # 0 to 100
    exp_move_pct: float
    band_low_pct: float
    band_high_pct: float
    group_scores: Dict[str, Optional[float]] = Field(default_factory=dict)
    group_weights_effective: Dict[str, float] = Field(default_factory=dict)
    coverage: float = 0.0
    agreement: float = 0.0
    strength: float = 0.0
    event_pen: float = 0.0
    contributions: List[Contribution] = Field(default_factory=list)
    flags: ScorecardFlags = Field(default_factory=ScorecardFlags)
    upcoming: List[UpcomingItem] = Field(default_factory=list)
    data_quality: DataQuality = "LIVE"
    disclaimer: str = "Quantitative signal intelligence for research & informational purposes only. Not investment advice."
