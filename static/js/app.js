/**
 * Aslan Trading Signal Engine + Stock Intelligence (intel/) Client App
 * Manages TradingView Lightweight Charts, WebSocket real-time updates,
 * Multi-horizon NSE Stock Intel scorecards, Why waterfall, Macro board,
 * Sources health, and Strategy / Calibration Backtesting.
 */

// Global Chart & App State
const ASLAN_CFG = window.ASLAN_CONFIG || {};
const API_BASE = (ASLAN_CFG.apiBase || "").trim().replace(/\/+$/, "");

function apiUrl(path) {
  return API_BASE ? `${API_BASE}${path}` : path;
}

function wsEndpointUrl() {
  if (ASLAN_CFG.wsBase && ASLAN_CFG.wsBase.trim()) {
    const clean = ASLAN_CFG.wsBase.trim().replace(/\/+$/, "");
    return clean.endsWith("/ws") ? clean : `${clean}/ws`;
  }
  if (API_BASE) {
    const u = new URL(API_BASE, window.location.origin);
    const proto = u.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${u.host}/ws`;
  }
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/ws`;
}

let chart = null;
let candleSeries = null;
let volumeSeries = null;
let ema9Series = null;
let ema21Series = null;
let bbUpperSeries = null;
let bbLowerSeries = null;

let backtestChart = null;
let equityLineSeries = null;

let activeMarketFilter = "nse";
let activeSymbol = "RELIANCE";
let activeTimeframe = "1d";
let lastPrice = 0;
let lastTechnicalVerdict = null;
let ws = null;
let audioEnabled = true;
let priceLines = [];

// Intel state
let activeIntelSymbol = "RELIANCE";
let activeExplainHorizon = "1D";
let intelConfigCache = null;
let intelRefreshTimer = null;
let feedRefreshTimer = null;
let hasAutoRunBacktest = false;

function scheduleIntelRefresh(symbol = activeIntelSymbol) {
  if (intelRefreshTimer) clearTimeout(intelRefreshTimer);
  intelRefreshTimer = setTimeout(() => {
    intelRefreshTimer = null;
    if (document.getElementById("stockIntelTab").classList.contains("active")) {
      loadStockIntel(symbol, false);
    }
  }, 900);
}

function scheduleFeedRefresh() {
  if (feedRefreshTimer) clearTimeout(feedRefreshTimer);
  feedRefreshTimer = setTimeout(() => {
    feedRefreshTimer = null;
    if (document.getElementById("macroHealthTab").classList.contains("active")) {
      loadGlobalFeed();
    }
  }, 900);
}

const indicatorVisibility = {
  ema9: true,
  ema21: true,
  bb: false,
  volume: true,
};

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function currencyPrefix(symbol) {
  return symbol && symbol.includes("/") ? "$" : "₹";
}

function chipClassForVerdict(verdict) {
  if (!verdict) return "neutral";
  if (verdict.includes("BUY")) return "bull";
  if (verdict.includes("SELL")) return "bear";
  return "neutral";
}

function adminHeaders(extra = {}) {
  const headers = { "Content-Type": "application/json", ...extra };
  const key = (sessionStorage.getItem("aslan_admin_key") || "").trim();
  if (key) {
    headers["Authorization"] = `Bearer ${key}`;
  }
  return headers;
}

function updateDataQualityBadge(quality) {
  const el = document.getElementById("dataQualityBadge");
  if (!el) return;
  const q = (quality || "LIVE").toUpperCase();
  el.textContent = q;
  el.className = `dq-badge ${q}`;
  el.title = q === "SIMULATED"
    ? "Synthetic fallback active (dev/offline)"
    : q === "STALE"
      ? "Live feed unavailable (ALLOW_SYNTHETIC_FALLBACK=false)"
      : "Live market data feed";
}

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

  candleSeries = chart.addCandlestickSeries({
    upColor: "#10b981",
    downColor: "#f43f5e",
    borderVisible: false,
    wickUpColor: "#10b981",
    wickDownColor: "#f43f5e",
  });

  volumeSeries = chart.addHistogramSeries({
    color: "#26a69a",
    priceFormat: { type: "volume" },
    priceScaleId: "",
    scaleMargins: { top: 0.8, bottom: 0 },
  });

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

  bbUpperSeries = chart.addLineSeries({
    color: "#a855f7",
    lineWidth: 1,
    lineStyle: 2,
    priceLineVisible: false,
    visible: indicatorVisibility.bb,
    title: "BB Upper",
  });

  bbLowerSeries = chart.addLineSeries({
    color: "#a855f7",
    lineWidth: 1,
    lineStyle: 2,
    priceLineVisible: false,
    visible: indicatorVisibility.bb,
    title: "BB Lower",
  });

  window.addEventListener("resize", () => {
    if (chart && container && container.clientWidth > 0 && container.clientHeight > 0) {
      chart.applyOptions({
        width: container.clientWidth,
        height: container.clientHeight,
      });
    }
    if (backtestChart) {
      const btContainer = document.getElementById("equityChartViewport");
      if (btContainer && btContainer.clientWidth > 0 && btContainer.clientHeight > 0) {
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
    const res = await fetch(apiUrl(`/api/candles?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&limit=160`));
    if (res.status === 503) {
      updateDataQualityBadge("STALE");
      verdictBadgeEl.textContent = "FEED STALE";
      verdictBadgeEl.className = "verdict-badge NEUTRAL";
      return;
    }
    const data = await res.json();
    if (!data || !data.candles || data.candles.length === 0) return;

    updateDataQualityBadge(data.data_quality || "LIVE");

    const candles = data.candles;
    candleSeries.setData(candles);

    const volData = candles.map(c => ({
      time: c.time,
      value: c.volume,
      color: c.close >= c.open ? "rgba(16, 185, 129, 0.25)" : "rgba(244, 63, 94, 0.25)",
    }));
    volumeSeries.setData(volData);

    ema9Series.setData(candles.map(c => ({ time: c.time, value: c.ema_9 })));
    ema21Series.setData(candles.map(c => ({ time: c.time, value: c.ema_21 })));
    bbUpperSeries.setData(candles.map(c => ({ time: c.time, value: c.bb_upper })));
    bbLowerSeries.setData(candles.map(c => ({ time: c.time, value: c.bb_lower })));

    chart.timeScale().fitContent();

    if (data.signal) {
      updateSignalUI(data.signal);
    }

    renderTerminalIntelCard(symbol, data.intel_scorecards || null);

    lastPrice = candles[candles.length - 1].close;
    updateActiveSymbolHeader(symbol, lastPrice);
  } catch (err) {
    console.error("Error loading candles:", err);
  }
}

function renderTerminalIntelCard(symbol, scorecards) {
  const card = document.getElementById("terminalIntelCard");
  if (!card) return;
  if (!scorecards || (symbol && symbol.includes("/"))) {
    card.style.display = "none";
    return;
  }
  card.style.display = "block";

  const horizonsEl = document.getElementById("terminalIntelHorizons");
  const groupsEl = document.getElementById("terminalIntelGroups");
  const summaryEl = document.getElementById("terminalIntelSummary");

  horizonsEl.innerHTML = ["1D", "1W", "2W"].map(h => {
    const sc = scorecards[h];
    if (!sc) return "";
    const color = sc.score > 0 ? "var(--bull-green)" : sc.score < 0 ? "var(--bear-red)" : "var(--text-muted)";
    return `
      <div class="ti-hbox">
        <div style="font-size:0.68rem; color:var(--text-dim); font-family:var(--font-mono);">${h}</div>
        <div style="font-size:1.15rem; font-weight:800; color:${color}; font-family:var(--font-mono);">${sc.score >= 0 ? "+" : ""}${sc.score}</div>
        <div style="font-size:0.65rem; font-weight:700; color:${color};">${escapeHtml(sc.base_verdict.replace("_", " "))}</div>
        <div style="font-size:0.64rem; color:var(--text-dim);">Conf ${sc.confidence}%</div>
      </div>
    `;
  }).join("");

  const c1d = scorecards["1D"] || scorecards["1W"];
  if (c1d && c1d.group_scores) {
    groupsEl.innerHTML = Object.entries(c1d.group_scores)
      .filter(([, val]) => val !== null && val !== undefined)
      .map(([g, val]) => {
        const cls = val > 0 ? "var(--bull-green)" : val < 0 ? "var(--bear-red)" : "var(--text-muted)";
        return `<span class="badge-mini" style="color:${cls}">${escapeHtml(g)}: ${val >= 0 ? "+" : ""}${Number(val).toFixed(0)}</span>`;
      })
      .join("");
    const topContribs = (c1d.contributions || []).slice(0, 2).map(c => escapeHtml(c.title || c.type)).join(" · ");
    summaryEl.innerHTML = `1D Band: <span style="font-family:var(--font-mono);">[${c1d.band_low_pct}%, +${c1d.band_high_pct}%]</span>${topContribs ? ` · ${topContribs}` : ""}`;
  } else {
    groupsEl.innerHTML = "";
    summaryEl.textContent = "";
  }
}

function updateActiveSymbolHeader(symbol, price) {
  const pfx = currencyPrefix(symbol);
  symbolTitleEl.textContent = symbol;
  const oldPrice = parseFloat(symbolPriceEl.dataset.price || price);
  symbolPriceEl.textContent = `${pfx}${price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  symbolPriceEl.dataset.price = price;

  symbolPriceEl.classList.remove("price-up", "price-down");
  if (price > oldPrice) {
    symbolPriceEl.classList.add("price-up");
  } else if (price < oldPrice) {
    symbolPriceEl.classList.add("price-down");
  }
}

function updatePriceLines(sig) {
  priceLines.forEach(line => candleSeries.removePriceLine(line));
  priceLines = [];

  if (!sig || sig.verdict === "NEUTRAL") return;
  const pfx = currencyPrefix(sig.symbol || activeSymbol);

  const slLine = candleSeries.createPriceLine({
    price: sig.stop_loss,
    color: "#f43f5e",
    lineWidth: 2,
    lineStyle: LightweightCharts.LineStyle.Dashed,
    axisLabelVisible: true,
    title: `SL: ${pfx}${sig.stop_loss}`,
  });
  priceLines.push(slLine);

  const tp1Line = candleSeries.createPriceLine({
    price: sig.take_profit_1,
    color: "#10b981",
    lineWidth: 2,
    lineStyle: LightweightCharts.LineStyle.Dashed,
    axisLabelVisible: true,
    title: `TP1: ${pfx}${sig.take_profit_1}`,
  });
  priceLines.push(tp1Line);

  const tp2Line = candleSeries.createPriceLine({
    price: sig.take_profit_2,
    color: "#34d399",
    lineWidth: 2,
    lineStyle: LightweightCharts.LineStyle.Dotted,
    axisLabelVisible: true,
    title: `TP2: ${pfx}${sig.take_profit_2}`,
  });
  priceLines.push(tp2Line);
}

function updateChartMarkers(sig) {
  if (!candleSeries || !sig) return;

  const markerTime = sig.timestamp
    ? Math.floor(sig.timestamp / 1000)
    : Math.floor(Date.now() / 1000);
  const markers = [];
  if (sig.verdict.includes("BUY")) {
    markers.push({
      time: markerTime,
      position: "belowBar",
      color: "#10b981",
      shape: "arrowUp",
      text: `${sig.verdict} (${sig.score}%)`,
      size: 2,
    });
  } else if (sig.verdict.includes("SELL")) {
    markers.push({
      time: markerTime,
      position: "aboveBar",
      color: "#f43f5e",
      shape: "arrowDown",
      text: `${sig.verdict} (${sig.score}%)`,
      size: 2,
    });
  }
  candleSeries.setMarkers(markers);
}

function updateSignalUI(sig) {
  if (!sig) return;
  const pfx = currencyPrefix(sig.symbol || activeSymbol);

  verdictBadgeEl.textContent = sig.verdict.replace("_", " ");
  verdictBadgeEl.className = `verdict-badge ${sig.verdict}`;

  const score = sig.score;
  meterScoreEl.textContent = `${score > 0 ? "+" : ""}${score}%`;
  meterConfidenceEl.textContent = `Confidence: ${(sig.confidence * 100).toFixed(0)}%`;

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

  trendStateEl.textContent = sig.trend_state;
  trendStateEl.style.color = sig.trend_state === "BULLISH" ? "var(--bull-green)" : sig.trend_state === "BEARISH" ? "var(--bear-red)" : "var(--neutral-gray)";
  riskRewardEl.textContent = `1 : ${sig.risk_reward_ratio}`;

  entryPriceEl.textContent = `${pfx}${sig.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  stopLossEl.textContent = `${pfx}${sig.stop_loss.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  tp1El.textContent = `${pfx}${sig.take_profit_1.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
  tp2El.textContent = `${pfx}${sig.take_profit_2.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;

  if (sig.metrics) {
    rsiValEl.textContent = sig.metrics.rsi;
    rsiValEl.style.color = sig.metrics.rsi <= 30 ? "var(--bull-green)" : sig.metrics.rsi >= 70 ? "var(--bear-red)" : "#fff";
    macdValEl.textContent = sig.metrics.macd_hist;
    macdValEl.style.color = sig.metrics.macd_hist >= 0 ? "var(--bull-green)" : "var(--bear-red)";
    atrValEl.textContent = `${pfx}${sig.metrics.atr}`;
    relVolValEl.textContent = `${sig.metrics.rel_vol}x`;
  }

  reasonsListEl.innerHTML = "";
  if (sig.reasons && sig.reasons.length > 0) {
    sig.reasons.forEach(r => {
      const li = document.createElement("li");
      const isBull = r.toLowerCase().includes("bull") || r.toLowerCase().includes("golden") || r.toLowerCase().includes("oversold") || r.toLowerCase().includes("lower band");
      const isBear = r.toLowerCase().includes("bear") || r.toLowerCase().includes("death") || r.toLowerCase().includes("overbought") || r.toLowerCase().includes("upper band");
      li.className = `reason-item ${isBull ? "bull" : isBear ? "bear" : ""}`;
      li.innerHTML = `<span>${isBull ? "🟢" : isBear ? "🔴" : "⚡"}</span> <span>${escapeHtml(r)}</span>`;
      reasonsListEl.appendChild(li);
    });
  } else {
    reasonsListEl.innerHTML = `<li class="reason-item"><span>⚖️</span> <span>Balanced market momentum; waiting for breakout confluence.</span></li>`;
  }

  updatePriceLines(sig);
  updateChartMarkers(sig);

  if (
    audioEnabled &&
    lastTechnicalVerdict !== sig.verdict &&
    (sig.verdict === "STRONG_BUY" || sig.verdict === "STRONG_SELL")
  ) {
    playAudioBeep(sig.verdict === "STRONG_BUY" ? 784 : 440);
  }
  lastTechnicalVerdict = sig.verdict;
}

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
  } catch (e) {}
}

// Watchlist Rendering (NSE Equities primary + optional Crypto)
function renderCombinedWatchlist(markets) {
  watchlistBarEl.innerHTML = "";

  (markets || []).forEach(item => {
    if (item.market === "CRYPTO") {
      const card = document.createElement("div");
      card.className = `ticker-card ${item.symbol === activeSymbol ? "active" : ""}`;
      card.id = `ticker-${item.symbol.replace("/", "_")}`;
      const tagClass = `tag-${(item.verdict || "NEUTRAL").toLowerCase().replace("_", "-")}`;

      card.innerHTML = `
        <div>
          <div class="ticker-symbol">${escapeHtml(item.symbol)}</div>
          <div class="ticker-price" id="price-${item.symbol.replace("/", "_")}">$${item.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}</div>
        </div>
        <div style="display:flex; flex-direction:column; align-items:flex-end; gap:3px;">
          <span class="ticker-change" style="color: ${item.change_24h >= 0 ? 'var(--bull-green)' : 'var(--bear-red)'}; font-family:var(--font-mono)">${item.change_24h >= 0 ? "+" : ""}${item.change_24h}%</span>
          <span class="ticker-tag ${tagClass}">${escapeHtml((item.verdict || "NEUTRAL").replace("_", " "))}</span>
        </div>
      `;

      card.addEventListener("click", () => {
        document.querySelectorAll(".ticker-card").forEach(c => c.classList.remove("active"));
        card.classList.add("active");
        activeSymbol = item.symbol;
        lastTechnicalVerdict = null;
        if (activeTimeframe === "1d" || activeTimeframe === "4h") {
          activeTimeframe = "15m";
          document.querySelectorAll(".tf-btn[data-tf]").forEach(b => b.classList.toggle("active", b.dataset.tf === "15m"));
        }
        loadCandles(activeSymbol, activeTimeframe);
      });
      watchlistBarEl.appendChild(card);
      return;
    }

    // NSE Equity card with 1D / 1W / 2W Intel chips
    const card = document.createElement("div");
    card.className = `ticker-card ${item.symbol === activeSymbol ? "active" : ""}`;
    card.id = `ticker-nse-${item.symbol}`;
    const h = item.horizons || {};
    const chipHtml = ["1D", "1W", "2W"]
      .map(hor => {
        const info = h[hor] || { verdict: "NEUTRAL", score: 0 };
        const cls = chipClassForVerdict(info.verdict);
        return `<span class="h-chip ${cls}" id="chip-${item.symbol}-${hor}" title="${hor}: ${info.verdict} (${info.score})">${hor}:${info.score >= 0 ? "+" : ""}${info.score}</span>`;
      })
      .join("");

    card.innerHTML = `
      <div>
        <div class="ticker-symbol">${escapeHtml(item.symbol)} <span style="font-size:0.65rem;color:var(--accent-cyan);">NSE</span></div>
        <div class="ticker-price" id="price-nse-${item.symbol}">₹${item.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</div>
      </div>
      <div style="display:flex; flex-direction:column; align-items:flex-end; gap:3px;">
        <span class="ticker-change" style="color: ${item.change_24h >= 0 ? 'var(--bull-green)' : 'var(--bear-red)'}; font-family:var(--font-mono)">${item.change_24h >= 0 ? "+" : ""}${item.change_24h}%</span>
        <div class="horizon-chips-row">${chipHtml}</div>
      </div>
    `;

    card.addEventListener("click", () => {
      document.querySelectorAll(".ticker-card").forEach(c => c.classList.remove("active"));
      card.classList.add("active");
      activeSymbol = item.symbol;
      activeIntelSymbol = item.symbol;
      lastTechnicalVerdict = null;
      const sel = document.getElementById("intelSymbolSelect");
      if (sel) sel.value = item.symbol;

      if (activeTimeframe === "1m" || activeTimeframe === "5m") {
        activeTimeframe = "1d";
        document.querySelectorAll(".tf-btn[data-tf]").forEach(b => b.classList.toggle("active", b.dataset.tf === "1d"));
      }
      loadCandles(activeSymbol, activeTimeframe);
      if (document.getElementById("stockIntelTab").classList.contains("active")) {
        loadStockIntel(activeIntelSymbol);
      }
    });
    watchlistBarEl.appendChild(card);
  });
}

async function loadMarkets() {
  try {
    const res = await fetch(apiUrl(`/api/markets?market=${encodeURIComponent(activeMarketFilter)}`));
    const data = await res.json();
    renderCombinedWatchlist(data.markets || []);
  } catch (e) {
    console.error("Failed loading markets:", e);
  }
}

// WebSocket Connection Management
function connectWebSocket() {
  const wsUrl = wsEndpointUrl();
  ws = new WebSocket(wsUrl);

  ws.onopen = () => {
    wsStatusDot.style.background = "var(--bull-green)";
    wsStatusDot.style.boxShadow = "0 0 8px var(--bull-green)";
    wsStatusText.textContent = "Engine Connected (Live)";
  };

  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === "SNAPSHOT") {
        if (msg.signals && msg.signals[activeSymbol]) {
          updateSignalUI(msg.signals[activeSymbol]);
        }
        if (msg.intel_scorecards && msg.intel_scorecards[activeSymbol]) {
          renderTerminalIntelCard(activeSymbol, msg.intel_scorecards[activeSymbol]);
        }
      } else if (msg.type === "TICK") {
        const pfx = currencyPrefix(msg.symbol);
        const tickerPriceEl = msg.symbol.includes("/")
          ? document.getElementById(`price-${msg.symbol.replace("/", "_")}`)
          : document.getElementById(`price-nse-${msg.symbol}`);
        if (tickerPriceEl) {
          tickerPriceEl.textContent = `${pfx}${msg.price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: msg.symbol.includes("/") ? 4 : 2 })}`;
        }
        // Only live-update candlestick chart when BOTH symbol and timeframe match
        if (msg.symbol === activeSymbol && msg.timeframe === activeTimeframe && candleSeries) {
          updateDataQualityBadge(msg.data_quality || "LIVE");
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
      } else if (msg.type === "intel_score_update") {
        const sym = msg.symbol;
        const cards = msg.scorecards || {};
        ["1D", "1W", "2W"].forEach(hor => {
          const chip = document.getElementById(`chip-${sym}-${hor}`);
          if (chip && cards[hor]) {
            chip.textContent = `${hor}:${cards[hor].score >= 0 ? "+" : ""}${cards[hor].score}`;
            chip.className = `h-chip ${chipClassForVerdict(cards[hor].base_verdict)}`;
          }
        });
        if (audioEnabled && cards["1D"] && Math.abs(msg.delta_1d || 0) >= 20 && cards["1D"].confidence >= 60) {
          playAudioBeep(cards["1D"].score >= 0 ? 880 : 392);
        }
        if (sym === activeSymbol) {
          renderTerminalIntelCard(sym, cards);
        }
        if (sym === activeIntelSymbol && document.getElementById("stockIntelTab").classList.contains("active")) {
          scheduleIntelRefresh(sym);
        }
      } else if (msg.type === "intel_event") {
        if (document.getElementById("macroHealthTab").classList.contains("active")) {
          scheduleFeedRefresh();
        }
        const evSym = msg.event && msg.event.symbol;
        if (
          document.getElementById("stockIntelTab").classList.contains("active") &&
          (!evSym || evSym === activeIntelSymbol)
        ) {
          scheduleIntelRefresh(activeIntelSymbol);
        }
      } else if (msg.type === "intel_events_batch") {
        if (document.getElementById("macroHealthTab").classList.contains("active")) {
          scheduleFeedRefresh();
        }
        const batchSyms = msg.symbols || [];
        if (
          document.getElementById("stockIntelTab").classList.contains("active") &&
          (batchSyms.length === 0 || batchSyms.includes(activeIntelSymbol))
        ) {
          scheduleIntelRefresh(activeIntelSymbol);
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

// =========================================================
// Stock Intel (NSE) Tab Logic
// =========================================================
async function populateIntelCompanies() {
  const selectEl = document.getElementById("intelSymbolSelect");
  if (!selectEl || selectEl.options.length > 0) return;
  try {
    const res = await fetch(apiUrl("/api/intel/companies"));
    const data = await res.json();
    (data.companies || []).forEach(c => {
      const opt = document.createElement("option");
      opt.value = c.symbol;
      opt.textContent = `${c.symbol} — ${c.name} (${c.sector})`;
      selectEl.appendChild(opt);
    });
    selectEl.value = activeIntelSymbol;
    selectEl.addEventListener("change", () => {
      activeIntelSymbol = selectEl.value;
      loadStockIntel(activeIntelSymbol);
    });
  } catch (err) {
    console.error("Failed populating NSE companies:", err);
  }
}

async function loadStockIntel(symbol, forceRefresh = false) {
  try {
    const refreshParam = forceRefresh ? "&refresh=true" : "&refresh=false";
    const [stockRes, explainRes, eventsRes, calRes] = await Promise.all([
      fetch(apiUrl(`/api/intel/stock/${encodeURIComponent(symbol)}?horizons=1D,1W,2W${refreshParam}`)),
      fetch(apiUrl(`/api/intel/stock/${encodeURIComponent(symbol)}/explain?horizon=${activeExplainHorizon}`)),
      fetch(apiUrl(`/api/intel/stock/${encodeURIComponent(symbol)}/events`)),
      fetch(apiUrl(`/api/intel/calendar?symbol=${encodeURIComponent(symbol)}`)),
    ]);
    const stockData = await stockRes.json();
    const explainData = await explainRes.json();
    const eventsData = await eventsRes.json();
    const calData = await calRes.json();

    const comp = stockData.company || {};
    document.getElementById("intelCompanyName").textContent = `${symbol} — ${comp.name || symbol}`;
    const card1d = (stockData.scorecards || {})["1D"];
    document.getElementById("intelCompanyMeta").textContent =
      `Sector: ${comp.sector || "—"} · Price: ₹${stockData.price || "—"} · As of: ${card1d ? card1d.as_of_ist : "—"} · Config: ${explainData.config_hash || "—"}`;

    renderHorizonCards(stockData.scorecards || {});
    renderUpcomingStrip(calData.events || []);
    renderExplainWaterfall(explainData);
    renderEventTimeline(eventsData.events || [], explainData.contributions || []);
  } catch (err) {
    console.error("Error loading Stock Intel:", err);
  }
}

function renderHorizonCards(scorecards) {
  const grid = document.getElementById("intelHorizonsGrid");
  grid.innerHTML = "";
  ["1D", "1W", "2W"].forEach(h => {
    const sc = scorecards[h];
    if (!sc) return;
    const widthPct = Math.abs(sc.score) / 2;
    const fillStyle = sc.score >= 0
      ? `left:50%; width:${widthPct}%; background:linear-gradient(90deg, #10b981, #34d399);`
      : `left:${50 - widthPct}%; width:${widthPct}%; background:linear-gradient(90deg, #fb7185, #f43f5e);`;
    const scoreColor = sc.score > 0 ? "var(--bull-green)" : sc.score < 0 ? "var(--bear-red)" : "var(--text-muted)";

    const flags = sc.flags || {};
    const flagPills = [];
    if (flags.untradable) flagPills.push(`<span class="flag-pill danger">UNTRADABLE</span>`);
    if (flags.auditor_override) flagPills.push(`<span class="flag-pill danger">AUDITOR OVERRIDE</span>`);
    if (flags.event_risk) flagPills.push(`<span class="flag-pill">EVENT RISK</span>`);
    if (flags.liquidity_flag) flagPills.push(`<span class="flag-pill danger">ASM/T2T LIQUIDITY</span>`);
    if (flags.circuit) flagPills.push(`<span class="flag-pill danger">CIRCUIT</span>`);
    if (flags.rumour_present) flagPills.push(`<span class="flag-pill">RUMOUR PRESENT</span>`);
    if (flags.fno_ban) flagPills.push(`<span class="flag-pill">F&amp;O BAN</span>`);
    if (flags.expiry_day) flagPills.push(`<span class="flag-pill">EXPIRY DAY</span>`);
    if (flags.market_closed) flagPills.push(`<span class="flag-pill">AS OF LAST CLOSE</span>`);
    if (flags.stale_groups && flags.stale_groups.length > 0) {
      flagPills.push(`<span class="flag-pill">STALE: ${escapeHtml(flags.stale_groups.join(","))}</span>`);
    }

    const card = document.createElement("div");
    card.className = "glass-panel horizon-card";
    card.innerHTML = `
      <div class="horizon-card-head">
        <span class="horizon-label">${h} HORIZON</span>
        <span class="verdict-badge ${escapeHtml(sc.base_verdict)}" style="font-size:0.85rem; padding:4px 10px; margin:0;">${escapeHtml(sc.verdict.replace(/_/g, " "))}</span>
      </div>
      <div class="horizon-score-row">
        <span class="horizon-score-num" style="color:${scoreColor}">${sc.score >= 0 ? "+" : ""}${sc.score}</span>
        <span style="font-family:var(--font-mono); font-size:0.8rem; color:var(--text-muted);">Conf: <b>${sc.confidence}%</b> · Cov: ${(sc.coverage * 100).toFixed(0)}%</span>
      </div>
      <div class="meter-track"><div class="meter-fill" style="${fillStyle}"></div></div>
      <div class="horizon-band-box">
        <span>Exp Move: <b style="color:${scoreColor}">${sc.exp_move_pct >= 0 ? "+" : ""}${sc.exp_move_pct}%</b></span>
        <span>Band: [${sc.band_low_pct >= 0 ? "+" : ""}${sc.band_low_pct}%, ${sc.band_high_pct >= 0 ? "+" : ""}${sc.band_high_pct}%]</span>
      </div>
      <div class="flags-row">${flagPills.join("") || '<span style="font-size:0.72rem; color:var(--text-dim);">No active risk flags</span>'}</div>
    `;
    grid.appendChild(card);
  });
}

function renderUpcomingStrip(calEvents) {
  const strip = document.getElementById("intelUpcomingStrip");
  strip.innerHTML = "";
  if (!calEvents || calEvents.length === 0) {
    strip.innerHTML = `<div style="font-size:0.8rem; color:var(--text-dim);">No scheduled catalysts in next 14 days.</div>`;
    return;
  }
  calEvents.forEach(ev => {
    const pill = document.createElement("div");
    pill.className = `upcoming-pill imp-${ev.importance || 1}`;
    pill.innerHTML = `
      <div style="display:flex; justify-content:space-between; font-family:var(--font-mono); font-size:0.72rem; color:var(--accent-cyan);">
        <span>${escapeHtml(ev.date)}</span>
        <span>Imp ${ev.importance || 1} · ${escapeHtml(ev.scope.toUpperCase())}</span>
      </div>
      <div style="font-size:0.78rem; font-weight:600; margin-top:4px; color:var(--text-main);">${escapeHtml(ev.title || ev.type)}</div>
    `;
    strip.appendChild(pill);
  });
}

function renderExplainWaterfall(explain) {
  document.getElementById("explainHorizonLabel").textContent = explain.horizon || activeExplainHorizon;
  document.getElementById("explainSummarySub").textContent = `Score: ${explain.score} · Conf: ${explain.confidence}%`;

  const wfEl = document.getElementById("intelWaterfallBars");
  wfEl.innerHTML = "";
  (explain.waterfall || []).forEach(row => {
    const val = row.weighted_contribution || 0;
    const rawScore = row.score === null || row.score === undefined ? "—" : row.score.toFixed(1);
    const pct = Math.min(50, Math.abs(val) * 1.2);
    const barStyle = val >= 0
      ? `left:50%; width:${pct}%; background:var(--bull-green);`
      : `left:${50 - pct}%; width:${pct}%; background:var(--bear-red);`;
    const rowEl = document.createElement("div");
    rowEl.className = "wf-row";
    rowEl.innerHTML = `
      <span><b>${escapeHtml(row.group)}</b> <span style="color:var(--text-dim); font-size:0.68rem;">(${(row.weight * 100).toFixed(0)}%)</span></span>
      <div class="wf-track"><div class="wf-bar" style="${barStyle}"></div></div>
      <span style="text-align:right; color:${val >= 0 ? 'var(--bull-green)' : 'var(--bear-red)'}">${val >= 0 ? "+" : ""}${val.toFixed(2)} <span style="color:var(--text-dim); font-size:0.65rem;">[${rawScore}]</span></span>
    `;
    wfEl.appendChild(rowEl);
  });

  const cList = document.getElementById("intelContribList");
  cList.innerHTML = "";
  const contribs = explain.contributions || [];
  if (contribs.length === 0) {
    cList.innerHTML = `<div style="font-size:0.78rem; color:var(--text-dim);">No event/macro contributions above threshold yet.</div>`;
    return;
  }
  contribs.forEach(c => {
    const cls = c.impact >= 0 ? "bull" : "bear";
    const titleHtml = c.source_url
      ? `<a href="${escapeHtml(c.source_url)}" target="_blank" rel="noopener" style="color:var(--accent-cyan); text-decoration:none;">${escapeHtml(c.title || c.type)} ↗</a>`
      : escapeHtml(c.title || c.type);
    const item = document.createElement("div");
    item.className = `contrib-item ${cls}`;
    item.innerHTML = `
      <div style="display:flex; justify-content:space-between; gap:8px;">
        <div><span class="badge-mini">${escapeHtml(c.group)}</span> <b>${escapeHtml(c.type)}</b></div>
        <span style="font-family:var(--font-mono); font-weight:700; color:${c.impact >= 0 ? 'var(--bull-green)' : 'var(--bear-red)'}">${c.impact >= 0 ? "+" : ""}${c.impact.toFixed(2)}</span>
      </div>
      <div style="margin-top:3px;">${titleHtml}</div>
      <div class="formula-line">raw=${c.raw} × rel=${c.rel} × rlb=${c.rlb} × dec=${c.dec} × hm=${c.hm} × rem=${c.rem}</div>
    `;
    cList.appendChild(item);
  });
}

function renderEventTimeline(events, contribs) {
  const listEl = document.getElementById("intelTimelineList");
  listEl.innerHTML = "";
  if (!events || events.length === 0) {
    listEl.innerHTML = `<div style="font-size:0.78rem; color:var(--text-dim);">No company/sector events ingested for this symbol yet. Use the form below or wait for RSS pollers.</div>`;
    return;
  }
  const remById = {};
  (contribs || []).forEach(c => {
    remById[c.event_id] = c.rem;
  });

  events.slice(0, 30).forEach(ev => {
    const cls = ev.direction > 0 ? "bull" : ev.direction < 0 ? "bear" : "";
    const rem = remById[ev.event_id];
    const pricedInPct = rem !== undefined ? Math.round((1 - rem) * 100) : 0;
    const item = document.createElement("div");
    item.className = `timeline-item ${cls}`;
    const linkPart = ev.source_url
      ? `<a href="${escapeHtml(ev.source_url)}" target="_blank" rel="noopener" style="color:var(--accent-cyan); text-decoration:none;">Source ↗</a>`
      : "";
    item.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
        <div>
          <span class="badge-mini">${escapeHtml(ev.tier)}</span>
          <span class="badge-mini">${escapeHtml(ev.type)}</span>
          ${ev.is_rumour ? '<span class="badge-mini rumour">RUMOUR</span>' : ""}
          ${pricedInPct > 0 ? `<span class="badge-mini">PRICED-IN ${pricedInPct}%</span>` : ""}
        </div>
        <span style="font-family:var(--font-mono); font-size:0.7rem; color:var(--text-dim);">${escapeHtml(ev.published_at.slice(0, 16).replace("T", " "))}</span>
      </div>
      <div style="margin-top:4px;">${escapeHtml(ev.title)} ${linkPart}</div>
    `;
    listEl.appendChild(item);
  });
}

// =========================================================
// Macro Board, Sector Heatmap & Sources Health Tab Logic
// =========================================================
async function loadMacroAndSourcesTab() {
  try {
    const [macroRes, secRes, healthRes] = await Promise.all([
      fetch(apiUrl("/api/intel/macro")),
      fetch(apiUrl("/api/intel/sectors/heatmap")),
      fetch(apiUrl("/api/intel/sources/health")),
    ]);
    const macroData = await macroRes.json();
    const secData = await secRes.json();
    const healthData = await healthRes.json();

    renderMacroBoard(macroData.macro || []);
    renderSectorHeatmap(secData.sectors || []);
    renderSourcesHealth(healthData.sources || []);
    loadGlobalFeed();
  } catch (err) {
    console.error("Failed loading Macro/Sources tab:", err);
  }
}

function renderMacroBoard(tiles) {
  const grid = document.getElementById("macroBoardGrid");
  grid.innerHTML = "";
  tiles.forEach(t => {
    const zColor = t.z_1d > 0.5 ? "var(--bull-green)" : t.z_1d < -0.5 ? "var(--bear-red)" : "var(--text-main)";
    const arrows = (t.affected_sectors || [])
      .map(a => `<span class="badge-mini" style="color:${a.impact_direction === 'UP' ? 'var(--bull-green)' : 'var(--bear-red)'}">${escapeHtml(a.sector)} ${a.impact_direction === 'UP' ? '↑' : '↓'}</span>`)
      .join("");
    const el = document.createElement("div");
    el.className = "macro-tile";
    el.innerHTML = `
      <div style="display:flex; justify-content:space-between; font-size:0.75rem; color:var(--text-muted);">
        <span><b>${escapeHtml(t.label)}</b></span>
        <span>${escapeHtml(t.group)}</span>
      </div>
      <div style="display:flex; justify-content:space-between; align-items:baseline; margin-top:6px; font-family:var(--font-mono);">
        <span style="font-size:1.15rem; font-weight:800;">${t.value} <span style="font-size:0.68rem; color:var(--text-dim);">${escapeHtml(t.unit)}</span></span>
        <span style="color:${zColor}; font-weight:700;">z1D: ${t.z_1d >= 0 ? "+" : ""}${t.z_1d.toFixed(2)}</span>
      </div>
      <div style="font-family:var(--font-mono); font-size:0.7rem; color:var(--text-dim); margin-top:2px;">z5D: ${t.z_5d >= 0 ? "+" : ""}${t.z_5d.toFixed(2)} · Δ1D: ${t.delta_1d >= 0 ? "+" : ""}${t.delta_1d}</div>
      <div class="macro-arrows">${arrows}</div>
    `;
    grid.appendChild(el);
  });
}

function renderSectorHeatmap(sectors) {
  const grid = document.getElementById("sectorHeatmapGrid");
  grid.innerHTML = "";
  sectors.forEach(s => {
    const sc = s.avg_score_1d || 0;
    const bg = sc >= 15
      ? "rgba(16, 185, 129, 0.2)"
      : sc <= -15
        ? "rgba(244, 63, 94, 0.2)"
        : "rgba(30, 41, 59, 0.6)";
    const color = sc >= 15 ? "var(--bull-green)" : sc <= -15 ? "var(--bear-red)" : "var(--text-main)";
    const cell = document.createElement("div");
    cell.className = "sector-cell";
    cell.style.background = bg;
    cell.innerHTML = `
      <div style="font-size:0.78rem; font-weight:700;">${escapeHtml(s.sector)}</div>
      <div style="font-family:var(--font-mono); font-size:1.05rem; font-weight:800; color:${color}; margin-top:4px;">${sc >= 0 ? "+" : ""}${sc}</div>
      <div style="font-size:0.68rem; color:var(--text-dim);">${s.stock_count} stocks</div>
    `;
    cell.addEventListener("click", () => loadSectorDetail(s.sector));
    grid.appendChild(cell);
  });
}

async function loadSectorDetail(sector) {
  const box = document.getElementById("sectorDetailBox");
  try {
    const res = await fetch(apiUrl(`/api/intel/sector/${encodeURIComponent(sector)}`));
    const data = await res.json();
    const movers = (data.stocks || [])
      .map(m => `<span class="badge-mini">${escapeHtml(m.symbol)}: ${m.score_1d >= 0 ? "+" : ""}${m.score_1d}</span>`)
      .join(" ");
    box.innerHTML = `<div><b>${escapeHtml(data.sector)}</b> (1D avg ${data.avg_score_1d}, 1W avg ${data.avg_score_1w}): ${movers}</div>`;
  } catch (err) {}
}

function renderSourcesHealth(sources) {
  const body = document.getElementById("sourcesHealthBody");
  body.innerHTML = "";
  sources.forEach(s => {
    const statusCls = s.status === "OK" ? "tag-buy" : s.status === "DISABLED" ? "tag-neutral" : "tag-sell";
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${escapeHtml(s.id)}</td>
      <td>${escapeHtml(s.tier)}</td>
      <td><span class="ticker-tag ${statusCls}">${escapeHtml(s.status)}</span></td>
      <td>${s.fail_count}</td>
      <td style="font-size:0.72rem; color:var(--text-dim);">${s.last_ok ? escapeHtml(s.last_ok.slice(0, 19).replace("T", " ")) : "—"}</td>
    `;
    body.appendChild(row);
  });
}

async function loadGlobalFeed() {
  const feedEl = document.getElementById("globalFeedList");
  try {
    const res = await fetch(apiUrl("/api/intel/feed?limit=25"));
    const data = await res.json();
    feedEl.innerHTML = "";
    if (!data.events || data.events.length === 0) {
      feedEl.innerHTML = `<div style="font-size:0.78rem; color:var(--text-dim);">No live events recorded yet.</div>`;
      return;
    }
    data.events.forEach(ev => {
      const div = document.createElement("div");
      div.className = `timeline-item ${ev.direction > 0 ? "bull" : ev.direction < 0 ? "bear" : ""}`;
      div.innerHTML = `<div><span class="badge-mini">${escapeHtml(ev.symbol || ev.sector || "MKT")}</span><span class="badge-mini">${escapeHtml(ev.type)}</span> ${escapeHtml(ev.title)}</div>`;
      feedEl.appendChild(div);
    });
  } catch (err) {}
}

// =========================================================
// Event Listeners & Modal / Tabs / Backtesting
// =========================================================
const openFullIntelBtn = document.getElementById("openFullIntelBtn");
if (openFullIntelBtn) {
  openFullIntelBtn.addEventListener("click", () => {
    if (!activeSymbol.includes("/")) {
      activeIntelSymbol = activeSymbol;
      const sel = document.getElementById("intelSymbolSelect");
      if (sel) sel.value = activeIntelSymbol;
    }
    const intelTabBtn = document.querySelector('.nav-tab-btn[data-tab="stockIntelTab"]');
    if (intelTabBtn) intelTabBtn.click();
  });
}

document.querySelectorAll(".mkt-btn").forEach(btn => {
  btn.addEventListener("click", async () => {
    document.querySelectorAll(".mkt-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    activeMarketFilter = btn.dataset.market;
    await loadMarkets();

    if (activeMarketFilter === "crypto" && !activeSymbol.includes("/")) {
      activeSymbol = "BTC/USDT";
      activeTimeframe = "15m";
      document.querySelectorAll(".tf-btn[data-tf]").forEach(b => b.classList.toggle("active", b.dataset.tf === "15m"));
      loadCandles(activeSymbol, activeTimeframe);
    } else if (activeMarketFilter === "nse" && activeSymbol.includes("/")) {
      activeSymbol = "RELIANCE";
      activeIntelSymbol = "RELIANCE";
      activeTimeframe = "1d";
      document.querySelectorAll(".tf-btn[data-tf]").forEach(b => b.classList.toggle("active", b.dataset.tf === "1d"));
      loadCandles(activeSymbol, activeTimeframe);
    }
  });
});

document.querySelectorAll(".tf-btn[data-tf]").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tf-btn[data-tf]").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    activeTimeframe = btn.dataset.tf;
    loadCandles(activeSymbol, activeTimeframe);
  });
});

