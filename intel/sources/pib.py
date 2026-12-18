"""
PIB (Press Information Bureau) RSS Adapter (T1).
Parses official Government of India ministry press releases with ministry tags.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, List, Optional

import feedparser

from intel.models import RawDocument
from intel.sessions import ensure_utc
from intel.sources.base import SourceAdapter
from intel.sources.company_ir import strip_html
from intel.sources.moneycontrol import _parse_rss_dt


class PibRssAdapter(SourceAdapter):
    DEFAULT_URL = "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3"

    def __init__(self, url: Optional[str] = None, enabled: bool = True, rate_limit_per_min: int = 15):
        super().__init__(
            source_id="pib",
            tier="T1",
            enabled=enabled,
            rate_limit_per_min=rate_limit_per_min,
        )
        self.url = url or self.DEFAULT_URL

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        if not isinstance(payload, str):
            return []
        parsed = feedparser.parse(payload)
        docs: List[RawDocument] = []
        now = datetime.now(timezone.utc)
        for entry in parsed.entries:
            title = strip_html(str(entry.get("title") or "")).strip()
            if not title:
                continue
            link = str(entry.get("link") or "").strip()
            body = strip_html(str(entry.get("summary") or entry.get("description") or title))[:1200]
            ministry = str(entry.get("category") or entry.get("author") or "").strip()
            ext_id = str(entry.get("id") or entry.get("guid") or link or title[:64]).strip()
            pub_dt = _parse_rss_dt(entry)
            docs.append(
                RawDocument(
                    source_id=self.source_id,
                    external_id=ext_id,
                    url=link,
                    title=title,
                    body=body,
                    published_at_utc=pub_dt,
                    fetched_at=now,
                    lang="en",
                    raw_hash=self.compute_hash(f"{title}|{body}"),
                    metadata={"ministry": ministry, "authority_confirmed": True},
                )
            )
        return docs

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
