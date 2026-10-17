/**
 * Aslan Trading Signal Engine - Interactive Client App
 * Manages TradingView Lightweight Charts, WebSocket real-time updates,
 * Confluence metrics, dynamic risk lines, and strategy backtesting.
 */

// Global State
let chart = null;
let candleSeries = null;
let volumeSeries = null;
let ema9Series = null;
let ema21Series = null;
let bbUpperSeries = null;
let bbLowerSeries = null;

let backtestChart = null;
let equityLineSeries = null;

let activeSymbol = "BTC/USDT";
let activeTimeframe = "15m";
let lastPrice = 0;
let ws = null;
let audioEnabled = true;
let priceLines = [];

// Indicator visibility toggles
const indicatorVisibility = {
  ema9: true,
  ema21: true,
  bb: false,
  volume: true
};

// DOM Elements
const symbolTitleEl = document.getElementById("activeSymbolTitle");
const symbolPriceEl = document.getElementById("activeSymbolPrice");
const verdictBadgeEl = document.getElementById("verdictBadge");
const meterFillEl = document.getElementById("meterFill");
const meterScoreEl = document.getElementById("meterScore");
const meterConfidenceEl = document.getElementById("meterConfidence");
const trendStateEl = document.getElementById("trendState");
const riskRewardEl = document.getElementById("riskRewardRatio");
const entryPriceEl = document.getElementById("entryPriceVal");
const stopLossEl = document.getElementById("stopLossVal");
const tp1El = document.getElementById("tp1Val");
const tp2El = document.getElementById("tp2Val");
const rsiValEl = document.getElementById("rsiVal");
const macdValEl = document.getElementById("macdVal");
const atrValEl = document.getElementById("atrVal");
const relVolValEl = document.getElementById("relVolVal");
const reasonsListEl = document.getElementById("reasonsList");
const watchlistBarEl = document.getElementById("watchlistBar");
const wsStatusDot = document.getElementById("wsStatusDot");
const wsStatusText = document.getElementById("wsStatusText");

// Initialize TradingView Chart
function initMainChart() {
  const container = document.getElementById("tvChartViewport");
  if (!container) return;
  container.innerHTML = "";

  chart = LightweightCharts.createChart(container, {
    width: container.clientWidth,
    height: container.clientHeight,
    layout: {
      background: { color: "#090d16" },
      textColor: "#94a3b8",
      fontSize: 12,
      fontFamily: "'JetBrains Mono', 'Inter', monospace",
    },
    grid: {
      vertLines: { color: "rgba(255, 255, 255, 0.04)" },
      horzLines: { color: "rgba(255, 255, 255, 0.04)" },
    },
    crosshair: {
      mode: LightweightCharts.CrosshairMode.Normal,
      vertLine: { color: "rgba(56, 189, 248, 0.4)", width: 1, style: 2 },
      horzLine: { color: "rgba(56, 189, 248, 0.4)", width: 1, style: 2 },
    },
    rightPriceScale: {
      borderColor: "rgba(255, 255, 255, 0.08)",
      scaleMargins: { top: 0.1, bottom: 0.2 },
    },
    timeScale: {
      borderColor: "rgba(255, 255, 255, 0.08)",
      timeVisible: true,
      secondsVisible: false,
    },
  });

  // Candlestick Series
  candleSeries = chart.addCandlestickSeries({
    upColor: "#10b981",
    downColor: "#f43f5e",
    borderVisible: false,
    wickUpColor: "#10b981",
    wickDownColor: "#f43f5e",
  });

  // Volume Series
  volumeSeries = chart.addHistogramSeries({
    color: "#26a69a",
    priceFormat: { type: "volume" },
    priceScaleId: "",
    scaleMargins: { top: 0.8, bottom: 0 },
  });

  // EMA 9 & 21
  ema9Series = chart.addLineSeries({
    color: "#38bdf8",
    lineWidth: 2,
    priceLineVisible: false,
    title: "EMA 9",
  });

  ema21Series = chart.addLineSeries({
    color: "#fb923c",
    lineWidth: 2,
    priceLineVisible: false,
    title: "EMA 21",
  });

  // Bollinger Bands
  bbUpperSeries = chart.addLineSeries({
    color: "#a855f7",
    lineWidth: 1,
    lineStyle: 2,
    priceLineVisible: false,
    title: "BB Upper",
  });

  bbLowerSeries = chart.addLineSeries({
    color: "#a855f7",
    lineWidth: 1,
    lineStyle: 2,
    priceLineVisible: false,
    title: "BB Lower",
  });

  // Resize handling
  window.addEventListener("resize", () => {
    if (chart && container) {
      chart.applyOptions({
        width: container.clientWidth,
        height: container.clientHeight,
      });
    }
    if (backtestChart) {
      const btContainer = document.getElementById("equityChartViewport");
      if (btContainer) {
        backtestChart.applyOptions({
          width: btContainer.clientWidth,
          height: btContainer.clientHeight,
        });
      }
    }
  });
}

