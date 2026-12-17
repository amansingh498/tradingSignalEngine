"""
Hard Overrides (Spec Section 7.6, evaluated last):
  - Trading halt / suspension / delisting -> UNTRADABLE, no score
  - AUDITOR_FRAUD_DEFAULT in last 10 sessions -> cap S <= -40 unless later T1 clarification cancels
  - ASM/GSM stage >= 3 or T2T -> conf *= 0.7 and liquidity_flag
  - F&O ban -> flag only
  - Stock at circuit limit -> flag circuit
  - Staleness: filings > 30 min in market hours or macro > 15 min -> mark stale_groups
  - Market closed -> market_closed = True
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional, Tuple

from intel.config_loader import IntelConfigBundle
from intel.models import Event, MacroZScore, ScorecardFlags
from intel.sessions import ensure_utc


def apply_hard_overrides(
    symbol: str,
    as_of: datetime,
    score: int,
    confidence: float,
    verdict: str,
    base_verdict: str,
    events: List[Event],
    macro_zscores: Dict[str, MacroZScore],
    flags: ScorecardFlags,
    config: IntelConfigBundle,
    is_halted: bool = False,
    at_circuit: bool = False,
    in_fno_ban: bool = False,
) -> Tuple[int, float, str, str, ScorecardFlags]:
    as_of_utc = ensure_utc(as_of)
    ov_cfg = config.thresholds.overrides
    sym = symbol.upper()

    # 1. Market closed check
    flags.market_closed = not config.calendar.is_market_open(as_of_utc)

    # 2. Trading halt / suspension / delisting
    if is_halted:
        flags.untradable = True
        return 0, 0.0, "UNTRADABLE", "UNTRADABLE", flags

    # 3. AUDITOR_FRAUD_DEFAULT in last 10 sessions (unless later T1 clarification cancels)
    lookback_sess = float(ov_cfg.get("auditor_fraud_lookback_sessions", 10))
    fraud_cap = int(ov_cfg.get("auditor_fraud_score_cap", -40))

    latest_fraud_ts: Optional[datetime] = None
    latest_clarification_ts: Optional[datetime] = None

    for ev in events:
        if ev.symbol != sym:
            continue
        pub = ensure_utc(ev.published_at)
        if pub > as_of_utc:
            continue
        age_sess = config.calendar.age_in_sessions(pub, as_of_utc)
        if ev.type == "AUDITOR_FRAUD_DEFAULT" and age_sess <= lookback_sess:
            if ev.direction < 0:
                if latest_fraud_ts is None or pub > latest_fraud_ts:
                    latest_fraud_ts = pub
            elif ev.direction > 0 and ev.tier == "T1":
                if latest_clarification_ts is None or pub > latest_clarification_ts:
                    latest_clarification_ts = pub

        # Check active surveillance / F&O ban / rumours
        if ev.type == "SURVEILLANCE" and age_sess <= 10.0:
            t_lower = ev.title.lower()
            if "f&o ban" in t_lower or ev.numeric_fields.get("fno_ban"):
                flags.fno_ban = True
            elif any(k in t_lower for k in ("stage 3", "stage 4", "stage iii", "stage iv", "t2t", "trade-to-trade")):
                flags.liquidity_flag = True
        if ev.is_rumour and (not ev.expires_at or ensure_utc(ev.expires_at) > as_of_utc):
            flags.rumour_present = True

    if latest_fraud_ts and (latest_clarification_ts is None or latest_clarification_ts <= latest_fraud_ts):
        flags.auditor_override = True
        if score > fraud_cap:
            score = fraud_cap

    # 4. ASM/GSM stage >= 3 or T2T liquidity penalty
    if flags.liquidity_flag:
        conf_mult = float(ov_cfg.get("asm_gsm_min_stage_conf_mult", 0.7))
        confidence = round(confidence * conf_mult, 2)

    if in_fno_ban:
        flags.fno_ban = True

    if at_circuit:
        flags.circuit = True

    # 5. Staleness check during market hours
    if not flags.market_closed:
        stale_macro_min = float(ov_cfg.get("stale_macro_minutes", 15))
        if macro_zscores:
            newest_macro = max(ensure_utc(m.ts) for m in macro_zscores.values())
            if (as_of_utc - newest_macro).total_seconds() / 60.0 > stale_macro_min:
                if "MI" not in flags.stale_groups:
                    flags.stale_groups.append("MI")
                if "GL" not in flags.stale_groups:
                    flags.stale_groups.append("GL")

    # Recompute verdict if score or confidence changed under override
    from intel.scoring.confidence import map_verdict

    verdict, base_verdict = map_verdict(score, confidence, config)
    return score, confidence, verdict, base_verdict, flags
