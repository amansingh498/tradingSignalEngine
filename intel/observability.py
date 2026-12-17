"""
Observability: Structured JSON logging & Prometheus text metrics exposition.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List

from intel.settings import get_settings


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload)


def configure_logging() -> None:
    settings = get_settings()
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler()
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    if settings.log_format == "json":
        fmt: logging.Formatter = JsonLogFormatter()
    else:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    for h in root.handlers:
        h.setFormatter(fmt)


class MetricsRegistry:
    """Lightweight thread-safe/async-safe Prometheus text metric exporter."""

    def __init__(self) -> None:
        self.http_requests_total: int = 0
        self.ws_broadcasts_total: int = 0
        self.intel_events_ingested_total: int = 0

    def render_prometheus(
        self,
        ws_clients: int,
        sources_health: List[Dict[str, Any]],
        symbol_quality: Dict[str, str],
    ) -> str:
        sim_count = sum(1 for v in symbol_quality.values() if v == "SIMULATED")
        stale_count = sum(1 for v in symbol_quality.values() if v == "STALE")
        live_count = sum(1 for v in symbol_quality.values() if v == "LIVE")

        lines = [
            "# HELP aslan_ws_clients Number of active WebSocket clients",
            "# TYPE aslan_ws_clients gauge",
            f"aslan_ws_clients {ws_clients}",
            "# HELP aslan_http_requests_total Total HTTP requests processed",
            "# TYPE aslan_http_requests_total counter",
            f"aslan_http_requests_total {self.http_requests_total}",
            "# HELP aslan_ws_broadcasts_total Total WebSocket messages broadcast",
            "# TYPE aslan_ws_broadcasts_total counter",
            f"aslan_ws_broadcasts_total {self.ws_broadcasts_total}",
            "# HELP aslan_intel_events_ingested_total Total classified intel events ingested",
            "# TYPE aslan_intel_events_ingested_total counter",
            f"aslan_intel_events_ingested_total {self.intel_events_ingested_total}",
            "# HELP aslan_data_quality_symbols Count of watched symbols by feed quality",
            "# TYPE aslan_data_quality_symbols gauge",
            f'aslan_data_quality_symbols{{quality="LIVE"}} {live_count}',
            f'aslan_data_quality_symbols{{quality="SIMULATED"}} {sim_count}',
            f'aslan_data_quality_symbols{{quality="STALE"}} {stale_count}',
            "# HELP aslan_source_fail_count Consecutive failures per source adapter",
            "# TYPE aslan_source_fail_count gauge",
        ]
        for s in sources_health:
            sid = str(s.get("id", "unknown")).replace('"', "")
            lines.append(f'aslan_source_fail_count{{source="{sid}"}} {int(s.get("fail_count", 0))}')

        lines.extend([
            "# HELP aslan_source_lag_seconds Average ingest lag per source adapter",
            "# TYPE aslan_source_lag_seconds gauge",
        ])
        for s in sources_health:
            sid = str(s.get("id", "unknown")).replace('"', "")
            lines.append(f'aslan_source_lag_seconds{{source="{sid}"}} {float(s.get("avg_lag_seconds", 0.0))}')

        return "\n".join(lines) + "\n"


metrics_registry = MetricsRegistry()
