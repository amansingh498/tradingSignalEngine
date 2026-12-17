# Stock Intelligence Engine (`intel/`) — Design Spec v1

*Audience: coding agent · Host project: Aslan Trading Signal Engine (FastAPI, Pandas/NumPy, TradingView Lightweight Charts) · Market: NSE/BSE equities*

## 0. Goal, principles, assumptions

**Goal.** For any listed Indian stock, ingest direct information (company, exchange, news) and indirect information (government, macro, global, calendar), convert it into structured events, and output a deterministic, explainable directional score with confidence and an expected-move band for three horizons: **1D** (next session close), **1W** (5 sessions), **2W** (10 sessions).

**Principles**

1. **LLM/NLP is the parser, math is the judge.** Text becomes structured events (rules first, optional LLM with strict schema). Scores come only from stored events + fixed formulas + versioned config. Same inputs + same config version = identical output.
2. **Everything explainable.** Each score ships with ranked contributions: source URL, timestamp, and every formula term.
3. **Config over code.** Weights, half-lives, sensitivities, keyword maps live in YAML, versioned and hot-reloadable.
4. **Source tiers.** Official > reputable media > social. Rumours decay fast and need corroboration.
5. **It scores pressure on price, not certainty.** Calibrate by backtest (section 13). Always show confidence and a not-investment-advice disclaimer.
6. **Replayable.** Store all raw documents so any historical score can be recomputed.

**Assumptions (override in config).** Universe = user watchlist (start with 50 NSE stocks, scale to Nifty 500). Python 3.11+, async FastAPI, SQLAlchemy 2.0 (SQLite default, Postgres-ready), APScheduler, httpx, pydantic v2, feedparser, pdfplumber, pytest. Timestamps stored UTC, shown IST. Horizons counted in NSE sessions (9:15–15:30 IST = 375 min; holidays from `holidays.csv`). The existing `data_feed.py` is crypto (CCXT): add an equity feed (yfinance `.NS`/`.BO` or NSE bhavcopy) that returns the same candle schema. If IndiaStockLens fetchers (NSE/Screener/Yahoo) are reusable, wrap them as adapters instead of rewriting.

## 1. Repo layout (added next to `engine/`, `static/`, `main.py`)

```
intel/
  config/  sources.yaml event_taxonomy.yaml sensitivities.yaml policy_map.yaml
           weights.yaml thresholds.yaml companies.csv holidays.csv
  models.py        # pydantic: RawDocument, Event, Contribution, Scorecard
  db.py            # tables from section 9
  sources/         # base.py (SourceAdapter ABC), nse.py, bse.py, company_ir.py,
                   # moneycontrol.py, pib.py, rbi.py, sebi.py, x_accounts.py,
                   # macro.py, calendar.py
  pipeline/        # scheduler.py normalize.py dedupe.py entities.py
                   # classify_rules.py classify_llm.py(optional) extract_numbers.py fanout.py
  scoring/         # events.py groups.py macro.py fundamentals.py flows.py
                   # sentiment.py aggregate.py confidence.py overrides.py explain.py
  backtest/        # replay.py metrics.py tune.py
  api.py           # APIRouter mounted in main.py at /api/intel
tests/intel/  fixtures/   # recorded filings, RSS, tweets, price series
```

## 2. Source registry (`sources.yaml`)

Each source has: `id`, `tier` (T1 official, T2 reputable media/aggregator, T3 social/unverified), `method`, `poll_seconds` (market hours / off hours), `parser`, `enabled`.

