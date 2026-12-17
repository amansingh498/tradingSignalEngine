"""
Event Impact Scoring Formula (Spec Section 7.1):
  raw    = sign * mag                         in [-100, 100]
  rel    = relevance(s, event)
  rlb    = tier_w * corroboration * (0.5 if is_rumour else 1.0)
  dec    = 0.5 ** (age_sessions / HL_type)
  hm     = horizon_mult[type][h]
  rem    = max(0.15, 1 - priced_in)
  impact = raw * rel * rlb * dec * hm * rem
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional, Tuple

from intel.config_loader import IntelConfigBundle
from intel.models import Contribution, Event, Horizon
from intel.pipeline.fanout import EventFanoutEngine
from intel.sessions import ensure_utc


def compute_priced_in(
    direction: int,
    age_minutes: float,
    realised_move_pct: Optional[float],
    atr_pct: Optional[float],
    rel_volume: Optional[float],
    config: IntelConfigBundle,
) -> float:
    pi_cfg = config.thresholds.priced_in
    min_age = float(pi_cfg.get("min_age_minutes", 15))
    min_rvol = float(pi_cfg.get("min_rel_volume", 1.5))
    atr_mult = float(pi_cfg.get("atr_multiplier", 1.5))

    if direction == 0 or age_minutes < min_age:
        return 0.0
    if rel_volume is None or rel_volume < min_rvol:
        return 0.0
    if realised_move_pct is None or atr_pct is None or atr_pct <= 0:
        return 0.0

    move_in_dir = realised_move_pct * float(direction)
    if move_in_dir <= 0:
        return 0.0

    ratio = move_in_dir / (atr_mult * atr_pct)
    return max(0.0, min(1.0, ratio))


def score_single_event(
    event: Event,
    symbol: str,
    horizon: Horizon,
    as_of: datetime,
    config: IntelConfigBundle,
    fanout: EventFanoutEngine,
    realised_move_pct: Optional[float] = None,
    atr_pct: Optional[float] = None,
    rel_volume: Optional[float] = None,
) -> Optional[Contribution]:
    as_of_utc = ensure_utc(as_of)
    pub_utc = ensure_utc(event.published_at)

    # No look-ahead: ignore events published strictly after evaluation time
    if pub_utc > as_of_utc:
        return None
    if event.expires_at and ensure_utc(event.expires_at) <= as_of_utc:
        return None

    rel, relation = fanout.relevance_for_symbol(event, symbol, as_of_utc)
    if rel <= 0.0:
        return None

    # Raw directional score [-100, 100]
    raw = float(event.direction) * float(event.magnitude)
    if raw == 0.0:
        return None

    # Reliability = tier_w * corroboration * (rumour penalty)
    rlb_cfg = config.thresholds.reliability
    tier_weights = rlb_cfg.get("tier_weights", {"T1": 1.0, "T2": 0.8, "T3": 0.4})
    tier_w = float(tier_weights.get(event.tier, 0.8))
    corr_step = float(rlb_cfg.get("corroboration_step", 0.1))
    corr_cap = float(rlb_cfg.get("corroboration_cap", 1.3))
    corroboration = min(corr_cap, 1.0 + corr_step * max(0, event.n_sources - 1))
    rumour_mult = float(rlb_cfg.get("rumour_multiplier", 0.5)) if event.is_rumour else 1.0
    rlb = tier_w * corroboration * rumour_mult

    # Exponential decay over fractional NSE trading sessions
    rule = config.taxonomy.event_types.get(event.type)
    hl = float(rule.half_life_sessions) if rule else 5.0
    age_sessions = config.calendar.age_in_sessions(pub_utc, as_of_utc)
    dec = 0.5 ** (age_sessions / max(0.25, hl))

    # Horizon multiplier
    hm_map = rule.horizon_mult if rule else {"1D": 1.0, "1W": 1.0, "2W": 1.0}
    hm = float(hm_map.get(horizon, 1.0))

    # Index inclusion ramps up toward effective date (Spec Section 8)
    if event.type == "INDEX_CHANGE" and event.effective_at and ensure_utc(event.effective_at) > as_of_utc:
        sessions_to_eff = max(0.0, config.calendar.age_in_sessions(as_of_utc, ensure_utc(event.effective_at)))
        if sessions_to_eff <= 5.0:
            hm = round(hm * (1.0 + 0.2 * (5.0 - sessions_to_eff) / 5.0), 4)

    # Priced-in dampening
    age_minutes = max(0.0, (as_of_utc - pub_utc).total_seconds() / 60.0)
    priced_in = compute_priced_in(
        direction=event.direction,
        age_minutes=age_minutes,
        realised_move_pct=realised_move_pct,
        atr_pct=atr_pct,
        rel_volume=rel_volume,
        config=config,
    )
    min_rem = float(config.thresholds.priced_in.get("min_remaining_factor", 0.15))
    rem = max(min_rem, 1.0 - priced_in)

    raw_r = round(raw, 4)
    rel_r = round(rel, 4)
    rlb_r = round(rlb, 4)
    dec_r = round(dec, 6)
    hm_r = round(hm, 4)
    rem_r = round(rem, 4)
    impact = raw_r * rel_r * rlb_r * dec_r * hm_r * rem_r
    return Contribution(
        event_id=event.event_id,
        type=event.type,
        group=event.group,
        impact=round(impact, 4),
        raw=raw_r,
        rel=rel_r,
        rlb=rlb_r,
        dec=dec_r,
        hm=hm_r,
        rem=rem_r,
        source_url=event.source_url,
        published_at=pub_utc,
        title=event.title,
        note=f"{relation}; priced_in={priced_in:.2f}",
    )


def score_events_by_group(
    events: List[Event],
    symbol: str,
    horizon: Horizon,
    as_of: datetime,
    config: IntelConfigBundle,
    fanout: EventFanoutEngine,
    realised_move_pct: Optional[float] = None,
    atr_pct: Optional[float] = None,
    rel_volume: Optional[float] = None,
) -> Tuple[Dict[str, float], List[Contribution]]:
    raw_sums: Dict[str, float] = {}
    contribs: List[Contribution] = []

    for ev in events:
        if ev.type == "NEWS_NEUTRAL":
            continue  # NEWS_NEUTRAL feeds SE lexicon only (Spec Section 6)
        c = score_single_event(
            event=ev,
            symbol=symbol,
            horizon=horizon,
            as_of=as_of,
            config=config,
            fanout=fanout,
            realised_move_pct=realised_move_pct,
            atr_pct=atr_pct,
            rel_volume=rel_volume,
        )
        if c is None:
            continue
        raw_sums[c.group] = raw_sums.get(c.group, 0.0) + c.impact
        contribs.append(c)

    return raw_sums, contribs
