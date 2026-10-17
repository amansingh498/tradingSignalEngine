"""
Confluence Analysis & Signal Generation Engine.
Evaluates trend, momentum, volatility, and volume indicators simultaneously
to produce high-confidence trading signals with dynamic Stop Loss and Take Profit levels.
"""
from typing import Dict, Any, List, Optional
import math
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field


class SignalDetail(BaseModel):
    symbol: str
    timeframe: str
    timestamp: int
    price: float
    verdict: str  # STRONG_BUY, BUY, NEUTRAL, SELL, STRONG_SELL
    score: int  # -100 to +100
    confidence: float  # 0.0 to 1.0
    trend_state: str  # BULLISH, BEARISH, RANGING
    reasons: List[str]
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    risk_reward_ratio: float
    metrics: Dict[str, Any]


class ConfluenceConfig(BaseModel):
    weight_ema_cross: float = 20.0
    weight_macro_trend: float = 15.0
    weight_supertrend: float = 20.0
    weight_rsi: float = 15.0
    weight_macd: float = 15.0
    weight_bollinger: float = 10.0
    weight_volume: float = 5.0
    atr_sl_multiplier: float = 1.5
    rr_tp1_multiplier: float = 1.5
    rr_tp2_multiplier: float = 2.5


class ConfluenceEngine:
    def __init__(self, config: Optional[ConfluenceConfig] = None):
        self.config = config or ConfluenceConfig()

    def evaluate(self, df: pd.DataFrame, symbol: str, timeframe: str) -> Optional[SignalDetail]:
        """
        Evaluates the latest candle against previous candles in the DataFrame.
        Requires df with computed indicators.
        """
        if len(df) < 30:
            return None

        curr = df.iloc[-1]
        prev = df.iloc[-2]

        close = float(curr['close'])
        timestamp = int(curr.get('timestamp', 0))
        atr = float(curr.get('atr_14', close * 0.015))
        if math.isnan(atr) or atr <= 0:
            atr = close * 0.015

        bull_points = 0.0
        bear_points = 0.0
        reasons: List[str] = []

        # 1. EMA 9 / EMA 21 Trend & Cross
        ema_9_curr = curr.get('ema_9', close)
        ema_21_curr = curr.get('ema_21', close)
        ema_9_prev = prev.get('ema_9', close)
        ema_21_prev = prev.get('ema_21', close)

        if ema_9_curr > ema_21_curr:
            if ema_9_prev <= ema_21_prev:
                bull_points += self.config.weight_ema_cross * 1.2
                reasons.append("Fresh Golden EMA (9 crossed above 21)")
            else:
                bull_points += self.config.weight_ema_cross * 0.7
                reasons.append("EMA Trend Bullish (EMA 9 > EMA 21)")
        elif ema_9_curr < ema_21_curr:
            if ema_9_prev >= ema_21_prev:
                bear_points += self.config.weight_ema_cross * 1.2
                reasons.append("Fresh Death EMA (9 crossed below 21)")
            else:
                bear_points += self.config.weight_ema_cross * 0.7
                reasons.append("EMA Trend Bearish (EMA 9 < EMA 21)")

        # 2. Macro Trend (Price vs EMA 50 / 200)
        ema_50 = curr.get('ema_50', close)
        ema_200 = curr.get('ema_200', close)
        if close > ema_50 and (math.isnan(ema_200) or close > ema_200):
            bull_points += self.config.weight_macro_trend
            reasons.append("Price above EMA 50/200 Macro Trend")
        elif close < ema_50 and (math.isnan(ema_200) or close < ema_200):
            bear_points += self.config.weight_macro_trend
            reasons.append("Price below EMA 50/200 Macro Trend")

        # 3. Supertrend
        st_dir = curr.get('supertrend_direction', 1)
        st_prev_dir = prev.get('supertrend_direction', 1)
        if st_dir == 1:
            if st_prev_dir == -1:
                bull_points += self.config.weight_supertrend * 1.2
                reasons.append("Supertrend Flipped Bullish")
            else:
                bull_points += self.config.weight_supertrend * 0.8
                reasons.append("Supertrend Bullish Support Active")
        elif st_dir == -1:
            if st_prev_dir == 1:
                bear_points += self.config.weight_supertrend * 1.2
                reasons.append("Supertrend Flipped Bearish")
            else:
                bear_points += self.config.weight_supertrend * 0.8
                reasons.append("Supertrend Bearish Resistance Active")

        # 4. RSI (14)
        rsi = float(curr.get('rsi_14', 50.0))
        rsi_prev = float(prev.get('rsi_14', 50.0))
        if rsi < 30:
            bull_points += self.config.weight_rsi * 1.2
            reasons.append(f"RSI Oversold ({rsi:.1f}) - Extreme Bullish Reversal Area")
        elif rsi < 40 and rsi > rsi_prev:
            bull_points += self.config.weight_rsi * 0.8
            reasons.append(f"RSI Hooking Up from Value Zone ({rsi:.1f})")
        elif rsi > 70:
            bear_points += self.config.weight_rsi * 1.2
            reasons.append(f"RSI Overbought ({rsi:.1f}) - Bearish Exhaustion Area")
        elif rsi > 60 and rsi < rsi_prev:
            bear_points += self.config.weight_rsi * 0.8
            reasons.append(f"RSI Rolling Over from Highs ({rsi:.1f})")
        elif 50 <= rsi <= 65:
            bull_points += self.config.weight_rsi * 0.4
        elif 35 <= rsi < 50:
            bear_points += self.config.weight_rsi * 0.4

        # 5. MACD (Line, Signal, Histogram)
        macd_line = float(curr.get('macd_line', 0.0))
        macd_sig = float(curr.get('macd_signal', 0.0))
        macd_hist = float(curr.get('macd_hist', 0.0))
        macd_hist_prev = float(prev.get('macd_hist', 0.0))

        if macd_line > macd_sig:
            if macd_hist_prev <= 0 and macd_hist > 0:
                bull_points += self.config.weight_macd * 1.2
                reasons.append("MACD Bullish Histogram Crossover")
            else:
                bull_points += self.config.weight_macd * 0.7
                if macd_hist > macd_hist_prev:
                    reasons.append("MACD Momentum Accelerating Upward")
        elif macd_line < macd_sig:
            if macd_hist_prev >= 0 and macd_hist < 0:
                bear_points += self.config.weight_macd * 1.2
                reasons.append("MACD Bearish Histogram Crossover")
            else:
                bear_points += self.config.weight_macd * 0.7
                if macd_hist < macd_hist_prev:
                    reasons.append("MACD Momentum Accelerating Downward")

        # 6. Bollinger Bands
        bb_upper = float(curr.get('bb_upper', close * 1.02))
        bb_lower = float(curr.get('bb_lower', close * 0.98))
        bb_mid = float(curr.get('bb_mid', close))
        percent_b = float(curr.get('bb_percent_b', 0.5))
        bandwidth = float(curr.get('bb_bandwidth', 2.0))

        if close <= bb_lower or percent_b <= 0.05:
            bull_points += self.config.weight_bollinger * 1.2
            reasons.append("Bollinger Band Lower Band Tag (Mean Reversion Long)")
        elif close >= bb_upper or percent_b >= 0.95:
            bear_points += self.config.weight_bollinger * 1.2
            reasons.append("Bollinger Band Upper Band Rejection (Mean Reversion Short)")
        elif close > bb_mid and prev.get('close', close) <= bb_mid:
            bull_points += self.config.weight_bollinger * 0.6
            reasons.append("Bollinger Band Baseline Reclaimed")
        elif close < bb_mid and prev.get('close', close) >= bb_mid:
            bear_points += self.config.weight_bollinger * 0.6
            reasons.append("Bollinger Band Baseline Lost")

        # 7. Volume Confirmation
        rel_vol = float(curr.get('rel_volume', 1.0))
        if rel_vol >= 1.5:
            if bull_points > bear_points:
                bull_points += self.config.weight_volume
                reasons.append(f"High Relative Volume Confirmation ({rel_vol:.1f}x)")
            elif bear_points > bull_points:
                bear_points += self.config.weight_volume
                reasons.append(f"Heavy Sell Volume Pressure ({rel_vol:.1f}x)")

        # Total normalization
        net_score = bull_points - bear_points
        net_score = max(-100, min(100, int(net_score)))

        # Verdict
        if net_score >= 55:
            verdict = "STRONG_BUY"
        elif net_score >= 25:
            verdict = "BUY"
        elif net_score <= -55:
            verdict = "STRONG_SELL"
        elif net_score <= -25:
            verdict = "SELL"
        else:
            verdict = "NEUTRAL"

        confidence = round(abs(net_score) / 100.0, 2)

        # Trend State
        if st_dir == 1 and ema_9_curr > ema_21_curr:
            trend_state = "BULLISH"
        elif st_dir == -1 and ema_9_curr < ema_21_curr:
            trend_state = "BEARISH"
        else:
            trend_state = "RANGING"

        # Calculate Dynamic Risk Parameters (Stop Loss & Take Profits)
        sl_dist = atr * self.config.atr_sl_multiplier
        if "BUY" in verdict:
            stop_loss = round(close - sl_dist, 4)
            take_profit_1 = round(close + (sl_dist * self.config.rr_tp1_multiplier), 4)
            take_profit_2 = round(close + (sl_dist * self.config.rr_tp2_multiplier), 4)
            rr_ratio = round(self.config.rr_tp1_multiplier, 2)
        elif "SELL" in verdict:
            stop_loss = round(close + sl_dist, 4)
            take_profit_1 = round(close - (sl_dist * self.config.rr_tp1_multiplier), 4)
            take_profit_2 = round(close - (sl_dist * self.config.rr_tp2_multiplier), 4)
            rr_ratio = round(self.config.rr_tp1_multiplier, 2)
        else:
            stop_loss = round(close - sl_dist, 4)
            take_profit_1 = round(close + (sl_dist * self.config.rr_tp1_multiplier), 4)
            take_profit_2 = round(close + (sl_dist * self.config.rr_tp2_multiplier), 4)
            rr_ratio = 1.5

        metrics = {
            "rsi": round(rsi, 2),
            "macd_hist": round(macd_hist, 4),
            "atr": round(atr, 4),
            "rel_vol": round(rel_vol, 2),
            "ema_9": round(float(ema_9_curr), 4),
            "ema_21": round(float(ema_21_curr), 4),
            "bb_bandwidth": round(bandwidth, 2)
        }

        return SignalDetail(
            symbol=symbol,
            timeframe=timeframe,
            timestamp=timestamp,
            price=close,
            verdict=verdict,
            score=net_score,
            confidence=confidence,
            trend_state=trend_state,
            reasons=reasons,
            stop_loss=stop_loss,
            take_profit_1=take_profit_1,
            take_profit_2=take_profit_2,
            risk_reward_ratio=rr_ratio,
            metrics=metrics
        )
