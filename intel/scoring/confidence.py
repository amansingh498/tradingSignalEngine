"""
Confidence, Expected-Move Band, Calendar Event Risk, and Verdict Mapping (Spec Section 7.5 & 8):
  coverage  = sum(w_g active) / sum(all w_g)
  agreement = |sum(w_g * sign(G_g))| / sum(w_g) over groups with |G_g| >= 10
  strength  = min(1, |S| / 60)
  event_pen = 0.30 if major scheduled event inside horizon, 0.15 if minor, else 0
  conf      = 100 * (0.4 * coverage + 0.4 * agreement + 0.2 * strength) * (1 - event_pen)

  sigma_h   = atr_pct * sqrt(h_sessions)
  exp_move  = 0.5 * (S / 100) * sigma_h
  band      = exp_move +/- sigma_h (* 1.3 if event_pen == 0.30)
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from intel.config_loader import IntelConfigBundle
from intel.models import CalendarEvent, Horizon, UpcomingItem
from intel.sessions import ensure_utc, to_ist


def evaluate_calendar_risk(
    symbol: str,
    sector: str,
    horizon: Horizon,
    as_of: datetime,
    calendar_events: List[CalendarEvent],
    config: IntelConfigBundle,
) -> Tuple[float, bool, bool, List[UpcomingItem]]:
    """
    Returns (event_pen, event_risk_flag, expiry_day_flag, upcoming_14d_items).
    """
    as_of_utc = ensure_utc(as_of)
    as_of_date = to_ist(as_of_utc).date()
    h_sessions = int(config.thresholds.market.get("horizon_sessions", {"1D": 1, "1W": 5, "2W": 10}).get(horizon, 1))

    conf_cfg = config.thresholds.confidence
    major_pen = float(conf_cfg.get("major_event_penalty", 0.30))
    minor_pen = float(conf_cfg.get("minor_event_penalty", 0.15))

    max_pen = 0.0
    expiry_flag = False
    upcoming_14d: List[UpcomingItem] = []

    for cev in calendar_events:
        # Filter relevance to symbol / sector / market
        if cev.scope == "symbol" and (cev.symbol or "").upper() != symbol.upper():
            continue
        if cev.scope == "sector" and cev.sector != sector:
            continue

        days_diff = (cev.date - as_of_date).days
        if days_diff < 0:
            continue

        if days_diff <= 14:
            upcoming_14d.append(
                UpcomingItem(
                    date=cev.date,
                    type=cev.type,
                    importance=cev.importance,
                    scope=cev.scope,
                    title=cev.title or cev.type,
                )
            )

        sessions_away = config.calendar.trading_sessions_until(as_of_utc, cev.date)
        if 0 <= sessions_away <= h_sessions:
            if cev.type == "FNO_EXPIRY" and sessions_away <= 1:
                expiry_flag = True
            if cev.type in ("NSE_HOLIDAY",):
                continue
            if cev.importance >= 3:
                max_pen = max(max_pen, major_pen)
            elif cev.importance == 2:
                max_pen = max(max_pen, minor_pen)

    upcoming_14d.sort(key=lambda u: (u.date, -u.importance))
    return max_pen, (max_pen > 0), expiry_flag, upcoming_14d


def compute_confidence_and_band(
    score_val: float,
    group_scores: Dict[str, Optional[float]],
    effective_weights: Dict[str, float],
    coverage: float,
    horizon: Horizon,
    atr_pct: Optional[float],
    event_pen: float,
    config: IntelConfigBundle,
) -> Tuple[float, float, float, float, float, float]:
    """
    Returns (confidence, agreement, strength, exp_move_pct, band_low_pct, band_high_pct).
    """
    conf_cfg = config.thresholds.confidence
    w_cov = float(conf_cfg.get("weight_coverage", 0.4))
    w_agr = float(conf_cfg.get("weight_agreement", 0.4))
    w_str = float(conf_cfg.get("weight_strength", 0.2))
    min_abs = float(conf_cfg.get("agreement_min_group_abs", 10.0))
    str_div = float(conf_cfg.get("strength_divisor", 60.0))

    # Agreement across active groups with |G_g| >= 10
    sig_groups = {
        g: float(group_scores[g])
        for g in effective_weights
        if group_scores.get(g) is not None and abs(float(group_scores[g])) >= min_abs
    }
    if sig_groups:
        w_sig_sum = sum(effective_weights[g] for g in sig_groups)
        signed_sum = sum(effective_weights[g] * (1.0 if v > 0 else -1.0) for g, v in sig_groups.items())
        agreement = abs(signed_sum) / w_sig_sum if w_sig_sum > 0 else 0.0
    else:
        agreement = 0.0

    strength = min(1.0, abs(score_val) / max(1.0, str_div))
    conf = 100.0 * (w_cov * coverage + w_agr * agreement + w_str * strength) * (1.0 - event_pen)
    conf = round(max(0.0, min(100.0, conf)), 2)

    # Expected move & band
    h_sessions = float(config.thresholds.market.get("horizon_sessions", {"1D": 1, "1W": 5, "2W": 10}).get(horizon, 1))
    use_atr_pct = atr_pct if (atr_pct is not None and atr_pct > 0) else 1.5
    sigma_h = use_atr_pct * math.sqrt(h_sessions)

    k_fac = float(config.thresholds.expected_move.get("k_factor", 0.5))
    major_pen = float(conf_cfg.get("major_event_penalty", 0.30))
    band_mult = float(config.thresholds.expected_move.get("major_event_band_multiplier", 1.3)) if event_pen >= major_pen else 1.0

    exp_move = k_fac * (score_val / 100.0) * sigma_h
    half_width = sigma_h * band_mult
    band_low = exp_move - half_width
    band_high = exp_move + half_width

    return (
        conf,
        round(agreement, 4),
        round(strength, 4),
        round(exp_move, 2),
        round(band_low, 2),
        round(band_high, 2),
    )


def map_verdict(score: int, confidence: float, config: IntelConfigBundle) -> Tuple[str, str]:
    v_cfg = config.thresholds.verdicts
    sb = int(v_cfg.get("strong_buy", 55))
    b = int(v_cfg.get("buy", 25))
    s = int(v_cfg.get("sell", -25))
    ss = int(v_cfg.get("strong_sell", -55))
    low_conf = float(v_cfg.get("low_confidence_threshold", 40))

    if score >= sb:
        base = "STRONG_BUY"
    elif score >= b:
        base = "BUY"
    elif score <= ss:
        base = "STRONG_SELL"
    elif score <= s:
        base = "SELL"
    else:
        base = "NEUTRAL"

    verdict = f"{base}_LOW_CONFIDENCE" if confidence < low_conf else base
    return verdict, base
