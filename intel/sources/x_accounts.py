"""
Official Verified X (Twitter) Accounts Adapter (T2).
Uses official X API v2 ONLY when X_BEARER_TOKEN env var is set.
Never scrapes X (Spec Section 14 constraint).

Cost Guards (Production Audit Item 5):
  - Tracks `since_id` checkpoint so already-fetched posts are never re-read
  - Resets UTC-day read counter (`X_DAILY_READ_CAP`) & monthly spend cap (`X_MONTHLY_SPEND_CAP_USD`)
  - Pay-per-use metering: $0.005/post read + $0.010/user read
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from intel.models import RawDocument
from intel.sessions import ensure_utc
from intel.settings import get_settings
from intel.sources.base import SourceAdapter


COST_PER_POST_USD = 0.005
COST_PER_USER_USD = 0.010


class XAccountsAdapter(SourceAdapter):
    SEARCH_URL = "https://api.twitter.com/2/tweets/search/recent"

    def __init__(
        self,
        handles: Optional[List[str]] = None,
        enabled: bool = False,
        rate_limit_per_min: int = 10,
        daily_read_cap: Optional[int] = None,
        monthly_spend_cap_usd: Optional[float] = None,
    ):
        settings = get_settings()
        token = os.environ.get("X_BEARER_TOKEN", "").strip() or settings.x_bearer_token
        super().__init__(
            source_id="x_accounts",
            tier="T2",
            enabled=enabled and bool(token),
            rate_limit_per_min=rate_limit_per_min,
        )
        self.handles = handles or []
        self.bearer_token = token
        self.daily_read_cap = daily_read_cap if daily_read_cap is not None else settings.x_daily_read_cap
        self.monthly_spend_cap_usd = (
            monthly_spend_cap_usd if monthly_spend_cap_usd is not None else settings.x_monthly_spend_cap_usd
        )

        now = datetime.now(timezone.utc)
        self.since_id: Optional[str] = None
        self.daily_reads: int = 0
        self.daily_reset_date: str = now.strftime("%Y-%m-%d")
        self.monthly_spend_usd: float = 0.0
        self.month_key: str = now.strftime("%Y-%m")
        self.budget_capped: bool = False

    def _rollover_counters(self, now: Optional[datetime] = None) -> None:
        cur = ensure_utc(now or datetime.now(timezone.utc))
        today_str = cur.strftime("%Y-%m-%d")
        month_str = cur.strftime("%Y-%m")
        if self.daily_reset_date != today_str:
            self.daily_reads = 0
            self.daily_reset_date = today_str
        if self.month_key != month_str:
            self.monthly_spend_usd = 0.0
            self.month_key = month_str
        self.budget_capped = (
            self.daily_reads >= self.daily_read_cap
            or self.monthly_spend_usd >= self.monthly_spend_cap_usd
        )

    def can_poll(self, now: Optional[datetime] = None) -> bool:
        self._rollover_counters(now)
        return not self.budget_capped

    def record_usage(self, posts_read: int, users_read: int = 0, highest_id: Optional[str] = None, now: Optional[datetime] = None) -> None:
        self._rollover_counters(now)
        self.daily_reads += max(0, posts_read)
        self.monthly_spend_usd = round(
            self.monthly_spend_usd + (posts_read * COST_PER_POST_USD) + (users_read * COST_PER_USER_USD),
            4,
        )
        if highest_id:
            if not self.since_id or (highest_id.isdigit() and self.since_id.isdigit() and int(highest_id) > int(self.since_id)):
                self.since_id = highest_id
            elif not self.since_id:
                self.since_id = highest_id
        self._rollover_counters(now)

    def load_cursor_state(
        self,
        since_id: Optional[str],
        daily_reads: int,
        daily_reset_date: str,
        monthly_spend_usd: float,
        month_key: str,
    ) -> None:
        self.since_id = since_id
        self.daily_reads = daily_reads
        if daily_reset_date:
            self.daily_reset_date = daily_reset_date
        self.monthly_spend_usd = monthly_spend_usd
        if month_key:
            self.month_key = month_key
        self._rollover_counters()

    def get_health(self) -> Dict[str, Any]:
        h = super().get_health()
        self._rollover_counters()
        if self.enabled and self.budget_capped:
            h["status"] = "BUDGET_CAPPED"
        h.update(
            {
                "since_id": self.since_id,
                "daily_reads": self.daily_reads,
                "daily_read_cap": self.daily_read_cap,
                "monthly_spend_usd": round(self.monthly_spend_usd, 4),
                "monthly_spend_cap_usd": self.monthly_spend_cap_usd,
                "budget_capped": self.budget_capped,
            }
        )
        return h

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        """Parses X API v2 recent search payload or fixture list."""
        if isinstance(payload, dict):
            tweets = payload.get("data", [])
            user_list = payload.get("includes", {}).get("users", [])
            users = {u["id"]: u for u in user_list if "id" in u}
        elif isinstance(payload, list):
            tweets = payload
            user_list = []
            users = {}
        else:
            return []

        docs: List[RawDocument] = []
        now = datetime.now(timezone.utc)
        highest_id: Optional[str] = None

        for tw in tweets:
            if not isinstance(tw, dict):
                continue
            tid = str(tw.get("id") or "").strip()
            if tid and tid.isdigit():
                if highest_id is None or int(tid) > int(highest_id):
                    highest_id = tid
            text = str(tw.get("text") or "").strip()
            if not text:
                continue
            author_id = str(tw.get("author_id") or "")
            username = tw.get("username") or users.get(author_id, {}).get("username") or "official"
            created_str = str(tw.get("created_at") or "")
            try:
                pub_dt = ensure_utc(datetime.fromisoformat(created_str.replace("Z", "+00:00")))
            except Exception:
                pub_dt = now
            url = f"https://x.com/{username}/status/{tid}" if tid else ""
            docs.append(
                RawDocument(
                    source_id=self.source_id,
                    external_id=tid or self.compute_hash(text)[:24],
                    url=url,
                    title=f"@{username}: {text[:120]}",
                    body=text,
                    published_at_utc=pub_dt,
                    fetched_at=now,
                    lang="en",
                    raw_hash=self.compute_hash(f"{username}|{text}"),
                    metadata={
                        "handle": username,
                        "is_official_tweet": True,
                        "authority_confirmed": False,
                    },
                )
            )

        if tweets:
            self.record_usage(posts_read=len(tweets), users_read=len(users), highest_id=highest_id, now=now)
        return docs

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        if not self.enabled or not self.bearer_token or not self.handles or self.is_circuit_open():
            return []
        if not self.can_poll():
            return []
        try:
            from_clause = " OR ".join(f"from:{h.lstrip('@')}" for h in self.handles[:12])
            query = f"({from_clause}) -is:retweet lang:en"
            remaining_reads = max(10, min(20, self.daily_read_cap - self.daily_reads))
            params = (
                f"?query={query}&max_results={remaining_reads}"
                "&tweet.fields=created_at,author_id&expansions=author_id&user.fields=username"
            )
            if self.since_id:
                params += f"&since_id={self.since_id}"
            resp = await self.http_get(
                f"{self.SEARCH_URL}{params}",
                headers={"Authorization": f"Bearer {self.bearer_token}"},
            )
            if resp is None:
                return []
            docs = self.parse_raw(resp.json())
            if since:
                since_utc = ensure_utc(since)
                docs = [d for d in docs if d.published_at_utc >= since_utc]
            self.record_success()
            return docs
        except Exception as exc:
            self.record_failure(str(exc))
            return []