| id | Tier | What / how | Poll |
| --- | --- | --- | --- |
| nse\_corp\_ann | T1 | NSE corporate announcements (JSON endpoint needs browser-like headers + session cookie; fallback to `nsepython`) | 60s / 300s |
| nse\_data | T1 | board meetings (result dates), bulk/block deals, insider (PIT) and SAST disclosures, shareholding patterns, pledge, ASM/GSM lists, F&O ban list, bhavcopy (delivery %), option chain (OI, PCR), FII/DII provisional, circulars (holidays, expiry changes) | daily, intraday for OI |
| bse\_ann | T1 | BSE announcements API / RSS; same filings, used for cross-check and BSE-only stocks | 60s |
| company\_ir | T1 | per-company IR page, press-release RSS, investor presentations, concall transcripts (PDF). Triggered when an exchange filing links to one, plus daily sweep | on demand |
| moneycontrol | T2 | company news, results summaries, broker recommendations/target prices. Use RSS/headline pages; store headline + short snippet + URL only | 120s |
| news\_general | T2 | ET, Business Standard, Mint, Reuters RSS (headlines) | 120s |
| pib | T1 | PIB press releases (RSS) with ministry tag | 120s |
| rbi / sebi | T1 | RBI press releases, notifications, MPC statements; SEBI circulars and orders (RSS) | 120s |
| mospi\_gst | T1 | release calendar and data: CPI, IIP, GDP, WPI, GST collections, PMI | daily |
| x\_accounts | T2 | official verified accounts only (list below) via X API v2; do not scrape | 90s |
| global\_macro | T1/T2 | Brent, USDINR, DXY, US10Y, S&P 500, Nasdaq, India VIX, GIFT Nifty, gold, copper/LME proxies, India 10Y G-sec | 1–5 min |
| econ\_calendar | T2 | FOMC, US CPI/NFP, OPEC+, RBI MPC, India data dates. Prefer official calendars; fallback to a calendar API | daily |

**Accounts and feeds to follow (`policy_map.yaml`, handles are config, verify before use).** Finance Ministry / Finance Minister, Commerce and Industry, Railways, Petroleum and Natural Gas, Civil Aviation, Road Transport and Highways, Power, Defence, Electronics and IT (MeitY), Telecom, Health, Agriculture, Food and Consumer Affairs, Steel/Mines/Coal, Heavy Industries, Chemicals and Fertilisers, RBI, SEBI, PMO India, PIB. Every ministry maps to sectors and keywords:

| Authority | Sectors affected (examples) | Trigger keywords (examples) |
| --- | --- | --- |
| Finance / CBIC | market-wide, PSU banks, disinvestment, consumption | Budget, GST rate, customs duty, STT, capital gains, disinvestment |
| Commerce | exporters, textiles, pharma, electronics, metals | tariff, FTA, anti-dumping, export ban, PLI |
| Railways | rail EPC, wagons, rail PSUs | tender, wagon order, Vande Bharat, freight |
| Petroleum | OMCs, upstream, gas utilities, CGD | excise, windfall tax, price cut/hike, APM gas |
| Civil Aviation | airlines, airports | airfare cap, airport privatisation, ATF |
| Roads / Power / Defence | infra, cement, utilities, power equipment, defence | NHAI awards, tariff order, defence procurement, DAC approval |
| MeitY / Telecom | telecom, EMS, IT | spectrum, AGR, semiconductor scheme, data rules |
| Health | pharma, hospitals | NLEM, price cap, USFDA, CDSCO |
| Agriculture / Food | agri inputs, sugar, edible oil, FMCG | MSP, export ban, stock limit, monsoon |
| RBI | banks, NBFCs, payments | repo, CRR, risk weights, ban on onboarding |
| SEBI | brokers, AMCs, exchanges, market-wide | F&O rules, margin, circuit, investigation |

## 3. Ingestion pipeline

1. **Fetch.** Each adapter implements `async fetch(since) -> list[RawDocument]`. ETag/If-Modified-Since, per-source rate limit, exponential backoff with jitter, circuit breaker (open after 5 failures, retry in 5 min). Health at `/api/intel/sources/health`.
2. **Normalize.** `RawDocument(source_id, external_id, url, title, body, published_at_utc, fetched_at, lang, raw_hash, symbol_hint)`. Strip HTML, parse PDFs, extract numbers (₹ crore/lakh/mn/bn, %, bps) with `extract_numbers.py`.
3. **Dedupe.** Exact on (source\_id, external\_id) or `raw_hash`. Near-duplicates across sources: normalized-title token Jaccard ≥ 0.8 within 24h merge into one cluster; cluster size is the corroboration count `n`.
4. **Entity resolution.** Exchange filings carry symbol/ISIN (exact match). Other text: alias dictionary (names, brands, subsidiaries, promoter group, CEO names) with word-boundary regex. If ambiguous, downgrade to a sector-level event; never guess a stock.
5. **Classify.** `classify_rules.py` maps keywords/regex + numeric fields to `event_type` using `event_taxonomy.yaml` (e.g. ‘bagged order worth’ -> ORDER\_WIN; ‘resignation of statutory auditor’ -> AUDITOR\_FRAUD\_DEFAULT). Optional `classify_llm.py`: temperature 0, strict JSON schema, fills only fields (type, direction, entities, numbers, confidence), cached by `raw_hash`, stored with model name. Rules win on conflict for T1 sources. Unclassified text becomes NEWS\_NEUTRAL (sentiment only).
6. **Create Event.** `Event(event_id, type, scope{symbol|sector|market}, direction, numeric_fields, cluster_id, tier, n_sources, published_at, effective_at, expires_at, is_rumour)`.
7. **Fan-out** through the impact graph (section 4): one event creates impacts on the named stock plus peers, suppliers, customers, and sector with a relevance factor.
8. **Rescore.** Mark affected symbols dirty; recompute within 5s; push a WebSocket message if |ΔS| ≥ 10 or the verdict changes.

