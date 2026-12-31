"""StaticGraphStrategy — wraps the verified v1 Deep Research graph."""
from __future__ import annotations

from jobpilot.core.state import CandidateState
from jobpilot.deep_research.graph import build_deep_research_graph
from jobpilot.deep_research.harness.governance.budget import RunBudgetTracker
from jobpilot.deep_research.harness.governance.policy import EffectivePolicy
from jobpilot.deep_research.harness.tools.registry import ToolRegistry


class StaticGraphStrategy:
    """Deterministic v1 pipeline strategy (planner → scraper → evaluator → context → reporter)."""

    name = "static"

    async def execute(
        self,
        state: CandidateState,
        *,
        registry: ToolRegistry,
        policy: EffectivePolicy,
        budget: RunBudgetTracker,
    ) -> CandidateState:
        graph = build_deep_research_graph()
        result = await graph.ainvoke(state)
        result["run_usage"] = budget.to_dict()
        return result
