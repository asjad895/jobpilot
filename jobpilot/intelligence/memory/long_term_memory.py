import structlog
from typing import Optional, List, Dict, Set
from langgraph.store.base import BaseStore

logger = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Swipe Preferences
# ---------------------------------------------------------------------------
async def get_learned_preferences(store: Optional[BaseStore], user_id: str) -> str:
    """Retrieve deduced career preferences constraints for a user."""
    learned_preferences = "(none)"
    if store:
        try:
            memories = await store.asearch(("memories", str(user_id), "swipe_preferences"), query="job preferences constraints")
            if memories:
                learned_preferences = "\n".join([m.value.get("text", "") for m in memories])
        except Exception as e:
            logger.warning("ltm_search_failed", user_id=user_id, error=str(e), memory_type="swipe_preferences")
    return learned_preferences

async def save_learned_preferences(store: BaseStore, user_id: str, rule_text: str) -> None:
    """Save deduced career preferences for a user."""
    namespace = ("memories", str(user_id), "swipe_preferences")
    try:
        await store.aput(namespace, "rules", {"text": rule_text.strip()})
        logger.info("ltm_save_success", user_id=str(user_id), memory_type="swipe_preferences")
    except Exception as e:
        logger.error("ltm_save_failed", user_id=str(user_id), error=str(e))
        raise

# ---------------------------------------------------------------------------
# Planner Approval Feedback
# ---------------------------------------------------------------------------
async def get_planner_feedback(store: Optional[BaseStore], user_id: str) -> str:
    """Retrieve aggregated user feedback on previous planner decisions."""
    feedback_text = "(none)"
    if store:
        try:
            memories = await store.asearch(("memories", str(user_id), "planner_feedback"), query="search plan feedback")
            if memories:
                feedback_text = "\n".join([m.value.get("text", "") for m in memories])
        except Exception as e:
            logger.warning("ltm_search_failed", user_id=user_id, error=str(e), memory_type="planner_feedback")
    return feedback_text

async def save_planner_feedback(store: BaseStore, user_id: str, feedback: str) -> None:
    """Save user feedback on a search plan to avoid repeating mistakes."""
    namespace = ("memories", str(user_id), "planner_feedback")
    try:
        # We can store each piece of feedback with a unique ID or aggregate them.
        import uuid
        key = str(uuid.uuid4())
        await store.aput(namespace, key, {"text": feedback.strip()})
        logger.info("ltm_save_success", user_id=str(user_id), memory_type="planner_feedback")
    except Exception as e:
        logger.error("ltm_save_failed", user_id=str(user_id), error=str(e))

# ---------------------------------------------------------------------------
# Email Draft Feedback
# ---------------------------------------------------------------------------
async def get_email_feedback(store: Optional[BaseStore], user_id: str) -> str:
    """Retrieve past email corrections so the drafter adopts the user's tone/style."""
    feedback_text = "(none)"
    if store:
        try:
            memories = await store.asearch(("memories", str(user_id), "email_feedback"), query="email feedback tone style")
            if memories:
                feedback_text = "\n".join([m.value.get("text", "") for m in memories])
        except Exception as e:
            logger.warning("ltm_search_failed", user_id=user_id, error=str(e), memory_type="email_feedback")
    return feedback_text

async def save_email_feedback(store: BaseStore, user_id: str, feedback: str) -> None:
    """Save user feedback on an email draft."""
    namespace = ("memories", str(user_id), "email_feedback")
    try:
        import uuid
        key = str(uuid.uuid4())
        await store.aput(namespace, key, {"text": feedback.strip()})
        logger.info("ltm_save_success", user_id=str(user_id), memory_type="email_feedback")
    except Exception as e:
        logger.error("ltm_save_failed", user_id=str(user_id), error=str(e))

# ---------------------------------------------------------------------------
# Campaign Summaries (Top 3)
# ---------------------------------------------------------------------------
async def get_recent_campaign_summaries(store: Optional[BaseStore], user_id: str) -> List[Dict]:
    """Retrieve the last 3 session summaries for a user."""
    if not store:
        return []
    try:
        record = await store.aget(("memories", str(user_id), "campaign_summaries"), "recent")
        if record and record.value:
            return record.value.get("summaries", [])
    except Exception as e:
        logger.warning("ltm_get_failed", user_id=user_id, error=str(e), memory_type="campaign_summaries")
    return []

async def save_campaign_summary(store: BaseStore, user_id: str, campaign_id: str, queries: List[str], takeaways: str) -> None:
    """Saves the search queries and report summary from a completed session."""
    namespace = ("memories", str(user_id), "campaign_summaries")
    try:
        current_summaries = await get_recent_campaign_summaries(store, user_id)
        current_summaries.append({
            "campaign_id": campaign_id,
            "queries": queries,
            "takeaways": takeaways
        })
        
        # Keep only the last 3 sessions
        if len(current_summaries) > 3:
            current_summaries = current_summaries[-3:]
            
        await store.aput(namespace, "recent", {"summaries": current_summaries})
        logger.info("ltm_save_success", user_id=str(user_id), memory_type="campaign_summaries")
    except Exception as e:
        logger.error("ltm_save_failed", user_id=str(user_id), error=str(e))

# ---------------------------------------------------------------------------
# Seen Jobs Cache
# ---------------------------------------------------------------------------
async def get_seen_urls(store: Optional[BaseStore], user_id: str) -> Set[str]:
    """Returns a set of seen URLs for a specific user."""
    if not store:
        return set()
    try:
        record = await store.aget(("memories", str(user_id), "seen_jobs"), "urls")
        if record and record.value:
            return set(record.value.get("urls", []))
    except Exception as e:
        logger.warning("ltm_get_failed", user_id=user_id, error=str(e), memory_type="seen_jobs")
    return set()

async def mark_jobs_seen(store: Optional[BaseStore], user_id: str, jobs: List[Dict]) -> None:
    """Marks a list of jobs as seen for a user."""
    if not store:
        return
    namespace = ("memories", str(user_id), "seen_jobs")
    try:
        existing_urls = await get_seen_urls(store, user_id)
        
        added = 0
        for job in jobs:
            url = job.get("url") or job.get("job_url")
            if url and url not in existing_urls:
                existing_urls.add(url)
                added += 1
                
        if added > 0:
            await store.aput(namespace, "urls", {"urls": list(existing_urls)})
            logger.info("ltm_save_success", user_id=str(user_id), memory_type="seen_jobs", added=added)
    except Exception as e:
        logger.error("ltm_save_failed", user_id=str(user_id), error=str(e))