## 4. Entity master and impact graph

**Company master** (`companies.csv` + table): symbol, isin, bse\_code, name, aliases\[\], sector, industry, mcap\_bucket, promoter\_group, subsidiaries\[\], key\_people\[\], peers\[\], suppliers\[\], customers\[\], is\_bellwether, revenue\_mix (domestic / export / USD %), commodity\_inputs\[\], commodity\_outputs\[\], fo\_eligible, index\_membership\[\].

**Impact graph.** Nodes: market, macro variables, policies, sectors, industries, companies. Edges: `(src, dst, sign, beta[-1..1], lag_sessions, note)`. Seed from `sensitivities.yaml` (below) and `policy_map.yaml`. Company-level overrides beat sector defaults (e.g. ONGC Brent +0.8 vs sector). Bellwether read-across: a result/guidance event from a bellwether propagates to peers with relevance 0.3 for 3 sessions.

**Seed sensitivities (tune by backtest).** Beta of sector to a rise in each variable:

| Sector | Brent | USDINR (INR weaker) | US10Y | Rate-cut expectation\* | Nasdaq | FII flow | Metals | Monsoon good |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| IT | 0 | +0.5 | -0.2 | +0.1 | +0.6 | +0.2 | 0 | 0 |
| Pharma | 0 | +0.3 | 0 | 0 | +0.2 | +0.1 | 0 | 0 |
| Private banks | -0.1 | -0.1 | -0.2 | +0.2 | +0.2 | +0.6 | 0 | +0.1 |
| PSU banks | -0.1 | -0.1 | -0.3 | +0.1 | 0 | +0.4 | 0 | +0.1 |
| NBFC/HFC | -0.1 | -0.1 | -0.3 | +0.6 | +0.1 | +0.4 | 0 | +0.2 |
| Auto | -0.3 | -0.2 | -0.1 | +0.4 | 0 | +0.3 | -0.2 | +0.3 |
| OMC | -0.7 | -0.3 | 0 | +0.1 | 0 | +0.2 | 0 | 0 |
| Upstream oil/gas | +0.7 | +0.2 | 0 | 0 | 0 | +0.1 | 0 | 0 |
| Aviation | -0.8 | -0.5 | 0 | +0.2 | 0 | +0.2 | 0 | 0 |
| Paints/Chemicals | -0.6 | -0.2 | 0 | +0.2 | 0 | +0.2 | 0 | 0 |
| Metals | 0 | +0.2 | -0.1 | +0.1 | +0.2 | +0.2 | +0.8 | 0 |
| FMCG | -0.2 | -0.1 | 0 | +0.1 | 0 | +0.2 | 0 | +0.3 |
| Realty | 0 | 0 | -0.2 | +0.6 | 0 | +0.3 | +0.1 | 0 |
| Infra/Capital goods | -0.1 | 0 | -0.1 | +0.3 | 0 | +0.3 | +0.1 | 0 |

\*Proxy until a better feed exists: negative z-score of the change in India 10Y G-sec yield.

## 5. Factor groups (what feeds the score)

