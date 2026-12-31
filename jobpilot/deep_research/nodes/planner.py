import json
import structlog
from langchain_core.runnables import RunnableConfig

from jobpilot.core.state import CandidateState
from jobpilot.deep_research.guardrails import (
    resolve_scoped_user_id,
    sanitize_user_feedback,
    wrap_untrusted_block,
)
from jobpilot.deep_research.prompts import (
    DEEP_RESEARCH_PLANNER_USER_TEMPLATE,
    PLANNER_SYSTEM_PROMPT,
)
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider

logger = structlog.get_logger(__name__)


async def search_planner_node(state: CandidateState, config: RunnableConfig) -> CandidateState:
    """Tool-Aware Planner node for Deep Research.

    HITL plan approval runs ONLY on the initial depth-0, retry-0 pass.
    Autonomous evaluator retries (`EVALUATOR_REJECTED` / `retry_count > 0`)
    and deeper research passes (`search_depth > 0`) regenerate queries
    autonomously without interrupting the user again.
    """
    candidate_id = state.get("candidate_id", "?")
    logger.info("planner_node_started", candidate_id=candidate_id)

    llm = LLMFactory.get_client(provider=resolve_llm_provider())

    resume_json = state.get("extracted_json") or {}
    raw_user_feedback = (state.get("user_feedback") or "").strip()
    user_feedback, _ = sanitize_user_feedback(raw_user_feedback)
    previous_plan = state.get("search_plan") or {}
    market_signals = state.get("market_signals") or []
    search_depth = int(state.get("search_depth") or 0)
    retry_count = int(state.get("retry_count") or 0)
    is_autonomous_retry = state.get("status") == "EVALUATOR_REJECTED" or retry_count > 0

    user_id = await resolve_scoped_user_id(state)

    # Retrieve memory streams from Semantic Memory (scoped by authenticated user_id)
    from jobpilot.intelligence.memory import semantic_manager, JobPilotMemoryModule

    learned_preferences_list = await semantic_manager.retrieve_relevant_memories(
        str(user_id), "career preferences constraints rules", JobPilotMemoryModule.SWIPE_PREFERENCES
    )
    learned_preferences = "\n".join(learned_preferences_list) if learned_preferences_list else "(none)"

    past_sessions = await semantic_manager.retrieve_relevant_memories(
        str(user_id), "past campaign summaries", JobPilotMemoryModule.CAMPAIGN_SUMMARY, limit=3
    )

    planner_feedback_list = await semantic_manager.retrieve_relevant_memories(
        str(user_id), "search plan outline feedback", JobPilotMemoryModule.PLANNER_FEEDBACK
    )
    past_feedback = "\n".join(planner_feedback_list) if planner_feedback_list else "(none)"

    # 1. Autonomous path: deeper research passes OR evaluator-triggered retries
    if search_depth > 0 or is_autonomous_retry:
        prompt = _build_user_prompt(
            search_depth=search_depth,
            retry_count=retry_count,
            resume_json=resume_json,
            previous_plan=previous_plan,
            user_feedback="(none)",
            past_feedback=past_feedback,
            learned_preferences=learned_preferences,
            market_signals=market_signals,
            past_sessions=past_sessions,
        )
        decision = await _generate_plan(llm, prompt, candidate_id, resume_json)
        state["search_plan"] = decision
        if is_autonomous_retry and search_depth == 0:
            state["status"] = f"DEEP_RESEARCH_RETRY_{retry_count}"
        else:
            state["status"] = f"DEEP_RESEARCHING_DEPTH_{search_depth}"
        logger.info(
            "planner_autonomous_plan_generated",
            candidate_id=candidate_id,
            search_depth=search_depth,
            retry_count=retry_count,
            query_count=len(decision.get("queries") or []),
        )
        return state

    # 2. Initial HITL Plan Approval Loop (depth == 0 and retry_count == 0)
    plan_approved = False
    while not plan_approved:
        logger.info(
            "planner_generating_plan",
            candidate_id=candidate_id,
            feedback_len=len(user_feedback),
            has_previous_plan=bool(previous_plan),
        )

        # Save sanitized, non-injection feedback only
        if user_feedback and user_feedback != "(none)":
            await semantic_manager.save_memory(
                str(user_id), user_feedback, JobPilotMemoryModule.PLANNER_FEEDBACK
            )

        prompt = _build_user_prompt(
            search_depth=search_depth,
            retry_count=retry_count,
            resume_json=resume_json,
            previous_plan=previous_plan,
            user_feedback=user_feedback or "(none)",
            past_feedback=past_feedback,
            learned_preferences=learned_preferences,
            market_signals=market_signals,
            past_sessions=past_sessions,
        )

        decision = await _generate_plan(llm, prompt, candidate_id, resume_json)

        # Soft guard: if feedback was given but outline unchanged, prefix so UI shows a revise
        prev_outline = (previous_plan or {}).get("user_friendly_outline") or ""
        new_outline = (decision.get("user_friendly_outline") or "").strip()
        if user_feedback and prev_outline and new_outline == prev_outline.strip():
            decision["user_friendly_outline"] = (
                f"Revised based on your feedback ({user_feedback[:120]}): {new_outline}"
            )
            logger.warning("planner_outline_unchanged_after_feedback", candidate_id=candidate_id)

        state["search_plan"] = decision
        state["status"] = "AWAITING_PLAN_APPROVAL"

        try:
            from jobpilot.core.callbacks import emit_node_status

            await emit_node_status(
                candidate_id,
                "DEEP_RESEARCH_PLANNER",
                "Search plan ready for your approval",
                status="awaiting_approval",
                data={"search_plan": decision},
            )
        except Exception as emit_err:
            logger.debug("planner_status_emit_failed", candidate_id=candidate_id, error=str(emit_err))

        from langgraph.types import interrupt

        response = interrupt(
            {
                "type": "plan_approval",
                "search_plan": decision,
                "message": "Plan generated. Please approve or edit.",
            }
        )

        # Resumed! Parse and sanitize feedback
        raw_feedback = ""
        if isinstance(response, str):
            raw_feedback = response.strip()
        elif isinstance(response, dict):
            raw_feedback = (response.get("feedback") or response.get("user_feedback") or "").strip()

        feedback_lower = raw_feedback.lower()
        if raw_feedback and feedback_lower not in {"no", "n", "approve", "ok", "yes"}:
            clean_feedback, rejected_rule = sanitize_user_feedback(raw_feedback)
            if rejected_rule:
                logger.warning(
                    "planner_feedback_blocked_by_guardrail",
                    candidate_id=candidate_id,
                    rule=rejected_rule,
                )
                # Keep plan awaiting approval instead of accepting malicious feedback
                user_feedback = ""
                previous_plan = decision
                continue
            user_feedback = clean_feedback
            previous_plan = decision
            logger.info("planner_feedback_received_looping", candidate_id=candidate_id, feedback_len=len(user_feedback))
            continue
        else:
            plan_approved = True
            state["user_feedback"] = ""
            state["status"] = "PLAN_APPROVED"
            logger.info("planner_approved", candidate_id=candidate_id)

    return state


