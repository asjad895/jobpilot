"""Retry LangGraph checkpoint DB ops after Neon SSL / idle disconnects."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

import structlog

logger = structlog.get_logger(__name__)

T = TypeVar("T")

try:
    import psycopg

    _OPERATIONAL_ERRORS: tuple[type[BaseException], ...] = (psycopg.OperationalError,)
except ImportError:  # pragma: no cover
    _OPERATIONAL_ERRORS = ()


async def with_checkpoint_retry(
    operation: Callable[[], Awaitable[T]],
    pool: object | None = None,
    *,
    attempts: int = 3,
    base_delay_s: float = 1.5,
) -> T:
    """Run an async checkpoint operation; retry on ``psycopg.OperationalError``."""
    last_error: BaseException | None = None

    for attempt in range(attempts):
        try:
            if attempt > 0 and pool is not None and hasattr(pool, "check"):
                await pool.check()  # type: ignore[misc]
            return await operation()
        except _OPERATIONAL_ERRORS as exc:
            last_error = exc
            if attempt >= attempts - 1:
                break
            delay = base_delay_s * (attempt + 1)
            logger.warning(
                "checkpoint_db_retry",
                attempt=attempt + 1,
                max_attempts=attempts,
                error=str(exc),
                delay_s=delay,
            )
            await asyncio.sleep(delay)

    assert last_error is not None
    raise last_error