| Group | Direct/Indirect | Sub-factors |
| --- | --- | --- |
| **CE** Company events | Direct | results, guidance, orders, capex, M&A, fundraising, buyback, dividend/bonus/split, management change, rating changes, regulatory action, litigation, product approvals, operational incidents, index changes, surveillance (ASM/GSM/F&O ban) |
| **FU** Fundamentals | Direct | YoY and QoQ PAT/EBITDA growth, margin change, ROE/ROCE, debt/equity, interest cover, operating cash flow, valuation percentile vs own 5y PE and sector, estimate revisions. Slow-moving; updated per quarter |
| **FL** Ownership and flows | Direct | delivery % vs 20d average, OI x price quadrant (long build-up +, short build-up -, short covering +, long unwinding -), PCR, rollover, bulk/block deals, promoter buy/sell, pledge %, FII/DII holding change |
| **SP** Sector and policy | Indirect | sector news, ministry statements, policy/duty/price-cap changes, peer and bellwether results, sector index relative strength |
| **MI** India macro | Indirect | RBI policy and surprise, CPI/WPI/IIP/GDP/PMI/GST, Budget, G-sec yield, INR, FII/DII aggregate flows, monsoon, elections |
| **GL** Global | Indirect | overnight S&P/Nasdaq/Asia, GIFT Nifty gap, Fed/US data, DXY, US10Y, Brent, metals, China data, geopolitics, tariffs and sanctions, VIX and India VIX |
| **SE** Sentiment | Mixed | news tone (finance lexicon: Loughran-McDonald plus India terms), mention-volume z-score, analyst rating and target-price changes. Capped at |
| **TE** Technical | — | existing `engine/confluence.py` score (daily candles for 1W/2W, 1h for 1D) |

## 6. Event taxonomy (`event_taxonomy.yaml`, seed values)

`mag` in \[0,100\]. `HL` = half-life in trading sessions. Multipliers are for 1D / 1W / 2W. Sign comes from the rule; magnitudes are seeds to tune.

| event\_type | Sign and magnitude rule | HL | 1D/1W/2W |
| --- | --- | --- | --- |
| RESULT\_SURPRISE | sign of surprise; mag = min(90, 4.5 x \|PAT surprise %\|) blended 50/50 with EBITDA surprise; no consensus: use YoY/QoQ change vs trailing average | 5 | 1.0/0.8/0.6 |
| GUIDANCE\_CHANGE | up + / down -, mag = 30 + 3 x \|% change\|, cap 80 | 10 | 0.7/1.0/0.9 |
| ORDER\_WIN | +; mag = min(70, 100 x order value / (0.25 x TTM revenue)) | 3 | 1.0/0.7/0.4 |
| CAPEX\_EXPANSION | + 30, reduced if debt-funded and capex > 30% of mcap | 15 | 0.4/0.8/1.0 |
| MNA\_TARGET | +; mag = min(90, 3 x premium %) | 5 | 1.0/1.0/0.9 |
| MNA\_ACQUIRER | -25 if > 15% of mcap or debt-funded, else +10 | 5 | 1.0/0.8/0.6 |
| FUNDRAISE\_DILUTIVE | QIP/rights/FPO/non-promoter preferential: -; mag = min(60, 4 x dilution % + 2 x discount %) | 5 | 0.9/0.8/0.6 |
| FUNDRAISE\_PROMOTER | promoter preferential issue +25 | 5 | 0.9/0.8/0.6 |
| BUYBACK | +; mag = 20 + 2 x premium %, cap 70 | 7 | 0.8/1.0/0.8 |
| DIVIDEND\_BONUS\_SPLIT | + 15; special dividend: 15 + 5 x yield % cap 40 | 3 | 1.0/0.6/0.3 |
| PROMOTER\_PLEDGE | increase -45, release +30, scaled by change in pledged % | 10 | 0.5/0.9/1.0 |
| INSIDER\_TRADE | buy +, sell -; mag = min(40, 20 + value as % of daily traded value) | 5 | 0.6/1.0/0.8 |
| BULK\_BLOCK\_DEAL | MF/FII buyer +, promoter/PE seller -; mag = min(50, 15 x % equity) | 3 | 1.0/0.6/0.3 |
| RATING\_CHANGE (credit) | +/-35 per notch, cap 70 | 15 | 0.5/0.8/1.0 |
| BROKER\_RATING | up +, down -; mag = min(45, 10 + 2 x \|target change %\|), weight by broker tier | 3 | 1.0/0.7/0.4 |
| MGMT\_CHANGE | abrupt CEO/CFO exit -40, planned succession -10, marquee hire +15 | 7 | 0.8/1.0/0.7 |
| AUDITOR\_FRAUD\_DEFAULT | auditor resignation, qualified opinion, fraud, default, probe: -70 to -90 | 20 | 1.0/1.0/1.0 |
| REGULATORY\_ACTION | SEBI/RBI/CCI/ED: -; mag by penalty / mcap, plus -60 if operations restricted (e.g. RBI lending ban) | 10 | 1.0/1.0/0.8 |
| LITIGATION | outcome sign; mag by claim / mcap, cap 60 | 7 | 0.9/1.0/0.8 |
| PRODUCT\_REGULATORY | USFDA warning letter -60, observations -35, approval +30, licence win +30 | 10 | 0.8/1.0/0.9 |
| OPERATIONAL\_INCIDENT | fire, shutdown, strike, cyberattack, recall: -30 to -60 | 7 | 1.0/0.9/0.6 |
| INDEX\_CHANGE | Nifty 50/Next 50/MSCI/FTSE inclusion +45, exclusion -45, F&O inclusion +15; weight rises toward effective date | 5 | 0.6/1.0/0.8 |
| SURVEILLANCE | ASM/GSM stage up -20 to -50, T2T move -30, F&O ban flag only | 5 | 0.8/1.0/0.8 |
| SECTOR\_POLICY | sign/mag from `policy_map.yaml`; scaled by stock sector exposure | 10 | 0.6/1.0/1.0 |
| GOV\_STATEMENT | minister/official tweet or speech; capped at 40 until confirmed by PIB/gazette, then promoted to SECTOR\_POLICY | 3 | 1.0/0.7/0.4 |
| MACRO\_RELEASE | surprise-based, via sensitivities (section 7.3) | 3 | 0.8/1.0/0.8 |
| GEOPOLITICAL | regime shocks via VIX/Brent/gold z-scores | 7 | 0.9/1.0/0.8 |
| NEWS\_NEUTRAL | no event; feeds SE only | 2 | — |

