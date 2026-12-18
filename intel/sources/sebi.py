"""
SEBI Circulars and Enforcement Orders RSS Adapter (T1).
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, List, Optional

from intel.models import RawDocument
from intel.sessions import ensure_utc
from intel.sources.base import SourceAdapter
from intel.sources.moneycontrol import _parse_rss_feed


class SebiRssAdapter(SourceAdapter):
    DEFAULT_URL = "https://www.sebi.gov.in/sebirss.xml"

    def __init__(self, url: Optional[str] = None, enabled: bool = True, rate_limit_per_min: int = 10):
        super().__init__(
            source_id="sebi",
            tier="T1",
            enabled=enabled,
            rate_limit_per_min=rate_limit_per_min,
        )
        self.url = url or self.DEFAULT_URL

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        if isinstance(payload, str):
            docs = _parse_rss_feed(payload, self.source_id, feed_tag="sebi", max_snippet=1200)
            for d in docs:
                d.metadata["authority"] = "SEBI"
                d.metadata["authority_confirmed"] = True
            return docs
        return []

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        if not self.enabled or self.is_circuit_open():
            return []
        t0 = time.monotonic()
        try:
            resp = await self.http_get(self.url)
            if resp is None:
                return []
            docs = self.parse_raw(resp.text)
            if since:
                since_utc = ensure_utc(since)
                docs = [d for d in docs if d.published_at_utc >= since_utc]
            self.record_success(lag_seconds=time.monotonic() - t0)
            return docs
        except Exception as exc:
            self.record_failure(str(exc))
            return []
