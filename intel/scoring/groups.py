"""
Factor Group Scoring (Spec Section 7.2 & 7.4).
Applies tanh saturation G_g,h = 100 * tanh(sum(impact in g) / K_g) to event-driven groups,
and integrates FU, FL, SE, and TE (from engine/confluence.py).
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import pandas as pd

from engine.confluence import ConfluenceEngine
from engine.indicators import compute_all_indicators
from intel.config_loader import IntelConfigBundle
from intel.models import (
    Contribution,
    Event,
    FlowSnapshot,
    FundamentalsSnapshot,
    Horizon,
    MacroZScore,
)
from intel.pipeline.fanout import EventFanoutEngine
from intel.scoring.events import score_events_by_group
from intel.scoring.flows import score_flows
from intel.scoring.fundamentals import score_fundamentals
from intel.scoring.macro import score_macro_and_global
from intel.scoring.sentiment import score_sentiment


def saturate(raw_sum: float, k: float) -> float:
    if k <= 0:
        return max(-100.0, min(100.0, raw_sum))
    return round(100.0 * math.tanh(raw_sum / k), 4)


def compute_technical_group(
    symbol: str,
    horizon: Horizon,
    candles_1h: Optional[pd.DataFrame],
    candles_1d: Optional[pd.DataFrame],
    confluence_engine: ConfluenceEngine,
) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    """
    Computes TE score directly via engine/confluence.py (1h for 1D, 1d for 1W/2W).
    Returns: (te_score, atr_pct_in_percent, realised_move_pct, rel_volume)
    """
    df = candles_1h if (horizon == "1D" and candles_1h is not None and len(candles_1h) >= 30) else candles_1d
    if df is None or len(df) < 30:
        df = candles_1h if (candles_1h is not None and len(candles_1h) >= 30) else None
    if df is None or len(df) < 30:
        return None, None, None, None

    df_ind = df if "ema_9" in df.columns else compute_all_indicators(df)
    tf = "1h" if (horizon == "1D" and df is candles_1h) else "1d"
    sig = confluence_engine.evaluate(df_ind, symbol=symbol, timeframe=tf)
    if sig is None:
        return None, None, None, None

    last = df_ind.iloc[-1]
    prev = df_ind.iloc[-2]
    close = float(last["close"])
    prev_close = float(prev["close"])
    atr = float(last.get("atr_14", close * 0.015))
    atr_pct = (atr / close * 100.0) if close > 0 else 1.5
    realised_move_pct = ((close - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
    rel_volume = float(last.get("rel_volume", 1.0))

    return float(sig.score), atr_pct, realised_move_pct, rel_volume


def compute_all_group_scores(
    symbol: str,
    horizon: Horizon,
    as_of: datetime,
    events: List[Event],
    macro_zscores: Dict[str, MacroZScore],
    fundamentals: Optional[FundamentalsSnapshot],
    flows: Optional[FlowSnapshot],
    candles_1h: Optional[pd.DataFrame],
    candles_1d: Optional[pd.DataFrame],
    config: IntelConfigBundle,
    fanout: EventFanoutEngine,
    confluence_engine: ConfluenceEngine,
) -> Tuple[Dict[str, Optional[float]], List[Contribution], Optional[float]]:
    """
    Computes all 8 factor groups (CE, FU, FL, SP, MI, GL, SE, TE) and all contributions.
    Returns (group_scores, all_contributions, atr_pct_in_percent).
    """
    te_score, atr_pct, realised_move_pct, rel_volume = compute_technical_group(
        symbol=symbol,
        horizon=horizon,
        candles_1h=candles_1h,
        candles_1d=candles_1d,
        confluence_engine=confluence_engine,
    )

    # Event-based impacts per group
    ev_raw_sums, ev_contribs = score_events_by_group(
        events=events,
        symbol=symbol,
        horizon=horizon,
        as_of=as_of,
        config=config,
        fanout=fanout,
        realised_move_pct=realised_move_pct,
        atr_pct=atr_pct,
        rel_volume=rel_volume,
    )

    # Macro & global transmission
    mi_macro_sum, gl_macro_sum, macro_contribs = score_macro_and_global(
        symbol=symbol,
        horizon=horizon,
        macro_zscores=macro_zscores,
        config=config,
        as_of=as_of,
    )

    k_map = config.weights.group_saturation_k
    group_scores: Dict[str, Optional[float]] = {
        "CE": None,
        "FU": None,
        "FL": None,
        "SP": None,
        "MI": None,
        "GL": None,
        "SE": None,
        "TE": te_score,
    }

    if "CE" in ev_raw_sums:
        group_scores["CE"] = saturate(ev_raw_sums["CE"], float(k_map.get("CE", 60.0)))

    if "SP" in ev_raw_sums:
        group_scores["SP"] = saturate(ev_raw_sums["SP"], float(k_map.get("SP", 60.0)))

    mi_total = ev_raw_sums.get("MI", 0.0) + mi_macro_sum
    if "MI" in ev_raw_sums or any(c.group == "MI" for c in macro_contribs):
        group_scores["MI"] = saturate(mi_total, float(k_map.get("MI", 60.0)))

    gl_total = ev_raw_sums.get("GL", 0.0) + gl_macro_sum
    if "GL" in ev_raw_sums or any(c.group == "GL" for c in macro_contribs):
        group_scores["GL"] = saturate(gl_total, float(k_map.get("GL", 60.0)))

    # Fundamentals (FU)
    fu_score = score_fundamentals(fundamentals, horizon, config)
    group_scores["FU"] = fu_score

    # Flows (FL): snapshot signals + FL events (bulk/block, insider, pledge)
    fl_snap_score = score_flows(flows, config)
    fl_ev_sum = ev_raw_sums.get("FL")
    if fl_snap_score is not None and fl_ev_sum is not None:
        fl_ev_sat = saturate(fl_ev_sum, float(k_map.get("FL", 60.0)))
        group_scores["FL"] = round(max(-100.0, min(100.0, 0.55 * fl_snap_score + 0.45 * fl_ev_sat)), 4)
    elif fl_snap_score is not None:
        group_scores["FL"] = fl_snap_score
    elif fl_ev_sum is not None:
        group_scores["FL"] = saturate(fl_ev_sum, float(k_map.get("FL", 60.0)))

    # Sentiment (SE): clamped [-50, 50]
    se_ev_sum = ev_raw_sums.get("SE", 0.0)
    se_score = score_sentiment(symbol, events, as_of, config, se_event_impact_sum=se_ev_sum)
    group_scores["SE"] = se_score

    all_contribs = ev_contribs + macro_contribs
    return group_scores, all_contribs, atr_pct
