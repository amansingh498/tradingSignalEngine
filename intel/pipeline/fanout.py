"""
Impact Graph Fan-Out & Relevance Resolver (Spec Section 3.7 & Section 4).
Computes relevance factor `rel` between any Event and a target stock `symbol`:
  - 1.0: direct match on symbol
  - 0.6: group / subsidiary match
  - 0.5 * |beta| or sector match for SECTOR_POLICY / GOV_STATEMENT / sector events
  - 0.3: bellwether read-across for RESULT_SURPRISE / GUIDANCE_CHANGE within 3 sessions
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional, Tuple

from intel.config_loader import IntelConfigBundle
from intel.models import Event


@dataclass
class EventTarget:
    symbol: str
    relevance: float
    relation: str  # direct | subsidiary | bellwether_read_across | sector_policy | peer


class EventFanoutEngine:
    def __init__(self, config: IntelConfigBundle):
        self.config = config

    def affected_symbols(self, event: Event) -> List[EventTarget]:
        targets: List[EventTarget] = []
        seen = set()

        rel_cfg = self.config.thresholds.relevance
        direct_w = float(rel_cfg.get("direct_symbol", 1.0))
        bell_w = float(rel_cfg.get("bellwether_read_across", 0.3))

        # 1. Direct symbol event
        if event.symbol and event.symbol in self.config.companies:
            targets.append(EventTarget(symbol=event.symbol, relevance=direct_w, relation="direct"))
            seen.add(event.symbol)

            comp = self.config.companies[event.symbol]
            # Bellwether read-across to peers on results / guidance
            if comp.is_bellwether and event.type in ("RESULT_SURPRISE", "GUIDANCE_CHANGE"):
                for peer in comp.peers:
                    if peer in self.config.companies and peer not in seen:
                        targets.append(
                            EventTarget(symbol=peer, relevance=bell_w, relation="bellwether_read_across")
                        )
                        seen.add(peer)

        # 2. Sector / Policy / Market events
        sectors_affected = list(event.numeric_fields.get("sectors_affected") or [])
        if event.sector and event.sector not in sectors_affected:
            sectors_affected.append(event.sector)

        if sectors_affected:
            for sym, comp in self.config.companies.items():
                if sym in seen:
                    continue
                if comp.sector in sectors_affected:
                    rel = 0.8 if event.type in ("SECTOR_POLICY", "GOV_STATEMENT") else 0.5
                    targets.append(EventTarget(symbol=sym, relevance=rel, relation="sector_policy"))
                    seen.add(sym)
        elif event.scope == "market" and event.type in ("SECTOR_POLICY", "GOV_STATEMENT", "MACRO_RELEASE", "GEOPOLITICAL"):
            for sym in self.config.companies:
                if sym not in seen:
                    targets.append(EventTarget(symbol=sym, relevance=0.45, relation="market"))
                    seen.add(sym)

        return targets

    def relevance_for_symbol(
        self,
        event: Event,
        target_symbol: str,
        as_of: datetime,
    ) -> Tuple[float, str]:
        sym = target_symbol.upper()
        comp = self.config.companies.get(sym)
        if not comp:
            return 0.0, "none"

        rel_cfg = self.config.thresholds.relevance
        direct_w = float(rel_cfg.get("direct_symbol", 1.0))
        sub_w = float(rel_cfg.get("group_or_subsidiary", 0.6))
        bell_w = float(rel_cfg.get("bellwether_read_across", 0.3))
        bell_lag = float(rel_cfg.get("bellwether_lag_sessions", 3))
        sector_factor = float(rel_cfg.get("sector_or_peer_factor", 0.5))

        if event.symbol == sym:
            if event.numeric_fields.get("is_subsidiary"):
                return sub_w, "subsidiary"
            return direct_w, "direct"

        # Bellwether read-across (results / guidance from bellwether within 3 sessions)
        if event.symbol and event.symbol in self.config.companies:
            src_comp = self.config.companies[event.symbol]
            if (
                src_comp.is_bellwether
                and event.type in ("RESULT_SURPRISE", "GUIDANCE_CHANGE")
                and (sym in src_comp.peers or event.symbol in comp.peers)
            ):
                age_sess = self.config.calendar.age_in_sessions(event.published_at, as_of)
                if age_sess <= bell_lag:
                    return bell_w, "bellwether_read_across"

        # Sector policy / government statement / sector-wide events
        sectors_affected = list(event.numeric_fields.get("sectors_affected") or [])
        if event.sector and event.sector not in sectors_affected:
            sectors_affected.append(event.sector)

        if comp.sector in sectors_affected:
            if event.type in ("SECTOR_POLICY", "GOV_STATEMENT"):
                return 0.8, "sector_policy"
            return sector_factor, "sector"

        if event.scope == "market" and event.type in ("SECTOR_POLICY", "GOV_STATEMENT", "MACRO_RELEASE", "GEOPOLITICAL"):
            return 0.45, "market"

        return 0.0, "none"
