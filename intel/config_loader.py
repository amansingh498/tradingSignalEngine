"""
Versioned YAML/CSV Configuration Loader & Validator for intel/.
Validates all config files with Pydantic v2, computes deterministic SHA-256
config_hash, and supports runtime hot-reload + versioned updates.
"""
from __future__ import annotations

import csv
import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from pydantic import BaseModel, Field, model_validator

from intel.models import CompanyInfo
from intel.sessions import SessionCalendar


DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent / "config"


class SourceDefinition(BaseModel):
    id: str
    name: str
    tier: str = "T2"
    method: str = "rss"
    poll_seconds_market: int = 120
    poll_seconds_off: int = 600
    parser: str = ""
    enabled: bool = True
    rate_limit_per_min: int = 15
    urls: Dict[str, Any] = Field(default_factory=dict)
    notes: str = ""


class SourcesConfig(BaseModel):
    sources: List[SourceDefinition] = Field(default_factory=list)


class EventTaxonomyRule(BaseModel):
    group: str
    half_life_sessions: float = 5.0
    horizon_mult: Dict[str, float] = Field(default_factory=lambda: {"1D": 1.0, "1W": 1.0, "2W": 1.0})
    default_sign: int = 1
    base_magnitude: float = 25.0
    keywords: List[str] = Field(default_factory=list)
    regex_patterns: List[str] = Field(default_factory=list)
    description: str = ""


class TaxonomyConfig(BaseModel):
    version: str = "1.0.0"
    event_types: Dict[str, EventTaxonomyRule] = Field(default_factory=dict)


class SensitivitiesConfig(BaseModel):
    version: str = "1.0.0"
    variables: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    sectors: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    company_overrides: Dict[str, Dict[str, float]] = Field(default_factory=dict)


class PolicyAuthority(BaseModel):
    id: str
    name: str
    tier: str = "T1"
    handles: List[str] = Field(default_factory=list)
    sectors: List[str] = Field(default_factory=list)
    market_wide: bool = False
    trigger_keywords: List[str] = Field(default_factory=list)
    positive_keywords: List[str] = Field(default_factory=list)
    negative_keywords: List[str] = Field(default_factory=list)
    default_magnitude: float = 35.0


class PolicyMapConfig(BaseModel):
    version: str = "1.0.0"
    authorities: List[PolicyAuthority] = Field(default_factory=list)


class WeightsConfig(BaseModel):
    version: str = "1.0.0"
    group_saturation_k: Dict[str, float] = Field(default_factory=dict)
    horizon_weights: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    fundamentals: Dict[str, Any] = Field(default_factory=dict)
    flows: Dict[str, Any] = Field(default_factory=dict)
    sentiment: Dict[str, Any] = Field(default_factory=dict)
    macro_transmission: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_horizon_weights_sum(self) -> "WeightsConfig":
        for horizon, weights in self.horizon_weights.items():
            total = sum(weights.values())
            if abs(total - 1.0) > 1e-4:
                raise ValueError(f"Horizon '{horizon}' weights must sum to 1.0, got {total:.6f}")
        return self


class ThresholdsConfig(BaseModel):
    version: str = "1.0.0"
    market: Dict[str, Any] = Field(default_factory=dict)
    verdicts: Dict[str, Any] = Field(default_factory=dict)
    reliability: Dict[str, Any] = Field(default_factory=dict)
    relevance: Dict[str, Any] = Field(default_factory=dict)
    priced_in: Dict[str, Any] = Field(default_factory=dict)
    confidence: Dict[str, Any] = Field(default_factory=dict)
    expected_move: Dict[str, Any] = Field(default_factory=dict)
    overrides: Dict[str, Any] = Field(default_factory=dict)
    alerts: Dict[str, Any] = Field(default_factory=dict)
    disclaimer: str = "Quantitative signal intelligence for research & informational purposes only. Not investment advice."


def _split_list(val: Optional[str]) -> List[str]:
    if not val:
        return []
    return [item.strip() for item in val.split(";") if item.strip()]


