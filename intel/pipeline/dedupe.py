"""
Exact & Near-Duplicate Document Deduplication and Corroboration Clustering.
- Exact dedupe on (source_id, external_id) or raw_hash.
- Near-duplicate clustering across sources within 24h:
  normalized-title token Jaccard >= 0.8 merges into one cluster_id;
  cluster size = corroboration count n_sources.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple

from intel.models import RawDocument, Tier
from intel.sessions import ensure_utc


_STOPWORDS = {
    "the", "a", "an", "of", "to", "in", "for", "on", "with", "at", "by",
    "from", "as", "is", "are", "was", "were", "and", "or", "ltd", "limited",
    "india", "nse", "bse", "update", "press", "release",
}
_TOKEN_RE = re.compile(r"[a-z0-9]+")

TIER_RANK: Dict[str, int] = {"T1": 3, "T2": 2, "T3": 1}


def tokenize_title(title: str) -> Set[str]:
    tokens = set(_TOKEN_RE.findall(title.lower()))
    return {t for t in tokens if t not in _STOPWORDS and len(t) > 1}


def jaccard_similarity(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union > 0 else 0.0


@dataclass
class ClusterRecord:
    cluster_id: str
    tokens: Set[str]
    best_tier: Tier
    sources: Set[str] = field(default_factory=set)
    first_seen: datetime = field(default_factory=datetime.utcnow)
    last_seen: datetime = field(default_factory=datetime.utcnow)
    authority_confirmed: bool = False


class DocumentDeduplicator:
    """In-memory + preloadable deduplicator for incoming RawDocuments."""

    def __init__(self, jaccard_threshold: float = 0.8, window_hours: int = 24):
        self.jaccard_threshold = jaccard_threshold
        self.window = timedelta(hours=window_hours)
        self.seen_source_ext: Set[Tuple[str, str]] = set()
        self.seen_hashes: Set[str] = set()
        self.clusters: Dict[str, ClusterRecord] = {}

    def is_exact_duplicate(self, doc: RawDocument) -> bool:
        key = (doc.source_id, doc.external_id[:250])
        if key in self.seen_source_ext:
            return True
        if doc.raw_hash and doc.raw_hash in self.seen_hashes:
            return True
        return False

    def preload(
        self,
        records: List[Tuple[str, str, str, Optional[str], str, datetime]],
        now: Optional[datetime] = None,
    ) -> None:
        """
        Hydrates deduplicator state from DB rows:
        (source_id, external_id, raw_hash, cluster_id, title, published_at).
        """
        ref = ensure_utc(now or datetime.now(timezone.utc))
        for source_id, external_id, raw_hash, cluster_id, title, pub_at in records:
            self.seen_source_ext.add((source_id, external_id[:250]))
            if raw_hash:
                self.seen_hashes.add(raw_hash)
            pub_utc = ensure_utc(pub_at)
            if cluster_id and abs((ref - pub_utc).total_seconds()) <= self.window.total_seconds():
                rec = self.clusters.get(cluster_id)
                if rec is None:
                    self.clusters[cluster_id] = ClusterRecord(
                        cluster_id=cluster_id,
                        tokens=tokenize_title(title),
                        best_tier="T2",
                        sources={source_id},
                        first_seen=pub_utc,
                        last_seen=pub_utc,
                        authority_confirmed=False,
                    )
                else:
                    rec.sources.add(source_id)
                    rec.last_seen = max(rec.last_seen, pub_utc)

    def register(self, doc: RawDocument, tier: Tier) -> Tuple[bool, str, int, Tier, bool]:
        """
        Registers a document.
        Returns: (is_exact_dup, cluster_id, n_sources, best_tier, promoted_to_confirmed)
        """
        if self.is_exact_duplicate(doc):
            cid = doc.cluster_id or doc.raw_hash[:16]
            rec = self.clusters.get(cid)
            return True, cid, len(rec.sources) if rec else 1, rec.best_tier if rec else tier, False

        self.seen_source_ext.add((doc.source_id, doc.external_id[:250]))
        if doc.raw_hash:
            self.seen_hashes.add(doc.raw_hash)

        pub = ensure_utc(doc.published_at_utc)
        tokens = tokenize_title(doc.title)
        is_confirmed = bool(doc.metadata.get("authority_confirmed")) or tier == "T1"

        matched_cid: Optional[str] = None
        best_sim = 0.0
        for cid, rec in self.clusters.items():
            if abs((pub - rec.last_seen).total_seconds()) > self.window.total_seconds():
                continue
            sim = jaccard_similarity(tokens, rec.tokens)
            if sim >= self.jaccard_threshold and sim > best_sim:
                best_sim = sim
                matched_cid = cid

        if matched_cid is None:
            matched_cid = hashlib.sha256(
                f"{doc.raw_hash}|{doc.title}".encode("utf-8", errors="ignore")
            ).hexdigest()[:16]
            self.clusters[matched_cid] = ClusterRecord(
                cluster_id=matched_cid,
                tokens=tokens,
                best_tier=tier,
                sources={doc.source_id},
                first_seen=pub,
                last_seen=pub,
                authority_confirmed=is_confirmed,
            )
            return False, matched_cid, 1, tier, False

        rec = self.clusters[matched_cid]
        was_confirmed = rec.authority_confirmed
        rec.sources.add(doc.source_id)
        rec.last_seen = max(rec.last_seen, pub)
        if TIER_RANK.get(tier, 0) > TIER_RANK.get(rec.best_tier, 0):
            rec.best_tier = tier
        if is_confirmed:
            rec.authority_confirmed = True
        promoted = (not was_confirmed) and rec.authority_confirmed
        return False, matched_cid, len(rec.sources), rec.best_tier, promoted
