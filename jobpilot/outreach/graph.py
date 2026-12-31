import asyncio
import json
import uuid
import structlog
from typing import Any, Dict, TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt
from sqlmodel import select

from jobpilot.outreach.composer import (
    _load_opportunity_and_profile,
    _persist_draft_to_thread,
    _fetch_tone_preference,
)
from jobpilot.intelligence.prompts import render_email_writer_prompt
from jobpilot.intelligence.templates import email_template_registry
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.schema.models import OutreachThread

logger = structlog.get_logger(__name__)


class OutreachState(TypedDict):
    thread_id: str
    opportunity_id: str
    email_draft: str
    user_feedback: str
    revision_count: int
    decision: str
    status: str


async def drafter_node(state: OutreachState) -> Dict[str, Any]:
    """Drafts or redrafts the outreach email using composer logic."""
    thread_id = state["thread_id"]
    opportunity_id = state["opportunity_id"]
    feedback = state.get("user_feedback") or ""
    previous_draft = state.get("email_draft") or ""
    revision = state.get("revision_count", 0)

    logger.info("outreach_graph_drafting", thread_id=thread_id, opportunity_id=opportunity_id, revision=revision)

    # Load opportunity & candidate details
    loaded = await asyncio.to_thread(_load_opportunity_and_profile, thread_id, opportunity_id)
    if not loaded:
        raise ValueError(f"Opportunity {opportunity_id} not found for thread {thread_id}")

    job_dict, profile_dict = loaded
    company = job_dict.get("company", "")
    title = job_dict.get("title", "")

    # LLM prompt configuration
    candidate_profile = json.dumps(profile_dict, indent=2)
    job_profile = f"Title: {title}\nCompany: {company}\nDescription: {job_dict.get('description', '')}"

    template_id = await asyncio.to_thread(_fetch_tone_preference, thread_id)
    template = email_template_registry.get(template_id)
    system_prompt = render_email_writer_prompt(template)

    llm = LLMFactory.get_client(provider=resolve_llm_provider())
    user_content = f"Candidate Profile:\n{candidate_profile}\n\nJob Listing Details:\n{job_profile}"

    if feedback.strip() and previous_draft.strip():
        user_content += (
            f"\n\nPrevious email draft:\n{previous_draft}\n\n"
            f"User revision instructions:\n{feedback.strip()}\n\n"
            "Rewrite the outreach email incorporating the user's feedback. "
            "Return only the revised email body."
        )

    from jobpilot.core.callbacks import StreamingPubSubCallback
    # Send streaming tokens for real-time UI display!
    callbacks = [StreamingPubSubCallback(thread_id, "EMAIL_COMPOSER_NODE")]

    email_draft = await llm.process_message(system_prompt, user_content, callbacks=callbacks)

    # Persist draft to PostgreSQL immediately so UI gets it
    await asyncio.to_thread(_persist_draft_to_thread, thread_id, company, title, email_draft, opportunity_id)

    return {
        "email_draft": email_draft,
        "status": "DRAFTED",
    }


async def human_review_node(state: OutreachState) -> Dict[str, Any]:
    """Pauses the graph using interrupt() to let the human approve, edit, or reject the draft."""
    logger.info("outreach_graph_awaiting_review", thread_id=state["thread_id"])

    response = interrupt(
        {
            "type": "outreach_review",
            "thread_id": state["thread_id"],
            "opportunity_id": state["opportunity_id"],
            "email_draft": state["email_draft"],
            "message": "Review the email draft. Approve, Edit, or Reject with feedback."
        }
    )

    # Parse response payload
    if isinstance(response, str):
        response = {"action": response}

    action = (response.get("action") or "approve").lower()

    if action == "edit":
        edited_content = response.get("content", state["email_draft"])
        # Persist the user's edited draft back to PostgreSQL
        loaded = await asyncio.to_thread(_load_opportunity_and_profile, state["thread_id"], state["opportunity_id"])
        if loaded:
            job_dict, _ = loaded
            await asyncio.to_thread(
                _persist_draft_to_thread,
                state["thread_id"],
                job_dict.get("company", ""),
                job_dict.get("title", ""),
                edited_content,
                state["opportunity_id"]
            )
        return {
            "decision": "edit",
            "email_draft": edited_content,
            "status": "FINAL_APPROVED"
        }

    if action == "reject":
        feedback = response.get("feedback") or response.get("user_feedback") or ""
        return {
            "decision": "reject",
            "user_feedback": feedback,
            "revision_count": state.get("revision_count", 0) + 1,
            "status": "REVISION_REQUESTED",
        }

    return {
        "decision": "approve",
        "status": "FINAL_APPROVED"
    }


def route_after_review(state: OutreachState) -> str:
    if state.get("decision") == "reject" and state.get("revision_count", 0) < 3:
        return "drafter"
    return "finalize"


async def finalize_node(state: OutreachState) -> Dict[str, Any]:
    logger.info("outreach_graph_finalizing", thread_id=state["thread_id"])
    db = NeonDBClient()
    with db.get_primary_session() as session:
        thread = session.exec(
            select(OutreachThread).where(OutreachThread.opportunity_id == uuid.UUID(state["opportunity_id"]))
        ).first()
        if thread:
            thread.status = "FINAL_APPROVED"
            session.commit()
    return {"status": "FINAL_APPROVED"}


def build_outreach_graph(checkpointer=None, store=None):
    builder = StateGraph(OutreachState)
    builder.add_node("drafter", drafter_node)
    builder.add_node("human_review", human_review_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "drafter")
    builder.add_edge("drafter", "human_review")
    builder.add_conditional_edges(
        "human_review",
        route_after_review,
        {"drafter": "drafter", "finalize": "finalize"}
    )
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer, store=store)
