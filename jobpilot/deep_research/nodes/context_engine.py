import json
import structlog

from jobpilot.core.state import CandidateState
from jobpilot.deep_research.guardrails import sanitize_untrusted_text, wrap_untrusted_block
from jobpilot.deep_research.prompts import CONTEXT_ENGINE_SYSTEM_PROMPT
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider

logger = structlog.get_logger(__name__)

MAX_DEPTH = 2


def _preview(value, limit: int) -> str:
    """Slice sanitized text fields; JobSpy may leave description as float NaN."""
    return sanitize_untrusted_text(value, max_chars=limit)


async def context_engine_node(state: CandidateState) -> CandidateState:
    """Smart Depth Context Engine.

    Extracts market signals from the scraped jobs, bumps search_depth,
    and decides whether to loop back to the planner or proceed to reporting.
    """
    candidate_id = state.get("candidate_id", "?")
    logger.info("context_engine_started", candidate_id=candidate_id)

    depth = int(state.get("search_depth") or 0)
    if depth >= MAX_DEPTH:
        logger.info("context_engine_max_depth_reached", depth=depth)
        state["status"] = "DEPTH_COMPLETE"
        return state

    jobs = state.get("jobs_list") or []
    if not jobs:
        # Stop looping endlessly when no jobs remain after retries
        logger.info("context_engine_no_jobs_completing", candidate_id=candidate_id, depth=depth)
        state["status"] = "DEPTH_COMPLETE"
        return state

    sample_jobs = jobs[-10:]
    safe_sample = [
        {"title": _preview(j.get("title"), 120), "description": _preview(j.get("description"), 200)}
        for j in sample_jobs
    ]
    user_prompt = wrap_untrusted_block("untrusted_scraped_jobs", json.dumps(safe_sample), max_chars=4000)

    llm = LLMFactory.get_client(provider=resolve_llm_provider())
    try:
        from jobpilot.core.callbacks import StreamingPubSubCallback

        callbacks = [StreamingPubSubCallback(candidate_id, "DEEP_RESEARCH_CONTEXT", stream_tokens=False)]
        signals_json = await llm.process_message(
            CONTEXT_ENGINE_SYSTEM_PROMPT,
            user_prompt,
            response_schema=True,
            callbacks=callbacks,
        )
        if isinstance(signals_json, list):
            raw_signals = signals_json
        elif isinstance(signals_json, dict):
            raw_signals = signals_json.get("signals", [])
        else:
            raw_signals = []
        new_signals = [sanitize_untrusted_text(s, max_chars=240) for s in raw_signals if s]
    except Exception as e:
        logger.error("context_engine_failed", error=str(e))
        new_signals = []

    market_signals = list(state.get("market_signals") or [])
    market_signals.extend(new_signals)

    state["market_signals"] = market_signals
    state["search_depth"] = depth + 1
    state["status"] = "DEPTH_CONTINUE"

    logger.info(
        "context_engine_completed",
        candidate_id=candidate_id,
        new_signals_count=len(new_signals),
        new_depth=state["search_depth"],
    )
    return state