document.querySelectorAll("[data-intel-h]").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-intel-h]").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    activeExplainHorizon = btn.dataset.intelH;
    loadStockIntel(activeIntelSymbol);
  });
});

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

document.querySelectorAll(".nav-tab-btn").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".nav-tab-btn").forEach(t => t.classList.remove("active"));
    document.querySelectorAll(".tab-content").forEach(tc => tc.classList.remove("active"));

    tab.classList.add("active");
    const target = document.getElementById(tab.dataset.tab);
    if (target) target.classList.add("active");

    if (tab.dataset.tab === "backtestTab") {
      initBacktestChart();
      const btContainer = document.getElementById("equityChartViewport");
      if (backtestChart && btContainer && btContainer.clientWidth > 0 && btContainer.clientHeight > 0) {
        backtestChart.applyOptions({ width: btContainer.clientWidth, height: btContainer.clientHeight });
      }
      if (!hasAutoRunBacktest) {
        hasAutoRunBacktest = true;
        runBacktest(true);
      }
    } else if (tab.dataset.tab === "stockIntelTab") {
      populateIntelCompanies().then(() => loadStockIntel(activeIntelSymbol, false));
    } else if (tab.dataset.tab === "macroHealthTab") {
      loadMacroAndSourcesTab();
    } else {
      setTimeout(() => {
        const container = document.getElementById("tvChartViewport");
        if (chart && container && container.clientWidth > 0 && container.clientHeight > 0) {
          chart.applyOptions({ width: container.clientWidth, height: container.clientHeight });
          chart.timeScale().fitContent();
        }
      }, 50);
    }
  });
});

