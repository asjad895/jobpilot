"""User data lifecycle - wipe all persisted rows for a user."""
from __future__ import annotations

import structlog
from sqlmodel import select

from jobpilot.schema.models import (
    AgentCampaign,
    CandidateProfile,
    OutreachThread,
    SourcedOpportunity,
    User,
)
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.storage.identity import resolve_user_by_thread

logger = structlog.get_logger(__name__)


def delete_all_data_for_candidate(candidate_id: str) -> dict:
    """Delete all DB rows for the user tied to ``candidate_id``.

    Removes campaigns, opportunities, outreach threads, profiles, and the user row.
    Returns metadata for cache/checkpoint cleanup (best-effort).
    """
    db = NeonDBClient()
    with db.get_primary_session() as session:
        user = resolve_user_by_thread(session, candidate_id)
        if user is None:
            return {"deleted": False, "reason": "no_user", "thread_ids": []}

        user_id = user.id
        campaigns = session.exec(
            select(AgentCampaign).where(AgentCampaign.user_id == user_id)
        ).all()
        thread_ids = [c.langgraph_thread_id for c in campaigns]

        for campaign in campaigns:
            opportunities = session.exec(
                select(SourcedOpportunity).where(
                    SourcedOpportunity.session_id == campaign.id
                )
            ).all()
            for opp in opportunities:
                threads = session.exec(
                    select(OutreachThread).where(
                        OutreachThread.opportunity_id == opp.id
                    )
                ).all()
                for thread in threads:
                    session.delete(thread)
                session.delete(opp)
            session.delete(campaign)

        profiles = session.exec(
            select(CandidateProfile).where(CandidateProfile.user_id == user_id)
        ).all()
        for profile in profiles:
            session.delete(profile)

        session.delete(user)
        session.commit()

        logger.info(
            "user_data_cleared",
            user_id=str(user_id),
            campaigns=len(thread_ids),
        )
        return {
            "deleted": True,
            "user_id": str(user_id),
            "thread_ids": thread_ids,
        }


async def invalidate_caches_for_threads(thread_ids: list[str]) -> None:
    """Best-effort Upstash invalidation after a user wipe."""
    from jobpilot.storage.cache_upstash import UpstashRedisClient

    cache = UpstashRedisClient()
    for tid in thread_ids:
        await cache.delete_cache(f"opportunities:{tid}")
        await cache.delete_cache(f"user_settings:{tid}")
