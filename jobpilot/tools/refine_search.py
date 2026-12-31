"""Helpers for campaign-level search refinement (Agent Radar chat)."""
from __future__ import annotations

import uuid

import structlog
from sqlmodel import select

from jobpilot.schema.models import SourcedOpportunity
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.storage.identity import resolve_campaign_by_thread

logger = structlog.get_logger(__name__)

MAX_REFINE_SEARCHES = 3


def refine_search_count_from_state(values: dict | None) -> int:
    """Return how many refine_search runs have completed for this campaign."""
    if not values:
        return 0
    return int(values.get("refine_search_count") or 0)


async def invalidate_opportunities_cache(candidate_id: str) -> None:
    """Drop the read-through opportunities cache after scoring/refine."""
    from jobpilot.storage.cache_upstash import UpstashRedisClient

    cache = UpstashRedisClient()
    deleted = await cache.delete_cache(f"opportunities:{candidate_id}")
    logger.debug(
        "opportunities_cache_invalidated",
        candidate_id=candidate_id,
        deleted=deleted,
    )


async def read_checkpoint_values(candidate_id: str) -> dict | None:
    """Load LangGraph checkpoint values for a candidate thread."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from jobpilot.core.config import get_settings
    from jobpilot.core.graph import build_workflow
    from jobpilot.storage.checkpoint_pool import create_checkpoint_pool
    from jobpilot.storage.checkpoint_retry import with_checkpoint_retry

    config = get_settings()
    pool = create_checkpoint_pool(
        config.NEON_DATABASE_URL,
        min_size=1,
        max_size=2,
    )
    async with pool:
        checkpointer = AsyncPostgresSaver(pool)
        workflow = build_workflow(checkpointer=checkpointer)
        graph_config = {"configurable": {"thread_id": candidate_id}}
        snapshot = await with_checkpoint_retry(
            lambda: workflow.aget_state(graph_config),
            pool,
        )
        if snapshot is None or not snapshot.values:
            return None
        return dict(snapshot.values)


def opportunity_to_anchor(candidate_id: str, opportunity_id: str) -> dict | None:
    """Load a scored DB opportunity as a search anchor dict."""
    db = NeonDBClient()
    with db.get_replica_session() as session:
        campaign = resolve_campaign_by_thread(session, candidate_id)
        if campaign is None:
            return None

        opp = session.exec(
            select(SourcedOpportunity).where(
                SourcedOpportunity.id == uuid.UUID(opportunity_id),
                SourcedOpportunity.session_id == campaign.id,
            )
        ).first()
        if opp is None:
            return None

        return {
            "title": opp.title,
            "company": opp.company,
            "description": opp.description or "",
            "job_url": opp.url,
            "url": opp.url,
            "location": opp.location or "",
            "source": opp.platform,
            "search_job_id": opp.search_job_id,
        }
