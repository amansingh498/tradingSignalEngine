"""
Walk-Forward Calibration Tuner (Spec Section 13):
  - Splits observations chronologically into train / test (e.g. 70% train / 30% OOS test)
  - Perturbs weights.yaml within +/-30% of seed
  - Accepts an update ONLY if out-of-sample Spearman IC improves
  - Produces a new config version hash when accepted
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from intel.backtest.metrics import spearman_ic
from intel.backtest.replay import ReplayObservation
from intel.config_loader import IntelConfigBundle
from intel.models import Horizon


def _score_with_weights(obs: ReplayObservation, weights: Dict[str, float]) -> float:
    active = {
        g: float(obs.group_scores[g])
        for g, w in weights.items()
        if obs.group_scores.get(g) is not None and w > 0
    }
    w_sum = sum(weights[g] for g in active)
    if w_sum <= 0:
        return 0.0
    return sum((weights[g] / w_sum) * v for g, v in active.items())


def _normalize_weights(w: Dict[str, float]) -> Dict[str, float]:
    tot = sum(w.values()) or 1.0
    return {k: round(v / tot, 6) for k, v in w.items()}


def walk_forward_tune_horizon(
    observations: List[ReplayObservation],
    horizon: Horizon,
    config: IntelConfigBundle,
    train_ratio: float = 0.7,
    apply_if_improved: bool = False,
) -> Dict[str, Any]:
    sub = sorted([o for o in observations if o.horizon == horizon], key=lambda o: o.as_of)
    if len(sub) < 20:
        return {
            "horizon": horizon,
            "accepted": False,
            "reason": "Insufficient observations (need >= 20)",
            "baseline_oos_ic": 0.0,
            "tuned_oos_ic": 0.0,
        }

    split_idx = int(len(sub) * train_ratio)
    train_obs = sub[:split_idx]
    test_obs = sub[split_idx:]

    seed_w = dict(config.weights.horizon_weights.get(horizon, {}))
    base_train_ic = spearman_ic(
        [_score_with_weights(o, seed_w) for o in train_obs],
        [o.excess_return_pct for o in train_obs],
    )
    base_oos_ic = spearman_ic(
        [_score_with_weights(o, seed_w) for o in test_obs],
        [o.excess_return_pct for o in test_obs],
    )

    best_w = dict(seed_w)
    best_train_ic = base_train_ic

    # Coordinate search within +/-30% of seed weights
    for grp, base_val in seed_w.items():
        if base_val <= 0:
            continue
        for mult in (0.7, 0.85, 1.15, 1.3):
            cand = dict(best_w)
            cand[grp] = max(0.01, base_val * mult)
            cand = _normalize_weights(cand)
            ic_train = spearman_ic(
                [_score_with_weights(o, cand) for o in train_obs],
                [o.excess_return_pct for o in train_obs],
            )
            if ic_train > best_train_ic + 1e-4:
                best_train_ic = ic_train
                best_w = cand

    tuned_oos_ic = spearman_ic(
        [_score_with_weights(o, best_w) for o in test_obs],
        [o.excess_return_pct for o in test_obs],
    )

    accepted = tuned_oos_ic > base_oos_ic + 1e-4
    new_hash = config.config_hash
    if accepted and apply_if_improved:
        new_hash = config.update_weights(horizon_weights={horizon: best_w}, persist=False)

    return {
        "horizon": horizon,
        "accepted": accepted,
        "baseline_train_ic": base_train_ic,
        "tuned_train_ic": best_train_ic,
        "baseline_oos_ic": base_oos_ic,
        "tuned_oos_ic": tuned_oos_ic,
        "seed_weights": seed_w,
        "candidate_weights": best_w,
        "config_hash": new_hash,
    }
