from langgraph.graph import StateGraph, START, END
from jobpilot.core.state import CandidateState

from jobpilot.intelligence.parser import (
    ocr_parser_node,
    json_extractor_node,
    critic_node,
)
from jobpilot.tools.agentic_search import agentic_job_search_node
from jobpilot.intelligence.scorer import rank_and_score_jobs as scoring_agent_node
from jobpilot.deep_research.graph import (
    wire_deep_research_nodes,
    wire_deep_research_edges,
)
from jobpilot.core.config import get_settings

_TERMINAL_FAILURE_STATUSES = {
    "OCR_FAILED",
    "EXTRACTION_FAILED",
    "SCORING_FAILED",
    "EMAIL_GENERATION_FAILED",
}


def _search_entry_node() -> str:
    """Deep research planner (parent HITL) vs legacy monolith search."""
    if get_settings().USE_DEEP_RESEARCH_AGENTS:
        return "search_planner_node"
    return "agentic_job_search_node"


def route_start(state: CandidateState) -> str:
    """If we already extracted the resume, skip OCR and extraction phases."""
    if state.get("extracted_json"):
        if state.get("status") == "FAILED_VALIDATION":
            return "human_input_node"
        return _search_entry_node()
    return "ocr_parser_node"


def route_after_ocr(state: CandidateState) -> str:
    if state.get("status") == "OCR_FAILED":
        return END
    return "json_extractor_node"


def route_after_extraction(state: CandidateState) -> str:
    if state.get("status") == "EXTRACTION_FAILED":
        return END
    return "critic_node"


def route_after_critic(state: CandidateState) -> str:
    if state.get("status") == "FAILED_VALIDATION":
        return END
    return _search_entry_node()


def route_after_scoring(state: CandidateState) -> str:
    """Scoring is the terminal success step — opportunities are served from DB."""
    if state.get("status") == "SCORING_FAILED":
        return END
    return END


def build_workflow(checkpointer=None, store=None):
    """Builds the LangGraph pipeline: parse → search → score → END.

    Deep research HITL (plan approval) is wired on this *parent* graph —
    same topology as gpt-researcher (planner → human → research), using
    functional interrupt() instead of interrupt_before node boundary pauses.
    """
    builder = StateGraph(CandidateState)

    builder.add_node("ocr_parser_node", ocr_parser_node)
    builder.add_node("json_extractor_node", json_extractor_node)
    builder.add_node("critic_node", critic_node)
    builder.add_node("agentic_job_search_node", agentic_job_search_node)
    builder.add_node("scoring_agent_node", scoring_agent_node)

    # Deep research nodes live on the parent graph so plan_approval HITL
    # checkpoints correctly.
    wire_deep_research_nodes(builder)
    wire_deep_research_edges(builder)

    builder.add_conditional_edges(START, route_start)
    builder.add_conditional_edges("ocr_parser_node", route_after_ocr)
    builder.add_conditional_edges("json_extractor_node", route_after_extraction)
    builder.add_conditional_edges("critic_node", route_after_critic)
    builder.add_edge("agentic_job_search_node", "scoring_agent_node")
    builder.add_edge("reporting_node", "scoring_agent_node")
    builder.add_conditional_edges("scoring_agent_node", route_after_scoring)

    # No more interrupt_before needed here! The interrupt() function handles pausing inline.
    return builder.compile(
        checkpointer=checkpointer,
        store=store,
    )
