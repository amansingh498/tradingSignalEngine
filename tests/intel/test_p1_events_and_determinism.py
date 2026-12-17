"""
P1 Tests: Golden fixtures (NSE/BSE announcements), deduplication & corroboration,
entity resolution, deterministic replay, and mathematical properties.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from intel.config_loader import IntelConfigBundle
from intel.equity_feed import EquityFeedManager
from intel.models import Event, RawDocument
from intel.pipeline.classify_rules import classify_document_rules
from intel.pipeline.dedupe import DocumentDeduplicator
from intel.pipeline.entities import EntityResolver
from intel.pipeline.fanout import EventFanoutEngine
from intel.pipeline.normalize import normalize_document
from intel.scoring.events import score_single_event
from intel.scoring.explain import ScorecardEngine
from intel.sources.bse import BseAnnouncementsAdapter
from intel.sources.nse import NseCorpAnnouncementsAdapter

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_golden_nse_results_beat_produces_positive_1d_score():
    cfg = IntelConfigBundle()
    nse = NseCorpAnnouncementsAdapter()
    raw_payload = json.loads((FIXTURES / "nse_announcements.json").read_text(encoding="utf-8"))
    docs = nse.parse_raw(raw_payload)
    assert len(docs) == 2

    rel_doc, numbers = normalize_document(docs[0])
    assert numbers["pat_surprise_pct"] == 14.0
    assert numbers["ebitda_surprise_pct"] == 10.0

    resolver = EntityResolver(cfg)
    deduper = DocumentDeduplicator()
    res = resolver.resolve(rel_doc)
    assert res.primary_symbol == "RELIANCE"

    is_dup, cid, n_src, tier, promoted = deduper.register(rel_doc, "T1")
    assert not is_dup
    ev = classify_document_rules(rel_doc, numbers, res, cfg, tier, n_src, cid, promoted)
    assert ev.type == "RESULT_SURPRISE"
    assert ev.direction == 1
    assert ev.magnitude == 54.0  # 4.5 * (0.5*14 + 0.5*10) = 54.0

    as_of = rel_doc.published_at_utc + timedelta(minutes=10)
    engine = ScorecardEngine(cfg)
    eq = EquityFeedManager(allow_live=False)
    df_1h = eq.generate_synthetic_history("RELIANCE", "1h", 120)
    df_1d = eq.generate_synthetic_history("RELIANCE", "1d", 120)

    sc_a = engine.evaluate_horizon("RELIANCE", "1D", as_of, [ev], candles_1h=df_1h, candles_1d=df_1d)
    sc_b = engine.evaluate_horizon("RELIANCE", "1D", as_of, [ev], candles_1h=df_1h, candles_1d=df_1d)

    # Determinism: byte-identical JSON
    assert sc_a.model_dump_json() == sc_b.model_dump_json()
    assert sc_a.group_scores["CE"] > 0
    assert sc_a.score > 0
    assert -100 <= sc_a.score <= 100


def test_cross_source_bse_nse_dedupe_corroboration():
    nse = NseCorpAnnouncementsAdapter()
    bse = BseAnnouncementsAdapter(bse_to_symbol={"500325": "RELIANCE"})
    nse_docs = nse.parse_raw(json.loads((FIXTURES / "nse_announcements.json").read_text(encoding="utf-8")))
    bse_docs = bse.parse_raw(json.loads((FIXTURES / "bse_announcements.json").read_text(encoding="utf-8")))

    deduper = DocumentDeduplicator(jaccard_threshold=0.75)
    d1, _ = normalize_document(nse_docs[0])
    d2, _ = normalize_document(bse_docs[0])

    dup1, cid1, n1, tier1, _ = deduper.register(d1, "T1")
    dup2, cid2, n2, tier2, _ = deduper.register(d2, "T1")

    assert not dup1
    assert not dup2
    assert cid1 == cid2
    assert n2 == 2
    assert tier2 == "T1"


def test_entity_resolution_ambiguous_never_guesses():
    cfg = IntelConfigBundle()
    resolver = EntityResolver(cfg)
    now = datetime.now(timezone.utc)
    ambig_doc = RawDocument(
        source_id="moneycontrol",
        external_id="ambig-1",
        title="TCS and Infosys compete for European banking mandate",
        body="Both TCS and Infosys submitted bids in the tender.",
        published_at_utc=now,
    )
    res = resolver.resolve(ambig_doc)
    assert res.primary_symbol is None
    assert res.scope == "sector"
    assert res.sector == "IT"


def test_scoring_mathematical_invariants():
    cfg = IntelConfigBundle()
    fanout = EventFanoutEngine(cfg)
    t0 = datetime(2026, 12, 17, 5, 0, tzinfo=timezone.utc)  # 10:30 IST (NSE open)

    ev_small = Event(
        event_id="e_small",
        type="RESULT_SURPRISE",
        group="CE",
        scope="symbol",
        symbol="TCS",
        sector="IT",
        direction=1,
        magnitude=30.0,
        tier="T1",
        n_sources=1,
        published_at=t0,
        effective_at=t0,
        title="Small beat",
    )
    ev_large = ev_small.model_copy(update={"event_id": "e_large", "magnitude": 75.0})

    c_small = score_single_event(ev_small, "TCS", "1D", t0 + timedelta(minutes=30), cfg, fanout)
    c_large = score_single_event(ev_large, "TCS", "1D", t0 + timedelta(minutes=30), cfg, fanout)
    assert c_small is not None and c_large is not None
    assert c_large.impact > c_small.impact

    # Monotonic decay over sessions
    c_t1 = score_single_event(ev_large, "TCS", "1D", t0 + timedelta(minutes=60), cfg, fanout)
    c_t2 = score_single_event(ev_large, "TCS", "1D", t0 + timedelta(minutes=180), cfg, fanout)
    assert c_t1 is not None and c_t2 is not None
    assert c_t1.dec > c_t2.dec
    assert c_t1.impact > c_t2.impact

    # Exact formula product identity
    expected = round(c_t1.raw * c_t1.rel * c_t1.rlb * c_t1.dec * c_t1.hm * c_t1.rem, 4)
    assert abs(c_t1.impact - expected) <= 1e-3
