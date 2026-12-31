"""Health router — /health/*

Two probes for container orchestrators (Kubernetes, ECS, Railway, etc.):

  GET /health/live   — liveness  : always 200 while the process is up.
  GET /health/ready  — readiness : checks Neon Postgres + Upstash Redis
                                   reachability before declaring ready.

Keeps the main /health endpoint for backward compatibility.
"""
import asyncio
from typing import Any, Dict

import httpx
import structlog
from fastapi import APIRouter, Response

from jobpilot.core.config import get_settings
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.storage.upstash import derive_rest_url, resolve_rest_token

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/health", tags=["health"])

_PROBE_TIMEOUT = 3.0  # seconds — readiness checks must be fast


# ---------------------------------------------------------------------------
# Sync helpers (run in threads so we don't import async DB drivers here)
# ---------------------------------------------------------------------------


def _check_neon() -> str:
    """Return 'ok' if Neon is reachable, else an error string."""
    try:
        db = NeonDBClient()
        with db.get_replica_session() as session:
            session.exec(__import__("sqlmodel").text("SELECT 1"))
        return "ok"
    except Exception as e:
        return f"error: {e}"


async def _check_upstash() -> str:
    """Return 'ok' if Upstash REST endpoint responds, else an error string."""
    config = get_settings()
    rest_url = derive_rest_url(config.UPSTASH_REDIS_URL)
    token = resolve_rest_token(config.UPSTASH_REDIS_URL, config.UPSTASH_REDIS_TOKEN)
    if not rest_url or not token:
        return "not_configured"
    try:
        async with httpx.AsyncClient(timeout=_PROBE_TIMEOUT) as client:
            resp = await client.post(
                f"{rest_url}/pipeline",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json=[["PING"]],
            )
            resp.raise_for_status()
        return "ok"
    except Exception as e:
        return f"error: {e}"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/live")
async def liveness() -> Dict[str, str]:
    """Liveness probe — always 200 while the process is running."""
    return {"status": "live"}


@router.get("/ready")
async def readiness(response: Response) -> Dict[str, Any]:
    """Readiness probe — checks Neon + Upstash before declaring ready."""
    neon_status, upstash_status = await asyncio.gather(
        asyncio.to_thread(_check_neon),
        _check_upstash(),
    )

    checks = {
        "neon_postgres": neon_status,
        "upstash_redis": upstash_status,
    }
    healthy = all(v in ("ok", "not_configured") for v in checks.values())

    if not healthy:
        response.status_code = 503
        logger.warning("readiness_probe_failed", checks=checks)
    else:
        logger.debug("readiness_probe_ok", checks=checks)

    return {"status": "ready" if healthy else "degraded", "checks": checks}
