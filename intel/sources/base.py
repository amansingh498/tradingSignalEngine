"""
Base SourceAdapter ABC with rate limiting, ETag/If-Modified-Since caching,
exponential backoff with jitter, and circuit breaker (opens after 5 failures,
retries after 5 minutes).
"""
from __future__ import annotations

import asyncio
import hashlib
import random
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

from intel.models import RawDocument, Tier


class CircuitOpenError(RuntimeError):
    """Raised when a source's circuit breaker is open."""


class SourceAdapter(ABC):
    source_id: str = "base"
    tier: Tier = "T2"

    def __init__(
        self,
        source_id: str,
        tier: Tier = "T2",
        enabled: bool = True,
        rate_limit_per_min: int = 15,
        timeout_seconds: float = 12.0,
        max_failures: int = 5,
        circuit_reset_seconds: int = 300,
    ):
        self.source_id = source_id
        self.tier = tier
        self.enabled = enabled
        self.rate_limit_per_min = max(1, rate_limit_per_min)
        self.timeout_seconds = timeout_seconds
        self.max_failures = max_failures
        self.circuit_reset_seconds = circuit_reset_seconds

        self.etag: Optional[str] = None
        self.last_modified: Optional[str] = None
        self._etags: Dict[str, str] = {}
        self._last_modifieds: Dict[str, str] = {}
        self.last_ok: Optional[datetime] = None
        self.last_error: Optional[str] = None
        self.fail_count: int = 0
        self.circuit_opened_at: Optional[float] = None
        self.avg_lag_seconds: float = 0.0
        self._last_request_ts: float = 0.0
        self._lock = asyncio.Lock()

    def is_circuit_open(self) -> bool:
        if self.circuit_opened_at is None:
            return False
        if (time.monotonic() - self.circuit_opened_at) >= self.circuit_reset_seconds:
            # Half-open: allow next attempt
            return False
        return True

    def record_success(self, lag_seconds: float = 0.0) -> None:
        self.last_ok = datetime.now(timezone.utc)
        self.last_error = None
        self.fail_count = 0
        self.circuit_opened_at = None
        if lag_seconds > 0:
            self.avg_lag_seconds = (
                lag_seconds if self.avg_lag_seconds == 0 else (0.7 * self.avg_lag_seconds + 0.3 * lag_seconds)
            )

    def record_failure(self, err: str) -> None:
        self.fail_count += 1
        self.last_error = err[:500]
        if self.fail_count >= self.max_failures and self.circuit_opened_at is None:
            self.circuit_opened_at = time.monotonic()

    def get_health(self) -> Dict[str, Any]:
        if not self.enabled:
            status = "DISABLED"
        elif self.is_circuit_open():
            status = "CIRCUIT_OPEN"
        elif self.fail_count > 0:
            status = "DEGRADED"
        else:
            status = "OK"
        return {
            "id": self.source_id,
            "tier": self.tier,
            "enabled": self.enabled,
            "status": status,
            "fail_count": self.fail_count,
            "last_ok": self.last_ok.isoformat() if self.last_ok else None,
            "last_error": self.last_error,
            "avg_lag_seconds": round(self.avg_lag_seconds, 2),
        }

    async def _respect_rate_limit(self) -> None:
        min_interval = 60.0 / float(self.rate_limit_per_min)
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_request_ts
            if elapsed < min_interval:
                await asyncio.sleep(min_interval - elapsed)
            self._last_request_ts = time.monotonic()

    async def http_get(
        self,
        url: str,
        headers: Optional[Dict[str, str]] = None,
        cookies: Optional[Dict[str, str]] = None,
        retries: int = 2,
    ) -> Optional[httpx.Response]:
        if not self.enabled:
            return None
        if self.is_circuit_open():
            raise CircuitOpenError(f"Circuit open for {self.source_id}")

        req_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/xml, application/rss+xml, text/html;q=0.9, */*;q=0.8",
        }
        if headers:
            req_headers.update(headers)
        url_etag = self._etags.get(url)
        url_lm = self._last_modifieds.get(url)
        if url_etag:
            req_headers["If-None-Match"] = url_etag
        if url_lm:
            req_headers["If-Modified-Since"] = url_lm

        last_exc: Optional[Exception] = None
        for attempt in range(retries + 1):
            await self._respect_rate_limit()
            try:
                t0 = time.monotonic()
                async with httpx.AsyncClient(
                    timeout=self.timeout_seconds,
                    follow_redirects=True,
                    cookies=cookies,
                ) as client:
                    resp = await client.get(url, headers=req_headers)
                if resp.status_code == 304:
                    self.record_success(lag_seconds=time.monotonic() - t0)
                    return None
                resp.raise_for_status()
                if "ETag" in resp.headers:
                    self.etag = resp.headers["ETag"]
                    self._etags[url] = resp.headers["ETag"]
                if "Last-Modified" in resp.headers:
                    self.last_modified = resp.headers["Last-Modified"]
                    self._last_modifieds[url] = resp.headers["Last-Modified"]
                return resp
            except Exception as exc:
                last_exc = exc
                if attempt < retries:
                    backoff = (0.5 * (2**attempt)) + random.uniform(0.05, 0.35)
                    await asyncio.sleep(backoff)

        raise RuntimeError(f"{self.source_id} HTTP error: {last_exc}")

    @staticmethod
    def compute_hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()

    @abstractmethod
    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        """Fetch new RawDocuments published at or after `since`."""

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        """Optional offline parser for recorded fixture testing."""
        return []
