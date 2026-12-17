"""
Group Weight Aggregation & Missing-Group Renormalization (Spec Section 7.2).
S_h = sum_g(w_g,h * G_g,h), dropping missing groups and renormalizing remaining weights.
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

from intel.config_loader import IntelConfigBundle
from intel.models import Horizon


def aggregate_groups(
    group_scores: Dict[str, Optional[float]],
    horizon: Horizon,
    config: IntelConfigBundle,
) -> Tuple[float, Dict[str, float], float]:
    """
    Returns: (composite_score_float, effective_weights, coverage)
    """
    base_weights = config.weights.horizon_weights.get(horizon, {})
    total_all = sum(base_weights.values()) or 1.0

    active_weights: Dict[str, float] = {}
    for grp, w in base_weights.items():
        if group_scores.get(grp) is not None and w > 0:
            active_weights[grp] = float(w)

    active_sum = sum(active_weights.values())
    if active_sum <= 0:
        return 0.0, {}, 0.0

    coverage = active_sum / total_all
    effective_weights = {grp: round(w / active_sum, 6) for grp, w in active_weights.items()}

    composite = sum(effective_weights[grp] * float(group_scores[grp]) for grp in effective_weights)
    composite = max(-100.0, min(100.0, composite))
    return composite, effective_weights, round(coverage, 4)