const refreshIntelBtn = document.getElementById("refreshIntelBtn");
if (refreshIntelBtn) {
  refreshIntelBtn.addEventListener("click", () => loadStockIntel(activeIntelSymbol, true));
}

const ingestSubmitBtn = document.getElementById("ingestSubmitBtn");
if (ingestSubmitBtn) {
  ingestSubmitBtn.addEventListener("click", async () => {
    const src = document.getElementById("ingestSourceSelect").value;
    const titleInput = document.getElementById("ingestTitleInput");
    const title = titleInput.value.trim();
    if (!title) return;
    ingestSubmitBtn.disabled = true;
    try {
      const res = await fetch(apiUrl("/api/intel/ingest"), {
        method: "POST",
        headers: adminHeaders(),
        body: JSON.stringify({
          source_id: src,
          title: `${activeIntelSymbol}: ${title}`,
          body: title,
          symbol_hint: src === "pib" ? null : activeIntelSymbol,
        }),
      });
      if (res.status === 401 || res.status === 403 || res.status === 503) {
        alert("Admin Bearer key required or invalid. Set it in Strategy Rules -> Admin Bearer / API Key.");
        return;
      }
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        alert(errData.detail || `Ingest failed (HTTP ${res.status})`);
        return;
      }
      titleInput.value = "";
      await loadStockIntel(activeIntelSymbol, true);
      await loadMarkets();
    } finally {
      ingestSubmitBtn.disabled = false;
    }
  });
}

