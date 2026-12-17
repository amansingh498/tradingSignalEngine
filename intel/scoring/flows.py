"""
Ownership & Flows (FL) Group Scoring (Spec Section 7.4):
  - Delivery % vs 20d avg * OI x Price quadrant sign:
      price + & OI + -> Long Build-up (+1)
      price - & OI + -> Short Build-up (-1)
      price + & OI - -> Short Covering (+0.6)
      price - & OI - -> Long Unwinding (-0.6)
  - Put-Call Ratio (PCR) signal
  - Aggregate FII/DII flow bias
"""
from __future__ import annotations

from typing import Optional

from intel.config_loader import IntelConfigBundle
from intel.models import FlowSnapshot


def _clamp100(x: float) -> float:
    return max(-100.0, min(100.0, x))


def oi_quadrant_sign(price_chg_pct: Optional[float], oi_chg_pct: Optional[float]) -> float:
    p = float(price_chg_pct or 0.0)
    o = float(oi_chg_pct or 0.0)
    if p >= 0 and o > 0:
        return 1.0   # Long build-up
    if p < 0 and o > 0:
        return -1.0  # Short build-up
    if p >= 0 and o < 0:
        return 0.6   # Short covering
    if p < 0 and o < 0:
        return -0.6  # Long unwinding
    return 0.0


def score_flows(
    snapshot: Optional[FlowSnapshot],
    config: IntelConfigBundle,
) -> Optional[float]:
    if snapshot is None:
        return None

    has_any = any(
        v is not None
        for v in (snapshot.delivery_pct, snapshot.oi_change_pct, snapshot.pcr, snapshot.fii_net_cr)
    )
    if not has_any:
        return None

    # 1. Delivery & OI quadrant
    deliv_ratio = 1.0
    if snapshot.delivery_pct is not None and snapshot.delivery_20d_avg and snapshot.delivery_20d_avg > 0:
        deliv_ratio = snapshot.delivery_pct / snapshot.delivery_20d_avg
    deliv_z_proxy = max(-2.5, min(2.5, (deliv_ratio - 1.0) * 3.0))

    if snapshot.oi_change_pct is not None and snapshot.price_change_pct is not None:
        q_sign = oi_quadrant_sign(snapshot.price_change_pct, snapshot.oi_change_pct)
        deliv_oi_score = _clamp100(q_sign * max(0.5, 1.0 + max(0.0, deliv_z_proxy)) * 45.0)
    else:
        p_sign = 1.0 if (snapshot.price_change_pct or 0.0) >= 0 else -1.0
        deliv_oi_score = _clamp100(p_sign * deliv_z_proxy * 30.0)

    # 2. PCR signal (balanced around 1.0)
    pcr_score = 0.0
    if snapshot.pcr is not None:
        pcr_score = _clamp100((snapshot.pcr - 1.0) * 80.0)

    # 3. Institutional FII/DII net flow (INR Cr)
    fii_dii_score = 0.0
    if snapshot.fii_net_cr is not None or snapshot.dii_net_cr is not None:
        net_inst = float(snapshot.fii_net_cr or 0.0) + 0.5 * float(snapshot.dii_net_cr or 0.0)
        fii_dii_score = _clamp100(net_inst / 40.0)

    sw = config.weights.flows.get(
        "sub_weights",
        {"delivery_oi_quadrant": 0.50, "pcr_signal": 0.25, "fii_dii_flow": 0.25},
    )
    total = (
        float(sw.get("delivery_oi_quadrant", 0.50)) * deliv_oi_score
        + float(sw.get("pcr_signal", 0.25)) * pcr_score
        + float(sw.get("fii_dii_flow", 0.25)) * fii_dii_score
    )
    return round(_clamp100(total), 4)
