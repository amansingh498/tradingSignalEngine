"""
API Security & Rate Limiting Utilities.
- Admin bearer / X-API-Key authentication for mutating & compute-heavy endpoints
  (fail-closed in ENV=prod if ADMIN_API_KEY is unset; seamless in local dev when unset).
- Per-client sliding-window rate limiter returning HTTP 429.
"""
from __future__ import annotations

import asyncio
import hmac
import time
from collections import defaultdict, deque
from typing import Callable, Deque, Dict, Optional

from fastapi import HTTPException, Request

from intel.settings import get_settings


def _extract_token(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    api_key = request.headers.get("x-api-key", "").strip()
    if api_key:
        return api_key
    return None


async def require_admin(request: Request) -> None:
    settings = get_settings()
    expected = settings.admin_api_key

    if settings.is_prod and not expected:
        raise HTTPException(
            status_code=503,
            detail="Server misconfigured: ADMIN_API_KEY must be set in production.",
        )

    if not expected:
        # Local dev without ADMIN_API_KEY configured
        return

    provided = _extract_token(request)
    if not provided:
        raise HTTPException(
            status_code=401,
            detail="Admin credentials required (Authorization: Bearer <key> or X-API-Key).",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="Invalid admin credentials.")


class SlidingWindowRateLimiter:
    """In-memory per-IP sliding-window rate limiter."""

    def __init__(self, limit_getter: Callable[[], int], window_seconds: int = 60, scope: str = "default"):
        self.limit_getter = limit_getter
        self.window_seconds = window_seconds
        self.scope = scope
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def __call__(self, request: Request) -> None:
        max_req = max(1, int(self.limit_getter()))
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded or (request.client.host if request.client else "unknown")
        bucket_key = f"{self.scope}:{client_ip}"
        now = time.monotonic()

        async with self._lock:
            dq = self._hits[bucket_key]
            cutoff = now - self.window_seconds
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= max_req:
                retry_after = max(1, int(self.window_seconds - (now - dq[0])))
                raise HTTPException(
                    status_code=429,
                    detail=f"Rate limit exceeded for {self.scope} ({max_req}/{self.window_seconds}s).",
                    headers={"Retry-After": str(retry_after)},
                )
            dq.append(now)

    def reset(self) -> None:
        self._hits.clear()


mutating_rate_limiter = SlidingWindowRateLimiter(
    limit_getter=lambda: get_settings().mutating_rate_limit_per_min,
    window_seconds=60,
    scope="mutating",
)

backtest_rate_limiter = SlidingWindowRateLimiter(
    limit_getter=lambda: get_settings().backtest_rate_limit_per_min,
    window_seconds=60,
    scope="backtest",
)