const audioToggleBtn = document.getElementById("audioToggleBtn");
if (audioToggleBtn) {
  audioToggleBtn.addEventListener("click", () => {
    audioEnabled = !audioEnabled;
    audioToggleBtn.textContent = audioEnabled ? "🔊 Sound On" : "🔇 Sound Muted";
  });
}

// Strategy & Intel Config Modal
const configModal = document.getElementById("configModal");
const openConfigBtn = document.getElementById("openConfigBtn");
const closeConfigBtn = document.getElementById("closeConfigBtn");
const saveConfigBtn = document.getElementById("saveConfigBtn");
const intelWeightHorizonSelect = document.getElementById("intelWeightHorizonSelect");

function renderIntelWeightSliders(horizon) {
  const container = document.getElementById("intelWeightSliders");
  if (!container || !intelConfigCache) return;
  const hw = (intelConfigCache.weights.horizon_weights || {})[horizon] || {};
  container.innerHTML = "";
  Object.entries(hw).forEach(([grp, val]) => {
    const row = document.createElement("div");
    row.className = "slider-row";
    row.innerHTML = `
      <div class="slider-label-row">
        <span>${escapeHtml(grp)} Group Weight</span>
        <span id="intelVal-${grp}" style="color:var(--accent-cyan); font-family:var(--font-mono);">${val}</span>
      </div>
      <input type="range" class="config-slider intel-group-slider" data-grp="${escapeHtml(grp)}" min="0" max="0.60" step="0.01" value="${val}">
    `;
    const slider = row.querySelector("input");
    slider.addEventListener("input", () => {
      row.querySelector(`#intelVal-${grp}`).textContent = slider.value;
    });
    container.appendChild(row);
  });
}

