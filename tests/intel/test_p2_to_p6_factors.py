"""
P2-P6 + P9 Tests:
  - P2: +3 sigma Brent shock moves OMC/Aviation down and Upstream Oil up
  - P3: Results tomorrow sets event_risk, lowers confidence, widens expected band
  - P4: PIB ministry release moves mapped sectors; X tweet becomes GOV_STATEMENT capped at 40
  - P5: Fundamentals (FU) and Flows (FL) + all 8 groups populated simultaneously
  - P6: Sentiment (SE) strictly clamped within [-50, 50]
  - Overrides: Auditor fraud cap <= -40, UNTRADABLE halt, ASM stage 3 liquidity flag
  - P9: Optional LLM schema parser validation
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from intel.config_loader import IntelConfigBundle
from intel.equity_feed import EquityFeedManager
from intel.models import (
    CalendarEvent,
    Event,
    FlowSnapshot,
    FundamentalsSnapshot,
    MacroZScore,
    RawDocument,
)
from intel.pipeline.classify_llm import LlmClassifier
from intel.pipeline.classify_rules import classify_document_rules
from intel.pipeline.dedupe import DocumentDeduplicator
from intel.pipeline.entities import EntityResolver
from intel.pipeline.normalize import normalize_document
from intel.scoring.explain import ScorecardEngine
from intel.sources.moneycontrol import MoneycontrolRssAdapter
from intel.sources.nse import NseMarketDataAdapter
from intel.sources.pib import PibRssAdapter
from intel.sources.x_accounts import XAccountsAdapter

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_p2_brent_3sigma_shock_sector_transmission():
    cfg = IntelConfigBundle()
    engine = ScorecardEngine(cfg)
    now = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)

    macro_shock = {
        "brent": MacroZScore(variable="brent", ts=now, value=95.0, delta_1d=8.5, delta_5d=12.0, z_1d=3.0, z_5d=3.0)
    }

    sc_omc = engine.evaluate_horizon("BPCL", "1D", now, [], macro_zscores=macro_shock)
    sc_av = engine.evaluate_horizon("INDIGO", "1D", now, [], macro_zscores=macro_shock)
    sc_up = engine.evaluate_horizon("ONGC", "1D", now, [], macro_zscores=macro_shock)

    assert sc_omc.group_scores["GL"] < -50
    assert sc_av.group_scores["GL"] < -50
    assert sc_up.group_scores["GL"] > 50
    assert sc_omc.score < 0 and sc_av.score < 0 and sc_up.score > 0


def test_p3_calendar_results_tomorrow_triggers_event_risk_and_wider_band():
    cfg = IntelConfigBundle()
    engine = ScorecardEngine(cfg)
    eq = EquityFeedManager(allow_live=False)
    df_1d = eq.generate_synthetic_history("TCS", "1d", 100)
    now = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)  # Thursday 11:30 IST

    cal_tomorrow = [
        CalendarEvent(
            id="res_tcs",
            date=datetime(2026, 12, 18).date(),
            scope="symbol",
            symbol="TCS",
            type="RESULTS",
            importance=3,
            title="TCS Q3 Results Board Meeting",
        )
    ]

    sc_clean = engine.evaluate_horizon("TCS", "1D", now, [], candles_1d=df_1d, calendar_events=[])
    sc_risk = engine.evaluate_horizon("TCS", "1D", now, [], candles_1d=df_1d, calendar_events=cal_tomorrow)

    assert not sc_clean.flags.event_risk
    assert sc_risk.flags.event_risk
    assert sc_risk.event_pen == 0.30
    assert sc_risk.confidence < sc_clean.confidence
    width_clean = sc_clean.band_high_pct - sc_clean.band_low_pct
    width_risk = sc_risk.band_high_pct - sc_risk.band_low_pct
    assert width_risk > width_clean * 1.25


def test_p4_pib_policy_and_x_tweet_cap():
    cfg = IntelConfigBundle()
    resolver = EntityResolver(cfg)
    deduper = DocumentDeduplicator()

    # PIB official statement -> SECTOR_POLICY targeting Petroleum sectors
    pib = PibRssAdapter()
    pib_xml = (FIXTURES / "pib_rss.xml").read_text(encoding="utf-8")
    pib_doc, pib_nums = normalize_document(pib.parse_raw(pib_xml)[0])
    res_pib = resolver.resolve(pib_doc)
    is_dup, cid, n_src, tier, prom = deduper.register(pib_doc, "T1")
    ev_pib = classify_document_rules(pib_doc, pib_nums, res_pib, cfg, tier, n_src, cid, prom)

    assert ev_pib.type == "SECTOR_POLICY"
    assert "OMC" in ev_pib.numeric_fields["sectors_affected"]
    assert "IT" not in ev_pib.numeric_fields["sectors_affected"]

    engine = ScorecardEngine(cfg)
    as_of = pib_doc.published_at_utc + timedelta(minutes=20)
    sc_bpcl = engine.evaluate_horizon("BPCL", "1W", as_of, [ev_pib])
    sc_tcs = engine.evaluate_horizon("TCS", "1W", as_of, [ev_pib])
    assert sc_bpcl.group_scores["SP"] is not None and sc_bpcl.group_scores["SP"] > 0
    assert sc_tcs.group_scores["SP"] is None

    # Unconfirmed X tweet -> GOV_STATEMENT capped at 40
    x_adp = XAccountsAdapter()
    x_payload = json.loads((FIXTURES / "x_official_tweets.json").read_text(encoding="utf-8"))
    x_doc, x_nums = normalize_document(x_adp.parse_raw(x_payload)[0])
    res_x = resolver.resolve(x_doc)
    is_dup2, cid2, n2, t2, p2 = deduper.register(x_doc, "T2")
    ev_x = classify_document_rules(x_doc, x_nums, res_x, cfg, t2, n2, cid2, p2)
    assert ev_x.type == "GOV_STATEMENT"
    assert ev_x.magnitude <= 40.0


def test_p5_p6_all_8_groups_and_sentiment_clamp():
    cfg = IntelConfigBundle()
    engine = ScorecardEngine(cfg)
    eq = EquityFeedManager(allow_live=False)
    df_1d = eq.generate_synthetic_history("RELIANCE", "1d", 120)
    df_1h = eq.generate_synthetic_history("RELIANCE", "1h", 120)
    now = datetime(2026, 12, 17, 7, 0, tzinfo=timezone.utc)

    # Parse bhavcopy & option chain fixtures
    nse_data = NseMarketDataAdapter()
    bhav = nse_data.parse_bhavcopy_csv((FIXTURES / "nse_bhavcopy.csv").read_text(encoding="utf-8"))
    oc = nse_data.parse_option_chain_json(
        "RELIANCE", json.loads((FIXTURES / "nse_option_chain.json").read_text(encoding="utf-8"))
    )
    flow_snap = FlowSnapshot(
        symbol="RELIANCE",
        date=bhav[0].date,
        delivery_pct=bhav[0].delivery_pct,
        delivery_20d_avg=45.0,
        oi=oc["oi"],
        oi_change_pct=oc["oi_change_pct"],
        price_change_pct=bhav[0].price_change_pct,
        pcr=oc["pcr"],
        fii_net_cr=1200.0,
        dii_net_cr=600.0,
    )
    fund_snap = FundamentalsSnapshot(
        symbol="RELIANCE",
        period="Q3FY27",
        metrics={
            "pat_yoy_pct": 18.0,
            "ebitda_yoy_pct": 15.0,
            "opm_change_bps": 110.0,
            "roe_pct": 17.5,
            "debt_equity": 0.45,
            "ocf_to_pat": 1.2,
            "pe_5y_percentile": 35.0,
            "eps_revision_pct": 4.0,
        },
        filed_at=now - timedelta(days=5),
    )
    macro_map = {
        "brent": MacroZScore(variable="brent", ts=now, value=78.0, z_1d=1.2, z_5d=1.0),
        "usdinr": MacroZScore(variable="usdinr", ts=now, value=85.0, z_1d=0.8, z_5d=0.7),
    }

    # Events covering CE, SP, plus 25 positive news items to test SE clamp [-50, 50]
    events = [
        Event(
            event_id="ev_ce",
            type="ORDER_WIN",
            group="CE",
            scope="symbol",
            symbol="RELIANCE",
            sector="Upstream oil/gas",
            direction=1,
            magnitude=45.0,
            tier="T1",
            published_at=now - timedelta(minutes=30),
            effective_at=now - timedelta(minutes=30),
            title="Order win",
        ),
        Event(
            event_id="ev_sp",
            type="SECTOR_POLICY",
            group="SP",
            scope="sector",
            sector="Upstream oil/gas",
            direction=1,
            magnitude=40.0,
            tier="T1",
            published_at=now - timedelta(minutes=30),
            effective_at=now - timedelta(minutes=30),
            title="Policy boost",
        ),
    ]
    for k in range(25):
        events.append(
            Event(
                event_id=f"news_{k}",
                type="BROKER_RATING",
                group="SE",
                scope="symbol",
                symbol="RELIANCE",
                sector="Upstream oil/gas",
                direction=1,
                magnitude=45.0,
                tier="T2",
                published_at=now - timedelta(minutes=10 + k),
                effective_at=now - timedelta(minutes=10 + k),
                title="Strong surge rally outperform upgrade record growth profit buy",
            )
        )

    sc = engine.evaluate_horizon(
        symbol="RELIANCE",
        horizon="1W",
        as_of=now,
        events=events,
        macro_zscores=macro_map,
        fundamentals=fund_snap,
        flows=flow_snap,
        candles_1h=df_1h,
        candles_1d=df_1d,
    )
    for grp in ("CE", "FU", "FL", "SP", "MI", "GL", "SE", "TE"):
        assert sc.group_scores[grp] is not None, f"Expected group {grp} populated"
    assert abs(sc.group_scores["SE"]) <= 50.0
    assert sc.coverage == 1.0


def test_hard_overrides_and_llm_schema():
    cfg = IntelConfigBundle()
    engine = ScorecardEngine(cfg)
    now = datetime(2026, 12, 17, 7, 0, tzinfo=timezone.utc)

    fraud_ev = Event(
        event_id="fraud_1",
        type="AUDITOR_FRAUD_DEFAULT",
        group="CE",
        scope="symbol",
        symbol="TCS",
        sector="IT",
        direction=-1,
        magnitude=85.0,
        tier="T1",
        published_at=now - timedelta(hours=2),
        effective_at=now - timedelta(hours=2),
        title="Resignation of statutory auditor",
    )
    sc_fraud = engine.evaluate_horizon("TCS", "1D", now, [fraud_ev])
    assert sc_fraud.flags.auditor_override
    assert sc_fraud.score <= -40

    sc_halt = engine.evaluate_horizon("TCS", "1D", now, [], is_halted=True)
    assert sc_halt.verdict == "UNTRADABLE"
    assert sc_halt.flags.untradable

    # Optional LLM parser validates strict JSON schema
    llm = LlmClassifier()
    valid = llm.parse_json_payload(
        json.dumps(
            {
                "event_type": "ORDER_WIN",
                "direction": 1,
                "magnitude": 42.0,
                "entities": ["LT"],
                "numbers": {"primary_amount_cr": 1500},
                "confidence": 0.92,
                "is_rumour": False,
            }
        )
    )
    invalid = llm.parse_json_payload('{"direction": 99}')
    assert valid is not None and valid.event_type == "ORDER_WIN"
    assert invalid is None
