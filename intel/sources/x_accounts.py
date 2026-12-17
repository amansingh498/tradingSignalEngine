"""
Official Verified X (Twitter) Accounts Adapter (T2).
Uses official X API v2 ONLY when X_BEARER_TOKEN env var is set.
Never scrapes X (Spec Section 14 constraint).
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from intel.models import RawDocument
from intel.sessions import ensure_utc
from intel.sources.base import SourceAdapter


class XAccountsAdapter(SourceAdapter):
    SEARCH_URL = "https://api.twitter.com/2/tweets/search/recent"

    def __init__(
        self,
        handles: Optional[List[str]] = None,
        enabled: bool = False,
        rate_limit_per_min: int = 10,
    ):
        token = os.environ.get("X_BEARER_TOKEN", "").strip()
        super().__init__(
            source_id="x_accounts",
            tier="T2",
            enabled=enabled and bool(token),
            rate_limit_per_min=rate_limit_per_min,
        )
        self.handles = handles or []
        self.bearer_token = token

    def parse_raw(self, payload: Any) -> List[RawDocument]:
        """Parses X API v2 recent search payload or fixture list."""
        if isinstance(payload, dict):
            tweets = payload.get("data", [])
            users = {u["id"]: u for u in payload.get("includes", {}).get("users", []) if "id" in u}
        elif isinstance(payload, list):
            tweets = payload
            users = {}
        else:
            return []

        docs: List[RawDocument] = []
        now = datetime.now(timezone.utc)
        for tw in tweets:
            if not isinstance(tw, dict):
                continue
            tid = str(tw.get("id") or "").strip()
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
        return docs

    async def fetch(self, since: Optional[datetime] = None) -> List[RawDocument]:
        if not self.enabled or not self.bearer_token or not self.handles or self.is_circuit_open():
            return []
        try:
            # Batch up to 12 handles per query
            from_clause = " OR ".join(f"from:{h.lstrip('@')}" for h in self.handles[:12])
            query = f"({from_clause}) -is:retweet lang:en"
            params = f"?query={query}&max_results=20&tweet.fields=created_at,author_id&expansions=author_id&user.fields=username"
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
