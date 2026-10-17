"""
Technical Indicators Calculation Engine.
Uses pandas and numpy for vectorized and robust financial time-series computations.
"""
from typing import Dict, Any, Optional
import numpy as np
import pandas as pd


def calculate_ema(series: pd.Series, period: int) -> pd.Series:
    """Calculate Exponential Moving Average."""
    return series.ewm(span=period, adjust=False).mean()


def calculate_sma(series: pd.Series, period: int) -> pd.Series:
    """Calculate Simple Moving Average."""
    return series.rolling(window=period).mean()


def calculate_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """Calculate Relative Strength Index (Wilder's RSI)."""
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    
    avg_gain = gain.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return rsi.fillna(50.0)


def calculate_macd(series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> Dict[str, pd.Series]:
    """Calculate Moving Average Convergence Divergence."""
    ema_fast = calculate_ema(series, fast)
    ema_slow = calculate_ema(series, slow)
    macd_line = ema_fast - ema_slow
    signal_line = calculate_ema(macd_line, signal)
    histogram = macd_line - signal_line
    return {
        "macd": macd_line,
        "signal": signal_line,
        "hist": histogram
    }


def calculate_bollinger_bands(series: pd.Series, period: int = 20, std_dev: float = 2.0) -> Dict[str, pd.Series]:
    """Calculate Bollinger Bands (Upper, Middle, Lower, %B, Bandwidth)."""
    middle = calculate_sma(series, period)
    std = series.rolling(window=period).std()
    upper = middle + (std_dev * std)
    lower = middle - (std_dev * std)
    bandwidth = ((upper - lower) / middle.replace(0, np.nan)) * 100
    percent_b = (series - lower) / (upper - lower).replace(0, np.nan)
    return {
        "upper": upper,
        "middle": middle,
        "lower": lower,
        "bandwidth": bandwidth.fillna(0),
        "percent_b": percent_b.fillna(0.5)
    }


def calculate_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Calculate Average True Range (ATR)."""
    high = df['high']
    low = df['low']
    close_prev = df['close'].shift(1)
    
    tr1 = high - low
    tr2 = (high - close_prev).abs()
    tr3 = (low - close_prev).abs()
    
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    return atr.bfill().fillna(0.0)


def calculate_supertrend(df: pd.DataFrame, period: int = 10, multiplier: float = 3.0) -> Dict[str, pd.Series]:
    """Calculate Supertrend indicator."""
    high = df['high'].values
    low = df['low'].values
    close = df['close'].values
    atr = calculate_atr(df, period).values
    
    n = len(df)
    upper_band = np.zeros(n)
    lower_band = np.zeros(n)
    trend = np.ones(n)  # 1 for bull, -1 for bear
    
    for i in range(n):
        hl2 = (high[i] + low[i]) / 2.0
        cur_atr = atr[i] if not np.isnan(atr[i]) else 0.0
        basic_upper = hl2 + (multiplier * cur_atr)
        basic_lower = hl2 - (multiplier * cur_atr)
        
        if i == 0:
            upper_band[i] = basic_upper
            lower_band[i] = basic_lower
            trend[i] = 1
            continue
            
        # Upper band adjustment
        if basic_upper < upper_band[i-1] or close[i-1] > upper_band[i-1]:
            upper_band[i] = basic_upper
        else:
            upper_band[i] = upper_band[i-1]
            
        # Lower band adjustment
        if basic_lower > lower_band[i-1] or close[i-1] < lower_band[i-1]:
            lower_band[i] = basic_lower
        else:
            lower_band[i] = lower_band[i-1]
            
        # Trend direction switch
        if close[i] > upper_band[i-1]:
            trend[i] = 1
        elif close[i] < lower_band[i-1]:
            trend[i] = -1
        else:
            trend[i] = trend[i-1]
            
    return {
        "upper": pd.Series(upper_band, index=df.index),
        "lower": pd.Series(lower_band, index=df.index),
        "trend": pd.Series(trend, index=df.index)
    }


def calculate_stochastic(df: pd.DataFrame, k_period: int = 14, d_period: int = 3) -> Dict[str, pd.Series]:
    """Calculate Stochastic Oscillator (%K, %D)."""
    low_min = df['low'].rolling(window=k_period).min()
    high_max = df['high'].rolling(window=k_period).max()
    
    k_fast = 100 * ((df['close'] - low_min) / (high_max - low_min).replace(0, np.nan))
    k = k_fast.rolling(window=3).mean()  # Slow %K
    d = k.rolling(window=d_period).mean()  # %D
    return {
        "k": k.fillna(50.0),
        "d": d.fillna(50.0)
    }


def compute_all_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """
    Computes full indicator suite on an OHLCV DataFrame.
    Expected columns: ['timestamp', 'open', 'high', 'low', 'close', 'volume']
    """
    if len(df) == 0:
        return df
        
    res = df.copy()
    close = res['close']
    
    # EMAs
    res['ema_9'] = calculate_ema(close, 9)
    res['ema_21'] = calculate_ema(close, 21)
    res['ema_50'] = calculate_ema(close, 50)
    res['ema_200'] = calculate_ema(close, 200)
    
    # SMAs
    res['sma_20'] = calculate_sma(close, 20)
    res['sma_50'] = calculate_sma(close, 50)
    
    # RSI
    res['rsi_14'] = calculate_rsi(close, 14)
    
    # MACD
    macd_res = calculate_macd(close, fast=12, slow=26, signal=9)
    res['macd_line'] = macd_res['macd']
    res['macd_signal'] = macd_res['signal']
    res['macd_hist'] = macd_res['hist']
    
    # Bollinger Bands
    bb_res = calculate_bollinger_bands(close, period=20, std_dev=2.0)
    res['bb_upper'] = bb_res['upper'].bfill().fillna(close)
    res['bb_mid'] = bb_res['middle'].bfill().fillna(close)
    res['bb_lower'] = bb_res['lower'].bfill().fillna(close)
    res['bb_bandwidth'] = bb_res['bandwidth'].bfill().fillna(0.0)
    res['bb_percent_b'] = bb_res['percent_b'].bfill().fillna(0.5)
    
    # ATR
    res['atr_14'] = calculate_atr(res, 14).bfill().fillna(0.0)
    
    # Supertrend
    st_res = calculate_supertrend(res, period=10, multiplier=3.0)
    res['supertrend_upper'] = st_res['upper'].bfill().fillna(close)
    res['supertrend_lower'] = st_res['lower'].bfill().fillna(close)
    res['supertrend_direction'] = st_res['trend']
    
    # Stochastic
    stoch_res = calculate_stochastic(res, k_period=14, d_period=3)
    res['stoch_k'] = stoch_res['k'].bfill().fillna(50.0)
    res['stoch_d'] = stoch_res['d'].bfill().fillna(50.0)
    
    # Volume SMA & relative volume
    res['vol_sma_20'] = res['volume'].rolling(window=20).mean().bfill().fillna(res['volume'])
    res['rel_volume'] = (res['volume'] / res['vol_sma_20'].replace(0, np.nan)).bfill().fillna(1.0)
    
    # Fill any remaining NaNs across all columns
    res = res.bfill().ffill().fillna(0.0)
    return res
