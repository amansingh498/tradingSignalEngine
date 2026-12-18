"""
NSE/BSE Equity OHLCV Candle Feed.
Fetches historical and live equity candles via yfinance (.NS/.BO), returning
the exact DataFrame schema used by engine/data_feed.py:
  ['timestamp', 'open', 'high', 'low', 'close', 'volume'] (timestamp in ms).
Includes deterministic seeded synthetic fallback so offline/local runs and tests work reliably.
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import random
import time
from typing import Dict, List, Optional

import pandas as pd

from engine.data_feed import TIMEFRAME_SECONDS
from intel.models import LiveDataUnavailableError
from intel.settings import get_settings


DEFAULT_NSE_WATCHLIST: List[str] = [
    "RELIANCE",
    "TCS",
    "HDFCBANK",
    "ICICIBANK",
    "INFY",
    "SBIN",
    "LT",
    "SUNPHARMA",
    "ONGC",
    "BPCL",
    "INDIGO",
    "M&M",
]


# Seed prices (INR) for the 50 NSE watchlist stocks when offline/synthetic
NSE_SEED_PRICES: Dict[str, float] = {
    "RELIANCE": 1295.0,
    "TCS": 4180.0,
    "HDFCBANK": 1765.0,
    "BHARTIARTL": 1620.0,
    "ICICIBANK": 1310.0,
    "INFY": 1915.0,
    "SBIN": 835.0,
    "HINDUNILVR": 2410.0,
    "ITC": 478.0,
    "LT": 3680.0,
    "HCLTECH": 1890.0,
    "BAJFINANCE": 7120.0,
    "SUNPHARMA": 1810.0,
    "MARUTI": 11450.0,
    "KOTAKBANK": 1795.0,
    "AXISBANK": 1165.0,
    "M&M": 3040.0,
    "NTPC": 365.0,
    "ONGC": 258.0,
    "TITAN": 3420.0,
    "ULTRACEMCO": 11520.0,
    "ADANIPORTS": 1245.0,
    "POWERGRID": 322.0,
    "TATAMOTORS": 257.1,
    "TMPV": 257.1,
    "TMCV": 425.95,
    "ASIANPAINT": 2440.0,
    "WIPRO": 305.0,
    "COALINDIA": 415.0,
    "BAJAJ-AUTO": 9050.0,
    "JSWSTEEL": 965.0,
    "TATASTEEL": 148.0,
    "ADANIENT": 2510.0,
    "NESTLEIND": 2245.0,
    "TRENT": 6850.0,
    "BEL": 308.0,
    "HAL": 4380.0,
    "GRASIM": 2615.0,
    "HINDALCO": 645.0,
    "TECHM": 1735.0,
    "CIPLA": 1485.0,
    "DRREDDY": 1275.0,
    "EICHERMOT": 4890.0,
    "BPCL": 298.0,
    "IOC": 142.0,
    "INDIGO": 4350.0,
    "DLF": 855.0,
    "GODREJPROP": 2840.0,
    "SHRIRAMFIN": 3020.0,
    "TATAPOWER": 412.0,
    "BANKBARODA": 248.0,
    "PIDILITIND": 3050.0,
    "^NSEI": 24350.0,
}

YF_INTERVAL_MAP = {
    "1m": ("1m", "5d"),
    "5m": ("5m", "15d"),
    "15m": ("15m", "30d"),
    "1h": ("60m", "60d"),
    "4h": ("60m", "120d"),
    "1d": ("1d", "1y"),
}


LEGACY_SYMBOL_MAP: Dict[str, str] = {
    "TATAMOTORS": "TMPV",
}


def normalize_nse_symbol(symbol: str) -> str:
    sym = symbol.strip().upper()
    if sym.endswith(".NS") or sym.endswith(".BO"):
        sym = sym[:-3]
    return LEGACY_SYMBOL_MAP.get(sym, sym)


def to_yahoo_ticker(symbol: str, exchange: str = "NS") -> str:
    sym = symbol.strip().upper()
    if sym.startswith("^") or sym.endswith(".NS") or sym.endswith(".BO"):
        return sym
    return f"{sym}.{exchange}"


class EquityFeedManager:
    """Provides OHLCV DataFrames for NSE/BSE stocks matching DataFeedManager's schema."""

    def __init__(
        self,
        allow_live: bool = True,
        live_ttl_seconds: float = 90.0,
        allow_synthetic_fallback: Optional[bool] = None,
        failure_cooldown_seconds: float = 300.0,
    ):
        self.allow_live = allow_live
        self.live_ttl_seconds = live_ttl_seconds
        self.failure_cooldown_seconds = failure_cooldown_seconds
        self._explicit_synthetic = allow_synthetic_fallback
        self.candle_cache: Dict[str, pd.DataFrame] = {}
        self.cache_timestamps: Dict[str, float] = {}
        self.cache_quality: Dict[str, str] = {}
        self.live_prices: Dict[str, float] = dict(NSE_SEED_PRICES)
        self.symbol_quality: Dict[str, str] = {}
        self.is_synthetic_mode = not allow_live
        self._live_fail_count = 0
        self._live_circuit_until: float = 0.0
        self._failed_cooldowns: Dict[str, float] = {}

    def _can_use_synthetic(self) -> bool:
        if self._explicit_synthetic is not None:
            return self._explicit_synthetic
        return get_settings().allow_synthetic_fallback

    def get_symbol_quality(self, symbol: str) -> str:
        return self.symbol_quality.get(normalize_nse_symbol(symbol), "SIMULATED" if self.is_synthetic_mode else "LIVE")

    def _advance_synthetic_tick(self, df: pd.DataFrame, symbol: str) -> pd.DataFrame:
        if len(df) == 0:
            return df
        last_close = float(df.iloc[-1]["close"])
        seed = int(hashlib.md5(f"{symbol}:{int(time.time() // 2)}".encode()).hexdigest()[:8], 16)
        rng = random.Random(seed)
        delta = last_close * rng.gauss(0.0, 0.00045)
        new_close = round(max(1.0, last_close + delta), 2)
        new_high = round(max(float(df.iloc[-1]["high"]), new_close), 2)
        new_low = round(min(float(df.iloc[-1]["low"]), new_close), 2)
        new_vol = round(float(df.iloc[-1]["volume"]) + rng.uniform(500.0, 4500.0), 2)

        df = df.copy()
        df.at[df.index[-1], "close"] = new_close
        df.at[df.index[-1], "high"] = new_high
        df.at[df.index[-1], "low"] = new_low
        df.at[df.index[-1], "volume"] = new_vol
        self.live_prices[normalize_nse_symbol(symbol)] = new_close
        return df

    def generate_synthetic_history(
        self,
        symbol: str,
        timeframe: str = "1d",
        count: int = 160,
        seed: Optional[int] = None,
    ) -> pd.DataFrame:
        clean_sym = normalize_nse_symbol(symbol)
        base_price = NSE_SEED_PRICES.get(clean_sym, 1000.0)
        tf_secs = TIMEFRAME_SECONDS.get(timeframe, 86400)
        now_ts = int(time.time())
        start_ts = ((now_ts - count * tf_secs) // tf_secs) * tf_secs

        if seed is None:
            seed = int(hashlib.md5(f"{clean_sym}:{timeframe}".encode()).hexdigest()[:8], 16)
        rng = random.Random(seed)

        curr_price = base_price * (1.0 + rng.uniform(-0.03, 0.03))
        vol_scale = 0.014 if timeframe == "1d" else 0.0045
        rows = []

        for i in range(count):
            candle_ts = start_ts + (i * tf_secs)
            drift = math.sin(i / 14.0) * 0.0018
            pct = rng.gauss(drift, vol_scale)
            open_p = curr_price
            close_p = max(1.0, open_p * (1.0 + pct))
            high_p = max(open_p, close_p) * (1.0 + abs(rng.gauss(0, vol_scale * 0.6)))
            low_p = min(open_p, close_p) * (1.0 - abs(rng.gauss(0, vol_scale * 0.6)))
            volume = rng.uniform(150_000, 1_800_000) * (1000.0 / max(base_price, 50.0))
            if rng.random() < 0.08:
                volume *= rng.uniform(2.0, 3.5)

            rows.append(
                {
                    "timestamp": candle_ts * 1000,
                    "open": round(open_p, 2),
                    "high": round(high_p, 2),
                    "low": round(low_p, 2),
                    "close": round(close_p, 2),
                    "volume": round(volume, 2),
                }
            )
            curr_price = close_p

        self.live_prices[clean_sym] = round(curr_price, 2)
        return pd.DataFrame(rows)

    def _fetch_yfinance_sync(self, symbol: str, timeframe: str, limit: int) -> Optional[pd.DataFrame]:
        try:
            import yfinance as yf

            yf_ticker = to_yahoo_ticker(symbol)
            interval, period = YF_INTERVAL_MAP.get(timeframe, ("1d", "1y"))
            if timeframe == "1d" and limit > 250:
                period = "2y"
            ticker = yf.Ticker(yf_ticker)
            hist = ticker.history(period=period, interval=interval, auto_adjust=False, timeout=6)
            if hist is None or hist.empty or len(hist) < 20:
                return None

            if timeframe == "4h":
                hist = hist.resample("4h").agg(
                    {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
                ).dropna()

            hist = hist.tail(limit).reset_index()
            ts_col = "Datetime" if "Datetime" in hist.columns else "Date"
            rows = []
            for _, r in hist.iterrows():
                ts_val = pd.Timestamp(r[ts_col])
                if ts_val.tzinfo is None:
                    ts_val = ts_val.tz_localize("Asia/Kolkata")
                rows.append(
                    {
                        "timestamp": int(ts_val.timestamp() * 1000),
                        "open": round(float(r["Open"]), 2),
                        "high": round(float(r["High"]), 2),
                        "low": round(float(r["Low"]), 2),
                        "close": round(float(r["Close"]), 2),
                        "volume": round(float(r["Volume"]), 2),
                    }
                )
            return pd.DataFrame(rows)
        except Exception:
            return None

    async def get_candles(
        self,
        symbol: str,
        timeframe: str = "1d",
        limit: int = 160,
        advance_tick: bool = False,
    ) -> pd.DataFrame:
        clean_sym = normalize_nse_symbol(symbol)
        cache_key = f"{clean_sym}:{timeframe}:{limit}"
        now_mono = time.monotonic()
        cached_at = self.cache_timestamps.get(cache_key, 0.0)
        cached_quality = self.cache_quality.get(cache_key, "SIMULATED")
        is_fresh = cache_key in self.candle_cache and (now_mono - cached_at) < self.live_ttl_seconds
        sym_in_cooldown = now_mono < self._failed_cooldowns.get(clean_sym, 0.0)
        global_in_cooldown = now_mono < self._live_circuit_until

        if is_fresh and (cached_quality == "LIVE" or self._can_use_synthetic()):
            df = self.candle_cache[cache_key]
            if advance_tick and (self.is_synthetic_mode or sym_in_cooldown or global_in_cooldown):
                if not self._can_use_synthetic():
                    self.symbol_quality[clean_sym] = "STALE"
                    raise LiveDataUnavailableError(f"Live NSE feed unavailable for {clean_sym}")
                if cached_quality != "LIVE":
                    df = self._advance_synthetic_tick(df, clean_sym)
                    self.candle_cache[cache_key] = df
                    self.cache_quality[cache_key] = "SIMULATED"
                    self.symbol_quality[clean_sym] = "SIMULATED"
            return df

        if self.allow_live and not self.is_synthetic_mode and not global_in_cooldown and not sym_in_cooldown:
            df = await asyncio.to_thread(self._fetch_yfinance_sync, clean_sym, timeframe, limit)
            if df is not None and len(df) >= 20:
                self._live_fail_count = 0
                self._failed_cooldowns.pop(clean_sym, None)
                self._live_circuit_until = 0.0
                self.candle_cache[cache_key] = df
                self.cache_timestamps[cache_key] = now_mono
                self.cache_quality[cache_key] = "LIVE"
                self.live_prices[clean_sym] = float(df.iloc[-1]["close"])
                self.symbol_quality[clean_sym] = "LIVE"
                return df
            self._failed_cooldowns[clean_sym] = now_mono + self.failure_cooldown_seconds
            self._live_fail_count += 1
            if self._live_fail_count >= 4:
                self._live_circuit_until = now_mono + self.failure_cooldown_seconds
                self._live_fail_count = 0

        if not self._can_use_synthetic():
            self.symbol_quality[clean_sym] = "STALE"
            raise LiveDataUnavailableError(
                f"Live equity feed failed for {clean_sym} and ALLOW_SYNTHETIC_FALLBACK=false"
            )

        self.symbol_quality[clean_sym] = "SIMULATED"
        if cache_key in self.candle_cache:
            df = self._advance_synthetic_tick(self.candle_cache[cache_key], clean_sym)
            self.candle_cache[cache_key] = df
            self.cache_timestamps[cache_key] = now_mono
            self.cache_quality[cache_key] = "SIMULATED"
            return df

        df = self.generate_synthetic_history(clean_sym, timeframe=timeframe, count=limit)
        self.candle_cache[cache_key] = df
        self.cache_timestamps[cache_key] = now_mono
        self.cache_quality[cache_key] = "SIMULATED"
        return df

    def clear_cache(self) -> None:
        self.candle_cache.clear()
        self.cache_timestamps.clear()
        self.cache_quality.clear()
