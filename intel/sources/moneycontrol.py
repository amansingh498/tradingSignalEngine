"""
Financial News RSS Adapters (T2): Moneycontrol, Economic Times, Mint, Business Standard.
Constraint (Spec Section 14): Store headline, short snippet (<= 320 chars), and URL only.
"""
from __future__ import annotations

import email.utils
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import feedparser

from intel.models import RawDocument
from intel.sessions import ensure_utc
from intel.sources.base import SourceAdapter
from intel.sources.company_ir import strip_html


def _parse_rss_dt(entry: Any) -> datetime:
    for key in ("published", "updated", "pubDate"):
        raw = entry.get(key)
        if raw:
            try:
                return ensure_utc(email.utils.parsedate_to_datetime(raw))
            except Exception:
                pass
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed:
        try:
            return datetime(*parsed[:6], tzinfo=timezone.utc)
        except Exception:
            pass
    return datetime.now(timezone.utc)


def _parse_rss_feed(
    xml_text: str,
    source_id: str,
    feed_tag: str = "",
    max_snippet: int = 320,
) -> List[RawDocument]:
    parsed = feedparser.parse(xml_text)
    docs: List[RawDocument] = []
    now = datetime.now(timezone.utc)
    for entry in parsed.entries:
        title = strip_html(str(entry.get("title") or "")).strip()
        if not title:
            continue
        link = str(entry.get("link") or "").strip()
        raw_summary = str(entry.get("summary") or entry.get("description") or "")
        snippet = strip_html(raw_summary)[:max_snippet].strip()
        ext_id = str(entry.get("id") or entry.get("guid") or link or title[:64]).strip()
        pub_dt = _parse_rss_dt(entry)
        raw_hash = SourceAdapter.compute_hash(f"{title}|{snippet}")
        docs.append(
            RawDocument(
                source_id=source_id,
                external_id=ext_id,
                url=link,
                title=title,
                body=snippet,
                published_at_utc=pub_dt,
                fetched_at=now,
                lang="en",
                raw_hash=raw_hash,
                metadata={"feed": feed_tag},
            )
        )
    return docs


class MoneycontrolRssAdapter(SourceAdapter):
    DEFAULT_FEEDS = {
        "latest_news": "https://www.moneycontrol.com/rss/latestnews.xml",
        "business": "https://www.moneycontrol.com/rss/business.xml",
        "markets": "https://www.moneycontrol.com/rss/marketreports.xml",
    }

    def __init__(
        self,
        feeds: Optional[Dict[str, str]] = None,
        enabled: bool = True,
        rate_limit_per_min: int = 15,
    ):
        super().__init__(
            source_id="moneycontrol",
            tier="T2",
            enabled=enabled,
            rate_limit_per_min=rate_limit_per_min,
        )
        self.feeds = feeds or dict(self.DEFAULT_FEEDS)

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        if isinstance(payload, str):
            return _parse_rss_feed(payload, self.source_id, feed_tag="moneycontrol")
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
                items = _parse_rss_feed(resp.text, self.source_id, feed_tag=tag)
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


class GeneralNewsRssAdapter(SourceAdapter):
    DEFAULT_FEEDS = {
        "et_markets": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
        "et_stocks": "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms",
        "mint_markets": "https://www.livemint.com/rss/markets",
        "bs_markets": "https://www.business-standard.com/rss/markets-106.rss",
    }

    def __init__(
        self,
        feeds: Optional[Dict[str, str]] = None,
        enabled: bool = True,
        rate_limit_per_min: int = 20,
    ):
        super().__init__(
            source_id="news_general",
            tier="T2",
            enabled=enabled,
            rate_limit_per_min=rate_limit_per_min,
        )
        self.feeds = feeds or dict(self.DEFAULT_FEEDS)

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        if isinstance(payload, str):
            return _parse_rss_feed(payload, self.source_id, feed_tag="news_general")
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
                items = _parse_rss_feed(resp.text, self.source_id, feed_tag=tag)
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
