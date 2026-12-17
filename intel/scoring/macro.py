"""
Macro & Global Transmission Scoring (MI and GL groups, Spec Section 7.3):
  z_v    = clamp((delta_v - mu_v) / sigma_v, -3, 3)
  impact = 25 * beta[s, v] * z_v * hm_v[h]
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Tuple

from intel.config_loader import IntelConfigBundle
from intel.models import Contribution, Horizon, MacroZScore


def score_macro_and_global(
    symbol: str,
    horizon: Horizon,
    macro_zscores: Dict[str, MacroZScore],
    config: IntelConfigBundle,
    as_of: datetime,
) -> Tuple[float, float, List[Contribution]]:
    """
    Returns (mi_raw_impact_sum, gl_raw_impact_sum, macro_contributions).
    """
    if not macro_zscores:
        return 0.0, 0.0, []

    mt_cfg = config.weights.macro_transmission
    scale = float(mt_cfg.get("impact_scale", 25.0))
    z_clamp = float(mt_cfg.get("z_clamp", 3.0))
    overnight_hm = mt_cfg.get("overnight_horizon_mult", {"1D": 1.0, "1W": 0.5, "2W": 0.2})
    default_hm = mt_cfg.get("default_horizon_mult", {"1D": 0.8, "1W": 1.0, "2W": 0.9})

    mi_sum = 0.0
    gl_sum = 0.0
    contribs: List[Contribution] = []

    for var, meta in config.sensitivities.variables.items():
        mz = macro_zscores.get(var)
        if mz is None:
            continue
        beta = config.get_beta(symbol, var)
        if abs(beta) < 1e-6:
            continue

        z_val = mz.z_1d if horizon == "1D" else mz.z_5d
        z_val = max(-z_clamp, min(z_clamp, float(z_val)))

        is_overnight = bool(meta.get("is_overnight", False))
        hm = float(overnight_hm.get(horizon, 1.0) if is_overnight else default_hm.get(horizon, 1.0))
        group = str(meta.get("group", "GL"))
        impact = scale * beta * z_val * hm

        if group == "MI":
            mi_sum += impact
        else:
            gl_sum += impact

        if abs(impact) >= 0.5:
            contribs.append(
                Contribution(
                    event_id=f"macro_{var}_{horizon}",
                    type="MACRO_TRANSMISSION",
                    group=group,  # type: ignore[arg-type]
                    impact=round(impact, 4),
                    raw=round(scale * z_val, 4),
                    rel=round(abs(beta), 4),
                    rlb=1.0,
                    dec=1.0,
                    hm=round(hm, 4),
                    rem=1.0,
                    published_at=mz.ts,
                    title=f"{meta.get('label', var)} (z={z_val:+.2f}, beta={beta:+.2f})",
                    note="Macro transmission",
                )
            )

    return mi_sum, gl_sum, contribs
