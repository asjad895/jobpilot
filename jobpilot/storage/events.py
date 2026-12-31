"""Pub/Sub + Redis Streams event utilities for durable real-time telemetry.

Phase 1 upgrades:
  - Shared singleton async Redis connection pool (eliminates per-LLM-call TCP connects)
  - Dual-write to Redis Streams (`agent_stream_log:{id}`, capped + TTL) so
    reconnecting WebSocket clients replay missed events via `last_event_id`
  - Backwards-compatible `EventPublisher` / `EventSubscriber` APIs
"""
import asyncio
import json
from typing import AsyncGenerator, List, Optional, Tuple
from urllib.parse import urlparse

import redis.asyncio as redis
import structlog

from jobpilot.core.config import get_settings
from jobpilot.schema.telemetry import AgentTelemetryPayload

logger = structlog.get_logger(__name__)

_STREAM_MAXLEN = 500
_STREAM_TTL_SECONDS = 3600  # 1 hour replay window

_shared_redis_client: Optional[redis.Redis] = None
_shared_redis_url: Optional[str] = None


def _get_redis_tcp_url() -> str:
    """Derive standard TCP Redis URL (rediss://) from Upstash configs."""
    config = get_settings()
    url = config.UPSTASH_REDIS_URL
    if not url:
        return "redis://localhost:6379"

    if url.startswith("redis://") or url.startswith("rediss://"):
        from jobpilot.storage.upstash import normalize_arq_redis_dsn

        return normalize_arq_redis_dsn(url)

    if url.startswith("https://") or url.startswith("http://"):
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port or 37574
        token = config.UPSTASH_REDIS_TOKEN
        if token:
            return f"rediss://default:{token}@{host}:{port}"

    return "redis://localhost:6379"


def get_shared_redis_client() -> redis.Redis:
    """Return a shared pooled async Redis client for publishing & stream reads."""
    global _shared_redis_client, _shared_redis_url
    url = _get_redis_tcp_url()
    if _shared_redis_client is None or _shared_redis_url != url:
        _shared_redis_url = url
        _shared_redis_client = redis.from_url(
            url,
            decode_responses=True,
            health_check_interval=30,
            retry_on_timeout=True,
            max_connections=20,
        )
    return _shared_redis_client


def stream_key_for(candidate_id: str) -> str:
    return f"agent_stream_log:{candidate_id}"


def channel_for(candidate_id: str) -> str:
    return f"agent_stream:{candidate_id}"


class EventPublisher:
    """Publishes telemetry events via shared Redis pool to Pub/Sub + Stream log."""

    def __init__(self, candidate_id: str, redis_client: Optional[redis.Redis] = None):
        self.candidate_id = candidate_id
        self.channel = channel_for(candidate_id)
        self.stream_key = stream_key_for(candidate_id)
        self._owns_client = False
        self.redis = redis_client if redis_client is not None else get_shared_redis_client()

    async def publish(self, payload: AgentTelemetryPayload) -> Optional[str]:
        """Publish to live Pub/Sub and append to capped Redis Stream.

        Returns the Redis Stream entry ID when available.
        """
        data = payload.model_dump_json()
        stream_id: Optional[str] = None
        try:
            await self.redis.publish(self.channel, data)
        except Exception as e:
            logger.error("publish_failed", channel=self.channel, error=str(e))

        try:
            stream_id = await self.redis.xadd(
                self.stream_key,
                {"data": data},
                maxlen=_STREAM_MAXLEN,
                approximate=True,
            )
            await self.redis.expire(self.stream_key, _STREAM_TTL_SECONDS)
        except Exception as e:
            logger.debug("stream_xadd_failed", stream=self.stream_key, error=str(e))

        return stream_id

    async def close(self):
        # Shared pool is reused across calls; only close injected owned clients.
        if self._owns_client:
            await self.redis.aclose()


async def replay_stream_events(
    candidate_id: str,
    last_event_id: Optional[str] = None,
    count: int = 100,
    redis_client: Optional[redis.Redis] = None,
) -> List[Tuple[str, AgentTelemetryPayload]]:
    """Read missed telemetry events from Redis Stream starting after `last_event_id`."""
    client = redis_client if redis_client is not None else get_shared_redis_client()
    key = stream_key_for(candidate_id)
    start = f"({last_event_id}" if last_event_id else "-"
    events: List[Tuple[str, AgentTelemetryPayload]] = []
    try:
        entries = await client.xrange(key, min=start, max="+", count=count)
        for entry_id, fields in entries or []:
            raw = fields.get("data")
            if not raw:
                continue
            try:
                parsed = AgentTelemetryPayload(**json.loads(raw))
                events.append((str(entry_id), parsed))
            except Exception as exc:
                logger.warning("invalid_stream_entry", stream=key, entry_id=entry_id, error=str(exc))
    except Exception as exc:
        logger.debug("stream_replay_failed", stream=key, error=str(exc))
    return events


class EventSubscriber:
    """Subscribes to telemetry events on a specific Redis channel."""

    def __init__(self, candidate_id: str):
        self.channel = channel_for(candidate_id)
        self.redis = redis.from_url(
            _get_redis_tcp_url(),
            decode_responses=True,
            health_check_interval=30,
            retry_on_timeout=True,
        )
        self.pubsub = self.redis.pubsub()

    async def listen(self) -> AsyncGenerator[AgentTelemetryPayload, None]:
        max_retries = 5
        retry_delay = 1.0

        for attempt in range(max_retries):
            try:
                if attempt > 0:
                    logger.info("reconnecting_to_redis", channel=self.channel, attempt=attempt)
                    try:
                        await self.pubsub.unsubscribe(self.channel)
                    except Exception:
                        pass
                    try:
                        await self.redis.aclose()
                    except Exception:
                        pass

                    self.redis = redis.from_url(
                        _get_redis_tcp_url(),
                        decode_responses=True,
                        health_check_interval=30,
                        retry_on_timeout=True,
                    )
                    self.pubsub = self.redis.pubsub()

                await self.pubsub.subscribe(self.channel)
                logger.info("subscribed_to_channel", channel=self.channel)

                async for message in self.pubsub.listen():
                    if message["type"] == "message":
                        try:
                            data = json.loads(message["data"])
                            payload = AgentTelemetryPayload(**data)
                            yield payload
                        except Exception as e:
                            logger.warning("invalid_payload_received", channel=self.channel, error=str(e))
                break

            except (redis.ConnectionError, redis.TimeoutError, ConnectionResetError) as ce:
                if attempt == max_retries - 1:
                    logger.error("redis_subscription_max_retries_exhausted", channel=self.channel, error=str(ce))
                    raise
                logger.warning("redis_connection_lost_retrying", channel=self.channel, error=str(ce), delay=retry_delay)
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 10.0)
            except asyncio.CancelledError:
                logger.info("subscription_cancelled", channel=self.channel)
                raise
            except Exception as e:
                logger.error("redis_subscription_unexpected_error", channel=self.channel, error=str(e))
                raise
        else:
            try:
                await self.pubsub.unsubscribe(self.channel)
            except Exception:
                pass
            await self.redis.aclose()