// Fetch Candles and Update Chart
async function loadCandles(symbol, timeframe) {
  try {
    const res = await fetch(`/api/candles?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&limit=160`);
    const data = await res.json();
    if (!data || !data.candles || data.candles.length === 0) return;

    const candles = data.candles;
    candleSeries.setData(candles);

    // Volume data
    const volData = candles.map(c => ({
      time: c.time,
      value: c.volume,
      color: c.close >= c.open ? "rgba(16, 185, 129, 0.25)" : "rgba(244, 63, 94, 0.25)",
    }));
    volumeSeries.setData(volData);

    // Indicator series data
    ema9Series.setData(candles.map(c => ({ time: c.time, value: c.ema_9 })));
    ema21Series.setData(candles.map(c => ({ time: c.time, value: c.ema_21 })));
    bbUpperSeries.setData(candles.map(c => ({ time: c.time, value: c.bb_upper })));
    bbLowerSeries.setData(candles.map(c => ({ time: c.time, value: c.bb_lower })));

    chart.timeScale().fitContent();

    // Update signal UI
    if (data.signal) {
      updateSignalUI(data.signal);
    }

    lastPrice = candles[candles.length - 1].close;
    updateActiveSymbolHeader(symbol, lastPrice);
  } catch (err) {
    console.error("Error loading candles:", err);
  }
}