## 7. Scoring model (deterministic)

### 7.1 Event impact (per event i, stock s, horizon h)

```
raw    = sign x mag                         # [-100, 100]
rel    = relevance(s, event)                # 1.0 direct, 0.6 group/subsidiary,
                                            # sector/peer: 0.5 x |beta|, bellwether read-across: 0.3
rlb    = tier_w x corroboration             # tier_w: T1 1.0, T2 0.8, T3 0.4
                                            # corroboration = min(1.3, 1 + 0.1 x (n_sources - 1))
                                            # rumour (is_rumour) additionally x 0.5, expires in 2 sessions
dec    = 0.5 ^ (age_sessions / HL_type)     # age in fractional sessions (minutes / 375)
hm     = horizon_mult[type][h]
rem    = max(0.15, 1 - priced_in)           # share of the move not yet seen in price
         priced_in = clamp(realised_move_in_direction / (1.5 x atr_pct), 0, 1)
                     only if event age >= 15 min AND relative volume >= 1.5, else 0
impact = raw x rel x rlb x dec x hm x rem
```

### 7.2 Group score and aggregation

```
G_g,h = 100 x tanh( sum(impact in group g) / K_g )      # K_g = 60 default, saturates one-sided pile-ups
S_h   = sum_g( w_g,h x G_g,h )                           # S in [-100, 100]
```

If a group has no fresh data, drop it and renormalise the remaining weights (this lowers `coverage`).

**Default weights (`weights.yaml`, each column sums to 1):**

| Group | 1D | 1W | 2W |
| --- | --- | --- | --- |
| CE Company events | 0.30 | 0.22 | 0.15 |
| FU Fundamentals | 0.05 | 0.10 | 0.15 |
| FL Ownership and flows | 0.10 | 0.12 | 0.12 |
| SP Sector and policy | 0.10 | 0.14 | 0.16 |
| MI India macro | 0.05 | 0.10 | 0.14 |
| GL Global | 0.12 | 0.10 | 0.10 |
| SE Sentiment | 0.08 | 0.05 | 0.03 |
| TE Technical | 0.20 | 0.17 | 0.15 |

### 7.3 Macro and global transmission (MI and GL groups)

