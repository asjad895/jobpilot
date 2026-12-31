import json
import uuid
import structlog
from typing import Optional
from sqlmodel import select, Session

from langgraph.store.base import BaseStore
from jobpilot.storage.db_neon import get_engine
from jobpilot.schema.models import OutreachThread, SourcedOpportunity, AgentCampaign, User
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider
from jobpilot.intelligence.memory import semantic_manager, JobPilotMemoryModule

logger = structlog.get_logger(__name__)

async def extract_swipe_preferences(candidate_id: str, store: BaseStore):
    """Pre-Flight Preference Extractor.
    
    Deduces user's career preferences from past swiping history across all their campaigns,
    and stores it in LangGraph's BaseStore for the planner node to use.
    
    Args:
        candidate_id: The langgraph_thread_id of the current campaign.
        store: The LangGraph BaseStore instance.
    """
    logger.info("extract_swipe_preferences_started", candidate_id=candidate_id)
    engine = get_engine()
    
    # We must resolve the user_id from the candidate_id (langgraph_thread_id)
    with Session(engine) as session:
        campaign = session.exec(
            select(AgentCampaign).where(AgentCampaign.langgraph_thread_id == candidate_id)
        ).first()
        
        if not campaign:
            logger.warning("extractor_no_campaign_found", candidate_id=candidate_id)
            return

        user_id = campaign.user_id
        
        # Get all SourcedOpportunities for this user across ALL campaigns,
        # joined with OutreachThread to see approval/rejection status.
        statement = (
            select(SourcedOpportunity, OutreachThread)
            .join(OutreachThread, SourcedOpportunity.id == OutreachThread.opportunity_id)
            .join(AgentCampaign, SourcedOpportunity.session_id == AgentCampaign.id)
            .where(AgentCampaign.user_id == user_id)
            .where(OutreachThread.status.in_(["FINAL_APPROVED", "REJECTED", "APPLIED", "HUMAN_APPROVED", "DRAFTED"]))
            .order_by(OutreachThread.updated_at.desc())
            .limit(50)  # recent 50 swiped jobs
        )
        
        results = session.exec(statement).all()
        
    if not results:
        logger.info("extractor_no_history_found", candidate_id=candidate_id)
        return
        
    approved_jobs = []
    rejected_jobs = []
    
    for opp, thread in results:
        job_info = f"Title: {opp.title} | Company: {opp.company} | Location: {opp.location}"
        if thread.status == "REJECTED":
            rejected_jobs.append(job_info)
        else:
            approved_jobs.append(job_info)
            
    if not approved_jobs and not rejected_jobs:
        return
        
    prompt = (
        "You are an expert career profiler.\n"
        f"The user approved these jobs:\n{json.dumps(approved_jobs, indent=2)}\n\n"
        f"The user rejected these jobs:\n{json.dumps(rejected_jobs, indent=2)}\n\n"
        "Deduce their permanent career preferences and constraints in exactly 3 concise rules. "
        "Focus on implicit patterns (e.g. they prefer startups, they avoid specific tech, they only want remote). "
        "Do not include preamble or conversational text."
    )
    
    try:
        llm = LLMFactory.get_client(provider=resolve_llm_provider())
        rule_text = await llm.process_message(
            "You are a helpful assistant.",
            prompt,
            response_schema=False
        )
        
        await semantic_manager.save_memory(str(user_id), rule_text, JobPilotMemoryModule.SWIPE_PREFERENCES)
        logger.info("extractor_success", user_id=str(user_id), preferences=rule_text.strip())
        
    except Exception as e:
        logger.error("extractor_failed", user_id=str(user_id), error=str(e))