class IntelConfigBundle:
    """Loaded, validated, and hashed configuration bundle."""

    def __init__(self, config_dir: Optional[Path] = None):
        self.config_dir = Path(config_dir or DEFAULT_CONFIG_DIR)
        self.sources: SourcesConfig = SourcesConfig()
        self.taxonomy: TaxonomyConfig = TaxonomyConfig()
        self.sensitivities: SensitivitiesConfig = SensitivitiesConfig()
        self.policy_map: PolicyMapConfig = PolicyMapConfig()
        self.weights: WeightsConfig = WeightsConfig()
        self.thresholds: ThresholdsConfig = ThresholdsConfig()
        self.companies: Dict[str, CompanyInfo] = {}
        self.holidays: List[date] = []
        self.holiday_descriptions: Dict[date, str] = {}
        self.calendar: SessionCalendar = SessionCalendar()
        self.config_hash: str = ""
        self.yaml_blob: str = ""
        self.reload()

    def _read_yaml(self, filename: str) -> Dict[str, Any]:
        path = self.config_dir / filename
        with path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    def reload(self) -> str:
        raw_sources = self._read_yaml("sources.yaml")
        raw_taxonomy = self._read_yaml("event_taxonomy.yaml")
        raw_sensitivities = self._read_yaml("sensitivities.yaml")
        raw_policy = self._read_yaml("policy_map.yaml")
        raw_weights = self._read_yaml("weights.yaml")
        raw_thresholds = self._read_yaml("thresholds.yaml")

        self.sources = SourcesConfig(**raw_sources)
        self.taxonomy = TaxonomyConfig(**raw_taxonomy)
        self.sensitivities = SensitivitiesConfig(**raw_sensitivities)
        self.policy_map = PolicyMapConfig(**raw_policy)
        self.weights = WeightsConfig(**raw_weights)
        self.thresholds = ThresholdsConfig(**raw_thresholds)

        self.companies = self._load_companies()
        self.holidays, self.holiday_descriptions = self._load_holidays()
        self.calendar = SessionCalendar(self.holidays)

        canonical = json.dumps(
            {
                "sources": self.sources.model_dump(),
                "taxonomy": self.taxonomy.model_dump(),
                "sensitivities": self.sensitivities.model_dump(),
                "policy_map": self.policy_map.model_dump(),
                "weights": self.weights.model_dump(),
                "thresholds": self.thresholds.model_dump(),
                "companies_count": len(self.companies),
                "holidays_count": len(self.holidays),
            },
            sort_keys=True,
        )
        self.yaml_blob = canonical
        self.config_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        return self.config_hash

    def _load_companies(self) -> Dict[str, CompanyInfo]:
        path = self.config_dir / "companies.csv"
        companies: Dict[str, CompanyInfo] = {}
        with path.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                sym = row["symbol"].strip().upper()
                companies[sym] = CompanyInfo(
                    symbol=sym,
                    isin=row.get("isin", "").strip(),
                    bse_code=row.get("bse_code", "").strip(),
                    name=row.get("name", sym).strip(),
                    aliases=_split_list(row.get("aliases")),
                    sector=row.get("sector", "Unknown").strip(),
                    industry=row.get("industry", "").strip(),
                    mcap_bucket=row.get("mcap_bucket", "LARGE").strip(),
                    promoter_group=row.get("promoter_group", "").strip(),
                    subsidiaries=_split_list(row.get("subsidiaries")),
                    key_people=_split_list(row.get("key_people")),
                    peers=_split_list(row.get("peers")),
                    suppliers=_split_list(row.get("suppliers")),
                    customers=_split_list(row.get("customers")),
                    is_bellwether=str(row.get("is_bellwether", "false")).strip().lower() == "true",
                    revenue_mix_domestic_pct=float(row.get("revenue_mix_domestic_pct") or 100.0),
                    revenue_mix_export_pct=float(row.get("revenue_mix_export_pct") or 0.0),
                    revenue_mix_usd_pct=float(row.get("revenue_mix_usd_pct") or 0.0),
                    commodity_inputs=_split_list(row.get("commodity_inputs")),
                    commodity_outputs=_split_list(row.get("commodity_outputs")),
                    fo_eligible=str(row.get("fo_eligible", "true")).strip().lower() == "true",
                    index_membership=_split_list(row.get("index_membership")),
                )
        return companies

    def _load_holidays(self) -> tuple[List[date], Dict[date, str]]:
        path = self.config_dir / "holidays.csv"
        holidays: List[date] = []
        descriptions: Dict[date, str] = {}
        with path.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                d = date.fromisoformat(row["date"].strip())
                holidays.append(d)
                descriptions[d] = row.get("description", "NSE Holiday").strip()
        return holidays, descriptions

    def get_source(self, source_id: str) -> Optional[SourceDefinition]:
        for src in self.sources.sources:
            if src.id == source_id:
                return src
        return None

    def get_beta(self, symbol: str, variable: str) -> float:
        sym = symbol.upper()
        overrides = self.sensitivities.company_overrides.get(sym, {})
        if variable in overrides:
            return float(overrides[variable])
        comp = self.companies.get(sym)
        if not comp:
            return 0.0
        sector_betas = self.sensitivities.sectors.get(comp.sector, {})
        return float(sector_betas.get(variable, 0.0))

    def update_weights(
        self,
        horizon_weights: Optional[Dict[str, Dict[str, float]]] = None,
        thresholds_patch: Optional[Dict[str, Any]] = None,
        persist: bool = False,
    ) -> str:
        """
        Hot-updates weights/thresholds in memory and recomputes config_hash.
        Only writes back to local YAML files if persist=True and ENV != prod;
        production deployments persist immutable snapshots in config_versions DB table.
        """
        from intel.settings import get_settings

        write_disk = bool(persist and not get_settings().is_prod)

        if horizon_weights:
            merged = dict(self.weights.horizon_weights)
            for h, group_map in horizon_weights.items():
                total = sum(group_map.values())
                if total <= 0:
                    raise ValueError(f"Weights for {h} must sum > 0")
                # Normalize gracefully to exact sum = 1.0
                merged[h] = {k: round(float(v) / total, 6) for k, v in group_map.items()}
                # Adjust rounding residue on largest key
                diff = 1.0 - sum(merged[h].values())
                if abs(diff) > 0:
                    max_k = max(merged[h], key=lambda k: merged[h][k])
                    merged[h][max_k] = round(merged[h][max_k] + diff, 6)
            new_weights = WeightsConfig(**{**self.weights.model_dump(), "horizon_weights": merged})
            self.weights = new_weights
            if write_disk:
                with (self.config_dir / "weights.yaml").open("w", encoding="utf-8") as f:
                    yaml.safe_dump(self.weights.model_dump(), f, sort_keys=False)

        if thresholds_patch:
            cur_t = self.thresholds.model_dump()
            for section, vals in thresholds_patch.items():
                if isinstance(vals, dict) and isinstance(cur_t.get(section), dict):
                    cur_t[section] = {**cur_t[section], **vals}
                else:
                    cur_t[section] = vals
            self.thresholds = ThresholdsConfig(**cur_t)
            if write_disk:
                with (self.config_dir / "thresholds.yaml").open("w", encoding="utf-8") as f:
                    yaml.safe_dump(self.thresholds.model_dump(), f, sort_keys=False)

        canonical = json.dumps(
            {
                "sources": self.sources.model_dump(),
                "taxonomy": self.taxonomy.model_dump(),
                "sensitivities": self.sensitivities.model_dump(),
                "policy_map": self.policy_map.model_dump(),
                "weights": self.weights.model_dump(),
                "thresholds": self.thresholds.model_dump(),
                "companies_count": len(self.companies),
                "holidays_count": len(self.holidays),
            },
            sort_keys=True,
        )
        self.yaml_blob = canonical
        self.config_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        return self.config_hash

    def apply_snapshot_json(self, blob: str) -> Optional[str]:
        """Restores weights & thresholds from an immutable config_versions JSON snapshot."""
        try:
            data = json.loads(blob)
            if "weights" in data:
                self.weights = WeightsConfig(**data["weights"])
            if "thresholds" in data:
                self.thresholds = ThresholdsConfig(**data["thresholds"])
            canonical = json.dumps(
                {
                    "sources": self.sources.model_dump(),
                    "taxonomy": self.taxonomy.model_dump(),
                    "sensitivities": self.sensitivities.model_dump(),
                    "policy_map": self.policy_map.model_dump(),
                    "weights": self.weights.model_dump(),
                    "thresholds": self.thresholds.model_dump(),
                    "companies_count": len(self.companies),
                    "holidays_count": len(self.holidays),
                },
                sort_keys=True,
            )
            self.yaml_blob = canonical
            self.config_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
            return self.config_hash
        except Exception:
            return None
