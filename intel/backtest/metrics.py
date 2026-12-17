"""
Calibration & Backtest Evaluation Metrics (Spec Section 13):
  - Spearman IC per horizon
  - Score bucket table (<= -55, -55..-25, -25..25, 25..55, >= 55) + monotonicity
  - Confidence calibration (confidence vs realised |return| / sigma)
  - Group ablation (drop one group at a time, measure IC impact)
  - Realised reaction per event type
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from intel.backtest.replay import ReplayObservation
from intel.config_loader import IntelConfigBundle
from intel.models import Horizon


SCORE_BUCKETS = [
    ("<= -55", -101, -55),
    ("-55..-25", -54, -25),
    ("-25..25", -24, 24),
    ("25..55", 25, 54),
    (">= 55", 55, 101),
]


def spearman_ic(x: List[float], y: List[float]) -> float:
    if len(x) < 3 or len(y) < 3 or len(x) != len(y):
        return 0.0
    sx = pd.Series(x, dtype=float)
    sy = pd.Series(y, dtype=float)
    if sx.nunique() < 2 or sy.nunique() < 2:
        return 0.0
    corr = sx.rank().corr(sy.rank(), method="pearson")
    return 0.0 if pd.isna(corr) else round(float(corr), 4)


def compute_bucket_table(obs: List[ReplayObservation]) -> Dict[str, Any]:
    rows = []
    bucket_means: List[Optional[float]] = []

    for label, lo, hi in SCORE_BUCKETS:
        sub = [o for o in obs if lo <= o.score <= hi]
        n = len(sub)
        if n == 0:
            rows.append(
                {
                    "bucket": label,
                    "count": 0,
                    "mean_return_pct": 0.0,
                    "mean_excess_pct": 0.0,
                    "hit_rate_pct": 0.0,
                }
            )
            bucket_means.append(None)
            continue

        mean_ret = float(np.mean([o.forward_return_pct for o in sub]))
        mean_exc = float(np.mean([o.excess_return_pct for o in sub]))
        if hi <= -25:
            hits = sum(1 for o in sub if o.forward_return_pct < 0)
        elif lo >= 25:
            hits = sum(1 for o in sub if o.forward_return_pct > 0)
        else:
            hits = sum(1 for o in sub if abs(o.forward_return_pct) < 2.0)

        rows.append(
            {
                "bucket": label,
                "count": n,
                "mean_return_pct": round(mean_ret, 3),
                "mean_excess_pct": round(mean_exc, 3),
                "hit_rate_pct": round((hits / n) * 100.0, 2),
            }
        )
        bucket_means.append(mean_ret)

    populated = [m for m in bucket_means if m is not None]
    monotonic = all(populated[i] <= populated[i + 1] for i in range(len(populated) - 1)) if len(populated) >= 2 else False
    return {"buckets": rows, "monotonic": monotonic}


def compute_ablation(
    obs: List[ReplayObservation],
    horizon: Horizon,
    config: IntelConfigBundle,
) -> Dict[str, float]:
    base_weights = config.weights.horizon_weights.get(horizon, {})
    base_ic = spearman_ic([float(o.score) for o in obs], [o.excess_return_pct for o in obs])
    ablation: Dict[str, float] = {}

    for drop_grp in base_weights.keys():
        ablated_scores: List[float] = []
        for o in obs:
            active = {
                g: float(o.group_scores[g])
                for g, w in base_weights.items()
                if g != drop_grp and o.group_scores.get(g) is not None and w > 0
            }
            w_sum = sum(base_weights[g] for g in active)
            if w_sum <= 0:
                ablated_scores.append(0.0)
            else:
                s = sum((base_weights[g] / w_sum) * val for g, val in active.items())
                ablated_scores.append(s)
        ic_without = spearman_ic(ablated_scores, [o.excess_return_pct for o in obs])
        ablation[drop_grp] = round(base_ic - ic_without, 4)

    return ablation


def compute_event_type_reactions(obs: List[ReplayObservation]) -> Dict[str, Dict[str, Any]]:
    by_type: Dict[str, List[float]] = {}
    for o in obs:
        for t in o.event_types:
            by_type.setdefault(t, []).append(o.excess_return_pct)

    out: Dict[str, Dict[str, Any]] = {}
    for t, rets in by_type.items():
        out[t] = {
            "count": len(rets),
            "mean_excess_return_pct": round(float(np.mean(rets)), 3),
        }
    return out


def build_calibration_report(
    observations: List[ReplayObservation],
    config: IntelConfigBundle,
) -> Dict[str, Any]:
    by_horizon: Dict[str, Any] = {}
    for h in ("1D", "1W", "2W"):
        sub = [o for o in observations if o.horizon == h]
        if not sub:
            by_horizon[h] = {
                "count": 0,
                "spearman_ic_raw": 0.0,
                "spearman_ic_excess": 0.0,
                "confidence_norm_vol_corr": 0.0,
                "buckets": [],
                "monotonic": False,
                "ablation_ic_drop": {},
                "event_type_reactions": {},
            }
            continue

        scores = [float(o.score) for o in sub]
        raw_rets = [o.forward_return_pct for o in sub]
        exc_rets = [o.excess_return_pct for o in sub]
        confs = [o.confidence for o in sub]
        norm_mag = [abs(o.forward_return_pct) / max(0.25, o.sigma_pct) for o in sub]

        b_info = compute_bucket_table(sub)
        by_horizon[h] = {
            "count": len(sub),
            "spearman_ic_raw": spearman_ic(scores, raw_rets),
            "spearman_ic_excess": spearman_ic(scores, exc_rets),
            "confidence_norm_vol_corr": spearman_ic(confs, norm_mag),
            "buckets": b_info["buckets"],
            "monotonic": b_info["monotonic"],
            "ablation_ic_drop": compute_ablation(sub, h, config),  # type: ignore[arg-type]
            "event_type_reactions": compute_event_type_reactions(sub),
        }

    return {
        "config_hash": config.config_hash,
        "total_observations": len(observations),
        "horizons": by_horizon,
    }
