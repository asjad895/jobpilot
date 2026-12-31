"""LangGraph Postgres checkpointer pool — Neon-safe connection settings.

Neon scale-to-zero and idle timeouts can drop SSL connections while the arq
worker holds a long-lived pool. Use ``check=AsyncConnectionPool.check_connection``
and bounded ``max_idle`` / ``max_lifetime`` so stale sockets are discarded
before LangGraph reads checkpoints.
"""
from __future__ import annotations

from typing import Any

from psycopg_pool import AsyncConnectionPool


def neon_checkpoint_pool_kwargs(
    *,
    min_size: int = 1,
    max_size: int = 10,
) -> dict[str, Any]:
    """Keyword args for ``AsyncConnectionPool`` against Neon Postgres."""
    return {
        "min_size": min_size,
        "max_size": max_size,
        "kwargs": {"autocommit": True},
        "check": AsyncConnectionPool.check_connection,
        "max_idle": 300.0,       # 5 min — recycle idle connections
        "max_lifetime": 1800.0,  # 30 min — rotate long-lived sockets
        "reconnect_timeout": 60.0,
    }


def create_checkpoint_pool(
    conninfo: str,
    *,
    min_size: int = 1,
    max_size: int = 10,
    open: bool = False,
) -> AsyncConnectionPool:
    """Build an ``AsyncConnectionPool`` with Neon-safe defaults."""
    return AsyncConnectionPool(
        conninfo=conninfo,
        open=open,
        **neon_checkpoint_pool_kwargs(min_size=min_size, max_size=max_size),
    )


async def open_checkpoint_pool(
    conninfo: str,
    *,
    min_size: int = 2,
    max_size: int = 10,
) -> AsyncConnectionPool:
    """Open and warm a checkpointer pool (worker startup)."""
    pool = create_checkpoint_pool(
        conninfo, min_size=min_size, max_size=max_size, open=False
    )
    await pool.open(wait=True)
    return pool
