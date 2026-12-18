"""
Market Data Feed Layer.
Fetches real-time and historical OHLCV data via CCXT (Binance, Bybit, Coinbase, etc.),
with an intelligent synthetic fallback generator for guaranteed offline/local operation.
"""
import asyncio
import time
import math
import random
from typing import Dict, List, Optional, Any
import ccxt.async_support as ccxt_async
import pandas as pd
import numpy as np

# Default monitored pairs and base prices for synthetic simulation
WATCHLIST_DEFAULTS = {
    "BTC/USDT": 96500.0,
    "ETH/USDT": 2750.0,
    "SOL/USDT": 185.0,
    "BNB/USDT": 640.0,
    "XRP/USDT": 2.45,
    "DOGE/USDT": 0.26
}

TIMEFRAME_SECONDS = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400
}


class DataFeedManager:
    def __init__(self, exchange_id: str = "binance", live_ttl_seconds: float = 15.0):
        self.exchange_id = exchange_id
        self.exchange = None
        self._init_exchange()
        self.candle_cache: Dict[str, pd.DataFrame] = {}
        self.cache_timestamps: Dict[str, float] = {}
        self.cache_quality: Dict[str, str] = {}
        self.live_ttl_seconds = live_ttl_seconds
        self.live_prices: Dict[str, float] = dict(WATCHLIST_DEFAULTS)
        self.symbol_quality: Dict[str, str] = {}
        self.is_synthetic_mode = False
        self._live_retry_at: float = 0.0
        self.allow_synthetic_fallback: Optional[bool] = None
        self._equity_feed = None

    def _can_use_synthetic(self) -> bool:
        if self.allow_synthetic_fallback is not None:
            return self.allow_synthetic_fallback
        from intel.settings import get_settings
        return get_settings().allow_synthetic_fallback

    def get_symbol_quality(self, symbol: str) -> str:
        if self.is_equity_symbol(symbol):
            return self._get_equity_feed().get_symbol_quality(symbol)
        return self.symbol_quality.get(symbol, "SIMULATED" if self.is_synthetic_mode else "LIVE")

    def _get_equity_feed(self):
        if self._equity_feed is None:
            from intel.equity_feed import EquityFeedManager
            self._equity_feed = EquityFeedManager(allow_live=True)
        return self._equity_feed

    @staticmethod
    def is_equity_symbol(symbol: str) -> bool:
        """Crypto symbols use QUOTE/BASE format (e.g. BTC/USDT); NSE equities do not."""
        sym = symbol.strip().upper()
        return "/" not in sym

    def _init_exchange(self):
        try:
            exchange_class = getattr(ccxt_async, self.exchange_id, None)
            if exchange_class:
                self.exchange = exchange_class({
                    'enableRateLimit': True,
                    'timeout': 10000,
                    'options': {'defaultType': 'spot'}
                })
        except Exception as e:
            print(f"[DataFeed] Warning initializing exchange {self.exchange_id}: {e}")
            self.exchange = None

    async def close(self):
        if self.exchange:
            try:
                await self.exchange.close()
            except Exception:
                pass

    def generate_synthetic_history(self, symbol: str, timeframe: str = "15m", count: int = 150) -> pd.DataFrame:
        """Generates realistic OHLCV price action with trends and volatility."""
        base_price = WATCHLIST_DEFAULTS.get(symbol, 100.0)
        tf_secs = TIMEFRAME_SECONDS.get(timeframe, 900)
        now_ts = int(time.time())
        # Snap to timeframe boundary
        start_ts = (now_ts - (count * tf_secs)) // tf_secs * tf_secs

        rows = []
        curr_price = base_price * (1.0 + random.uniform(-0.04, 0.04))
        volatility = 0.0035

        for i in range(count):
            candle_ts = start_ts + (i * tf_secs)
            # Add random walk with slight momentum
            drift = math.sin(i / 15.0) * 0.002
            pct_change = random.gauss(drift, volatility)
            open_p = curr_price
            close_p = open_p * (1.0 + pct_change)
            high_p = max(open_p, close_p) * (1.0 + abs(random.gauss(0, volatility * 0.7)))
            low_p = min(open_p, close_p) * (1.0 - abs(random.gauss(0, volatility * 0.7)))
            volume = random.uniform(50, 450) * (base_price / 1000.0)
            
            # occasional volume spike
            if random.random() < 0.08:
                volume *= random.uniform(2.5, 4.0)
                high_p *= 1.002
                low_p *= 0.998

            rows.append({
                'timestamp': candle_ts * 1000,  # ms timestamp
                'open': round(open_p, 4),
                'high': round(high_p, 4),
                'low': round(low_p, 4),
                'close': round(close_p, 4),
                'volume': round(volume, 2)
            })
            curr_price = close_p

        self.live_prices[symbol] = round(curr_price, 4)
        return pd.DataFrame(rows)

    async def get_candles(
        self,
        symbol: str,
        timeframe: str = "15m",
        limit: int = 150,
        advance_tick: bool = False,
    ) -> pd.DataFrame:
        """Fetches candles from exchange (crypto) or NSE equity feed, with synthetic fallback."""
        if self.is_equity_symbol(symbol):
            eq_feed = self._get_equity_feed()
            df = await eq_feed.get_candles(
                symbol,
                timeframe=timeframe,
                limit=limit,
                advance_tick=advance_tick,
            )
            if len(df) > 0:
                self.live_prices[symbol.strip().upper()] = float(df.iloc[-1]["close"])
            return df

        cache_key = f"{symbol}:{timeframe}:{limit}"
        now_mono = time.monotonic()
        cached_at = self.cache_timestamps.get(cache_key, 0.0)
        cached_quality = self.cache_quality.get(cache_key, "SIMULATED")
        if cache_key in self.candle_cache and (now_mono - cached_at) < self.live_ttl_seconds:
            if cached_quality == "LIVE" or self._can_use_synthetic():
                df = self.candle_cache[cache_key]
                self.symbol_quality[symbol] = cached_quality
                if len(df) > 0:
                    self.live_prices[symbol] = float(df.iloc[-1]['close'])
                return df

        # If exchange is configured and not flagged as offline/in-cooldown, attempt live fetch
        if self.exchange and not self.is_synthetic_mode and now_mono >= self._live_retry_at:
            try:
                # CCXT fetch_ohlcv returns list of [timestamp, open, high, low, close, volume]
                ohlcv = await self.exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
                if ohlcv and len(ohlcv) >= 30:
                    df = pd.DataFrame(ohlcv, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
                    self.candle_cache[cache_key] = df
                    self.cache_timestamps[cache_key] = now_mono
                    self.cache_quality[cache_key] = "LIVE"
                    self.symbol_quality[symbol] = "LIVE"
                    self._live_retry_at = 0.0
                    if len(df) > 0:
                        self.live_prices[symbol] = float(df.iloc[-1]['close'])
                    return df
            except Exception as e:
                print(f"[DataFeed] Live fetch failed for {symbol} ({e}). Backing off 120s.")
                self._live_retry_at = now_mono + 120.0

        if not self._can_use_synthetic():
            from intel.models import LiveDataUnavailableError
            self.symbol_quality[symbol] = "STALE"
            raise LiveDataUnavailableError(
                f"Live exchange feed unavailable for {symbol} and ALLOW_SYNTHETIC_FALLBACK=false"
            )

        self.symbol_quality[symbol] = "SIMULATED"
        # Fallback or synthetic generation
        if cache_key in self.candle_cache:
            df = self.candle_cache[cache_key]
            # Advance latest candle by generating simulated live tick
            df = self._advance_synthetic_candle(df, symbol, timeframe)
            self.candle_cache[cache_key] = df
            self.cache_timestamps[cache_key] = now_mono
            self.cache_quality[cache_key] = "SIMULATED"
            return df
        else:
            df = self.generate_synthetic_history(symbol, timeframe, limit)
            self.candle_cache[cache_key] = df
            self.cache_timestamps[cache_key] = now_mono
            self.cache_quality[cache_key] = "SIMULATED"
            return df

    def _advance_synthetic_candle(self, df: pd.DataFrame, symbol: str, timeframe: str) -> pd.DataFrame:
        """Simulates real-time price tick and candle closing on existing dataframe."""
        if len(df) == 0:
            return df

        tf_secs = TIMEFRAME_SECONDS.get(timeframe, 900)
        now_ms = int(time.time() * 1000)
        last_row = df.iloc[-1].to_dict()
        last_ts = int(last_row['timestamp'])

        # Check if current candle period has expired
        if now_ms - last_ts >= (tf_secs * 1000):
            # Create a new candle
            new_open = float(last_row['close'])
            pct = random.gauss(0, 0.0015)
            new_close = round(new_open * (1.0 + pct), 4)
            new_high = round(max(new_open, new_close) * (1.0 + abs(random.gauss(0, 0.0008))), 4)
            new_low = round(min(new_open, new_close) * (1.0 - abs(random.gauss(0, 0.0008))), 4)
            new_vol = round(random.uniform(20, 100), 2)
            
            new_candle = {
                'timestamp': now_ms,
                'open': new_open,
                'high': new_high,
                'low': new_low,
                'close': new_close,
                'volume': new_vol
            }
            df = pd.concat([df.iloc[1:], pd.DataFrame([new_candle])], ignore_index=True)
            self.live_prices[symbol] = new_close
        else:
            # Update the latest open candle in-place
            curr_close = float(last_row['close'])
            tick_delta = curr_close * random.gauss(0, 0.0006)
            updated_close = round(curr_close + tick_delta, 4)
            updated_high = max(float(last_row['high']), updated_close)
            updated_low = min(float(last_row['low']), updated_close)
            updated_vol = float(last_row['volume']) + round(random.uniform(0.1, 1.5), 2)

            df.at[df.index[-1], 'close'] = updated_close
            df.at[df.index[-1], 'high'] = updated_high
            df.at[df.index[-1], 'low'] = updated_low
            df.at[df.index[-1], 'volume'] = updated_vol
            self.live_prices[symbol] = updated_close

        return df
