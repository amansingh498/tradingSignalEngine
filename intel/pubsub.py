"""
Redis Pub/Sub Event Bus for Multi-Worker WebSocket Fan-Out.
No-op / direct callback mode when REDIS_URL is unset (single-process local dev).
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from intel.settings import get_settings

logger = logging.getLogger("intel.pubsub")

WS_CHANNEL = "aslan:ws:events"


class RedisEventBus:
    def __init__(self, redis_url: Optional[str] = None):
        self.redis_url = (redis_url if redis_url is not None else get_settings().redis_url).strip()
        self._client = None
        self._sub_task: Optional[asyncio.Task] = None

    @property
    def enabled(self) -> bool:
        return bool(self.redis_url)

    async def connect(self) -> None:
        if not self.enabled or self._client is not None:
            return
        import redis.asyncio as aioredis

        self._client = aioredis.from_url(self.redis_url, decode_responses=True)

    async def close(self) -> None:
        if self._sub_task is not None:
            self._sub_task.cancel()
            try:
                await self._sub_task
            except asyncio.CancelledError:
                pass
            self._sub_task = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def ping(self) -> bool:
        if not self.enabled:
            return True
        await self.connect()
        assert self._client is not None
        return bool(await self._client.ping())

    async def publish(self, message: Dict[str, Any], channel: str = WS_CHANNEL) -> None:
        if not self.enabled:
            return
        await self.connect()
        assert self._client is not None
        await self._client.publish(channel, json.dumps(message))

    async def start_subscriber(
        self,
        on_message: Callable[[Dict[str, Any]], Awaitable[None]],
        channel: str = WS_CHANNEL,
    ) -> None:
        if not self.enabled or self._sub_task is not None:
            return
        await self.connect()
        assert self._client is not None
        pubsub = self._client.pubsub()
        await pubsub.subscribe(channel)

        async def _loop() -> None:
            try:
                async for item in pubsub.listen():
                    if item and item.get("type") == "message":
                        raw = item.get("data")
                        if isinstance(raw, str):
                            try:
                                payload = json.loads(raw)
                                await on_message(payload)
                            except Exception as exc:
                                logger.warning("PubSub handler error: %s", exc)
            except asyncio.CancelledError:
                await pubsub.unsubscribe(channel)
                await pubsub.aclose()
                raise

        self._sub_task = asyncio.create_task(_loop())