if (intelWeightHorizonSelect) {
  intelWeightHorizonSelect.addEventListener("change", () => {
    renderIntelWeightSliders(intelWeightHorizonSelect.value);
  });
}

if (openConfigBtn) {
  openConfigBtn.addEventListener("click", async () => {
    try {
      const [techRes, intelCfgRes] = await Promise.all([
        fetch(apiUrl("/api/strategy/config")),
        fetch(apiUrl("/api/intel/config")),
      ]);
      const cfg = await techRes.json();
      intelConfigCache = await intelCfgRes.json();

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

      renderIntelWeightSliders(intelWeightHorizonSelect.value);
      const adminInput = document.getElementById("adminApiKeyInput");
      if (adminInput) adminInput.value = sessionStorage.getItem("aslan_admin_key") || "";
    } catch (e) {}
    configModal.classList.add("active");
  });
}

if (closeConfigBtn) {
  closeConfigBtn.addEventListener("click", () => configModal.classList.remove("active"));
}

if (saveConfigBtn) {
  saveConfigBtn.addEventListener("click", async () => {
    const adminInput = document.getElementById("adminApiKeyInput");
    if (adminInput) {
      sessionStorage.setItem("aslan_admin_key", adminInput.value.trim());
    }
    const payload = {
      weight_ema_cross: parseFloat(document.getElementById("sliderEma").value),
      weight_supertrend: parseFloat(document.getElementById("sliderSupertrend").value),
      weight_rsi: parseFloat(document.getElementById("sliderRsi").value),
      weight_macd: parseFloat(document.getElementById("sliderMacd").value),
      weight_bollinger: parseFloat(document.getElementById("sliderBollinger").value),
      atr_sl_multiplier: parseFloat(document.getElementById("sliderAtrSl").value),
    };
    const r1 = await fetch(apiUrl("/api/strategy/config"), {
      method: "POST",
      headers: adminHeaders(),
      body: JSON.stringify(payload),
    });
    if (!r1.ok) {
      const err1 = await r1.json().catch(() => ({}));
      alert(err1.detail || `Strategy config update failed (HTTP ${r1.status}).`);
      return;
    }

    const selectedH = intelWeightHorizonSelect ? intelWeightHorizonSelect.value : "1D";
    const hWeights = {};
    document.querySelectorAll(".intel-group-slider").forEach(sl => {
      hWeights[sl.dataset.grp] = parseFloat(sl.value);
    });
    if (Object.keys(hWeights).length > 0) {
      const r2 = await fetch(apiUrl("/api/intel/config"), {
        method: "POST",
        headers: adminHeaders(),
        body: JSON.stringify({
          horizon_weights: { [selectedH]: hWeights },
          persist: false,
        }),
      });
      if (!r2.ok) {
        const err2 = await r2.json().catch(() => ({}));
        alert(err2.detail || `Intel config update failed (HTTP ${r2.status}).`);
        return;
      }
    }

    configModal.classList.remove("active");
    loadCandles(activeSymbol, activeTimeframe);
    if (document.getElementById("stockIntelTab").classList.contains("active")) {
      loadStockIntel(activeIntelSymbol);
    }
  });
}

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
    rightPriceScale: { borderColor: "rgba(255, 255, 255, 0.08)" },
    timeScale: { borderColor: "rgba(255, 255, 255, 0.08)", timeVisible: true },
  });

  equityLineSeries = backtestChart.addLineSeries({
    color: "#06b6d4",
    lineWidth: 3,
    title: "Portfolio Equity",
  });
}

