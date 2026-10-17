# Aslan Trading Signal Engine ⚡

An institutional-grade, multi-indicator quantitative trading signal engine and interactive web terminal built with **FastAPI**, **Pandas/NumPy**, **CCXT**, and **TradingView Lightweight Charts**.

---

## 🚀 Key Features

### 1. Vectorized Technical Indicators Engine (`engine/indicators.py`)
- **Exponential Moving Averages (EMA)**: 9, 21, 50, 200 periods with Golden & Death Cross detection.
- **Relative Strength Index (RSI)**: 14-period Wilder's smoothed RSI with dynamic overbought (70) / oversold (30) zones and reversal momentum hooks.
- **MACD (Moving Average Convergence Divergence)**: MACD line (12/26), Signal line (9), and accelerating/decelerating Histogram flips.
- **Bollinger Bands**: 20-period, 2-std dev bands with Upper, Middle, Lower, Bandwidth, and %B metrics for mean-reversion tags and breakout squeezes.
- **Average True Range (ATR)**: Dynamic 14-period volatility gauge for automatic risk sizing and adaptive Stop-Loss / Take-Profit targets.
- **Supertrend**: ATR-based trend filter (10, 3.0) for identifying macro regime switches.
- **Volume SMA & Relative Volume**: Detects institutional volume spikes (≥ 1.5x 20-period SMA).

### 2. Multi-Indicator Confluence Evaluator (`engine/confluence.py`)
- Evaluates trend, momentum, volatility, and volume indicators concurrently.
- Computes a normalized **Confluence Score (-100 to +100)**:
  - `STRONG_BUY` (Score ≥ 55)
  - `BUY` (Score ≥ 25)
  - `NEUTRAL` (Score between -25 and +25)
  - `SELL` (Score ≤ -25)
  - `STRONG_SELL` (Score ≤ -55)
- **Dynamic Risk Engine**: Automatically calculates recommended Entry, Stop-Loss (1.5x ATR), Take-Profit 1 (1.5R), and Take-Profit 2 (2.5R).
- Generates a transparent list of exact reasons triggering the verdict (e.g. *"Fresh Golden EMA 9/21 cross"*, *"RSI Oversold 26.4"*, *"Supertrend Flipped Bullish"*).

### 3. Market Data & Streaming Hub (`engine/data_feed.py` & `main.py`)
- **CCXT integration**: Direct connection to Binance, Bybit, Coinbase, Kraken, etc.
- **Synthetic Microstructure Fallback**: If offline or rate-limited, automatically generates realistic market price action with drift and volatility, ensuring 100% reliable local testing anytime.
- **Real-Time WebSocket Server (`/ws`)**: Streams 2-second ticks, updated candles, and confluence score updates directly to clients.

### 4. Interactive Web Terminal (`static/`)
- **TradingView Lightweight Charts**: Interactive candlesticks, EMA 9/21 overlays, Bollinger Bands, volume bars, dynamic SL/TP price lines, and signal arrow markers.
- **Live Ticker Watchlist**: Real-time ticker bar across `BTC/USDT`, `ETH/USDT`, `SOL/USDT`, `BNB/USDT`, `XRP/USDT`, `DOGE/USDT` with 24h change & live price pulsing.
- **Audio Chime Alerts**: Web Audio API synthesizer for instant audio notification when high-confidence signals trigger.
- **Strategy Backtesting Lab**: In-browser simulator computing Win Rate, Net Profit, Profit Factor, Max Drawdown, interactive Portfolio Equity Curve, and chronological trade execution logs.
- **Live Strategy Tuning Drawer**: Sliders to adjust indicator weights and ATR multipliers with instant runtime application.

---

## 🛠️ Quick Start

### 1. Activate Environment & Run Server

```powershell
# Activate Python virtual environment
.\.venv\Scripts\Activate.ps1

# Run the FastAPI server
python main.py
```

Or using `uvicorn`:
```powershell
.\.venv\Scripts\uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

### 2. Access Dashboard

Open your web browser and navigate to:
```
http://127.0.0.1:8000
```

---

## 📡 API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Web Trading Terminal Dashboard |
| `GET` | `/api/markets` | Watchlist symbols with prices, 24h % change, and latest verdict |
| `GET` | `/api/candles?symbol=BTC/USDT&timeframe=15m` | Historical OHLCV candles, computed indicators, and active signal |
| `GET` | `/api/signals/latest` | Latest confluence signals across all watched pairs |
| `POST` | `/api/backtest` | Run historical backtesting simulation with custom capital & risk parameters |
| `GET` | `/api/strategy/config` | Retrieve current strategy weights and risk multipliers |
| `POST` | `/api/strategy/config` | Update indicator weights live without server restarts |
| `WS` | `/ws` | Real-time WebSocket feed for price ticks and instant alerts |
