"""HybridStrategy (v2.3) — Fast v1 breadth pass + targeted gap-fill sub-agents.

Recommended production balance:
  - Phase 1: Runs the predictable, low-cost `StaticGraphStrategy` breadth sweep.
  - Phase 2: Detects concrete evidence gaps (e.g. no salary summary or < 5 sources)
    and spawns targeted `SubAgentRunner` tasks ONLY for those gaps.
"""
from __future__ import annotations

import asyncio
from typing import Any, List, Optional

import structlog

from jobpilot.core.state import CandidateState
from jobpilot.deep_research.harness.governance.budget import RunBudgetTracker, is_run_cancelled
from jobpilot.deep_research.harness.evidence.ledger import EvidenceLedger, compute_market_stats
from jobpilot.deep_research.harness.governance.policy import EffectivePolicy, PolicyEngine
from jobpilot.deep_research.harness.tools.registry import ToolRegistry
from jobpilot.deep_research.nodes.citation_agent import add_citations
from jobpilot.deep_research.strategies.base import SubAgentTask
from jobpilot.deep_research.strategies.static import StaticGraphStrategy
from jobpilot.deep_research.strategies.sub_agent import SubAgentRunner
from jobpilot.intelligence.llm_factory import BaseLLMClient

logger = structlog.get_logger(__name__)


def detect_evidence_gaps(state: CandidateState, registry: ToolRegistry) -> List[SubAgentTask]:
    """Deterministically identify concrete gaps after the v1 breadth pass."""
    available = [t.name for t in registry.list_tools()]
    if not available:
        return []

    jobs = state.get("jobs_list") or []
    stats = state.get("market_stats") or compute_market_stats(jobs)
    tasks: List[SubAgentTask] = []

    if len(jobs) < 5:
        tasks.append(
            SubAgentTask(
                task_id="gap-roles",
                role="role_finder",
                objective="Find additional relevant job postings to reach at least 5 verified roles.",
                allowed_tools=[t for t in ("exa", "yc", "jobspy") if t in available] or available,
                task_boundaries="Avoid duplicating URLs already collected.",
                max_tool_calls=3,
            )
        )

    if stats.get("salary_summary") is None and "exa" in available:
        tasks.append(
            SubAgentTask(
                task_id="gap-salary",
                role="salary_benchmarker",
                objective="Find salary benchmark ranges for the candidate's target role and location.",
                allowed_tools=["exa"],
                task_boundaries="Focus strictly on compensation benchmarks, not general job listings.",
                max_tool_calls=2,
            )
        )
    return tasks


class HybridStrategy:
    """v1 breadth pass followed by targeted v2 sub-agent gap filling."""

    name = "hybrid"

    def __init__(
        self,
        *,
        static_strategy: Optional[StaticGraphStrategy] = None,
        sub_agent_llm: Optional[BaseLLMClient] = None,
        citation_llm: Optional[BaseLLMClient] = None,
        cancel_cache: Any = None,
    ) -> None:
        self._static = static_strategy or StaticGraphStrategy()
        self._sub_agent_llm = sub_agent_llm
        self._citation_llm = citation_llm
        self._cancel_cache = cancel_cache

    async def execute(
        self,
        state: CandidateState,
        *,
        registry: ToolRegistry,
        policy: EffectivePolicy,
        budget: RunBudgetTracker,
    ) -> CandidateState:
        candidate_id = str(state.get("candidate_id") or "?")
        state = await self._static.execute(
            state, registry=registry, policy=policy, budget=budget
        )

        if await is_run_cancelled(candidate_id, cache_client=self._cancel_cache):
            state["status"] = "RUN_CANCELLED"
            return state

        within_budget, _ = budget.check_limits()
        if not within_budget or budget.remaining_tool_calls() <= 0:
            return state

        gap_tasks = detect_evidence_gaps(state, registry)
        if not gap_tasks:
            logger.info("hybrid_strategy_no_gaps_detected", candidate_id=candidate_id)
            return state

        ledger = EvidenceLedger(state.get("evidence_ledger"))
        for existing_job in state.get("jobs_list") or []:
            ledger.add_job(existing_job)
        runner = SubAgentRunner(
            registry=registry,
            policy_engine=PolicyEngine(policy),
            ledger=ledger,
            parent_budget=budget,
            llm_client=self._sub_agent_llm,
        )
        results = await asyncio.gather(*(runner.run(t) for t in gap_tasks))

        jobs = list(state.get("jobs_list") or [])
        seen = {j.get("canonical_url") or j.get("job_url") for j in jobs if j.get("canonical_url") or j.get("job_url")}
        additions: List[str] = []
        for res in results:
            additions.append(f"- **{res.role}**: {res.summary}")
            for job in res.discovered_jobs:
                key = job.get("canonical_url") or job.get("job_url")
                if key and key not in seen:
                    seen.add(key)
                    jobs.append(job)

        state["jobs_list"] = jobs
        state["evidence_ledger"] = ledger.to_dicts()
        resume_skills = (state.get("extracted_json") or {}).get("skills") or []
        state["market_stats"] = compute_market_stats(jobs, resume_skills)
        state["run_usage"] = budget.to_dict()

        base_report = state.get("market_analysis_report") or "## Market Analysis Report"
        enriched = f"{base_report.rstrip()}\n\n## Gap-Fill Findings\n\n" + "\n".join(additions)
        citation_out = await add_citations(enriched, ledger, llm_client=self._citation_llm)
        state["market_analysis_report"] = citation_out["cleaned_markdown"]
        state["citations"] = citation_out["valid_citations"]
        return state