async function runBacktest(silentAuth = false) {
  const sym = document.getElementById("btSymbol").value;
  const tf = document.getElementById("btTimeframe").value;
  const capital = parseFloat(document.getElementById("btCapital").value || 10000);
  const risk = parseFloat(document.getElementById("btRisk").value || 2.0);
  const candles = parseInt(document.getElementById("btCandles").value || 250);
  const pfx = currencyPrefix(sym);

  const btn = document.getElementById("runBtBtn");
  btn.textContent = "Simulating...";
  btn.disabled = true;

  try {
    const res = await fetch(apiUrl("/api/backtest"), {
      method: "POST",
      headers: adminHeaders(),
      body: JSON.stringify({
        symbol: sym,
        timeframe: tf,
        candles_count: candles,
        initial_capital: capital,
        risk_per_trade_pct: risk,
      }),
    });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      const detail = errData.detail || `Backtest failed (HTTP ${res.status})`;
      if (silentAuth && (res.status === 401 || res.status === 403 || res.status === 503)) {
        const tableBody = document.getElementById("tradesTableBody");
        if (tableBody) {
          tableBody.innerHTML = `<tr><td colspan="7" style="text-align:center; color:var(--text-dim); padding:20px;">Set Admin Bearer Key in Strategy Rules, then click Run Technical Backtest.</td></tr>`;
        }
        return;
      }
      alert(detail);
      return;
    }
    const data = await res.json();

    document.getElementById("kpiNetProfit").textContent = `${data.net_profit >= 0 ? "+" : ""}${pfx}${data.net_profit.toLocaleString()} (${data.net_profit_pct}%)`;
    document.getElementById("kpiNetProfit").style.color = data.net_profit >= 0 ? "var(--bull-green)" : "var(--bear-red)";
    document.getElementById("kpiWinRate").textContent = `${data.win_rate}%`;
    document.getElementById("kpiWinRateSub").textContent = `${data.winning_trades}W / ${data.losing_trades}L (${data.total_trades} total)`;
    document.getElementById("kpiProfitFactor").textContent = data.profit_factor;
    document.getElementById("kpiMaxDrawdown").textContent = `${data.max_drawdown_pct}%`;
    document.getElementById("kpiFinalCapital").textContent = `${pfx}${data.final_capital.toLocaleString()}`;

    if (equityLineSeries && data.equity_curve && data.equity_curve.length > 0) {
      const eqData = data.equity_curve.map(e => ({
        time: Math.floor(e.timestamp / 1000),
        value: e.equity,
      }));
      equityLineSeries.setData(eqData);
      backtestChart.timeScale().fitContent();
    }

    const tableBody = document.getElementById("tradesTableBody");
    tableBody.innerHTML = "";
    if (data.trades && data.trades.length > 0) {
      data.trades.forEach(t => {
        const row = document.createElement("tr");
        const outcomeClass = t.outcome.includes("WIN") ? "tag-buy" : "tag-sell";
        row.innerHTML = `
          <td>#${t.id}</td>
          <td><span class="ticker-tag ${t.side === 'LONG' ? 'tag-buy' : 'tag-sell'}">${escapeHtml(t.side)}</span></td>
          <td>${pfx}${t.entry_price}</td>
          <td>${pfx}${t.exit_price}</td>
          <td style="color:${t.pnl >= 0 ? 'var(--bull-green)' : 'var(--bear-red)'}">${t.pnl >= 0 ? '+' : ''}${pfx}${t.pnl} (${t.pnl_pct}%)</td>
          <td><span class="ticker-tag ${outcomeClass}">${escapeHtml(t.outcome)}</span></td>
          <td>${pfx}${t.balance.toLocaleString()}</td>
        `;
        tableBody.appendChild(row);
      });
    } else {
      tableBody.innerHTML = `<tr><td colspan="7" style="text-align:center; color:var(--text-dim); padding:20px;">No trades triggered with current parameters.</td></tr>`;
    }
  } catch (err) {
    console.error("Backtest error:", err);
  } finally {
    btn.textContent = "Run Technical Backtest";
    btn.disabled = false;
  }
}

