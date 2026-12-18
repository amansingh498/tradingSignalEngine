"""
Global & Domestic Macro Series Adapter (global_macro + mospi_gst).
Computes 1D and 5D deltas and clamped z-scores against trailing 60 sessions.
Includes deterministic synthetic fallback when offline.
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from intel.models import MacroZScore, RawDocument
from intel.sources.base import SourceAdapter


DEFAULT_MACRO_SYMBOLS: Dict[str, str] = {
    "brent": "BZ=F",
    "usdinr": "INR=X",
    "dxy": "DX-Y.NYB",
    "us10y": "^TNX",
    "sp500": "^GSPC",
    "nasdaq": "^IXIC",
    "india_vix": "^INDIAVIX",
    "nifty50": "^NSEI",
    "gold": "GC=F",
    "copper": "HG=F",
}

MACRO_SEED_BASE: Dict[str, float] = {
    "brent": 74.5,
    "usdinr": 84.8,
    "dxy": 106.2,
    "us10y": 4.25,
    "sp500": 6020.0,
    "nasdaq": 19650.0,
    "india_vix": 14.2,
    "nifty50": 24350.0,
    "gift_nifty": 24410.0,
    "gold": 2660.0,
    "copper": 4.25,
    "rate_cut_expectation": 0.15,
    "fii_flow": -450.0,
    "metals": 4.25,
    "monsoon_good": 0.25,
}


def compute_macro_zscore(
    variable: str,
    values: List[float],
    ts: Optional[datetime] = None,
    lookback: int = 60,
    z_clamp: float = 3.0,
) -> MacroZScore:
    now = ts or datetime.now(timezone.utc)
    if len(values) < 7:
        val = float(values[-1]) if values else 0.0
        return MacroZScore(variable=variable, ts=now, value=val)

    arr = np.array(values, dtype=float)
    diffs_1d = np.diff(arr)
    diffs_5d = arr[5:] - arr[:-5]

    hist_1d = diffs_1d[-lookback:-1] if len(diffs_1d) > 2 else diffs_1d
    hist_5d = diffs_5d[-lookback:-1] if len(diffs_5d) > 2 else diffs_5d

    d1 = float(diffs_1d[-1])
    d5 = float(diffs_5d[-1])

    mu1, sd1 = float(np.mean(hist_1d)), float(np.std(hist_1d))
    mu5, sd5 = float(np.mean(hist_5d)), float(np.std(hist_5d))

    z1 = ((d1 - mu1) / sd1) if sd1 > 1e-9 else 0.0
    z5 = ((d5 - mu5) / sd5) if sd5 > 1e-9 else 0.0

    z1 = max(-z_clamp, min(z_clamp, z1))
    z5 = max(-z_clamp, min(z_clamp, z5))

    return MacroZScore(
        variable=variable,
        ts=now,
        value=round(float(arr[-1]), 4),
        delta_1d=round(d1, 4),
        delta_5d=round(d5, 4),
        z_1d=round(z1, 4),
        z_5d=round(z5, 4),
    )


class GlobalMacroAdapter(SourceAdapter):
    """Fetches global/domestic macro series and computes standardized z-scores."""

    def __init__(
        self,
        symbols: Optional[Dict[str, str]] = None,
        allow_live: bool = True,
        enabled: bool = True,
    ):
        super().__init__(
            source_id="global_macro",
            tier="T1",
            enabled=enabled,
            rate_limit_per_min=12,
        )
        self.symbols = symbols or dict(DEFAULT_MACRO_SYMBOLS)
        self.allow_live = allow_live
        self.latest_zscores: Dict[str, MacroZScore] = {}
        self.series_cache: Dict[str, List[float]] = {}

    def _synthetic_series(self, variable: str, length: int = 90) -> List[float]:
        base = MACRO_SEED_BASE.get(variable, 100.0)
        seed = int(hashlib.md5(variable.encode()).hexdigest()[:8], 16)
        rng = random.Random(seed)
        vol = 0.012 if variable not in ("fii_flow", "monsoon_good", "rate_cut_expectation") else 0.2
        vals = [base]
        for i in range(1, length):
            if variable in ("fii_flow", "monsoon_good", "rate_cut_expectation"):
                vals.append(round(base + math.sin(i / 7.0) * 50.0 + rng.gauss(0, 30.0 if variable == "fii_flow" else 0.3), 4))
            else:
                vals.append(round(max(0.01, vals[-1] * (1.0 + rng.gauss(0.0002, vol))), 4))
        return vals

    def _fetch_yf_closes_sync(self, tickers: Dict[str, str]) -> Dict[str, List[float]]:
        out: Dict[str, List[float]] = {}
        try:
            import yfinance as yf

            for var, yf_sym in tickers.items():
                try:
                    hist = yf.Ticker(yf_sym).history(period="4mo", interval="1d", auto_adjust=False)
                    if hist is not None and not hist.empty and len(hist) >= 15:
                        out[var] = [float(x) for x in hist["Close"].dropna().tolist()]
                except Exception:
                    continue
        except Exception:
            pass
        return out

    async def refresh_zscores(self, lookback: int = 60, z_clamp: float = 3.0) -> Dict[str, MacroZScore]:
        t0 = time.monotonic()
        now = datetime.now(timezone.utc)
        series_map: Dict[str, List[float]] = {}
        if self.allow_live:
            series_map = await asyncio.to_thread(self._fetch_yf_closes_sync, self.symbols)

        for var in set(list(self.symbols.keys()) + ["metals", "gift_nifty", "rate_cut_expectation", "fii_flow", "monsoon_good"]):
            if var == "metals" and "copper" in series_map:
                vals = series_map["copper"]
            elif var == "gift_nifty" and "nifty50" in series_map:
                vals = series_map["nifty50"]
            elif var in series_map:
                vals = series_map[var]
            else:
                vals = self.series_cache.get(var) or self._synthetic_series(var)
            self.series_cache[var] = vals
            self.latest_zscores[var] = compute_macro_zscore(var, vals, ts=now, lookback=lookback, z_clamp=z_clamp)

        self.record_success(lag_seconds=time.monotonic() - t0)
        return self.latest_zscores

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        await self.refresh_zscores()
        return []


class MospiGstAdapter(SourceAdapter):
    """Handles MoSPI CPI/IIP/GDP/WPI and GST release surprises."""

    def __init__(self, enabled: bool = True):
        super().__init__(source_id="mospi_gst", tier="T1", enabled=enabled, rate_limit_per_min=6)

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        items = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
        docs: List[RawDocument] = []
        now = datetime.now(timezone.utc)
        for item in items:
            if not isinstance(item, dict):
                continue
            metric = str(item.get("metric") or "CPI").upper()
            actual = item.get("actual")
            consensus = item.get("consensus")
            sigma = float(item.get("sigma") or 0.3)
            surprise_z = 0.0
            if actual is not None and consensus is not None and sigma > 0:
                surprise_z = max(-3.0, min(3.0, (float(actual) - float(consensus)) / sigma))
            title = str(item.get("title") or f"{metric} Release: Actual {actual} vs Consensus {consensus}")
            docs.append(
                RawDocument(
                    source_id=self.source_id,
                    external_id=str(item.get("id") or self.compute_hash(title)[:24]),
                    url=str(item.get("url") or "https://www.mospi.gov.in/"),
                    title=title,
                    body=str(item.get("body") or title),
                    published_at_utc=now,
                    fetched_at=now,
                    raw_hash=self.compute_hash(title),
                    metadata={
                        "macro_metric": metric,
                        "actual": actual,
                        "consensus": consensus,
                        "surprise_z": round(surprise_z, 4),
                    },
                )
            )
        return docs

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        # Static / scheduled MoSPI polling; return empty safely if offline
        return []