```
z_v    = clamp((delta_v - mu_v) / sigma_v, -3, 3)    # delta over 1 session (1D) or 5 sessions (1W/2W); mu, sigma over trailing 60 sessions
impact = 25 x beta[s,v] x z_v x hm_v[h]              # beta from sensitivities (company override > sector)
```

For scheduled releases (CPI, RBI, Fed, GDP): `delta` = actual minus consensus, standardised by that series’ historical surprise sigma. Overnight cues (S&P, Nasdaq, GIFT Nifty gap) use hm = 1.0/0.5/0.2 so they matter mostly for 1D.

### 7.4 Fundamentals, flows, sentiment, technical

- **FU:** each sub-factor mapped to \[-100, 100\] by percentile bands, fixed sub-weights (earnings momentum 0.35, margin trend 0.15, balance sheet 0.15, cash flow 0.10, valuation 0.15, estimate revisions 0.10). Horizon scaling 0.3 / 0.6 / 1.0. Refresh on each results filing.
- **FL:** each flow signal mapped to \[-100, 100\] (e.g. delivery % z-score x OI quadrant sign), averaged with fixed sub-weights; events like bulk deals and insider trades go through 7.1.
- **SE:** lexicon tone of last 24h headlines (T2 weight 0.8) x mention z-score, plus analyst events; clamp to \[-50, 50\].
- **TE:** `G_TE = confluence_score` from `engine/confluence.py`. Do not add a separate fusion layer later (it would double count).

### 7.5 Confidence, band, verdict

```
coverage  = sum(w_g of groups with fresh data) / sum(all w_g)
agreement = | sum(w_g x sign(G_g)) | / sum(w_g)      # over groups with |G_g| >= 10; 1.0 = all agree
strength  = min(1, |S| / 60)
event_pen = 0.30 if major scheduled event (results, RBI, Budget) inside horizon, 0.15 if minor, else 0
conf      = 100 x (0.4 x coverage + 0.4 x agreement + 0.2 x strength) x (1 - event_pen)

sigma_h   = atr_pct x sqrt(h_sessions)               # h = 1, 5, 10; atr_pct = ATR14 / close
exp_move  = 0.5 x (S / 100) x sigma_h                # k = 0.5 seed, calibrate in backtest
band      = exp_move +/- sigma_h                     # x 1.3 if event_pen = 0.30
```

**Verdict** (same thresholds as the existing engine): S ≥ 55 STRONG\_BUY, ≥ 25 BUY, > -25 NEUTRAL, ≤ -25 SELL, ≤ -55 STRONG\_SELL. If conf < 40 append `LOW_CONFIDENCE`.

### 7.6 Hard overrides (evaluated last, `overrides.py`)

- Trading halt / suspension / delisting: status `UNTRADABLE`, no score.
- AUDITOR\_FRAUD\_DEFAULT in the last 10 sessions: cap S ≤ -40 on all horizons unless a later T1 clarification event cancels it.
- ASM/GSM stage ≥ 3 or T2T: conf x 0.7 and `liquidity_flag`.
- F&O ban: flag only. Stock at circuit limit: flag `circuit`, band marked unreliable.
- Staleness: exchange filings older than 30 min in market hours, or macro older than 15 min, count as missing data (coverage drops, banner shown).
- Market closed: 1D means the next session; label `as of last close`.

### 7.7 Output (`Scorecard`, one per horizon)

```
symbol, as_of, model_version, config_hash
horizon: 1D | 1W | 2W
score, verdict, confidence, exp_move_pct, band_low_pct, band_high_pct
group_scores: CE, FU, FL, SP, MI, GL, SE, TE
contributions: [ {event_id, type, group, impact, raw, rel, rlb, dec, hm, rem, source_url, published_at} ] # top 15 by |impact|
flags: event_risk, liquidity_flag, circuit, rumour_present, stale_groups[]
upcoming: [ {date, type, importance, scope} ]
```

## 8. Calendar and upcoming events

`calendar_events(date, time, scope{market|sector|symbol}, type, importance 1-3, consensus, previous, source)`. Sources: NSE board meetings and circulars, RBI MPC schedule, MoSPI release calendar, Fed/FOMC calendar, US CPI/NFP dates, OPEC+ meetings, Union Budget date, state/general elections, F&O expiry and index rebalance dates (from NSE circulars, do not hardcode weekdays), ex-dividend/record/bonus/split dates, lock-in expiries, IPO listings, MSCI/FTSE review dates, NSE holidays.

