"""
Explainability & Scorecard Assembly Engine (Spec Section 7.7 & 10).
Produces deterministic multi-horizon Scorecards (1D, 1W, 2W) with top 15
ranked contributions and complete formula terms.
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd

from engine.confluence import ConfluenceEngine
from intel.config_loader import IntelConfigBundle
from intel.models import (
    CalendarEvent,
    Contribution,
    Event,
    FlowSnapshot,
    FundamentalsSnapshot,
    Horizon,
    MacroZScore,
    Scorecard,
    ScorecardFlags,
)
from intel.pipeline.fanout import EventFanoutEngine
from intel.scoring.aggregate import aggregate_groups
from intel.scoring.confidence import (
    compute_confidence_and_band,
    evaluate_calendar_risk,
    map_verdict,
)
from intel.scoring.groups import compute_all_group_scores
from intel.scoring.overrides import apply_hard_overrides
from intel.sessions import ensure_utc, format_ist


class ScorecardEngine:
    """Deterministic multi-horizon scoring & explanation engine."""

    MODEL_VERSION = "1.0.0"

    def __init__(
        self,
        config: IntelConfigBundle,
        confluence_engine: Optional[ConfluenceEngine] = None,
    ):
        self.config = config
        self.confluence_engine = confluence_engine or ConfluenceEngine()
        self.fanout = EventFanoutEngine(config)

    def evaluate_horizon(
        self,
        symbol: str,
        horizon: Horizon,
        as_of: datetime,
        events: List[Event],
        macro_zscores: Optional[Dict[str, MacroZScore]] = None,
        fundamentals: Optional[FundamentalsSnapshot] = None,
        flows: Optional[FlowSnapshot] = None,
        calendar_events: Optional[List[CalendarEvent]] = None,
        candles_1h: Optional[pd.DataFrame] = None,
        candles_1d: Optional[pd.DataFrame] = None,
        is_halted: bool = False,
        at_circuit: bool = False,
        in_fno_ban: bool = False,
    ) -> Scorecard:
        sym = symbol.strip().upper()
        as_of_utc = ensure_utc(as_of)
        comp = self.config.companies.get(sym)
        sector = comp.sector if comp else "Unknown"

        macro_map = macro_zscores or {}
        cal_list = calendar_events or []

        group_scores, all_contribs, atr_pct = compute_all_group_scores(
            symbol=sym,
            horizon=horizon,
            as_of=as_of_utc,
            events=events,
            macro_zscores=macro_map,
            fundamentals=fundamentals,
            flows=flows,
            candles_1h=candles_1h,
            candles_1d=candles_1d,
            config=self.config,
            fanout=self.fanout,
            confluence_engine=self.confluence_engine,
        )

        raw_score, eff_weights, coverage = aggregate_groups(
            group_scores=group_scores,
            horizon=horizon,
            config=self.config,
        )

        event_pen, event_risk_flag, expiry_flag, upcoming_14d = evaluate_calendar_risk(
            symbol=sym,
            sector=sector,
            horizon=horizon,
            as_of=as_of_utc,
            calendar_events=cal_list,
            config=self.config,
        )

        conf, agreement, strength, exp_move, band_low, band_high = compute_confidence_and_band(
            score_val=raw_score,
            group_scores=group_scores,
            effective_weights=eff_weights,
            coverage=coverage,
            horizon=horizon,
            atr_pct=atr_pct,
            event_pen=event_pen,
            config=self.config,
        )

        score_int = int(round(raw_score))
        score_int = max(-100, min(100, score_int))
        verdict, base_verdict = map_verdict(score_int, conf, self.config)

        flags = ScorecardFlags(
            event_risk=event_risk_flag,
            expiry_day=expiry_flag,
        )

        score_int, conf, verdict, base_verdict, flags = apply_hard_overrides(
            symbol=sym,
            as_of=as_of_utc,
            score=score_int,
            confidence=conf,
            verdict=verdict,
            base_verdict=base_verdict,
            events=events,
            macro_zscores=macro_map,
            flags=flags,
            config=self.config,
            is_halted=is_halted,
            at_circuit=at_circuit,
            in_fno_ban=in_fno_ban,
        )

        # Rank top 15 contributions deterministically by |impact|, then event_id
        ranked_contribs = sorted(
            all_contribs,
            key=lambda c: (-abs(c.impact), c.event_id),
        )[:15]

        return Scorecard(
            symbol=sym,
            as_of=as_of_utc,
            as_of_ist=format_ist(as_of_utc),
            model_version=self.MODEL_VERSION,
            config_hash=self.config.config_hash,
            horizon=horizon,
            score=score_int,
            verdict=verdict,
            base_verdict=base_verdict,
            confidence=conf,
            exp_move_pct=exp_move,
            band_low_pct=band_low,
            band_high_pct=band_high,
            group_scores=group_scores,
            group_weights_effective=eff_weights,
            coverage=coverage,
            agreement=agreement,
            strength=strength,
            event_pen=event_pen,
            contributions=ranked_contribs,
            flags=flags,
            upcoming=upcoming_14d,
            disclaimer=self.config.thresholds.disclaimer,
        )

    def evaluate_all_horizons(
        self,
        symbol: str,
        as_of: datetime,
        events: List[Event],
        macro_zscores: Optional[Dict[str, MacroZScore]] = None,
        fundamentals: Optional[FundamentalsSnapshot] = None,
        flows: Optional[FlowSnapshot] = None,
        calendar_events: Optional[List[CalendarEvent]] = None,
        candles_1h: Optional[pd.DataFrame] = None,
        candles_1d: Optional[pd.DataFrame] = None,
        horizons: Optional[List[Horizon]] = None,
    ) -> Dict[str, Scorecard]:
        target_horizons: List[Horizon] = horizons or ["1D", "1W", "2W"]
        out: Dict[str, Scorecard] = {}
        for h in target_horizons:
            out[h] = self.evaluate_horizon(
                symbol=symbol,
                horizon=h,
                as_of=as_of,
                events=events,
                macro_zscores=macro_zscores,
                fundamentals=fundamentals,
                flows=flows,
                calendar_events=calendar_events,
                candles_1h=candles_1h,
                candles_1d=candles_1d,
            )
        return out
