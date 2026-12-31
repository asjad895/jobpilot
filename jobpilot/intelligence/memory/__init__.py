from .long_term_memory import (
    get_learned_preferences,
    save_learned_preferences,
    get_planner_feedback,
    save_planner_feedback,
    get_email_feedback,
    save_email_feedback,
    get_recent_campaign_summaries,
    save_campaign_summary,
    get_seen_urls,
    mark_jobs_seen,
)

from .semantic_memory import SemanticMemoryManager, JobPilotMemoryModule

# Global instance for use across agent nodes
semantic_manager = SemanticMemoryManager()

__all__ = [
    # Legacy BaseStore functions (preserved but largely unused except for seen_urls)
    "get_learned_preferences",
    "save_learned_preferences",
    "get_planner_feedback",
    "save_planner_feedback",
    "get_email_feedback",
    "save_email_feedback",
    "get_recent_campaign_summaries",
    "save_campaign_summary",
    "get_seen_urls",
    "mark_jobs_seen",
    
    # Active Semantic Memory system
    "semantic_manager",
    "JobPilotMemoryModule"
]