- **Before the event:** no directional score change. Set `event_risk` (importance 3 inside horizon = 0.30 penalty, else 0.15), widen the band, and show it in `upcoming`.
- **After the event:** compute surprise vs consensus, create the matching Event (RESULT\_SURPRISE, MACRO\_RELEASE), and score through 7.1/7.3.
- **Special cases:** index inclusion effective dates ramp up `hm` as the date approaches; expiry days add an `expiry_day` flag (volatility, not direction).

## 9. Data model (SQLAlchemy; keep ids as text/uuid)

- `companies`, `sectors`, `edges` (impact graph)
- `sources` (id, tier, enabled, last\_ok, last\_error, fail\_count)
- `raw_documents` (id, source\_id, external\_id, url, title, body, published\_at, fetched\_at, raw\_hash, cluster\_id); unique (source\_id, external\_id)
- `events` (id, type, scope, symbol, sector, direction, fields\_json, cluster\_id, tier, n\_sources, published\_at, effective\_at, expires\_at, is\_rumour, classifier, classifier\_version)
- `calendar_events`
- `macro_series` (variable, ts, value) and `macro_zscores`
- `fundamentals_snapshot` (symbol, period, metrics\_json, filed\_at)
- `flow_snapshot` (symbol, date, delivery\_pct, oi, pcr, ...)
- `scorecards` (symbol, horizon, as\_of, score, confidence, json, model\_version, config\_hash)
- `contributions` (scorecard\_id, event\_id, group, impact, terms\_json)
- `config_versions` (hash, yaml\_blob, created\_at)
- `backtest_runs`, `backtest_results`

Indexes: events(symbol, published\_at), raw\_documents(raw\_hash), scorecards(symbol, horizon, as\_of).

