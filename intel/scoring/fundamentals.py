"""
Fundamentals (FU) Group Scoring (Spec Section 7.4):
Sub-factors mapped to [-100, 100] with fixed weights:
  earnings_momentum 0.35, margin_trend 0.15, balance_sheet 0.15,
  cash_flow 0.10, valuation 0.15, estimate_revisions 0.10
Horizon scaling: 1D=0.30, 1W=0.60, 2W=1.00
"""
from __future__ import annotations

from typing import Dict, Optional

from intel.config_loader import IntelConfigBundle
from intel.models import FundamentalsSnapshot, Horizon


def _clamp100(x: float) -> float:
    return max(-100.0, min(100.0, x))


def score_fundamentals(
    snapshot: Optional[FundamentalsSnapshot],
    horizon: Horizon,
    config: IntelConfigBundle,
) -> Optional[float]:
    if snapshot is None or not snapshot.metrics:
        return None

    m = snapshot.metrics
    # Map fundamental ratios/percentiles into [-100, 100]
    pat_yoy = float(m.get("pat_yoy_pct", 0.0))
    ebitda_yoy = float(m.get("ebitda_yoy_pct", pat_yoy))
    earnings_mom = _clamp100((0.5 * pat_yoy + 0.5 * ebitda_yoy) * 2.5)

    margin_chg_bps = float(m.get("opm_change_bps", 0.0))
    margin_trend = _clamp100(margin_chg_bps / 3.0)

    roe = float(m.get("roe_pct", 15.0))
    de = float(m.get("debt_equity", 0.5))
    balance_sheet = _clamp100((roe - 12.0) * 3.0 - max(0.0, de - 0.8) * 35.0)

    ocf_pat = float(m.get("ocf_to_pat", 0.9))
    cash_flow = _clamp100((ocf_pat - 0.75) * 100.0)

    # Valuation percentile: lower PE percentile (cheaper vs 5y own & sector) -> positive score
    val_pctile = float(m.get("pe_5y_percentile", 50.0))
    valuation = _clamp100((50.0 - val_pctile) * 1.6)

    est_rev = float(m.get("eps_revision_pct", 0.0))
    estimate_revisions = _clamp100(est_rev * 5.0)

    fu_cfg = config.weights.fundamentals
    sw = fu_cfg.get(
        "sub_weights",
        {
            "earnings_momentum": 0.35,
            "margin_trend": 0.15,
            "balance_sheet": 0.15,
            "cash_flow": 0.10,
            "valuation": 0.15,
            "estimate_revisions": 0.10,
        },
    )
    h_scale = float(fu_cfg.get("horizon_scale", {"1D": 0.30, "1W": 0.60, "2W": 1.00}).get(horizon, 1.0))

    raw_score = (
        float(sw.get("earnings_momentum", 0.35)) * earnings_mom
        + float(sw.get("margin_trend", 0.15)) * margin_trend
        + float(sw.get("balance_sheet", 0.15)) * balance_sheet
        + float(sw.get("cash_flow", 0.10)) * cash_flow
        + float(sw.get("valuation", 0.15)) * valuation
        + float(sw.get("estimate_revisions", 0.10)) * estimate_revisions
    )
    return round(_clamp100(raw_score * h_scale), 4)
