"""
News Sentiment (SE) Group Scoring (Spec Section 7.4):
  - Finance lexicon (Loughran-McDonald + India market terms) on last 24h headlines/snippets
  - Tier-weighted (T2 = 0.8) * mention volume z-score proxy
  - Strictly clamped to [-50, +50] (Spec P6 acceptance criteria)
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from typing import List, Optional

from intel.config_loader import IntelConfigBundle
from intel.models import Event
from intel.sessions import ensure_utc


POS_LEXICON = {
    "beat", "beats", "surge", "surged", "rally", "rallies", "upgrade", "upgraded",
    "outperform", "bullish", "strong", "growth", "record", "expansion", "profit",
    "gain", "gains", "wins", "won", "approval", "approved", "boost", "optimistic",
    "robust", "healthy", "rebound", "accumulate", "buy", "overweight", "margin expansion",
    "order book", "healthy pipeline", "recovery",
}

NEG_LEXICON = {
    "miss", "misses", "missed", "slump", "slumped", "fall", "fell", "downgrade",
    "downgraded", "underperform", "bearish", "weak", "decline", "loss", "losses",
    "fraud", "default", "penalty", "probe", "raid", "ban", "warning", "cut", "cuts",
    "cuts target", "sell", "underweight", "margin pressure", "headwind", "slowdown",
    "resigns", "resignation", "litigation", "tax demand", "concern", "concerns",
}

_WORD_RE = re.compile(r"[a-z]+")


def lexicon_polarity(text: str) -> float:
    if not text:
        return 0.0
    lower = text.lower()
    words = _WORD_RE.findall(lower)
    pos = sum(1 for w in words if w in POS_LEXICON)
    neg = sum(1 for w in words if w in NEG_LEXICON)
    # Also check multi-word phrases
    for phrase in POS_LEXICON:
        if " " in phrase and phrase in lower:
            pos += 1
    for phrase in NEG_LEXICON:
        if " " in phrase and phrase in lower:
            neg += 1
    total = pos + neg
    if total == 0:
        return 0.0
    return (pos - neg) / float(total)


def score_sentiment(
    symbol: str,
    events: List[Event],
    as_of: datetime,
    config: IntelConfigBundle,
    se_event_impact_sum: float = 0.0,
) -> Optional[float]:
    se_cfg = config.weights.sentiment
    max_abs = float(se_cfg.get("max_abs_score", 50.0))
    lookback_h = float(se_cfg.get("lookback_hours", 24.0))

    as_of_utc = ensure_utc(as_of)
    cutoff = as_of_utc - timedelta(hours=lookback_h)
    tier_weights = config.thresholds.reliability.get("tier_weights", {"T1": 1.0, "T2": 0.8, "T3": 0.4})

    relevant_docs: List[Event] = []
    for ev in events:
        pub = ensure_utc(ev.published_at)
        if pub > as_of_utc or pub < cutoff:
            continue
        if ev.symbol == symbol.upper() or (
            ev.sector and symbol.upper() in config.companies and config.companies[symbol.upper()].sector == ev.sector
        ):
            relevant_docs.append(ev)

    if not relevant_docs and abs(se_event_impact_sum) < 1e-6:
        return None

    weighted_tone = 0.0
    weight_total = 0.0
    for ev in relevant_docs:
        tone = lexicon_polarity(ev.title)
        if tone == 0.0 and ev.direction != 0:
            tone = float(ev.direction) * 0.4
        tw = float(tier_weights.get(ev.tier, 0.8))
        if ev.is_rumour:
            tw *= 0.5
        weighted_tone += tone * tw
        weight_total += tw

    avg_tone = (weighted_tone / weight_total) if weight_total > 0 else 0.0
    mention_mult = 1.0 + min(1.5, math.log1p(len(relevant_docs)) * 0.5)
    lexicon_score = avg_tone * 35.0 * mention_mult

    # Combine with SE-group event contributions (e.g. BROKER_RATING) and strictly clamp to [-50, 50]
    combined = lexicon_score + se_event_impact_sum
    clamped = max(-max_abs, min(max_abs, combined))
    return round(clamped, 4)
