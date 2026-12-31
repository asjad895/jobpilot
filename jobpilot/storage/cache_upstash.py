"""Upstash Redis client — REST API with in-memory fallback.

When UPSTASH_REDIS_URL + UPSTASH_REDIS_TOKEN are configured the client
routes all commands through the Upstash HTTP pipeline endpoint so the
cache is shared across API replicas and workers.

The REST URL is derived from the UPSTASH_REDIS_URL:
  - If it starts with https://  → used directly.
  - If it starts with rediss:// → host extracted, https:// prepended.

When credentials are absent (dev / CI) an in-memory TTL-dict is used as
a transparent fallback — no code-path changes in callers.

All I/O uses httpx.AsyncClient with a 5-second timeout per command so a
dead Redis instance never stalls the FastAPI event loop.
"""
import time
from threading import Lock
from typing import Optional
from urllib.parse import urlparse

import httpx
import structlog

from jobpilot.core.config import get_settings
from jobpilot.storage.upstash import derive_rest_url, resolve_rest_token
from jobpilot.storage.base import BaseCacheClient

logger = structlog.get_logger(__name__)

_HTTP_TIMEOUT = 5.0  # seconds


def _derive_rest_url(redis_url: str) -> Optional[str]:
    """Backward-compatible alias — delegates to storage.upstash.derive_rest_url."""
    return derive_rest_url(redis_url)


class UpstashRedisClient(BaseCacheClient):
    """Singleton cache client (Upstash Redis REST API or in-memory fallback)."""

    _instance = None
    _lock = Lock()

    # In-memory fallback store: {key: {"value": str, "expiry": float}}
    _cache: dict = {}

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            with cls._lock:
                if not cls._instance:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        if not hasattr(self, "initialized"):
            config = get_settings()
            self._token: str = resolve_rest_token(
                config.UPSTASH_REDIS_URL, config.UPSTASH_REDIS_TOKEN
            )
            self._rest_url: Optional[str] = derive_rest_url(config.UPSTASH_REDIS_URL)
            self._use_rest = bool(self._rest_url and self._token)
            raw_url = (config.UPSTASH_REDIS_URL or "").strip()
            self._tcp_url: Optional[str] = (
                raw_url
                if (not self._use_rest and raw_url.startswith(("redis://", "rediss://")))
                else None
            )
            self._use_tcp = bool(self._tcp_url)
            self._tcp_client = None
            if self._use_rest:
                logger.info(
                    "upstash_redis_mode",
                    mode="REST",
                    endpoint=self._rest_url,
                )
            elif self._use_tcp:
                logger.info(
                    "upstash_redis_mode",
                    mode="TCP_REDIS",
                    endpoint=self._tcp_url,
                )
            else:
                logger.warning(
                    "upstash_redis_mode",
                    mode="in_memory_fallback",
                    reason="UPSTASH_REDIS_URL missing or token could not be resolved",
                )
            self.initialized = True

    def _get_tcp_client(self):
        if self._tcp_client is not None:
            return self._tcp_client
        from jobpilot.storage.events import get_shared_redis_client

        self._tcp_client = get_shared_redis_client()
        return self._tcp_client

    # ------------------------------------------------------------------
    # Upstash REST pipeline helper
    # ------------------------------------------------------------------

    async def _command(self, *args) -> object:
        """Execute a single Redis command via the Upstash pipeline REST endpoint."""
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            resp = await client.post(
                f"{self._rest_url}/pipeline",
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Content-Type": "application/json",
                },
                json=[list(args)],
            )
            resp.raise_for_status()
            payload = resp.json()
            # pipeline returns a list of per-command results
            return payload[0].get("result") if payload else None

    # ------------------------------------------------------------------
    # BaseCacheClient interface
    # ------------------------------------------------------------------

    async def set_cache(self, key: str, value: str, ttl: int = 86400) -> bool:
        if self._use_rest:
            try:
                await self._command("SET", key, value, "EX", str(ttl))
                logger.debug("cache_set", key=key, ttl=ttl, backend="upstash_rest")
                return True
            except Exception as e:
                logger.warning("upstash_set_failed", key=key, error=str(e))
                # fall through to in-memory write so the caller isn't broken
        elif self._use_tcp:
            try:
                await self._get_tcp_client().set(key, value, ex=int(ttl))
                logger.debug("cache_set", key=key, ttl=ttl, backend="tcp_redis")
                return True
            except Exception as e:
                logger.warning("tcp_redis_set_failed", key=key, error=str(e))

        logger.debug("cache_set", key=key, ttl=ttl, backend="in_memory")
        expiry = time.time() + ttl
        with self._lock:
            self._cache[key] = {"value": value, "expiry": expiry}
        return True

    async def get_cache(self, key: str) -> Optional[str]:
        if self._use_rest:
            try:
                result = await self._command("GET", key)
                if result is not None:
                    logger.debug("cache_hit", key=key, backend="upstash_rest")
                return result  # None on miss
            except Exception as e:
                logger.warning("upstash_get_failed", key=key, error=str(e))
                # fall through to in-memory read
        elif self._use_tcp:
            try:
                result = await self._get_tcp_client().get(key)
                if result is not None:
                    logger.debug("cache_hit", key=key, backend="tcp_redis")
                return result
            except Exception as e:
                logger.warning("tcp_redis_get_failed", key=key, error=str(e))

        with self._lock:
            data = self._cache.get(key)
            if not data:
                return None
            if time.time() > data["expiry"]:
                del self._cache[key]
                return None
            logger.debug("cache_hit", key=key, backend="in_memory")
            return data["value"]

    async def delete_cache(self, key: str) -> bool:
        if self._use_rest:
            try:
                await self._command("DEL", key)
                logger.debug("cache_invalidate", key=key, backend="upstash_rest")
                return True
            except Exception as e:
                logger.warning("upstash_del_failed", key=key, error=str(e))
        elif self._use_tcp:
            try:
                await self._get_tcp_client().delete(key)
                logger.debug("cache_invalidate", key=key, backend="tcp_redis")
                return True
            except Exception as e:
                logger.warning("tcp_redis_del_failed", key=key, error=str(e))

        logger.debug("cache_invalidate", key=key, backend="in_memory")
        with self._lock:
            self._cache.pop(key, None)
        return True
