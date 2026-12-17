"""
Indian Financial Number & Metric Extractor.
Parses INR crore/lakh/mn/bn, USD mn/bn, percentages, basis points,
PAT/EBITDA surprises, YoY changes, and order/claim values.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List


_RE_CRORE = re.compile(
    r"(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(?:crore|crores|cr\.?)\b",
    re.IGNORECASE,
)
_RE_LAKH = re.compile(
    r"(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(?:lakh|lakhs|lac|lacs)\b",
    re.IGNORECASE,
)
_RE_USD_MN_BN = re.compile(
    r"(?:\$|usd)\s*([\d,]+(?:\.\d+)?)\s*(million|mn|billion|bn|m|b)\b",
    re.IGNORECASE,
)
_RE_PCT = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%")
_RE_BPS = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(?:bps|basis points?)\b", re.IGNORECASE)

_RE_PAT_SURPRISE = re.compile(
    r"(?:pat|net profit)\s+(?:beats?|above|exceeded|missed?|below)\s+(?:estimates?|consensus|street)?\s*(?:by)?\s*([+-]?\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
_RE_EBITDA_SURPRISE = re.compile(
    r"ebitda\s+(?:beats?|above|exceeded|missed?|below)\s+(?:estimates?|consensus|street)?\s*(?:by)?\s*([+-]?\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
_RE_PAT_YOY = re.compile(
    r"(?:pat|net profit)\s+(?:up|rose|jumped|surged|grew|climbed|down|fell|slumped|declined|dropped)\s+(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
_RE_EBITDA_YOY = re.compile(
    r"ebitda\s+(?:up|rose|jumped|surged|grew|climbed|down|fell|slumped|declined|dropped)\s+(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
_RE_PLEDGE_PCT = re.compile(
    r"pledg(?:e|ed)\s+(?:shares?|stake)?\s*(?:by|to|at|of)?\s*(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)


def _to_float(raw: str) -> float:
    return float(raw.replace(",", "").strip())


def extract_financial_numbers(text: str, usdinr_rate: float = 84.5) -> Dict[str, Any]:
    if not text:
        return {}

    amounts_cr: List[float] = []
    for m in _RE_CRORE.finditer(text):
        try:
            amounts_cr.append(_to_float(m.group(1)))
        except ValueError:
            pass
    for m in _RE_LAKH.finditer(text):
        try:
            amounts_cr.append(_to_float(m.group(1)) / 100.0)
        except ValueError:
            pass
    for m in _RE_USD_MN_BN.finditer(text):
        try:
            val = _to_float(m.group(1))
            unit = m.group(2).lower()
            usd_mn = val * 1000.0 if unit in ("billion", "bn", "b") else val
            amounts_cr.append((usd_mn * usdinr_rate) / 10.0)  # 1 USD mn = ~8.45 Cr
        except ValueError:
            pass

    percentages: List[float] = []
    for m in _RE_PCT.finditer(text):
        try:
            percentages.append(float(m.group(1)))
        except ValueError:
            pass

    bps_vals: List[float] = []
    for m in _RE_BPS.finditer(text):
        try:
            bps_vals.append(float(m.group(1)))
        except ValueError:
            pass

    fields: Dict[str, Any] = {}
    if amounts_cr:
        fields["amounts_cr"] = [round(x, 2) for x in amounts_cr]
        fields["primary_amount_cr"] = round(max(amounts_cr), 2)
    if percentages:
        fields["percentages"] = percentages
    if bps_vals:
        fields["bps"] = bps_vals

    # Specific earnings surprise / growth patterns
    pat_s = _RE_PAT_SURPRISE.search(text)
    if pat_s:
        val = float(pat_s.group(1))
        if any(w in pat_s.group(0).lower() for w in ("miss", "below")):
            val = -abs(val)
        fields["pat_surprise_pct"] = val

    ebitda_s = _RE_EBITDA_SURPRISE.search(text)
    if ebitda_s:
        val = float(ebitda_s.group(1))
        if any(w in ebitda_s.group(0).lower() for w in ("miss", "below")):
            val = -abs(val)
        fields["ebitda_surprise_pct"] = val

    pat_y = _RE_PAT_YOY.search(text)
    if pat_y:
        val = float(pat_y.group(1))
        if any(w in pat_y.group(0).lower() for w in ("down", "fell", "slumped", "declined", "dropped")):
            val = -abs(val)
        fields["pat_yoy_pct"] = val

    ebitda_y = _RE_EBITDA_YOY.search(text)
    if ebitda_y:
        val = float(ebitda_y.group(1))
        if any(w in ebitda_y.group(0).lower() for w in ("down", "fell", "slumped", "declined", "dropped")):
            val = -abs(val)
        fields["ebitda_yoy_pct"] = val

    pledge_m = _RE_PLEDGE_PCT.search(text)
    if pledge_m:
        fields["pledge_pct"] = float(pledge_m.group(1))

    return fields