def _build_user_prompt(
    *,
    search_depth: int,
    retry_count: int,
    resume_json: dict,
    previous_plan: dict,
    user_feedback: str,
    past_feedback: str,
    learned_preferences: str,
    market_signals: list,
    past_sessions: list,
) -> str:
    return DEEP_RESEARCH_PLANNER_USER_TEMPLATE.format(
        search_depth=search_depth,
        retry_count=retry_count,
        resume_block=wrap_untrusted_block("untrusted_resume", json.dumps(resume_json), max_chars=4000),
        previous_plan_block=wrap_untrusted_block(
            "untrusted_previous_plan",
            json.dumps(previous_plan) if previous_plan else "null",
            max_chars=2500,
        ),
        user_feedback_block=wrap_untrusted_block(
            "untrusted_user_feedback", user_feedback or "(none)", max_chars=1000
        ),
        past_feedback_block=wrap_untrusted_block(
            "untrusted_past_feedback", past_feedback or "(none)", max_chars=1500
        ),
        learned_preferences_block=wrap_untrusted_block(
            "untrusted_learned_preferences", learned_preferences or "(none)", max_chars=1500
        ),
        market_signals_block=wrap_untrusted_block(
            "untrusted_market_signals", json.dumps(market_signals), max_chars=2000
        ),
        past_sessions_block=wrap_untrusted_block(
            "untrusted_past_sessions",
            json.dumps(past_sessions) if past_sessions else "(none)",
            max_chars=2000,
        ),
    )


async def _generate_plan(llm, prompt: str, candidate_id: str, resume_json: dict) -> dict:
    try:
        from jobpilot.core.callbacks import StreamingPubSubCallback

        callbacks = [StreamingPubSubCallback(candidate_id, "DEEP_RESEARCH_PLANNER", stream_tokens=False)]
        decision = await llm.process_message(
            PLANNER_SYSTEM_PROMPT,
            prompt,
            response_schema=True,
            callbacks=callbacks,
        )
    except Exception as e:
        logger.error("planner_failed", candidate_id=candidate_id, error=str(e))
        skills = resume_json.get("skills", [])
        decision = {
            "user_friendly_outline": "I will do a fallback search for standard roles.",
            "queries": [
                {
                    "tool": "jobspy",
                    "parameters": {
                        "search_term": skills[0] if skills else "Software Engineer",
                        "location": "Remote",
                        "country": "usa",
                    },
                }
            ],
        }

    if not isinstance(decision, dict):
        decision = {"user_friendly_outline": str(decision), "queries": []}
    if not isinstance(decision.get("queries"), list):
        decision["queries"] = []
    return decision