## 10. API and WebSocket (new router at `/api/intel`)

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/stock/{symbol}` | scorecards for 1D, 1W, 2W (`?horizons=1D,1W`) |
| GET | `/stock/{symbol}/explain?horizon=1W` | full contribution waterfall with formula terms |
| GET | `/stock/{symbol}/events?since=&type=` | classified events with source links |
| GET | `/sector/{sector}` | sector score, top movers, active policies |
| GET | `/macro` | macro/global tiles with z-scores and sector transmission |
| GET | `/calendar?from=&to=&symbol=` | upcoming and recent scheduled events |
| GET | `/feed?min_importance=` | live event feed (all watched stocks) |
| GET | `/sources/health` | adapter status, lag, error counts |
| GET/POST | `/config` | read/update weights and thresholds (creates new config version) |
| POST | `/backtest` | run replay with date range, symbols, config version |
| WS | `/ws` (existing) | new message types: `intel_event`, `intel_score_update`, `intel_calendar_alert` |

## 11. Integration with the existing project

- Mount the router in `main.py`; start the scheduler in the FastAPI lifespan; reuse the existing WebSocket manager.
- Technical group imports `engine.confluence`; equity candles come from the new equity feed (same schema as CCXT candles). Crypto symbols keep the old pipeline unchanged; `intel` only activates for symbols present in `companies.csv`.
- Strategy tuning drawer: extend with the weights.yaml sliders (group weights per horizon), writing a new config version.
- Watchlist bar: add NSE symbols with three small horizon chips (colour = verdict).

## 12. UI (`static/`)

1. **Stock Intel panel:** three horizon cards (score gauge, verdict, confidence, expected band, flags).
2. **Why chart:** waterfall of group scores plus the top contributing events; click an event to open its source.
3. **Event timeline:** chronological, colour by sign, tier badge (T1/T2/T3), rumour tag, ‘priced-in %’ badge.
4. **Upcoming strip:** next 14 days of calendar items for the stock, its sector, and the market.
5. **Macro board:** Brent, USDINR, US10Y, Nasdaq, India VIX, FII flow, each with z-score and arrows to affected sectors.
6. **Sector heatmap** and **Sources health** page. Reuse the audio chime for |ΔS| ≥ 20 with conf ≥ 60.

## 13. Calibration and backtest

- **Replay:** iterate sessions chronologically; use only events with `published_at` before the evaluation time (no look-ahead); compute scorecards at each close; compare with forward close-to-close returns (1, 5, 10 sessions), raw and excess over Nifty 50.
- **Metrics:** Spearman IC per horizon, mean forward return and hit-rate per score bucket (≤ -55, -55..-25, -25..25, 25..55, ≥ 55), monotonicity across buckets, confidence vs realised |return| / sigma, ablation (drop one group at a time), realised reaction per event type (to tune magnitudes and half-lives).
- **Tuning:** walk-forward (train 12 months, test 3). Only change `weights.yaml`, magnitudes and half-lives within ±30% of seed. Accept a change only if out-of-sample IC improves; every accepted config gets a new version hash.
- **Expectation:** an IC of 0.03–0.08 on 1W is already useful. Do not chase accuracy by overfitting. Historical announcements come from NSE/BSE archives and bhavcopy.

## 14. Testing, operations, constraints

**Tests (pytest):**

- Golden fixtures: recorded filing/RSS/tweet -> expected Event.
- Determinism: same events + config twice = byte-identical scorecard.
- Properties: score in \[-100, 100\]; larger positive surprise never lowers the score; decay is monotonic; weights sum to 1; contributions sum to the group score (before tanh).
- Adapters tested with recorded responses (no live network in CI). Replay test on a small historical slice.

**Ops:** structured logs, per-source metrics (lag, success rate), idempotent jobs, secrets via env, config validated with pydantic at load, graceful degradation when a source is down (coverage drops, no crash).

**Constraints:**

- Respect robots.txt and site terms. NSE endpoints are fragile and may block; keep an adapter-level feature flag and a fallback. For commercial use, license data from a vendor.
- X API is paid; do not scrape X. Without it, PIB, RBI, SEBI and ministry RSS cover most official announcements with a small delay.
- For third-party articles store headline, short snippet, and URL only.
- Personal research use is fine. Publishing signals to others in India can trigger SEBI research analyst / RIA rules; keep the disclaimer: not investment advice.

## 15. Build phases for the coding agent

Each phase must ship with tests, config docs, and a README update.

| Phase | Scope | Acceptance criteria |
| --- | --- | --- |
| P0 | scaffolding: models, db, config loader, `companies.csv` (50 stocks), `holidays.csv`, equity candle feed, `/api/intel/health` | tests pass; candles for 5 NSE symbols load |
| P1 | company events: NSE + BSE announcement adapters, normalize/dedupe/entities, rule classifier for the top 15 event types, CE group, aggregate, confidence, explain, `/stock/{symbol}`, `/events`, `/explain` | fixture results-beat filing -> RESULT\_SURPRISE event -> positive 1D score; replay is deterministic |
| P2 | macro and global: `macro.py`, z-scores, sensitivities, MI and GL groups | simulated +3σ Brent lowers OMC and aviation scores and raises upstream oil |
| P3 | calendar: board meetings, RBI/FOMC/CPI, expiries, holidays; event risk and band widening | stock with results tomorrow shows `event_risk`, lower confidence, wider band |
| P4 | government: PIB/RBI/SEBI RSS, X adapter, `policy_map.yaml`, SECTOR\_POLICY and GOV\_STATEMENT | sample ministry statement moves only mapped sectors; unconfirmed tweet capped at 40 |
| P5 | flows and fundamentals: bhavcopy delivery, OI/PCR, bulk/block, pledge, shareholding, results financials; FU and FL groups | all 8 groups populated for a test stock |
| P6 | news sentiment: Moneycontrol/ET RSS, lexicon, analyst events; SE group (clamped) | sentiment never exceeds ±50 group score |
| P7 | fusion UI and WebSocket: Stock Intel panel, macro board, calendar strip, alerts | live update visible within 5s of a new event |
| P8 | backtest and calibration (section 13) | report with IC, bucket table, ablation; tuned config versioned |
| P9 | optional LLM extraction for unstructured text, more sources, Postgres migration | LLM output validated against schema; rules still win for T1 |

**Defaults the agent should assume without asking:** NSE-only symbols first, daily bhavcopy for flows, rule-based classification first, SQLite first, polling not streaming, English sources only. Ask only when blocked by a missing credential (e.g. X API key) or a legal question.
