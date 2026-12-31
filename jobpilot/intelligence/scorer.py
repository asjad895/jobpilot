"""Job scoring node — LLM ranks fetched jobs and persists top results to the DB.

Uses resolve_campaign_by_thread() from the identity helper so opportunities
are always scoped to the correct user's campaign, never to a limit(1) User.
The User + AgentCampaign rows are guaranteed to exist before this node runs
because critic_node persists them on VALIDATED.

The sync SQLModel DB writes are wrapped in asyncio.to_thread so they don't
block the event loop while the graph runs in an async context.
"""
import asyncio
import json

import structlog
from sqlmodel import select

from jobpilot.core.state import CandidateState
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider
from jobpilot.intelligence.prompts import SYSTEM_PROMPTS
from jobpilot.schema.models import SourcedOpportunity
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.storage.identity import resolve_campaign_by_thread

logger = structlog.get_logger(__name__)


def _find_raw_job(raw_jobs: list, scored: dict) -> dict | None:
    """Match a scored row back to the accumulated search pool."""
    scored_url = scored.get("job_url", "")
    if scored_url:
        by_url = next((j for j in raw_jobs if j.get("job_url") == scored_url), None)
        if by_url:
            return by_url

    scored_id = scored.get("search_job_id")
    if scored_id:
        return next(
            (j for j in raw_jobs if j.get("search_job_id") == scored_id),
            None,
        )
    return None


def _persist_scored_jobs(
    thread_id: str,
    raw_jobs: list,
    top_jobs: list,
) -> int:
    """Sync DB writes — called via asyncio.to_thread from the async node.

    Looks up the campaign by thread_id (created by critic_node / identity
    helper).  Inserts SourcedOpportunity rows, deduped by URL per campaign.
    Marks the campaign ``completed`` when scoring finishes.
    """
    db = NeonDBClient()
    with db.get_primary_session() as session:
        campaign = resolve_campaign_by_thread(session, thread_id)
        if not campaign:
            logger.error(
                "scorer_no_campaign",
                thread_id=thread_id,
                message="Campaign not found — critic_node may not have run yet.",
            )
            return 0

        from sqlalchemy.dialects.postgresql import insert
        
        saved = 0
        for scored in top_jobs:
            job_url = scored.get("job_url", "")
            if not job_url:
                continue

            original = _find_raw_job(raw_jobs, scored)
            if not original:
                continue

            stmt = insert(SourcedOpportunity).values(
                session_id=campaign.id,
                platform=original.get("source", "unknown"),
                url=job_url,
                title=original.get("title", "Unknown Title"),
                company=original.get("company", "Unknown Company"),
                description=original.get("description", ""),
                location=original.get("location"),
                salary_range=original.get("salary_range"),
                ai_match_rationale=scored.get("why_its_a_match"),
                match_score=float(scored.get("match_score", 0)),
                search_job_id=original.get("search_job_id"),
            )
            
            # Idempotent UPSERT: Update score and rationale if URL already exists for this campaign
            stmt = stmt.on_conflict_do_update(
                index_elements=['session_id', 'url'],
                set_={
                    "match_score": stmt.excluded.match_score,
                    "ai_match_rationale": stmt.excluded.ai_match_rationale,
                    "title": stmt.excluded.title,
                    "company": stmt.excluded.company,
                }
            )
            session.exec(stmt)
            saved += 1

        campaign.status = "completed"
        session.add(campaign)
        session.commit()
    return saved


from langchain_core.runnables import RunnableConfig

async def rank_and_score_jobs(
    state: CandidateState, config: RunnableConfig | None = None
) -> CandidateState:
    """Score fetched job listings with the LLM and persist the top results."""
    candidate_profile = json.dumps(state.get("extracted_json") or {}, indent=2)
    jobs_data = json.dumps(state.get("jobs_list") or [], indent=2)

    try:
        llm = LLMFactory.get_client(provider=resolve_llm_provider())
        user_content = (
            f"Candidate Profile:\n{candidate_profile}\n\n"
            f"Available Jobs (each includes search_job_id):\n{jobs_data}"
        )

        structured_data = await llm.process_message(
            SYSTEM_PROMPTS["JOB_SCORER"], user_content, response_schema=True
        )

        state["job_recommendation_report"] = json.dumps(structured_data, indent=2)

        top_jobs = structured_data.get("top_jobs", [])
        raw_jobs = state.get("jobs_list") or []

        # Mark these recommended jobs as seen in the long term memory
        from jobpilot.intelligence.memory import mark_jobs_seen
        resume_json = state.get("extracted_json") or {}
        user_id = resume_json.get("email") or state.get("candidate_id", "unknown")
        
        jobs_to_mark = []
        for scored in top_jobs:
            original = _find_raw_job(raw_jobs, scored)
            if original:
                jobs_to_mark.append({
                    "url": scored.get("job_url", ""),
                    "company": original.get("company", "Unknown")
                })
        
        store = config.get("store") if isinstance(config, dict) else None
        await mark_jobs_seen(store, str(user_id), jobs_to_mark)

        saved = await asyncio.to_thread(
            _persist_scored_jobs,
            state.get("candidate_id", ""),
            raw_jobs,
            top_jobs,
        )

        logger.info("jobs_scored_and_saved", scored=len(top_jobs), saved_new=saved)
        state["status"] = "COMPLETED"

        # Save session summary to memory
        from jobpilot.intelligence.memory import semantic_manager, JobPilotMemoryModule
        search_plan = state.get("search_plan") or {}
        queries = [q.get("parameters", {}).get("search_term", "") for q in search_plan.get("queries", [])]
        queries = [q for q in queries if q]
        
        report = state.get("market_analysis_report") or "No report generated."
        
        import re
        match = re.search(r"##\s*Executive Summary\s*(.+?)$", report, re.IGNORECASE | re.DOTALL)
        if match:
            summary = match.group(1).strip()
            if len(summary) > 800:
                summary = summary[:800] + "..."
        else:
            summary = report[:500] + "..."
            
        candidate_id = state.get("candidate_id", "")
        await semantic_manager.save_memory(
            str(user_id),
            summary,
            JobPilotMemoryModule.CAMPAIGN_SUMMARY,
            metadata={"campaign_id": candidate_id, "queries": queries}
        )

        if candidate_id:
            from jobpilot.tools.refine_search import invalidate_opportunities_cache

            await invalidate_opportunities_cache(candidate_id)

    except Exception as e:
        logger.error("job_scoring_failed", error=str(e))
        state["error_log"] = f"Recommendation Reporting Error: {str(e)}"
        state["status"] = "SCORING_FAILED"

    return state