// Update Active Header Price
function updateActiveSymbolHeader(symbol, price) {
  symbolTitleEl.textContent = symbol;
  const oldPrice = parseFloat(symbolPriceEl.dataset.price || price);
  symbolPriceEl.textContent = `$${price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  symbolPriceEl.dataset.price = price;

  symbolPriceEl.classList.remove("price-up", "price-down");
  if (price > oldPrice) {
    symbolPriceEl.classList.add("price-up");
  } else if (price < oldPrice) {
    symbolPriceEl.classList.add("price-down");
  }
}

// Update Dynamic Price Lines (Entry, SL, TP1, TP2)
function updatePriceLines(sig) {
  // Clear existing lines
  priceLines.forEach(line => candleSeries.removePriceLine(line));
  priceLines = [];

  if (!sig || sig.verdict === "NEUTRAL") return;

  const isBuy = sig.verdict.includes("BUY");

  // Stop Loss Line
  const slLine = candleSeries.createPriceLine({
    price: sig.stop_loss,
    color: "#f43f5e",
    lineWidth: 2,
    lineStyle: LightweightCharts.LineStyle.Dashed,
    axisLabelVisible: true,
    title: `SL: $${sig.stop_loss}`,
  });
  priceLines.push(slLine);

  // Take Profit 1 Line
  const tp1Line = candleSeries.createPriceLine({
    price: sig.take_profit_1,
    color: "#10b981",
    lineWidth: 2,
    lineStyle: LightweightCharts.LineStyle.Dashed,
    axisLabelVisible: true,
    title: `TP1: $${sig.take_profit_1}`,
  });
  priceLines.push(tp1Line);

  // Take Profit 2 Line
  const tp2Line = candleSeries.createPriceLine({
    price: sig.take_profit_2,
    color: "#34d399",
    lineWidth: 2,
    lineStyle: LightweightCharts.LineStyle.Dotted,
    axisLabelVisible: true,
    title: `TP2: $${sig.take_profit_2}`,
  });
  priceLines.push(tp2Line);
}

// Update Chart Markers
function updateChartMarkers(sig) {
  if (!candleSeries || !sig) return;

  const markers = [];
  if (sig.verdict.includes("BUY")) {
    markers.push({
      time: Math.floor(Date.now() / 1000),
      position: "belowBar",
      color: "#10b981",
      shape: "arrowUp",
      text: `${sig.verdict} (${sig.score}%)`,
      size: 2,
    });
  } else if (sig.verdict.includes("SELL")) {
    markers.push({
      time: Math.floor(Date.now() / 1000),
      position: "aboveBar",
      color: "#f43f5e",
      shape: "arrowDown",
      text: `${sig.verdict} (${sig.score}%)`,
      size: 2,
    });
  }
  candleSeries.setMarkers(markers);
}

// Update Confluence Signal UI
function updateSignalUI(sig) {
  if (!sig) return;

  // 1. Verdict badge
  verdictBadgeEl.textContent = sig.verdict.replace("_", " ");
  verdictBadgeEl.className = `verdict-badge ${sig.verdict}`;

  // 2. Confluence Score & Meter
  const score = sig.score; // -100 to 100
  meterScoreEl.textContent = `${score > 0 ? "+" : ""}${score}%`;
  meterConfidenceEl.textContent = `Confidence: ${(sig.confidence * 100).toFixed(0)}%`;

  // Position meter fill: center is 50%
  const widthPct = Math.abs(score) / 2;
  if (score >= 0) {
    meterFillEl.style.left = "50%";
    meterFillEl.style.width = `${widthPct}%`;
    meterFillEl.style.background = "linear-gradient(90deg, #10b981, #34d399)";
  } else {
    meterFillEl.style.left = `${50 - widthPct}%`;
    meterFillEl.style.width = `${widthPct}%`;
    meterFillEl.style.background = "linear-gradient(90deg, #fb7185, #f43f5e)";
  }

  // 3. Stats
  trendStateEl.textContent = sig.trend_state;
  trendStateEl.style.color = sig.trend_state === "BULLISH" ? "var(--bull-green)" : sig.trend_state === "BEARISH" ? "var(--bear-red)" : "var(--neutral-gray)";
  riskRewardEl.textContent = `1 : ${sig.risk_reward_ratio}`;

  // 4. Dynamic Risk
  entryPriceEl.textContent = `$${sig.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  stopLossEl.textContent = `$${sig.stop_loss.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  tp1El.textContent = `$${sig.take_profit_1.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  tp2El.textContent = `$${sig.take_profit_2.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;

  // 5. Indicator telemetry
  if (sig.metrics) {
    rsiValEl.textContent = sig.metrics.rsi;
    rsiValEl.style.color = sig.metrics.rsi <= 30 ? "var(--bull-green)" : sig.metrics.rsi >= 70 ? "var(--bear-red)" : "#fff";
    
    macdValEl.textContent = sig.metrics.macd_hist;
    macdValEl.style.color = sig.metrics.macd_hist >= 0 ? "var(--bull-green)" : "var(--bear-red)";

    atrValEl.textContent = `$${sig.metrics.atr}`;
    relVolValEl.textContent = `${sig.metrics.rel_vol}x`;
  }

  // 6. Reasons list
  reasonsListEl.innerHTML = "";
  if (sig.reasons && sig.reasons.length > 0) {
    sig.reasons.forEach(r => {
      const li = document.createElement("li");
      const isBull = r.toLowerCase().includes("bull") || r.toLowerCase().includes("golden") || r.toLowerCase().includes("oversold") || r.toLowerCase().includes("lower band");
      const isBear = r.toLowerCase().includes("bear") || r.toLowerCase().includes("death") || r.toLowerCase().includes("overbought") || r.toLowerCase().includes("upper band");
      li.className = `reason-item ${isBull ? "bull" : isBear ? "bear" : ""}`;
      li.innerHTML = `<span>${isBull ? "🟢" : isBear ? "🔴" : "⚡"}</span> <span>${r}</span>`;
      reasonsListEl.appendChild(li);
    });
  } else {
    reasonsListEl.innerHTML = `<li class="reason-item"><span>⚖️</span> <span>Balanced market momentum; waiting for breakout confluence.</span></li>`;
  }

  updatePriceLines(sig);
  updateChartMarkers(sig);

  // Play audio alert on strong trigger
  if (audioEnabled && (sig.verdict === "STRONG_BUY" || sig.verdict === "STRONG_SELL")) {
    playAudioBeep(sig.verdict === "STRONG_BUY" ? 784 : 440);
  }
}

// Audio Chime Generator using Web Audio API
function playAudioBeep(freq = 600) {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, ctx.currentTime);
    gain.gain.setValueAtTime(0.06, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.35);
  } catch (e) {
    // Audio context may be blocked before first user gesture
  }
}

// Watchlist Rendering
function renderWatchlist(markets) {
  watchlistBarEl.innerHTML = "";
  markets.forEach(m => {
    const card = document.createElement("div");
    card.className = `ticker-card ${m.symbol === activeSymbol ? "active" : ""}`;
    card.id = `ticker-${m.symbol.replace("/", "_")}`;

    const changeClass = m.change_24h >= 0 ? "bull-green" : "bear-red";
    const tagClass = `tag-${m.verdict.toLowerCase().replace("_", "-")}`;

    card.innerHTML = `
      <div>
        <div class="ticker-symbol">${m.symbol}</div>
        <div class="ticker-price" id="price-${m.symbol.replace("/", "_")}">$${m.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}</div>
      </div>
      <div style="display:flex; flex-direction:column; align-items:flex-end; gap:3px;">
        <span class="ticker-change" style="color: ${m.change_24h >= 0 ? 'var(--bull-green)' : 'var(--bear-red)'}; font-family:var(--font-mono)">${m.change_24h >= 0 ? "+" : ""}${m.change_24h}%</span>
        <span class="ticker-tag ${tagClass}">${m.verdict.replace("_", " ")}</span>
      </div>
    `;

    card.addEventListener("click", () => {
      document.querySelectorAll(".ticker-card").forEach(c => c.classList.remove("active"));
      card.classList.add("active");
      activeSymbol = m.symbol;
      loadCandles(activeSymbol, activeTimeframe);
    });

    watchlistBarEl.appendChild(card);
  });
}

// WebSocket Connection Management
function connectWebSocket() {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${protocol}//${window.location.host}/ws`;

  ws = new WebSocket(wsUrl);

  ws.onopen = () => {
    wsStatusDot.style.background = "var(--bull-green)";
    wsStatusDot.style.boxShadow = "0 0 8px var(--bull-green)";
    wsStatusText.textContent = "Engine Connected (Live 2s)";
  };

  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === "SNAPSHOT") {
        if (msg.signals && msg.signals[activeSymbol]) {
          updateSignalUI(msg.signals[activeSymbol]);
        }
      } else if (msg.type === "TICK") {
        // Update watchlist price
        const tickerPriceEl = document.getElementById(`price-${msg.symbol.replace("/", "_")}`);
        if (tickerPriceEl) {
          tickerPriceEl.textContent = `$${msg.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
        }

        // If ticker is currently active symbol, update candle series live!
        if (msg.symbol === activeSymbol && candleSeries) {
          candleSeries.update(msg.candle);
          if (volumeSeries) {
            volumeSeries.update({
              time: msg.candle.time,
              value: msg.candle.volume,
              color: msg.candle.close >= msg.candle.open ? "rgba(16, 185, 129, 0.25)" : "rgba(244, 63, 94, 0.25)",
            });
          }
          if (ema9Series && msg.candle.ema_9) {
            ema9Series.update({ time: msg.candle.time, value: msg.candle.ema_9 });
          }
          if (ema21Series && msg.candle.ema_21) {
            ema21Series.update({ time: msg.candle.time, value: msg.candle.ema_21 });
          }
          updateActiveSymbolHeader(msg.symbol, msg.price);
          updateSignalUI(msg.signal);
        }
      }
    } catch (err) {
      console.error("WS Parse error:", err);
    }
  };

  ws.onclose = () => {
    wsStatusDot.style.background = "var(--bear-red)";
    wsStatusDot.style.boxShadow = "0 0 8px var(--bear-red)";
    wsStatusText.textContent = "Reconnecting...";
    setTimeout(connectWebSocket, 2000);
  };
}

// Load Initial Markets Watchlist
async function loadMarkets() {
  try {
    const res = await fetch("/api/markets");
    const data = await res.json();
    if (data && data.markets) {
      renderWatchlist(data.markets);
    }
  } catch (e) {
    console.error("Failed loading markets:", e);
  }
}

// Timeframe Selector handlers
document.querySelectorAll(".tf-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tf-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    activeTimeframe = btn.dataset.tf;
    loadCandles(activeSymbol, activeTimeframe);
  });
});

// Indicator Toggle handlers
document.querySelectorAll(".toggle-pill").forEach(pill => {
  pill.addEventListener("click", () => {
    const ind = pill.dataset.ind;
    indicatorVisibility[ind] = !indicatorVisibility[ind];
    pill.classList.toggle("active", indicatorVisibility[ind]);

    if (ind === "ema9" && ema9Series) ema9Series.applyOptions({ visible: indicatorVisibility.ema9 });
    if (ind === "ema21" && ema21Series) ema21Series.applyOptions({ visible: indicatorVisibility.ema21 });
    if (ind === "bb" && bbUpperSeries && bbLowerSeries) {
      bbUpperSeries.applyOptions({ visible: indicatorVisibility.bb });
      bbLowerSeries.applyOptions({ visible: indicatorVisibility.bb });
    }
    if (ind === "volume" && volumeSeries) volumeSeries.applyOptions({ visible: indicatorVisibility.volume });
  });
});

// Tab Navigation (Live Terminal vs Backtesting Lab)
document.querySelectorAll(".nav-tab-btn").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".nav-tab-btn").forEach(t => t.classList.remove("active"));
    document.querySelectorAll(".tab-content").forEach(tc => tc.classList.remove("active"));

    tab.classList.add("active");
    const target = document.getElementById(tab.dataset.tab);
    if (target) target.classList.add("active");

    if (tab.dataset.tab === "backtestTab") {
      initBacktestChart();
      runBacktest();
    } else {
      setTimeout(() => {
        if (chart) chart.timeScale().fitContent();
      }, 50);
    }
  });
});

// Sound Toggle
const audioToggleBtn = document.getElementById("audioToggleBtn");
if (audioToggleBtn) {
  audioToggleBtn.addEventListener("click", () => {
    audioEnabled = !audioEnabled;
    audioToggleBtn.textContent = audioEnabled ? "🔊 Sound On" : "🔇 Sound Muted";
  });
}

// Strategy Config Modal
const configModal = document.getElementById("configModal");
const openConfigBtn = document.getElementById("openConfigBtn");
const closeConfigBtn = document.getElementById("closeConfigBtn");
const saveConfigBtn = document.getElementById("saveConfigBtn");

if (openConfigBtn) {
  openConfigBtn.addEventListener("click", async () => {
    try {
      const res = await fetch("/api/strategy/config");
      const cfg = await res.json();
      document.getElementById("sliderEma").value = cfg.weight_ema_cross;
      document.getElementById("valEma").textContent = cfg.weight_ema_cross;
      document.getElementById("sliderSupertrend").value = cfg.weight_supertrend;
      document.getElementById("valSupertrend").textContent = cfg.weight_supertrend;
      document.getElementById("sliderRsi").value = cfg.weight_rsi;
      document.getElementById("valRsi").textContent = cfg.weight_rsi;
      document.getElementById("sliderMacd").value = cfg.weight_macd;
      document.getElementById("valMacd").textContent = cfg.weight_macd;
      document.getElementById("sliderBollinger").value = cfg.weight_bollinger;
      document.getElementById("valBollinger").textContent = cfg.weight_bollinger;
      document.getElementById("sliderAtrSl").value = cfg.atr_sl_multiplier;
      document.getElementById("valAtrSl").textContent = cfg.atr_sl_multiplier;
    } catch (e) {}
    configModal.classList.add("active");
  });
}

if (closeConfigBtn) {
  closeConfigBtn.addEventListener("click", () => configModal.classList.remove("active"));
}

if (saveConfigBtn) {
  saveConfigBtn.addEventListener("click", async () => {
    const payload = {
      weight_ema_cross: parseFloat(document.getElementById("sliderEma").value),
      weight_supertrend: parseFloat(document.getElementById("sliderSupertrend").value),
      weight_rsi: parseFloat(document.getElementById("sliderRsi").value),
      weight_macd: parseFloat(document.getElementById("sliderMacd").value),
      weight_bollinger: parseFloat(document.getElementById("sliderBollinger").value),
      atr_sl_multiplier: parseFloat(document.getElementById("sliderAtrSl").value)
    };
    await fetch("/api/strategy/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    configModal.classList.remove("active");
    loadCandles(activeSymbol, activeTimeframe);
  });
}

// Sliders real-time display
document.querySelectorAll(".config-slider").forEach(slider => {
  slider.addEventListener("input", (e) => {
    const valEl = document.getElementById(e.target.dataset.valTarget);
    if (valEl) valEl.textContent = e.target.value;
  });
});

// Backtest Laboratory Logic
function initBacktestChart() {
  const container = document.getElementById("equityChartViewport");
  if (!container || backtestChart) return;

  backtestChart = LightweightCharts.createChart(container, {
    width: container.clientWidth,
    height: container.clientHeight,
    layout: {
      background: { color: "#090d16" },
      textColor: "#94a3b8",
      fontSize: 12,
      fontFamily: "'JetBrains Mono', 'Inter', monospace",
    },
    grid: {
      vertLines: { color: "rgba(255, 255, 255, 0.04)" },
      horzLines: { color: "rgba(255, 255, 255, 0.04)" },
    },
    rightPriceScale: {
      borderColor: "rgba(255, 255, 255, 0.08)",
    },
    timeScale: {
      borderColor: "rgba(255, 255, 255, 0.08)",
      timeVisible: true,
    },
  });

  equityLineSeries = backtestChart.addLineSeries({
    color: "#06b6d4",
    lineWidth: 3,
    title: "Portfolio Equity ($)",
  });
}

async function runBacktest() {
  const sym = document.getElementById("btSymbol").value;
  const tf = document.getElementById("btTimeframe").value;
  const capital = parseFloat(document.getElementById("btCapital").value || 10000);
  const risk = parseFloat(document.getElementById("btRisk").value || 2.0);
  const candles = parseInt(document.getElementById("btCandles").value || 250);

  const btn = document.getElementById("runBtBtn");
  btn.textContent = "Simulating...";
  btn.disabled = true;

  try {
    const res = await fetch("/api/backtest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        symbol: sym,
        timeframe: tf,
        candles_count: candles,
        initial_capital: capital,
        risk_per_trade_pct: risk
      })
    });
    const data = await res.json();

    // Populate KPIs
    document.getElementById("kpiNetProfit").textContent = `${data.net_profit >= 0 ? "+" : ""}$${data.net_profit.toLocaleString()} (${data.net_profit_pct}%)`;
    document.getElementById("kpiNetProfit").style.color = data.net_profit >= 0 ? "var(--bull-green)" : "var(--bear-red)";

    document.getElementById("kpiWinRate").textContent = `${data.win_rate}%`;
    document.getElementById("kpiWinRateSub").textContent = `${data.winning_trades}W / ${data.losing_trades}L (${data.total_trades} total)`;

    document.getElementById("kpiProfitFactor").textContent = data.profit_factor;
    document.getElementById("kpiMaxDrawdown").textContent = `${data.max_drawdown_pct}%`;
    document.getElementById("kpiFinalCapital").textContent = `$${data.final_capital.toLocaleString()}`;

    // Render Equity Curve
    if (equityLineSeries && data.equity_curve && data.equity_curve.length > 0) {
      const eqData = data.equity_curve.map(e => ({
        time: Math.floor(e.timestamp / 1000),
        value: e.equity
      }));
      equityLineSeries.setData(eqData);
      backtestChart.timeScale().fitContent();
    }

    // Render Trades Table
    const tableBody = document.getElementById("tradesTableBody");
    tableBody.innerHTML = "";
    if (data.trades && data.trades.length > 0) {
      data.trades.forEach(t => {
        const row = document.createElement("tr");
        const outcomeClass = t.outcome.includes("WIN") ? "tag-buy" : "tag-sell";
        row.innerHTML = `
          <td>#${t.id}</td>
          <td><span class="ticker-tag ${t.side === 'LONG' ? 'tag-buy' : 'tag-sell'}">${t.side}</span></td>
          <td>$${t.entry_price}</td>
          <td>$${t.exit_price}</td>
          <td style="color:${t.pnl >= 0 ? 'var(--bull-green)' : 'var(--bear-red)'}">${t.pnl >= 0 ? '+' : ''}$${t.pnl} (${t.pnl_pct}%)</td>
          <td><span class="ticker-tag ${outcomeClass}">${t.outcome}</span></td>
          <td>$${t.balance.toLocaleString()}</td>
        `;
        tableBody.appendChild(row);
      });
    } else {
      tableBody.innerHTML = `<tr><td colspan="7" style="text-align:center; color:var(--text-dim); padding:20px;">No trades triggered with current parameters.</td></tr>`;
    }
  } catch (err) {
    console.error("Backtest error:", err);
  } finally {
    btn.textContent = "Run Backtest";
    btn.disabled = false;
  }
}

const runBtBtn = document.getElementById("runBtBtn");
if (runBtBtn) {
  runBtBtn.addEventListener("click", runBacktest);
}

// Initial Boot
window.addEventListener("DOMContentLoaded", async () => {
  initMainChart();
  await loadMarkets();
  await loadCandles(activeSymbol, activeTimeframe);
  connectWebSocket();
});
