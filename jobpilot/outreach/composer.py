"""Email writer node — generates a personalized outreach email draft.

Changes from the original:
- _fetch_tone_preference() now resolves tone from the correct user via
  thread_id instead of a blind select(User).limit(1).
- The system prompt is rendered through the Jinja email_writer.j2 template
  instead of raw string concatenation.
- _persist_draft_to_thread() saves the finished draft to OutreachThread so
  it is DB-backed and multi-user safe.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import structlog
from sqlmodel import select

from jobpilot.core.state import CandidateState
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider
from jobpilot.intelligence.prompts import SYSTEM_PROMPTS, render_email_writer_prompt
from jobpilot.intelligence.templates import email_template_registry
from jobpilot.schema.models import CandidateProfile, OutreachThread, SourcedOpportunity
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.storage.identity import (
    fetch_sourced_opportunity,
    resolve_campaign_by_thread,
    resolve_user_by_thread,
)

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Sync helpers (run in asyncio.to_thread)
# ---------------------------------------------------------------------------


def _fetch_tone_preference(thread_id: str) -> str:
    """Resolve tone preference from the user who owns this thread.

    Falls back to 'professional' when no user/campaign exists yet.
    """
    db = NeonDBClient()
    with db.get_replica_session() as session:
        user = resolve_user_by_thread(session, thread_id)
        return user.tone_preference if user else "professional"


def _persist_draft_to_thread(
    thread_id: str,
    company: str,
    title: str,
    email_draft: str,
    opportunity_id: str | None = None,
) -> None:
    """Upsert OutreachThread for the matched opportunity with status DRAFTED.

    Prefers ``opportunity_id`` when supplied (swipe-UI path).  Otherwise
    looks up the SourcedOpportunity by campaign + company/title.
    """
    import uuid

    db = NeonDBClient()
    with db.get_primary_session() as session:
        opp = None
        if opportunity_id:
            opp = session.get(SourcedOpportunity, uuid.UUID(opportunity_id))
        if opp is None:
            opp = fetch_sourced_opportunity(session, thread_id, company, title)
        if opp is None:
            logger.warning(
                "composer_no_opportunity",
                thread_id=thread_id,
                company=company,
                title=title,
                opportunity_id=opportunity_id,
            )
            return

        existing = session.exec(
            select(OutreachThread).where(
                OutreachThread.opportunity_id == opp.id
            )
        ).first()

        if existing:
            payload = dict(existing.generated_payload or {})
            payload["email_draft"] = email_draft
            existing.status = "DRAFTED"
            existing.generated_payload = payload
            existing.updated_at = datetime.now(timezone.utc)
        else:
            session.add(
                OutreachThread(
                    opportunity_id=opp.id,
                    status="DRAFTED",
                    generated_payload={"email_draft": email_draft},
                )
            )

        session.commit()
        logger.info(
            "draft_persisted",
            thread_id=thread_id,
            company=company,
            title=title,
            opportunity_id=str(opp.id),
        )


# ---------------------------------------------------------------------------
# Job matching helper
# ---------------------------------------------------------------------------


def _load_opportunity_and_profile(
    thread_id: str, opportunity_id: str
) -> tuple[dict, dict] | None:
    """Load a SourcedOpportunity and active CandidateProfile from the DB."""
    import uuid

    db = NeonDBClient()
    with db.get_replica_session() as session:
        campaign = resolve_campaign_by_thread(session, thread_id)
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

        profile = session.exec(
            select(CandidateProfile).where(
                CandidateProfile.langgraph_thread_id == thread_id,
                CandidateProfile.is_active == True,  # noqa: E712
            )
        ).first()

        job_dict = {
            "id": str(opp.id),
            "title": opp.title,
            "company": opp.company,
            "description": opp.description or "",
            "url": opp.url or "",
        }
        profile_dict: dict = {}
        if profile:
            profile_dict = {
                "name": profile.name,
                "email": profile.email,
                "phone": profile.phone,
                "linkedin_url": profile.linkedin_url,
                "github_url": profile.github_url,
                "portfolio_url": profile.portfolio_url,
                "summary": profile.summary,
                "skills": profile.skills or [],
                "experience": profile.experience or [],
                "projects": profile.projects or [],
                "education": profile.education or [],
                "target_roles": profile.target_roles or [],
            }
        return job_dict, profile_dict


def _load_thread_draft_context(
    thread_id: str, opportunity_id: str
) -> tuple[str, str] | None:
    """Return (previous_draft, user_feedback) for an outreach thread."""
    import uuid

    db = NeonDBClient()
    with db.get_replica_session() as session:
        thread = session.exec(
            select(OutreachThread).where(
                OutreachThread.opportunity_id == uuid.UUID(opportunity_id)
            )
        ).first()
        if thread is None:
            return None
        payload = thread.generated_payload or {}
        return (
            str(payload.get("email_draft") or ""),
            str(payload.get("user_feedback") or ""),
        )



async def draft_email_for_opportunity(
    thread_id: str,
    opportunity_id: str,
    llm_provider: str | None = None,
    *,
    user_feedback: str | None = None,
    previous_draft: str | None = None,
) -> str:
    """Draft and persist an outreach email for a specific DB opportunity.

    Used by the standalone ``draft_outreach_email`` arq job so swipe
  approvals do not depend on the LangGraph HITL checkpoint state.
    """
    loaded = await asyncio.to_thread(
        _load_opportunity_and_profile, thread_id, opportunity_id
    )
    if loaded is None:
        raise ValueError(
            f"Opportunity {opportunity_id} not found for thread {thread_id}"
        )

    job_dict, profile_dict = loaded
    company = job_dict.get("company", "")
    title = job_dict.get("title", "")

    logger.info(
        "draft_email_for_opportunity",
        candidate_id=thread_id,
        opportunity_id=opportunity_id,
        company=company,
        title=title,
    )

    candidate_profile = json.dumps(profile_dict, indent=2)
    job_profile = (
        f"Title: {title}\n"
        f"Company: {company}\n"
        f"Description: {job_dict.get('description', '')}"
    )

    template_id = await asyncio.to_thread(_fetch_tone_preference, thread_id)
    template = email_template_registry.get(template_id)
    system_prompt = render_email_writer_prompt(template)

    if user_feedback is None and previous_draft is None:
        ctx = await asyncio.to_thread(
            _load_thread_draft_context, thread_id, opportunity_id
        )
        if ctx:
            previous_draft, user_feedback = ctx

    llm = LLMFactory.get_client(provider=resolve_llm_provider(llm_provider))
    user_content = (
        f"Candidate Profile:\n{candidate_profile}\n\n"
        f"Job Listing Details:\n{job_profile}"
    )
    if (user_feedback or "").strip() and (previous_draft or "").strip():
        user_content += (
            f"\n\nPrevious email draft:\n{previous_draft}\n\n"
            f"User revision instructions:\n{user_feedback.strip()}\n\n"
            "Rewrite the outreach email incorporating the user's feedback. "
            "Return only the revised email body."
        )
        
        # Save this feedback to long term memory so future emails adopt this tone
        try:
            from jobpilot.core.config import config as app_config
            from jobpilot.storage.checkpoint_pool import open_checkpoint_pool
            from langgraph.store.postgres import AsyncPostgresStore
            from jobpilot.intelligence.memory import save_email_feedback
            
            pool = await open_checkpoint_pool(app_config.NEON_DATABASE_URL)
            store = AsyncPostgresStore(pool)
            await store.setup()
            
            db = NeonDBClient()
            with db.get_replica_session() as session:
                user = resolve_user_by_thread(session, thread_id)
                user_id = str(user.id) if user else thread_id
                
            await save_email_feedback(store, user_id, user_feedback)
            await pool.close()
        except Exception as e:
            logger.error("composer_save_feedback_failed", error=str(e))

    from jobpilot.core.callbacks import StreamingPubSubCallback
    callbacks = [StreamingPubSubCallback(thread_id, "EMAIL_COMPOSER_NODE")]
    email_draft = await llm.process_message(
        system_prompt, 
        user_content,
        callbacks=callbacks
    )
    await asyncio.to_thread(
        _persist_draft_to_thread,
        thread_id,
        company,
        title,
        email_draft,
        opportunity_id,
    )
    logger.info(
        "draft_email_for_opportunity_done",
        candidate_id=thread_id,
        opportunity_id=opportunity_id,
    )
    return email_draft


async def redraft_email_for_opportunity(
    thread_id: str,
    opportunity_id: str,
    llm_provider: str | None = None,
) -> str:
    """Re-generate an outreach email using stored user_feedback on the thread."""
    ctx = await asyncio.to_thread(
        _load_thread_draft_context, thread_id, opportunity_id
    )
    if ctx is None:
        raise ValueError(
            f"No outreach thread found for opportunity {opportunity_id}"
        )
    previous_draft, user_feedback = ctx
    if not user_feedback.strip():
        raise ValueError("No user_feedback on thread — save feedback before redrafting")

    return await draft_email_for_opportunity(
        thread_id,
        opportunity_id,
        llm_provider,
        user_feedback=user_feedback,
        previous_draft=previous_draft,
    )


def _find_approved_job(jobs_list: list, user_feedback: str) -> dict:
    """Return the job from jobs_list that best matches the user's approval text.

    The frontend sends feedback like 'I approve the job: <title> at <company>'.
    We scan jobs_list for a title or company substring match and return the first
    hit.  Falls back to jobs_list[0] when nothing matches.
    """
    if not user_feedback or not jobs_list:
        return jobs_list[0] if jobs_list else {}

    needle = user_feedback.lower()
    for job in jobs_list:
        title = (job.get("title") or "").lower()
        company = (job.get("company") or "").lower()
        if (title and title in needle) or (company and company in needle):
            return job

    return jobs_list[0]


# ---------------------------------------------------------------------------
# LangGraph node
# ---------------------------------------------------------------------------


from langchain_core.runnables import RunnableConfig

async def email_writer_node(
    state: CandidateState, config: RunnableConfig
) -> CandidateState:
    """Generate a personalized outreach email for the job the user approved.

    Flow:
    1. Identify target job from user_feedback (title/company substring match).
    2. Resolve tone from the *correct* user via thread_id (not limit(1)).
    3. Render system prompt through Jinja email_writer.j2 template.
    4. Call LLM to draft the email.
    5. Persist draft to OutreachThread (DRAFTED status + generated_payload).
    6. Clear user_feedback so the next loop iteration starts fresh.
    """
    thread_id = state.get("candidate_id", "")
    jobs_list = state.get("jobs_list") or []
    user_feedback = state.get("user_feedback") or ""
    approved_opp_id = state.get("approved_opportunity_id")

    top_job: dict = {}
    if approved_opp_id:
        loaded = await asyncio.to_thread(
            _load_opportunity_and_profile, thread_id, approved_opp_id
        )
        if loaded:
            top_job = loaded[0]
            if not state.get("extracted_json"):
                state["extracted_json"] = loaded[1]

    if not top_job and jobs_list:
        top_job = _find_approved_job(jobs_list, user_feedback)

    if not top_job:
        state["drafted_email"] = "No listings available to write email."
        state["status"] = "EMAIL_DRAFTED"
        return state

    company = top_job.get("company", "")
    title = top_job.get("title", "")
    opportunity_id = top_job.get("id")

    logger.info(
        "email_writer_target",
        candidate_id=thread_id,
        company=company,
        title=title,
    )

    candidate_profile = json.dumps(state.get("extracted_json") or {}, indent=2)
    job_profile = (
        f"Title: {title}\n"
        f"Company: {company}\n"
        f"Description: {top_job.get('description', '')}"
    )

    try:
        # Resolve correct user's tone preference
        template_id = await asyncio.to_thread(_fetch_tone_preference, thread_id)
        template = email_template_registry.get(template_id)

        # Render through Jinja (falls back to static prompt if .j2 missing)
        system_prompt = render_email_writer_prompt(template)

        llm = LLMFactory.get_client(provider=resolve_llm_provider())
        user_content = (
            f"Candidate Profile:\n{candidate_profile}\n\n"
            f"Job Listing Details:\n{job_profile}"
        )
        
        from jobpilot.intelligence.memory import get_email_feedback
        resume_json = state.get("extracted_json") or {}
        user_id = resume_json.get("email") or thread_id
        store = config.get("store")
        
        past_email_feedback = await get_email_feedback(store, str(user_id))
        if past_email_feedback and past_email_feedback != "(none)":
            user_content += f"\n\nTake note of past email revisions from this user to align with their tone:\n{past_email_feedback}"

        email_draft = await llm.process_message(system_prompt, user_content)

        state["drafted_email"] = email_draft
        state["status"] = "EMAIL_DRAFTED"
        state["user_feedback"] = ""

        # Persist draft to DB (non-blocking failure)
        try:
            await asyncio.to_thread(
                _persist_draft_to_thread,
                thread_id,
                company,
                title,
                email_draft,
                opportunity_id,
            )
        except Exception as db_err:
            logger.error("draft_persist_failed", error=str(db_err))

        logger.info("email_drafted", candidate_id=thread_id)

    except Exception as e:
        logger.error("email_writer_failed", error=str(e))
        state["error_log"] = f"Email Generation Error: {str(e)}"
        state["status"] = "EMAIL_GENERATION_FAILED"
        state["user_feedback"] = ""

    return state