async function runIntelCalibration() {
  const btn = document.getElementById("runIntelBtBtn");
  const card = document.getElementById("intelCalibrationCard");
  const body = document.getElementById("intelCalibrationBody");
  btn.textContent = "Calibrating...";
  btn.disabled = true;

  try {
    const res = await fetch(apiUrl("/api/intel/backtest"), {
      method: "POST",
      headers: adminHeaders(),
      body: JSON.stringify({
        symbols: ["RELIANCE", "TCS", "HDFCBANK", "ONGC", "BPCL"],
        candles_count: 140,
        horizons: ["1D", "1W", "2W"],
        run_walk_forward_tune: true,
        apply_tuned_weights: false,
      }),
    });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      alert(errData.detail || `Intel calibration failed (HTTP ${res.status})`);
      return;
    }
    const data = await res.json();
    const rep = data.report || {};
    card.style.display = "block";
    document.getElementById("intelBtConfigHash").textContent = `Run ${data.run_id} · Config ${rep.config_hash} · ${rep.total_observations} obs`;

    let html = `<div class="kpi-grid">`;
    ["1D", "1W", "2W"].forEach(h => {
      const hs = (rep.horizons || {})[h] || {};
      const t = (data.tuning || {})[h] || {};
      html += `
        <div class="glass-panel kpi-card">
          <span class="kpi-label">${h} Spearman IC (Excess)</span>
          <span class="kpi-value">${hs.spearman_ic_excess ?? 0}</span>
          <span class="kpi-sub">Raw IC: ${hs.spearman_ic_raw ?? 0} · Monotonic: ${hs.monotonic ? "Yes" : "No"} · OOS Tune: ${t.accepted ? "Improved" : "Kept seed"}</span>
        </div>
      `;
    });
    html += `</div>`;
    body.innerHTML = html;
  } catch (err) {
    console.error("Intel calibration error:", err);
  } finally {
    btn.textContent = "📊 Run Intel Calibration & IC";
    btn.disabled = false;
  }
}

const runBtBtn = document.getElementById("runBtBtn");
if (runBtBtn) runBtBtn.addEventListener("click", () => runBacktest(false));

const runIntelBtBtn = document.getElementById("runIntelBtBtn");
if (runIntelBtBtn) runIntelBtBtn.addEventListener("click", runIntelCalibration);

// Initial Boot
window.addEventListener("DOMContentLoaded", async () => {
  initMainChart();
  await loadMarkets();
  await loadCandles(activeSymbol, activeTimeframe);
  connectWebSocket();
});
