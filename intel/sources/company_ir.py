"""
Company Investor Relations & Concall Transcript / Filing PDF Adapter (T1).
Triggered on-demand when an exchange filing links a PDF or IR release.
Enforces strict file-size, page-count, and subprocess timeout limits.
"""
from __future__ import annotations

import asyncio
import io
import os
import sys
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bs4 import BeautifulSoup

from intel.models import RawDocument
from intel.settings import get_settings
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


async def extract_text_isolated(
    pdf_bytes: bytes,
    max_pages: Optional[int] = None,
    max_bytes: Optional[int] = None,
    timeout_seconds: Optional[int] = None,
) -> str:
    """Extracts PDF text in a separate subprocess with strict byte, page, and timeout caps."""
    settings = get_settings()
    byte_cap = max_bytes if max_bytes is not None else settings.pdf_max_bytes
    page_cap = max_pages if max_pages is not None else settings.pdf_max_pages
    timeout_cap = timeout_seconds if timeout_seconds is not None else settings.pdf_timeout_seconds

    if not pdf_bytes:
        return ""
    if len(pdf_bytes) > byte_cap:
        raise ValueError(f"PDF exceeds max allowed size ({len(pdf_bytes)} > {byte_cap} bytes)")

    tmp_path = ""
    proc: Optional[asyncio.subprocess.Process] = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(pdf_bytes)
            tmp_path = tf.name

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "intel.sources.pdf_worker",
            tmp_path,
            str(page_cap),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=float(timeout_cap))
        if proc.returncode != 0:
            err_msg = stderr.decode("utf-8", errors="ignore").strip()
            raise RuntimeError(f"PDF worker exited {proc.returncode}: {err_msg}")
        return stdout.decode("utf-8", errors="ignore").strip()
    except asyncio.TimeoutError:
        if proc and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        raise TimeoutError(f"PDF extraction timed out after {timeout_cap}s")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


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
        settings = get_settings()
        try:
            resp = await self.http_get(url)
            if resp is None:
                return None
            content_len = int(resp.headers.get("content-length") or len(resp.content))
            if content_len > settings.pdf_max_bytes or len(resp.content) > settings.pdf_max_bytes:
                raise ValueError(f"IR document exceeds PDF_MAX_BYTES ({settings.pdf_max_bytes})")

            content_type = resp.headers.get("content-type", "").lower()
            if "pdf" in content_type or url.lower().endswith(".pdf"):
                body = await extract_text_isolated(resp.content)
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
