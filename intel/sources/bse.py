"""
BSE Corporate Announcements Adapter (T1).
Used for cross-checking NSE filings and covering BSE-only scrip announcements.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from intel.models import RawDocument
from intel.sessions import IST, ensure_utc
from intel.sources.base import SourceAdapter
from intel.sources.moneycontrol import _parse_rss_feed


def _parse_bse_dt(dt_str: str) -> datetime:
    if not dt_str:
        return datetime.now(timezone.utc)
    s = dt_str.strip()
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%d/%m/%Y %H:%M:%S",
        "%d-%m-%Y %H:%M:%S",
        "%d %b %Y %H:%M:%S",
    ):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=IST).astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        return ensure_utc(datetime.fromisoformat(s))
    except Exception:
        return datetime.now(timezone.utc)


class BseAnnouncementsAdapter(SourceAdapter):
    """Fetches BSE India corporate announcements API / JSON fixtures."""

    API_URL = "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w?strCat=-1&strPrevDate=&strScrip=&strSearch=P&strToDate=&strType=C"
    RSS_NOTICES_URL = "https://www.bseindia.com/data/xml/notices.xml"
    PDF_BASE = "https://www.bseindia.com/xml-data/corpfiling/AttachLive/"

    def __init__(
        self,
        bse_to_symbol: Optional[Dict[str, str]] = None,
        enabled: bool = True,
        rate_limit_per_min: int = 20,
    ):
        super().__init__(
            source_id="bse_ann",
            tier="T1",
            enabled=enabled,
            rate_limit_per_min=rate_limit_per_min,
        )
        self.bse_to_symbol = bse_to_symbol or {}
        self._prefer_rss_fallback = False

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        if isinstance(payload, str):
            return _parse_rss_feed(payload, self.source_id, feed_tag="bse_notices", max_snippet=600)
        rows = (
            payload.get("Table", [])
            if isinstance(payload, dict)
            else payload
            if isinstance(payload, list)
            else []
        )
        docs: List[RawDocument] = []
        now = datetime.now(timezone.utc)

        for row in rows:
            if not isinstance(row, dict):
                continue
            scrip = str(row.get("SCRIP_CD") or "").strip()
            sym = self.bse_to_symbol.get(scrip) or (str(row.get("SYMBOL") or "").strip().upper() or None)
            company_name = str(row.get("SLONGNAME") or "").strip()
            headline = str(row.get("HEADLINE") or row.get("NEWSSUB") or "").strip()
            body = str(row.get("MORE") or row.get("NEWSSUB") or headline).strip()
            if not headline and not body:
                continue
            att = str(row.get("ATTACHMENTNAME") or "").strip()
            url = f"{self.PDF_BASE}{att}" if att and not att.startswith("http") else att
            ext_id = str(row.get("NEWSID") or f"{scrip}_{headline[:40]}").strip()
            pub_dt = _parse_bse_dt(str(row.get("NEWS_DT") or row.get("DissemDT") or ""))
            prefix = sym or company_name
            title = f"{prefix}: {headline}" if prefix else headline
            raw_hash = self.compute_hash(f"{prefix}|{title}|{body}")
            docs.append(
                RawDocument(
                    source_id=self.source_id,
                    external_id=ext_id,
                    url=url,
                    title=title,
                    body=body,
                    published_at_utc=pub_dt,
                    fetched_at=now,
                    lang="en",
                    raw_hash=raw_hash,
                    symbol_hint=sym,
                    metadata={"bse_code": scrip, "company": company_name, "attachment": url},
                )
            )
        return docs

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        if not self.enabled or self.is_circuit_open():
            return []
        t0 = time.monotonic()
        docs: Optional[List[RawDocument]] = None

        if not self._prefer_rss_fallback:
            try:
                resp = await self.http_get(
                    self.API_URL,
                    headers={
                        "Origin": "https://www.bseindia.com",
                        "Referer": "https://www.bseindia.com/corporates/ann.html",
                    },
                    retries=1,
                )
                if resp is None:
                    return []
                docs = self.parse_raw(resp.json())
            except Exception as exc:
                if "403" in str(exc) or "Access Denied" in str(exc):
                    self._prefer_rss_fallback = True
                else:
                    self.record_failure(str(exc))
                    return []

        if docs is None:
            try:
                rss_resp = await self.http_get(
                    self.RSS_NOTICES_URL,
                    headers={"Referer": "https://www.bseindia.com/"},
                )
                if rss_resp is None:
                    return []
                docs = self.parse_raw(rss_resp.text)
            except Exception as exc:
                self.record_failure(str(exc))
                return []

        if since:
            since_utc = ensure_utc(since)
            docs = [d for d in docs if d.published_at_utc >= since_utc]
        self.record_success(lag_seconds=time.monotonic() - t0)
        return docs
