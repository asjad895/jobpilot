"""Deep research graph helpers.

HITL plan approval lives on the *parent* workflow (`interrupt_before`),
because nested-subgraph interrupts do not reliably persist status /
`next` into the parent checkpointer used by the worker + WS progress API.
"""
from langgraph.graph import StateGraph, START, END

from jobpilot.core.state import CandidateState
from jobpilot.deep_research.nodes.planner import search_planner_node
from jobpilot.deep_research.nodes.scraper import parallel_scraper_node
from jobpilot.deep_research.nodes.evaluator import evaluator_node
from jobpilot.deep_research.nodes.context_engine import context_engine_node
from jobpilot.deep_research.nodes.reporter import reporting_node
import structlog

logger = structlog.get_logger(__name__)


def route_after_evaluator(state: CandidateState) -> str:
    """If evaluator rejected the jobs, loop to planner. Else context engine."""
    if state.get("status") == "EVALUATOR_REJECTED":
        return "search_planner_node"
    return "context_engine_node"


def route_after_context(state: CandidateState) -> str:
    """If depth limit reached, report. Else loop to planner with new signals."""
    if state.get("status") == "DEPTH_COMPLETE":
        return "reporting_node"
    return "search_planner_node"


def wire_deep_research_nodes(builder: StateGraph) -> None:
    """Register deep-research nodes on the parent StateGraph builder."""
    builder.add_node("search_planner_node", search_planner_node)
    builder.add_node("parallel_scraper_node", parallel_scraper_node)
    builder.add_node("evaluator_node", evaluator_node)
    builder.add_node("context_engine_node", context_engine_node)
    builder.add_node("reporting_node", reporting_node)


def wire_deep_research_edges(builder: StateGraph) -> None:
    """Wire deep-research topology (planner → scrape → … → report)."""
    builder.add_edge("search_planner_node", "parallel_scraper_node")
    builder.add_edge("parallel_scraper_node", "evaluator_node")
    builder.add_conditional_edges("evaluator_node", route_after_evaluator)
    builder.add_conditional_edges("context_engine_node", route_after_context)


def build_deep_research_graph():
    """Standalone deep-research graph (tests / isolated runs)."""
    builder = StateGraph(CandidateState)
    wire_deep_research_nodes(builder)
    builder.add_edge(START, "search_planner_node")
    wire_deep_research_edges(builder)
    builder.add_edge("reporting_node", END)
    return builder.compile()

