"""
Entity Resolution Engine.
Maps RawDocuments to NSE symbols, ISINs, subsidiaries, promoter groups,
key people, sectors, and government policy authorities.
Rule (Spec Section 3.4): Never guess a stock when ambiguous; downgrade to sector/market.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from intel.config_loader import IntelConfigBundle, PolicyAuthority
from intel.models import CompanyInfo, RawDocument, Scope


@dataclass
class EntityResolution:
    scope: Scope = "market"
    primary_symbol: Optional[str] = None
    matched_symbols: List[str] = field(default_factory=list)
    subsidiary_matches: List[str] = field(default_factory=list)
    sector: Optional[str] = None
    sectors_affected: List[str] = field(default_factory=list)
    authority: Optional[PolicyAuthority] = None
    match_confidence: float = 0.0
    relevance_type: str = "direct"  # direct | subsidiary | sector | market


class EntityResolver:
    def __init__(self, config: IntelConfigBundle):
        self.config = config
        self.isin_map: Dict[str, str] = {}
        self.bse_map: Dict[str, str] = {}
        self._direct_patterns: List[Tuple[str, re.Pattern]] = []
        self._group_patterns: List[Tuple[str, re.Pattern]] = []
        self._build_index()

    def _compile_word_pattern(self, term: str) -> Optional[re.Pattern]:
        clean = term.strip()
        if len(clean) < 2:
            return None
        escaped = re.escape(clean)
        return re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", re.IGNORECASE)

    def _build_index(self) -> None:
        self.isin_map.clear()
        self.bse_map.clear()
        self._direct_patterns.clear()
        self._group_patterns.clear()

        for sym, comp in self.config.companies.items():
            if comp.isin:
                self.isin_map[comp.isin.upper()] = sym
            if comp.bse_code:
                self.bse_map[comp.bse_code] = sym

            direct_terms = [sym, comp.name, *comp.aliases]
            for term in direct_terms:
                pat = self._compile_word_pattern(term)
                if pat:
                    self._direct_patterns.append((sym, pat))

            group_terms = [*comp.subsidiaries, *comp.key_people]
            for term in group_terms:
                pat = self._compile_word_pattern(term)
                if pat:
                    self._group_patterns.append((sym, pat))

    def resolve_authority(self, doc: RawDocument) -> Optional[PolicyAuthority]:
        text = f"{doc.title} {doc.body} {doc.metadata.get('ministry', '')} {doc.metadata.get('authority', '')}".lower()
        handle = str(doc.metadata.get("handle") or "").lower().lstrip("@")
        best_auth: Optional[PolicyAuthority] = None
        best_hits = 0

        for auth in self.config.policy_map.authorities:
            if handle and any(h.lower() == handle for h in auth.handles):
                return auth
            if auth.id == "rbi" and doc.source_id == "rbi":
                return auth
            if auth.id == "sebi" and doc.source_id == "sebi":
                return auth

            hits = sum(1 for kw in auth.trigger_keywords if kw.lower() in text)
            if auth.name.lower() in text:
                hits += 2
            if hits > best_hits:
                best_hits = hits
                best_auth = auth

        return best_auth if best_hits > 0 else None

    def resolve(self, doc: RawDocument) -> EntityResolution:
        # 1. Exact hint / ISIN / BSE code from official exchange filing
        hint = (doc.symbol_hint or "").strip().upper()
        if hint in self.config.companies:
            comp = self.config.companies[hint]
            return EntityResolution(
                scope="symbol",
                primary_symbol=hint,
                matched_symbols=[hint],
                sector=comp.sector,
                sectors_affected=[comp.sector],
                match_confidence=1.0,
                relevance_type="direct",
            )

        isin = str(doc.metadata.get("isin") or "").strip().upper()
        if isin in self.isin_map:
            sym = self.isin_map[isin]
            comp = self.config.companies[sym]
            return EntityResolution(
                scope="symbol",
                primary_symbol=sym,
                matched_symbols=[sym],
                sector=comp.sector,
                sectors_affected=[comp.sector],
                match_confidence=1.0,
                relevance_type="direct",
            )

        bse_code = str(doc.metadata.get("bse_code") or "").strip()
        if bse_code in self.bse_map:
            sym = self.bse_map[bse_code]
            comp = self.config.companies[sym]
            return EntityResolution(
                scope="symbol",
                primary_symbol=sym,
                matched_symbols=[sym],
                sector=comp.sector,
                sectors_affected=[comp.sector],
                match_confidence=1.0,
                relevance_type="direct",
            )

        # 2. Authority / Ministry check for PIB/RBI/SEBI/X government releases
        authority = self.resolve_authority(doc)
        if doc.source_id in ("pib", "rbi", "sebi", "x_accounts", "mospi_gst") and authority:
            if authority.market_wide and not authority.sectors:
                return EntityResolution(
                    scope="market",
                    authority=authority,
                    match_confidence=0.9,
                    relevance_type="market",
                )
            return EntityResolution(
                scope="sector" if authority.sectors else "market",
                sector=authority.sectors[0] if len(authority.sectors) == 1 else None,
                sectors_affected=list(authority.sectors),
                authority=authority,
                match_confidence=0.9,
                relevance_type="sector",
            )

        # 3. Title + body alias / subsidiary regex matching
        title_text = doc.title or ""
        full_text = f"{doc.title} {doc.body}".strip()

        title_hits: List[str] = []
        for sym, pat in self._direct_patterns:
            if sym not in title_hits and pat.search(title_text):
                title_hits.append(sym)

        if len(title_hits) == 1:
            sym = title_hits[0]
            comp = self.config.companies[sym]
            return EntityResolution(
                scope="symbol",
                primary_symbol=sym,
                matched_symbols=[sym],
                sector=comp.sector,
                sectors_affected=[comp.sector],
                authority=authority,
                match_confidence=0.95,
                relevance_type="direct",
            )

        body_hits: List[str] = list(title_hits)
        for sym, pat in self._direct_patterns:
            if sym not in body_hits and pat.search(full_text):
                body_hits.append(sym)

        if len(body_hits) == 1:
            sym = body_hits[0]
            comp = self.config.companies[sym]
            return EntityResolution(
                scope="symbol",
                primary_symbol=sym,
                matched_symbols=[sym],
                sector=comp.sector,
                sectors_affected=[comp.sector],
                authority=authority,
                match_confidence=0.85,
                relevance_type="direct",
            )

        # Ambiguous multi-company mention: downgrade to sector if all share same sector, else market
        if len(body_hits) > 1:
            sectors = list({self.config.companies[s].sector for s in body_hits if s in self.config.companies})
            if len(sectors) == 1:
                return EntityResolution(
                    scope="sector",
                    matched_symbols=body_hits,
                    sector=sectors[0],
                    sectors_affected=sectors,
                    authority=authority,
                    match_confidence=0.6,
                    relevance_type="sector",
                )
            return EntityResolution(
                scope="market",
                matched_symbols=body_hits,
                sectors_affected=sectors,
                authority=authority,
                match_confidence=0.4,
                relevance_type="market",
            )

        # 4. Subsidiary / key people match
        sub_hits: List[str] = []
        for sym, pat in self._group_patterns:
            if sym not in sub_hits and pat.search(full_text):
                sub_hits.append(sym)
        if len(sub_hits) == 1:
            sym = sub_hits[0]
            comp = self.config.companies[sym]
            return EntityResolution(
                scope="symbol",
                primary_symbol=sym,
                subsidiary_matches=[sym],
                sector=comp.sector,
                sectors_affected=[comp.sector],
                authority=authority,
                match_confidence=0.75,
                relevance_type="subsidiary",
            )

        # 5. Fallback to policy sector or market
        if authority:
            return EntityResolution(
                scope="sector" if authority.sectors else "market",
                sector=authority.sectors[0] if len(authority.sectors) == 1 else None,
                sectors_affected=list(authority.sectors),
                authority=authority,
                match_confidence=0.7,
                relevance_type="sector",
            )

        return EntityResolution(scope="market", match_confidence=0.3, relevance_type="market")
