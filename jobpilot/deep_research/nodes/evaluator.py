import json
import structlog
from langchain_core.runnables import RunnableConfig

from jobpilot.core.state import CandidateState
from jobpilot.deep_research.guardrails import (
    resolve_scoped_user_id,
    sanitize_untrusted_text,
    wrap_untrusted_block,
)
from jobpilot.deep_research.prompts import EVALUATOR_SYSTEM_PROMPT
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider

logger = structlog.get_logger(__name__)

MAX_EVALUATOR_RETRIES = 3


def _preview(value, limit: int) -> str:
    """Slice sanitized text fields; JobSpy may leave description as float NaN."""
    return sanitize_untrusted_text(value, max_chars=limit)


def _handle_rejection(state: CandidateState, candidate_id: str, reason: str) -> CandidateState:
    retry_count = int(state.get("retry_count") or 0)
    if retry_count >= MAX_EVALUATOR_RETRIES:
        logger.warning("evaluator_max_retries_reached", candidate_id=candidate_id, retry_count=retry_count)
        state["status"] = "EVALUATOR_APPROVED"
    else:
        state["retry_count"] = retry_count + 1
        state["status"] = "EVALUATOR_REJECTED"
        market_signals = list(state.get("market_signals") or [])
        market_signals.append(f"Evaluator rejected previous search: {sanitize_untrusted_text(reason, 240)}")
        state["market_signals"] = market_signals
    return state


async def evaluator_node(state: CandidateState, config: RunnableConfig) -> CandidateState:
    """Evaluator node that acts as a fact-checker & empty-result guard.

    If scraped jobs are empty (after dedup against seen_jobs) OR irrelevant,
    triggers an autonomous retry loop back to search_planner_node up to
    MAX_EVALUATOR_RETRIES (3).
    """
    candidate_id = state.get("candidate_id", "?")
    logger.info("evaluator_node_started", candidate_id=candidate_id)

    from jobpilot.intelligence.memory import get_seen_urls

    resume_json = state.get("extracted_json") or {}
    user_id = await resolve_scoped_user_id(state)

    store = config.get("store") if isinstance(config, dict) else None
    seen_urls = await get_seen_urls(store, str(user_id))

    jobs = state.get("jobs_list") or []

    # Deduplicate: only keep jobs we haven't seen before
    original_count = len(jobs)
    jobs = [j for j in jobs if (j.get("url") or j.get("job_url")) not in seen_urls]

    if original_count > len(jobs):
        logger.info("evaluator_deduplicated", dropped=original_count - len(jobs), remaining=len(jobs))
        state["jobs_list"] = jobs

    # Empty-result guardrail: retry with broadened queries instead of silently passing zero jobs
    if not jobs:
        logger.info("evaluator_node_empty_jobs", candidate_id=candidate_id)
        return _handle_rejection(
            state,
            candidate_id,
            "No unseen matching jobs were found; broaden job titles, skills, or location constraints.",
        )

    # Sample up to 5 most recent jobs for relevance QA
    sample_size = min(5, len(jobs))
    sample_jobs = jobs[-sample_size:]
    safe_sample = [
        {
            "title": _preview(j.get("title"), 120),
            "company": _preview(j.get("company"), 120),
            "description": _preview(j.get("description"), 200),
        }
        for j in sample_jobs
    ]

    user_prompt = "\n\n".join(
        [
            wrap_untrusted_block("untrusted_resume", json.dumps(resume_json), max_chars=3000),
            wrap_untrusted_block("untrusted_scraped_jobs", json.dumps(safe_sample), max_chars=3000),
        ]
    )

    llm = LLMFactory.get_client(provider=resolve_llm_provider())
    try:
        from jobpilot.core.callbacks import StreamingPubSubCallback

        callbacks = [StreamingPubSubCallback(candidate_id, "DEEP_RESEARCH_EVALUATOR", stream_tokens=False)]
        decision_json = await llm.process_message(
            EVALUATOR_SYSTEM_PROMPT,
            user_prompt,
            response_schema=True,
            callbacks=callbacks,
        )
        decision = str((decision_json or {}).get("decision", "APPROVE")).upper()
        reason = str((decision_json or {}).get("reason", ""))
    except Exception as e:
        logger.error("evaluator_failed", candidate_id=candidate_id, error=str(e))
        decision = "APPROVE"
        reason = "LLM failure, defaulting to approve"

    logger.info("evaluator_decision", candidate_id=candidate_id, decision=decision, reason=reason)

    if decision == "REJECT":
        return _handle_rejection(state, candidate_id, reason)

    state["status"] = "EVALUATOR_APPROVED"
    return state
