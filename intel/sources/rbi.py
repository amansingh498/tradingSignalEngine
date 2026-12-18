"""
Reserve Bank of India (RBI) RSS Adapter (T1).
Covers MPC statements, press releases, and banking/NBFC regulatory notifications.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from intel.models import RawDocument
from intel.sessions import ensure_utc
from intel.sources.base import SourceAdapter
from intel.sources.moneycontrol import _parse_rss_feed


class RbiRssAdapter(SourceAdapter):
    DEFAULT_FEEDS = {
        "press_releases": "https://www.rbi.org.in/pressreleases_rss.xml",
        "notifications": "https://www.rbi.org.in/notifications_rss.xml",
    }

    def __init__(
        self,
        feeds: Optional[Dict[str, str]] = None,
        enabled: bool = True,
        rate_limit_per_min: int = 10,
    ):
        super().__init__(
            source_id="rbi",
            tier="T1",
            enabled=enabled,
            rate_limit_per_min=rate_limit_per_min,
        )
        self.feeds = feeds or dict(self.DEFAULT_FEEDS)

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        if isinstance(payload, str):
            docs = _parse_rss_feed(payload, self.source_id, feed_tag="rbi", max_snippet=1200)
            for d in docs:
                d.metadata["authority"] = "RBI"
                d.metadata["authority_confirmed"] = True
            return docs
        return []

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        if not self.enabled or self.is_circuit_open():
            return []
        t0 = time.monotonic()
        docs: List[RawDocument] = []
        any_ok = False
        last_err: Optional[str] = None
        for tag, url in self.feeds.items():
            try:
                resp = await self.http_get(url)
                if resp is None:
                    any_ok = True
                    continue
                items = _parse_rss_feed(resp.text, self.source_id, feed_tag=tag, max_snippet=1200)
                for d in items:
                    d.metadata["authority"] = "RBI"
                    d.metadata["authority_confirmed"] = True
                if since:
                    since_utc = ensure_utc(since)
                    items = [d for d in items if d.published_at_utc >= since_utc]
                docs.extend(items)
                any_ok = True
            except Exception as exc:
                last_err = str(exc)
                continue
        if any_ok:
            self.record_success(lag_seconds=time.monotonic() - t0)
        elif last_err:
            self.record_failure(last_err)
        return docs
