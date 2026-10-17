"""
Fast Strategy Backtester.
Evaluates historical candles using the confluence rules and computes comprehensive
trading performance: Win Rate, Profit Factor, Max Drawdown, Equity Curve, and Trade Logs.
"""
from typing import Dict, List, Any, Optional
import pandas as pd
import numpy as np
from engine.indicators import compute_all_indicators
from engine.confluence import ConfluenceEngine, ConfluenceConfig


class BacktestResult:
    def __init__(self, initial_capital: float = 10000.0):
        self.initial_capital = initial_capital
        self.final_capital = initial_capital
        self.net_profit = 0.0
        self.net_profit_pct = 0.0
        self.total_trades = 0
        self.winning_trades = 0
        self.losing_trades = 0
        self.win_rate = 0.0
        self.profit_factor = 0.0
        self.max_drawdown_pct = 0.0
        self.equity_curve: List[Dict[str, Any]] = []
        self.trades: List[Dict[str, Any]] = []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "initial_capital": round(self.initial_capital, 2),
            "final_capital": round(self.final_capital, 2),
            "net_profit": round(self.net_profit, 2),
            "net_profit_pct": round(self.net_profit_pct, 2),
            "total_trades": self.total_trades,
            "winning_trades": self.winning_trades,
            "losing_trades": self.losing_trades,
            "win_rate": round(self.win_rate, 2),
            "profit_factor": round(self.profit_factor, 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 2),
            "equity_curve": self.equity_curve,
            "trades": self.trades[-50:]  # Latest 50 trades for clean presentation
        }


class StrategyBacktester:
    def __init__(self, confluence_engine: Optional[ConfluenceEngine] = None):
        self.engine = confluence_engine or ConfluenceEngine()

    def run(self, df: pd.DataFrame, symbol: str, timeframe: str, initial_capital: float = 10000.0, risk_per_trade_pct: float = 2.0) -> Dict[str, Any]:
        """
        Runs backtest across the dataframe.
        """
        if len(df) < 50:
            return BacktestResult(initial_capital).to_dict()

        # Ensure indicators are computed
        if 'ema_9' not in df.columns:
            df = compute_all_indicators(df)

        capital = initial_capital
        peak_capital = capital
        max_dd = 0.0

        equity_curve = [{"timestamp": int(df.iloc[0]['timestamp']), "equity": round(capital, 2)}]
        trades = []
        gross_profit = 0.0
        gross_loss = 0.0

        in_trade = False
        trade_side = None  # "LONG" or "SHORT"
        entry_price = 0.0
        entry_ts = 0
        sl_price = 0.0
        tp1_price = 0.0
        tp2_price = 0.0
        pos_size_units = 0.0

        # We start evaluation from index 30 to allow indicator warm-up
        for i in range(30, len(df)):
            curr = df.iloc[i]
            ts = int(curr['timestamp'])
            high = float(curr['high'])
            low = float(curr['low'])
            close = float(curr['close'])

            # 1. If currently in a position, check exit conditions on this bar
            if in_trade:
                exit_triggered = False
                exit_price = 0.0
                outcome = ""
                pnl = 0.0

                if trade_side == "LONG":
                    # Check Take Profit 2
                    if high >= tp2_price:
                        exit_price = tp2_price
                        outcome = "WIN_TP2"
                        exit_triggered = True
                    # Check Take Profit 1
                    elif high >= tp1_price:
                        exit_price = tp1_price
                        outcome = "WIN_TP1"
                        exit_triggered = True
                    # Check Stop Loss
                    elif low <= sl_price:
                        exit_price = sl_price
                        outcome = "LOSS_SL"
                        exit_triggered = True

                    if exit_triggered:
                        pnl = (exit_price - entry_price) * pos_size_units

                elif trade_side == "SHORT":
                    # Check Take Profit 2
                    if low <= tp2_price:
                        exit_price = tp2_price
                        outcome = "WIN_TP2"
                        exit_triggered = True
                    # Check Take Profit 1
                    elif low <= tp1_price:
                        exit_price = tp1_price
                        outcome = "WIN_TP1"
                        exit_triggered = True
                    # Check Stop Loss
                    elif high >= sl_price:
                        exit_price = sl_price
                        outcome = "LOSS_SL"
                        exit_triggered = True

                    if exit_triggered:
                        pnl = (entry_price - exit_price) * pos_size_units

                if exit_triggered:
                    capital += pnl
                    if capital > peak_capital:
                        peak_capital = capital
                    dd = ((peak_capital - capital) / peak_capital) * 100.0 if peak_capital > 0 else 0
                    if dd > max_dd:
                        max_dd = dd

                    if pnl > 0:
                        gross_profit += pnl
                    else:
                        gross_loss += abs(pnl)

                    pnl_pct = (pnl / (entry_price * pos_size_units)) * 100.0 if pos_size_units > 0 else 0.0

                    trades.append({
                        "id": len(trades) + 1,
                        "side": trade_side,
                        "entry_time": entry_ts,
                        "exit_time": ts,
                        "entry_price": round(entry_price, 4),
                        "exit_price": round(exit_price, 4),
                        "pnl": round(pnl, 2),
                        "pnl_pct": round(pnl_pct, 2),
                        "outcome": outcome,
                        "balance": round(capital, 2)
                    })

                    equity_curve.append({"timestamp": ts, "equity": round(capital, 2)})
                    in_trade = False
                    continue  # Can evaluate next trade on next candle

            # 2. If not in a position, evaluate signal on previous slice up to i
            if not in_trade:
                sub_df = df.iloc[:i+1]
                sig = self.engine.evaluate(sub_df, symbol, timeframe)
                if not sig:
                    continue

                if "BUY" in sig.verdict:
                    in_trade = True
                    trade_side = "LONG"
                    entry_price = close
                    entry_ts = ts
                    sl_price = sig.stop_loss
                    tp1_price = sig.take_profit_1
                    tp2_price = sig.take_profit_2

                    risk_amount = capital * (risk_per_trade_pct / 100.0)
                    sl_dist = abs(entry_price - sl_price)
                    pos_size_units = (risk_amount / sl_dist) if sl_dist > 0 else (capital * 0.1 / entry_price)

                elif "SELL" in sig.verdict:
                    in_trade = True
                    trade_side = "SHORT"
                    entry_price = close
                    entry_ts = ts
                    sl_price = sig.stop_loss
                    tp1_price = sig.take_profit_1
                    tp2_price = sig.take_profit_2

                    risk_amount = capital * (risk_per_trade_pct / 100.0)
                    sl_dist = abs(sl_price - entry_price)
                    pos_size_units = (risk_amount / sl_dist) if sl_dist > 0 else (capital * 0.1 / entry_price)

        total_trades = len(trades)
        wins = sum(1 for t in trades if t['pnl'] > 0)
        losses = sum(1 for t in trades if t['pnl'] <= 0)
        win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (99.0 if gross_profit > 0 else 1.0)
        net_profit = capital - initial_capital
        net_profit_pct = (net_profit / initial_capital) * 100.0

        result = BacktestResult(initial_capital)
        result.final_capital = capital
        result.net_profit = net_profit
        result.net_profit_pct = net_profit_pct
        result.total_trades = total_trades
        result.winning_trades = wins
        result.losing_trades = losses
        result.win_rate = win_rate
        result.profit_factor = profit_factor
        result.max_drawdown_pct = max_dd
        result.equity_curve = equity_curve
        result.trades = trades

        return result.to_dict()
