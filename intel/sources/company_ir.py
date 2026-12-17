"""
Company Investor Relations & Concall Transcript / Filing PDF Adapter (T1).
Triggered on-demand when an exchange filing links a PDF or IR release.
Uses pdfplumber for PDF text extraction and BeautifulSoup for HTML pages.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bs4 import BeautifulSoup

from intel.models import RawDocument
from intel.sources.base import SourceAdapter


def extract_text_from_pdf_bytes(pdf_bytes: bytes, max_pages: int = 12) -> str:
    try:
        import pdfplumber

        chunks: List[str] = []
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages[:max_pages]:
                txt = page.extract_text() or ""
                if txt:
                    chunks.append(txt)
        return "\n".join(chunks).strip()
    except Exception:
        return ""


def strip_html(html: str) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return " ".join(soup.get_text(" ").split())


class CompanyIrAdapter(SourceAdapter):
    """Fetches linked IR PDFs / press releases on demand or via configured IR URLs."""

    def __init__(self, ir_urls: Optional[Dict[str, str]] = None, enabled: bool = True):
        super().__init__(
            source_id="company_ir",
            tier="T1",
            enabled=enabled,
            rate_limit_per_min=10,
        )
        self.ir_urls = ir_urls or {}

    async def fetch_document(
        self, url: str, symbol: Optional[str] = None, title: str = ""
    ) -> Optional[RawDocument]:
        if not self.enabled or not url or self.is_circuit_open():
            return None
        try:
            resp = await self.http_get(url)
            if resp is None:
                return None
            content_type = resp.headers.get("content-type", "").lower()
            if "pdf" in content_type or url.lower().endswith(".pdf"):
                body = extract_text_from_pdf_bytes(resp.content)
            else:
                body = strip_html(resp.text)[:4000]
            now = datetime.now(timezone.utc)
            doc_title = title or f"{symbol or 'Company'} IR Release"
            raw_hash = self.compute_hash(f"{url}|{body[:1500]}")
            self.record_success()
            return RawDocument(
                source_id=self.source_id,
                external_id=self.compute_hash(url)[:24],
                url=url,
                title=doc_title,
                body=body,
                published_at_utc=now,
                fetched_at=now,
                raw_hash=raw_hash,
                symbol_hint=symbol,
            )
        except Exception as exc:
            self.record_failure(str(exc))
            return None

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        if not isinstance(payload, dict):
            return []
        url = str(payload.get("url") or "")
        sym = payload.get("symbol")
        title = str(payload.get("title") or f"{sym or 'Company'} IR Release")
        body = strip_html(str(payload.get("html") or "")) or str(payload.get("text") or "")
        now = datetime.now(timezone.utc)
        return [
            RawDocument(
                source_id=self.source_id,
                external_id=str(payload.get("external_id") or self.compute_hash(url + title)[:24]),
                url=url,
                title=title,
                body=body,
                published_at_utc=now,
                fetched_at=now,
                raw_hash=self.compute_hash(f"{title}|{body}"),
                symbol_hint=sym,
            )
        ]

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        docs: List[RawDocument] = []
        for sym, url in self.ir_urls.items():
            doc = await self.fetch_document(url, symbol=sym)
            if doc:
                docs.append(doc)
        return docs
