"""
Chronological Zero-Look-Ahead Replay Engine (Spec Section 13).
Evaluates scorecards at historical session closes using only events published
at or before evaluation time, and records 1D (1 session), 1W (5 sessions),
and 2W (10 sessions) raw & Nifty-excess forward returns.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

import pandas as pd

from engine.indicators import compute_all_indicators
from intel.config_loader import IntelConfigBundle
from intel.models import (
    CalendarEvent,
    Event,
    FlowSnapshot,
    FundamentalsSnapshot,
    Horizon,
    MacroZScore,
    Scorecard,
)
from intel.scoring.explain import ScorecardEngine
from intel.sessions import SESSION_CLOSE_TIME, IST, ensure_utc


HORIZON_SESSIONS: Dict[Horizon, int] = {"1D": 1, "1W": 5, "2W": 10}


@dataclass
class ReplayObservation:
    symbol: str
    horizon: Horizon
    as_of: datetime
    score: int
    confidence: float
    sigma_pct: float
    forward_return_pct: float
    excess_return_pct: float
    group_scores: Dict[str, Optional[float]] = field(default_factory=dict)
    event_types: List[str] = field(default_factory=list)


class ReplayEngine:
    def __init__(self, config: IntelConfigBundle, scorecard_engine: Optional[ScorecardEngine] = None):
        self.config = config
        self.engine = scorecard_engine or ScorecardEngine(config)

    @staticmethod
    def _bar_close_utc(ts_ms: int) -> datetime:
        dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).astimezone(IST)
        close_ist = datetime.combine(dt.date(), SESSION_CLOSE_TIME, tzinfo=IST)
        return close_ist.astimezone(timezone.utc)

    def replay_symbol(
        self,
        symbol: str,
        daily_df: pd.DataFrame,
        events: List[Event],
        benchmark_df: Optional[pd.DataFrame] = None,
        macro_series_by_date: Optional[Dict[str, Dict[str, MacroZScore]]] = None,
        fundamentals: Optional[FundamentalsSnapshot] = None,
        flows_by_date: Optional[Dict[str, FlowSnapshot]] = None,
        calendar_events: Optional[List[CalendarEvent]] = None,
        horizons: Optional[List[Horizon]] = None,
        warmup: int = 35,
        step: int = 1,
    ) -> List[ReplayObservation]:
        """
        Replays daily candles chronologically with strict no-look-ahead filtering.
        """
        if daily_df is None or len(daily_df) < warmup + 12:
            return []

        df_ind = daily_df if "ema_9" in daily_df.columns else compute_all_indicators(daily_df)
        target_horizons: List[Horizon] = horizons or ["1D", "1W", "2W"]
        max_h = max(HORIZON_SESSIONS[h] for h in target_horizons)

        # Align benchmark closes by date string for excess return computation
        bench_close_by_date: Dict[str, float] = {}
        if benchmark_df is not None and len(benchmark_df) > 0:
            for _, row in benchmark_df.iterrows():
                d_str = self._bar_close_utc(int(row["timestamp"])).astimezone(IST).date().isoformat()
                bench_close_by_date[d_str] = float(row["close"])

        observations: List[ReplayObservation] = []

        for i in range(warmup, len(df_ind) - max_h, max(1, step)):
            sub_df = df_ind.iloc[: i + 1]
            curr_row = df_ind.iloc[i]
            eval_ts = self._bar_close_utc(int(curr_row["timestamp"]))
            eval_date_str = eval_ts.astimezone(IST).date().isoformat()
            curr_close = float(curr_row["close"])
            atr = float(curr_row.get("atr_14", curr_close * 0.015))
            atr_pct = (atr / curr_close * 100.0) if curr_close > 0 else 1.5

            # Strict no look-ahead filter
            past_events = [ev for ev in events if ensure_utc(ev.published_at) <= eval_ts]
            macro_map = macro_series_by_date.get(eval_date_str, {}) if macro_series_by_date else {}
            flow_snap = flows_by_date.get(eval_date_str) if flows_by_date else None

            for h in target_horizons:
                fwd_idx = i + HORIZON_SESSIONS[h]
                fwd_row = df_ind.iloc[fwd_idx]
                fwd_close = float(fwd_row["close"])
                raw_ret = ((fwd_close - curr_close) / curr_close * 100.0) if curr_close > 0 else 0.0

                fwd_date_str = self._bar_close_utc(int(fwd_row["timestamp"])).astimezone(IST).date().isoformat()
                if eval_date_str in bench_close_by_date and fwd_date_str in bench_close_by_date:
                    b0 = bench_close_by_date[eval_date_str]
                    b1 = bench_close_by_date[fwd_date_str]
                    bench_ret = ((b1 - b0) / b0 * 100.0) if b0 > 0 else 0.0
                else:
                    bench_ret = 0.0

                card: Scorecard = self.engine.evaluate_horizon(
                    symbol=symbol,
                    horizon=h,
                    as_of=eval_ts,
                    events=past_events,
                    macro_zscores=macro_map,
                    fundamentals=fundamentals,
                    flows=flow_snap,
                    calendar_events=calendar_events,
                    candles_1d=sub_df,
                )

                sigma_h = atr_pct * (HORIZON_SESSIONS[h] ** 0.5)
                ev_types = list({c.type for c in card.contributions if c.group != "MI" and c.group != "GL"})
                observations.append(
                    ReplayObservation(
                        symbol=symbol.upper(),
                        horizon=h,
                        as_of=eval_ts,
                        score=card.score,
                        confidence=card.confidence,
                        sigma_pct=round(sigma_h, 4),
                        forward_return_pct=round(raw_ret, 4),
                        excess_return_pct=round(raw_ret - bench_ret, 4),
                        group_scores=card.group_scores,
                        event_types=ev_types,
                    )
                )

        return observations
