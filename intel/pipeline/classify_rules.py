"""
Deterministic Rule-Based Event Classifier (Spec Section 3.5 & Section 6).
Maps normalized RawDocuments + extracted numbers + EntityResolution into
typed Event objects with sign, magnitude [0..100], expiry, and rumour flags.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Tuple

from intel.config_loader import IntelConfigBundle
from intel.models import Event, GroupCode, RawDocument, Tier
from intel.pipeline.entities import EntityResolution
from intel.sessions import ensure_utc


_RUMOUR_RE = re.compile(
    r"\b(?:rumour|rumor|reportedly|sources say|people familiar|likely to|mulling|considering|buzz|unconfirmed|speculation)\b",
    re.IGNORECASE,
)

# Priority order so severe / unambiguous filings take precedence over generic keywords
CLASSIFICATION_PRIORITY: List[str] = [
    "AUDITOR_FRAUD_DEFAULT",
    "SURVEILLANCE",
    "REGULATORY_ACTION",
    "PRODUCT_REGULATORY",
    "OPERATIONAL_INCIDENT",
    "RESULT_SURPRISE",
    "GUIDANCE_CHANGE",
    "ORDER_WIN",
    "MNA_TARGET",
    "MNA_ACQUIRER",
    "FUNDRAISE_PROMOTER",
    "FUNDRAISE_DILUTIVE",
    "BUYBACK",
    "PROMOTER_PLEDGE",
    "INSIDER_TRADE",
    "BULK_BLOCK_DEAL",
    "DIVIDEND_BONUS_SPLIT",
    "RATING_CHANGE",
    "BROKER_RATING",
    "MGMT_CHANGE",
    "CAPEX_EXPANSION",
    "LITIGATION",
    "INDEX_CHANGE",
    "SECTOR_POLICY",
    "GOV_STATEMENT",
    "MACRO_RELEASE",
    "GEOPOLITICAL",
]

# Approximate TTM revenue proxy (INR Cr) by market-cap bucket when company TTM isn't in metadata
DEFAULT_TTM_REV_CR: Dict[str, float] = {
    "LARGE": 40000.0,
    "MID": 8000.0,
    "SMALL": 2000.0,
}

DEFAULT_MCAP_CR: Dict[str, float] = {
    "LARGE": 120000.0,
    "MID": 25000.0,
    "SMALL": 5000.0,
}


def _has_any(text: str, terms: Tuple[str, ...]) -> bool:
    return any(t in text for t in terms)


def _compute_sign_and_mag(
    event_type: str,
    text: str,
    numbers: Dict[str, Any],
    doc: RawDocument,
    res: EntityResolution,
    config: IntelConfigBundle,
) -> Tuple[int, float]:
    lower = text.lower()
    rule = config.taxonomy.event_types.get(event_type)
    base_mag = float(rule.base_magnitude) if rule else 25.0
    default_sign = int(rule.default_sign) if rule else 1

    pcts: List[float] = numbers.get("percentages") or []
    first_pct = abs(pcts[0]) if pcts else 0.0
    primary_cr = float(numbers.get("primary_amount_cr") or 0.0)

    comp = config.companies.get(res.primary_symbol or "")
    mcap_bucket = comp.mcap_bucket if comp else "LARGE"
    ttm_rev_cr = float(doc.metadata.get("ttm_revenue_cr") or DEFAULT_TTM_REV_CR.get(mcap_bucket, 20000.0))
    mcap_cr = float(doc.metadata.get("mcap_cr") or DEFAULT_MCAP_CR.get(mcap_bucket, 80000.0))

    if event_type == "AUDITOR_FRAUD_DEFAULT":
        if "clarif" in lower or "withdrawn" in lower or "reinstated" in lower:
            return 1, 25.0
        mag = 85.0 if ("fraud" in lower or "default" in lower or "forensic" in lower) else 80.0
        return -1, mag

    if event_type == "RESULT_SURPRISE":
        pat_s = numbers.get("pat_surprise_pct")
        ebitda_s = numbers.get("ebitda_surprise_pct")
        if pat_s is not None and ebitda_s is not None:
            blended = 0.5 * float(pat_s) + 0.5 * float(ebitda_s)
        elif pat_s is not None:
            blended = float(pat_s)
        elif ebitda_s is not None:
            blended = float(ebitda_s)
        else:
            pat_y = numbers.get("pat_yoy_pct")
            ebitda_y = numbers.get("ebitda_yoy_pct")
            if pat_y is not None and ebitda_y is not None:
                blended = 0.5 * float(pat_y) + 0.5 * float(ebitda_y)
            elif pat_y is not None:
                blended = float(pat_y)
            elif ebitda_y is not None:
                blended = float(ebitda_y)
            else:
                # Infer sign from wording + first pct
                neg = _has_any(lower, ("miss", "missed", "below", "decline", "fell", "loss", "weak", "slump", "drop"))
                pos = _has_any(lower, ("beat", "beats", "above", "rose", "jumped", "surged", "strong", "record", "grew"))
                sign_val = -1 if (neg and not pos) else 1
                blended = sign_val * (first_pct if first_pct > 0 else 8.0)

        sign = 1 if blended >= 0 else -1
        mag = min(90.0, max(10.0, 4.5 * abs(blended)))
        return sign, round(mag, 2)

    if event_type == "GUIDANCE_CHANGE":
        neg = _has_any(lower, ("cut", "cuts", "lower", "lowers", "trim", "trims", "slash", "reduce", "downgrade"))
        sign = -1 if neg else 1
        mag = min(80.0, 30.0 + 3.0 * min(20.0, first_pct))
        return sign, round(mag, 2)

    if event_type == "ORDER_WIN":
        if "cancel" in lower or "terminated" in lower:
            return -1, min(70.0, max(20.0, 100.0 * primary_cr / max(1.0, 0.25 * ttm_rev_cr)))
        if primary_cr > 0:
            mag = min(70.0, max(10.0, 100.0 * primary_cr / max(1.0, 0.25 * ttm_rev_cr)))
        else:
            mag = 28.0
        return 1, round(mag, 2)

    if event_type == "CAPEX_EXPANSION":
        mag = 30.0
        if "debt" in lower and primary_cr > 0.3 * mcap_cr:
            mag = 18.0
        return 1, mag

    if event_type == "MNA_TARGET":
        premium = first_pct if first_pct > 0 else 15.0
        return 1, round(min(90.0, 3.0 * premium), 2)

    if event_type == "MNA_ACQUIRER":
        if "debt" in lower or (primary_cr > 0.15 * mcap_cr):
            return -1, 25.0
        return 1, 10.0

    if event_type == "FUNDRAISE_DILUTIVE":
        dilution = float(doc.metadata.get("dilution_pct") or (first_pct if 0 < first_pct <= 25 else 5.0))
        discount = float(doc.metadata.get("discount_pct") or 3.0)
        mag = min(60.0, 4.0 * dilution + 2.0 * discount)
        return -1, round(mag, 2)

    if event_type == "FUNDRAISE_PROMOTER":
        return 1, 25.0

    if event_type == "BUYBACK":
        premium = first_pct if 0 < first_pct <= 40 else 15.0
        return 1, round(min(70.0, 20.0 + 2.0 * premium), 2)

    if event_type == "DIVIDEND_BONUS_SPLIT":
        if "special" in lower:
            yld = first_pct if 0 < first_pct <= 15 else 2.0
            return 1, round(min(40.0, 15.0 + 5.0 * yld), 2)
        return 1, 15.0

    if event_type == "PROMOTER_PLEDGE":
        if _has_any(lower, ("release", "revocation", "revoked", "unpledge", "reduced")):
            return 1, 30.0
        return -1, 45.0

    if event_type == "INSIDER_TRADE":
        neg = _has_any(lower, ("sold", "sale", "disposal", "sell", "offload"))
        sign = -1 if neg else 1
        mag = min(40.0, 20.0 + min(20.0, primary_cr / 10.0))
        return sign, round(mag, 2)

    if event_type == "BULK_BLOCK_DEAL":
        neg = _has_any(lower, ("promoter sold", "pe exit", "offload", "block sale", "seller"))
        pos = _has_any(lower, ("mutual fund", "mf bought", "fii bought", "abu dhabi", "gic", "nomura", "blackrock"))
        sign = -1 if (neg and not pos) else 1
        eq_pct = first_pct if 0 < first_pct <= 10 else 1.5
        return sign, round(min(50.0, max(15.0, 15.0 * eq_pct)), 2)

    if event_type == "RATING_CHANGE":
        if _has_any(lower, ("downgrade", "negative", "watch negative")):
            return -1, 35.0
        if "reaffirmed" in lower and "positive" not in lower:
            return 1, 10.0
        return 1, 35.0

    if event_type == "BROKER_RATING":
        neg = _has_any(lower, ("downgrade", "sell", "underperform", "reduce", "cuts target"))
        sign = -1 if neg else 1
        mag = min(45.0, 10.0 + 2.0 * min(20.0, first_pct if first_pct > 0 else 8.0))
        return sign, round(mag, 2)

    if event_type == "MGMT_CHANGE":
        if _has_any(lower, ("resign", "abrupt", "step down", "cessation", "terminated")):
            mag = 10.0 if "planned" in lower or "superannuation" in lower else 40.0
            return -1, mag
        return 1, 15.0

    if event_type == "REGULATORY_ACTION":
        if _has_any(lower, ("lifted", "revoked", "cleared", "relief", "quashed")):
            return 1, 35.0
        ops_ban = _has_any(lower, ("ban", "restriction", "embargo", "suspend", "cease"))
        pen_ratio_mag = min(50.0, (primary_cr / max(1.0, mcap_cr)) * 5000.0) if primary_cr > 0 else 25.0
        mag = min(90.0, pen_ratio_mag + (60.0 if ops_ban else 0.0))
        return -1, round(max(20.0, mag), 2)

    if event_type == "LITIGATION":
        pos = _has_any(lower, ("won", "favour", "in favor", "dismissed", "stay granted", "relief"))
        sign = 1 if pos else -1
        mag = min(60.0, max(15.0, (primary_cr / max(1.0, mcap_cr)) * 4000.0)) if primary_cr > 0 else 25.0
        return sign, round(mag, 2)

    if event_type == "PRODUCT_REGULATORY":
        if _has_any(lower, ("warning letter", "oai", "import alert", "ban", "rejected")):
            return -1, 60.0
        if _has_any(lower, ("form 483", "observations")):
            return -1, 35.0
        if _has_any(lower, ("approval", "eir", "cleared", "nai", "vail", "patent granted", "licence win")):
            return 1, 30.0
        return 1, 20.0

    if event_type == "OPERATIONAL_INCIDENT":
        severe = _has_any(lower, ("major fire", "shutdown", "explosion", "cyberattack", "ransomware", "recall"))
        return -1, 50.0 if severe else 35.0

    if event_type == "INDEX_CHANGE":
        if _has_any(lower, ("exclusion", "excluded", "deleted", "removal")):
            return -1, 45.0
        if "f&o inclusion" in lower:
            return 1, 15.0
        return 1, 45.0

    if event_type == "SURVEILLANCE":
        if _has_any(lower, ("exit", "removed from asm", "removed from f&o ban")):
            return 1, 20.0
        if "f&o ban" in lower:
            return -1, 5.0  # F&O ban is flag-only in overrides
        if "stage 4" in lower or "stage iv" in lower or "stage 3" in lower:
            return -1, 45.0
        if "t2t" in lower or "trade-to-trade" in lower:
            return -1, 30.0
        return -1, 25.0

    if event_type in ("SECTOR_POLICY", "GOV_STATEMENT"):
        auth = res.authority
        sign = 1
        mag = float(auth.default_magnitude) if auth else 35.0
        if auth:
            pos_hits = sum(1 for kw in auth.positive_keywords if kw.lower() in lower)
            neg_hits = sum(1 for kw in auth.negative_keywords if kw.lower() in lower)
            if neg_hits > pos_hits:
                sign = -1
            elif pos_hits == 0 and neg_hits == 0:
                if _has_any(lower, ("hike", "ban", "penalty", "cess", "tax", "cut subsidy", "restrict")):
                    sign = -1
        if event_type == "GOV_STATEMENT":
            mag = min(40.0, mag)
        return sign, round(mag, 2)

    if event_type == "MACRO_RELEASE":
        z = float(doc.metadata.get("surprise_z") or 0.0)
        if z != 0.0:
            sign = 1 if z > 0 else -1
            return sign, round(min(60.0, abs(z) * 20.0), 2)
        return default_sign, base_mag

    if event_type == "GEOPOLITICAL":
        return -1, 35.0

    return default_sign, base_mag


def classify_document_rules(
    doc: RawDocument,
    numbers: Dict[str, Any],
    res: EntityResolution,
    config: IntelConfigBundle,
    tier: Tier,
    n_sources: int,
    cluster_id: str,
    promoted_confirmed: bool = False,
) -> Event:
    combined = f"{doc.title} {doc.body}".strip()
    lower = combined.lower()

    matched_type: Optional[str] = None

    # Special metadata shortcuts from structured feeds
    kind = str(doc.metadata.get("kind") or "")
    if kind == "fno_ban":
        matched_type = "SURVEILLANCE"
    elif doc.source_id == "mospi_gst":
        matched_type = "MACRO_RELEASE"

    if matched_type is None:
        for ev_type in CLASSIFICATION_PRIORITY:
            rule = config.taxonomy.event_types.get(ev_type)
            if not rule:
                continue
            # Check regex patterns first, then keywords
            regex_hit = any(re.search(pat, combined, re.IGNORECASE) for pat in rule.regex_patterns)
            kw_hit = any(kw.lower() in lower for kw in rule.keywords)
            if regex_hit or kw_hit:
                matched_type = ev_type
                break

    # Policy / Authority handling: official T1 PIB/RBI/SEBI -> SECTOR_POLICY; unconfirmed tweet -> GOV_STATEMENT
    if matched_type in ("SECTOR_POLICY", "GOV_STATEMENT") or (res.authority and matched_type is None):
        is_confirmed = bool(doc.metadata.get("authority_confirmed")) or tier == "T1" or promoted_confirmed
        matched_type = "SECTOR_POLICY" if is_confirmed else "GOV_STATEMENT"

    if matched_type is None:
        matched_type = "NEWS_NEUTRAL"

    rule = config.taxonomy.event_types.get(matched_type)
    group: GroupCode = (rule.group if rule else "SE")  # type: ignore[assignment]
    hl_sessions = float(rule.half_life_sessions if rule else 2.0)

    sign, mag = _compute_sign_and_mag(matched_type, combined, numbers, doc, res, config)

    # Cap GOV_STATEMENT at 40 until confirmed by PIB/gazette
    if matched_type == "GOV_STATEMENT":
        mag = min(40.0, mag)

    is_rumour = bool(_RUMOUR_RE.search(combined)) or (tier == "T3" and n_sources < 2)
    if matched_type in ("AUDITOR_FRAUD_DEFAULT", "RESULT_SURPRISE", "SURVEILLANCE") and tier == "T1":
        is_rumour = False

    pub_utc = ensure_utc(doc.published_at_utc)
    if is_rumour:
        expiry_sessions = float(config.thresholds.reliability.get("rumour_expiry_sessions", 2.0))
        expires_at = config.calendar.add_sessions(pub_utc, expiry_sessions)
    else:
        expires_at = config.calendar.add_sessions(pub_utc, hl_sessions * 5.0)

    event_id = hashlib.sha256(
        f"{doc.source_id}|{doc.external_id}|{matched_type}|{res.primary_symbol or res.sector or 'MKT'}".encode()
    ).hexdigest()[:20]

    numeric_fields = dict(numbers)
    if res.sectors_affected:
        numeric_fields["sectors_affected"] = res.sectors_affected
    if res.authority:
        numeric_fields["authority"] = res.authority.id
    if doc.metadata:
        for k in ("fno_ban", "macro_metric", "surprise_z", "is_official_tweet", "kind"):
            if k in doc.metadata:
                numeric_fields[k] = doc.metadata[k]

    return Event(
        event_id=event_id,
        type=matched_type,
        group=group,
        scope=res.scope,
        symbol=res.primary_symbol,
        sector=res.sector,
        direction=sign,
        magnitude=round(max(0.0, min(100.0, mag)), 2),
        numeric_fields=numeric_fields,
        cluster_id=cluster_id,
        tier=tier,
        n_sources=n_sources,
        published_at=pub_utc,
        effective_at=pub_utc,
        expires_at=expires_at,
        is_rumour=is_rumour,
        source_url=doc.url,
        title=doc.title,
        classifier="rules",
        classifier_version="1.0.0",
    )
