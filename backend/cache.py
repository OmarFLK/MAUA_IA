"""Bounded disposable Redis cache; never stores sessions or chat answers."""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
from collections import Counter

from backend.config import settings


class JsonCache:
    def __init__(self, client=None):
        self.client = client
        self.metrics = Counter()
        self.retry_after = 0.0

    async def _call(self, operation, *args, **kwargs):
        if self.client is None or time.monotonic() < self.retry_after:
            return None
        try:
            async with asyncio.timeout(settings.cache_timeout_ms / 1000):
                return await getattr(self.client, operation)(*args, **kwargs)
        except Exception:
            self.metrics['error'] += 1
            self.retry_after = time.monotonic() + 2
            return None

    def key(self, category: str, parts: object) -> str:
        encoded = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        return f'{settings.cache_prefix}:{category}:v1:{hashlib.sha256(encoded.encode()).hexdigest()}'

    async def get(self, key: str):
        raw = await self._call('get', key)
        if raw is not None and len(raw) <= settings.cache_max_bytes:
            try:
                value = json.loads(raw)
                self.metrics['hit'] += 1
                return value
            except (ValueError, TypeError):
                self.metrics['invalid'] += 1
        self.metrics['miss'] += 1
        return None

    async def set(self, key: str, value: object, ttl: int = 300):
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        if len(raw) <= settings.cache_max_bytes:
            await self._call('set', key, raw, ex=max(1, int(ttl * random.uniform(.9, 1.1))))

    async def close(self):
        if self.client is not None:
            await self.client.aclose()


_cache: JsonCache | None = None


def get_cache() -> JsonCache:
    global _cache
    if _cache is None:
        client = None
        if settings.cache_enabled:
            if not settings.redis_url:
                raise ValueError('REDIS_URL is required when CACHE_ENABLED=true')
            from redis.asyncio import Redis
            client = Redis.from_url(settings.redis_url, max_connections=8,
                socket_timeout=settings.cache_timeout_ms / 1000,
                socket_connect_timeout=settings.cache_timeout_ms / 1000,
                decode_responses=False, protocol=2)
        _cache = JsonCache(client)
    return _cache


async def close_cache():
    global _cache
    if _cache is not None:
        await _cache.close()
        _cache = None
