"""HITL (Human-in-the-Loop) nodes.

Each node is registered in the graph with `interrupt_before`, so LangGraph
pauses execution before entering the node.  The arq `resume_candidate` job
then calls `aupdate_state` to inject the human's answer into the state, and
`ainvoke(None)` to continue.

The node bodies here only need to *read* the injected values and update
status accordingly — they must NOT block waiting for user input.
"""
import structlog
from jobpilot.core.state import CandidateState
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider

logger = structlog.get_logger(__name__)


async def human_input_node(state: CandidateState) -> CandidateState:
    """Resolves a validation failure that requires human correction.

    The graph pauses *before* this node.  When the operator supplies a
    corrected email via the feedback API, `resume_candidate` injects
    `corrected_email` into state and resumes.  This node reads it.
    """
    corrected_email = state.get("corrected_email")

    if not corrected_email:
        # State was resumed without a corrected email — mark as unresolved
        logger.warning(
            "human_input_no_email",
            candidate_id=state.get("candidate_id"),
            message="Graph resumed at human_input_node but corrected_email was not provided.",
        )
        state["error_log"] = (
            "Validation failed: missing email. "
            "Provide corrected_email via the feedback API to retry."
        )
        state["status"] = "FAILED_VALIDATION"
        return state

    from jobpilot.storage.email_validation import is_valid_email, normalize_email

    normalized = normalize_email(str(corrected_email))
    if not is_valid_email(normalized):
        state["error_log"] = (
            "Validation failed: corrected email is not a valid address. "
            "Use a real email format (e.g. you@company.com)."
        )
        state["status"] = "FAILED_VALIDATION"
        return state

    updated_json = dict(state.get("extracted_json") or {})
    updated_json["email"] = normalized
    state["extracted_json"] = updated_json
    state["corrected_email"] = None   # consume the value
    state["status"] = "HUMAN_CORRECTED"
    state["error_log"] = ""
    logger.info("human_input_resolved", candidate_id=state.get("candidate_id"))
    return state


async def human_feedback_node(state: CandidateState) -> CandidateState:
    """Conversational checkpoint where the candidate reviews the sourced jobs.

    The graph pauses *before* this node.  When the candidate sends feedback
    via the feedback API, `resume_candidate` injects `user_feedback` and resumes.

    Short-circuit: if `outreach_approved` is already True (swipe-UI direct approval),
    skip the conversational search loop and proceed straight to outreach.
    """
    # Swipe UI path: user approved a specific job → draft email in one resume
    if state.get("outreach_approved") is True:
        logger.info(
            "human_feedback_direct_approval",
            candidate_id=state.get("candidate_id"),
            message="outreach_approved=True; routing directly to email writer.",
        )
        state["status"] = "OUTREACH_APPROVED"
        state["outreach_approved"] = None  # consumed by outreach_approval_node semantics
        return state

    feedback = state.get("user_feedback", "").strip()
    feedback_lower = feedback.lower()

    # Fallback when outreach_approved was not injected into checkpoint state
    if feedback_lower.startswith("approve:") or feedback_lower.startswith("i approve the job:"):
        logger.info(
            "human_feedback_text_approval",
            candidate_id=state.get("candidate_id"),
            message="Approval detected in feedback text; routing to email writer.",
        )
        if feedback_lower.startswith("approve:"):
            parts = feedback.split(":", 2)
            if len(parts) >= 2 and parts[1].strip():
                state["approved_opportunity_id"] = parts[1].strip()
        state["status"] = "OUTREACH_APPROVED"
        return state

    if not feedback:
        # No feedback provided — exit the search loop
        logger.info("human_feedback_exit", candidate_id=state.get("candidate_id"))
        state["status"] = "EXIT"
        return state

    logger.info(
        "human_feedback_received",
        candidate_id=state.get("candidate_id"),
        feedback_length=len(feedback),
    )
    state["status"] = "FEEDBACK_RECEIVED"
    return state


async def feedback_processor_node(
    state: CandidateState, llm_provider: str | None = None
) -> CandidateState:
    """Parses conversational feedback to identify the anchor job the candidate liked."""
    user_feedback = state.get("user_feedback", "")
    jobs_list = state.get("jobs_list", [])

    formatted_jobs = "\n".join(
        f"{i + 1}. {job.get('title', '?')} at {job.get('company', '?')}"
        for i, job in enumerate(jobs_list)
    )

    try:
        llm = LLMFactory.get_client(provider=resolve_llm_provider(llm_provider))
        user_content = (
            f"List of recommended jobs:\n{formatted_jobs}\n\n"
            f"User Feedback:\n{user_feedback}"
        )
        parsed = await llm.process_message(
            "You are a feedback parser. Output JSON with a single key 'selected_index' "
            "(1-based integer) indicating which job the user liked most. "
            "If you cannot determine a preference, return {\"selected_index\": null}.",
            user_content,
            response_schema=True,
        )

        selected_index = parsed.get("selected_index")
        new_anchors = list(state.get("selected_job_anchors") or [])
        if selected_index is not None and 1 <= selected_index <= len(jobs_list):
            anchor = jobs_list[selected_index - 1]
            if anchor not in new_anchors:
                new_anchors.append(anchor)

        state["selected_job_anchors"] = new_anchors
        state["user_feedback"] = ""  # consume feedback so next iteration is fresh
        state["status"] = "FEEDBACK_PROCESSED"
        logger.info("feedback_processed", selected_index=selected_index)
    except Exception as e:
        logger.error("feedback_processor_error", error=str(e))
        state["status"] = "FEEDBACK_PROCESSED_FAILED"

    return state


async def outreach_approval_node(state: CandidateState) -> CandidateState:
    """Requests explicit candidate consent before drafting an outreach email.

    The graph pauses *before* this node.  `resume_candidate` injects
    `outreach_approved` (bool) and resumes.
    """
    approved = state.get("outreach_approved")

    if approved is True:
        state["status"] = "OUTREACH_APPROVED"
        logger.info("outreach_approved", candidate_id=state.get("candidate_id"))
    else:
        state["status"] = "OUTREACH_DECLINED"
        logger.info("outreach_declined", candidate_id=state.get("candidate_id"))

    state["outreach_approved"] = None  # consume
    return state
