"""
Document Normalizer: cleans HTML/whitespace, ensures UTC timestamps,
computes raw_hash, and extracts numeric metrics.
"""
from __future__ import annotations

import hashlib
import re
from typing import Tuple

from intel.models import RawDocument
from intel.pipeline.extract_numbers import extract_financial_numbers
from intel.sessions import ensure_utc
from intel.sources.company_ir import strip_html


_WS_RE = re.compile(r"\s+")


def clean_text(text: str) -> str:
    if not text:
        return ""
    if "<" in text and ">" in text:
        text = strip_html(text)
    return _WS_RE.sub(" ", text).strip()


def normalize_document(doc: RawDocument) -> Tuple[RawDocument, dict]:
    title = clean_text(doc.title)
    body = clean_text(doc.body)
    pub_utc = ensure_utc(doc.published_at_utc)
    fetched_utc = ensure_utc(doc.fetched_at)
    raw_hash = doc.raw_hash or hashlib.sha256(f"{title}|{body}".encode("utf-8", errors="ignore")).hexdigest()

    combined = f"{title}. {body}".strip()
    numbers = extract_financial_numbers(combined)

    normalized = doc.model_copy(
        update={
            "title": title,
            "body": body,
            "published_at_utc": pub_utc,
            "fetched_at": fetched_utc,
            "raw_hash": raw_hash,
            "symbol_hint": doc.symbol_hint.strip().upper() if doc.symbol_hint else None,
        }
    )
    return normalized, numbers
