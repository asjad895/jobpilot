"""Parallel Scraper node backed by ToolRegistry, EvidenceLedger, Budget & Cancel.

Features:
  - Uses unified ToolRegistry (`jobspy`, `exa`, `yc`, plus registered MCP/RAG tools)
  - Checks cooperative cancellation flag & hard RunBudgetTracker before each wave
  - Strict schema validation, timeouts, circuit breakers, and query caching
  - Emits structured `TOOL_CALL` / `NODE_STATUS` telemetry events
  - Builds canonicalized `evidence_ledger` entries (`src-001`, ...)
"""
import asyncio
from typing import Any, Dict, List, Optional

import structlog

from jobpilot.core.callbacks import emit_node_status, emit_tool_event
from jobpilot.core.state import CandidateState
from jobpilot.deep_research.guardrails import MAX_QUERIES_PER_WAVE
from jobpilot.deep_research.harness.governance.budget import (
    RunBudgetPolicy,
    RunBudgetTracker,
    is_run_cancelled,
)
from jobpilot.deep_research.harness.evidence.ledger import EvidenceLedger
from jobpilot.deep_research.harness.tools.registry import (
    ToolExecutionResult,
    ToolRegistry,
    build_default_registry,
)
from jobpilot.tools.agentic_search import _ensure_search_job_ids, _merge_jobs

logger = structlog.get_logger(__name__)

MAX_CONCURRENT_SCRAPES = 3


async def execute_query(
    query: dict,
    registry: ToolRegistry,
    semaphore: asyncio.Semaphore,
    *,
    candidate_id: str = "?",
    policy_engine: Any = None,
) -> ToolExecutionResult:
    """Execute one planned query through ToolRegistry under concurrency control."""
    async with semaphore:
        if not isinstance(query, dict):
            logger.warning("invalid_query_entry_skipped", entry_type=type(query).__name__)
            return ToolExecutionResult(tool_name="invalid", ok=False, error="Query must be a dict")

        tool_name = str(query.get("tool") or "")
        raw_params = query.get("parameters") or {}
        spec = registry.get(tool_name)
        label = spec.user_friendly_label if spec else tool_name

        await emit_tool_event(
            candidate_id,
            "DEEP_RESEARCH_SCRAPER",
            f"Searching {label}",
            data={"status": "started", "source_kind": spec.source_kind if spec else "unknown"},
        )

        result = await registry.execute(tool_name, raw_params, policy_engine=policy_engine)

        await emit_tool_event(
            candidate_id,
            "DEEP_RESEARCH_SCRAPER",
            (
                f"Finished {label}: {len(result.items)} results"
                + (" (cached)" if result.cached else "")
                if result.ok
                else f"Search skipped for {label}: {result.error or 'error'}"
            ),
            data={
                "status": "completed" if result.ok else "failed",
                "count": len(result.items),
                "cached": result.cached,
                "latency_ms": result.latency_ms,
            },
        )
        return result


async def parallel_scraper_node(
    state: CandidateState,
    *,
    registry: Optional[ToolRegistry] = None,
    budget_policy: Optional[RunBudgetPolicy] = None,
    cancel_cache: Any = None,
    policy_engine: Any = None,
) -> CandidateState:
    """Execute validated search plan queries in parallel with budget & cancel guards."""
    candidate_id = state.get("candidate_id", "?")
    logger.info("scraper_node_started", candidate_id=candidate_id)

    # 1. Cooperative cancellation guard
    if await is_run_cancelled(candidate_id, cache_client=cancel_cache):
        logger.warning("scraper_cancelled_by_user", candidate_id=candidate_id)
        state["status"] = "RUN_CANCELLED"
        await emit_node_status(
            candidate_id,
            "DEEP_RESEARCH_SCRAPER",
            "Search cancelled by user request",
            status="cancelled",
        )
        return state

    # 2. Hard budget guard (cost / tokens / tool calls / wall time)
    tracker = RunBudgetTracker(policy=budget_policy, initial_state=state.get("run_usage"))
    within_budget, stop_reason = tracker.check_limits()
    if not within_budget:
        logger.warning("scraper_stopped_by_budget", candidate_id=candidate_id, reason=stop_reason)
        state["run_usage"] = tracker.to_dict()
        state["status"] = "BUDGET_EXCEEDED"
        await emit_node_status(
            candidate_id,
            "DEEP_RESEARCH_SCRAPER",
            f"Budget limit reached: {stop_reason}",
            status="budget_exceeded",
            data={"stop_reason": stop_reason},
        )
        return state

    active_registry = registry or build_default_registry()
    run_user_id = str(state.get("user_id") or "")
    if run_user_id and registry is None:
        from jobpilot.deep_research.harness.tools.user_mcp_loader import load_user_mcp_tools
        await load_user_mcp_tools(active_registry, run_user_id)

    search_plan = state.get("search_plan") or {}
    queries = list(search_plan.get("queries") or [])
    cap = min(MAX_QUERIES_PER_WAVE, tracker.remaining_tool_calls())
    if len(queries) > cap:
        logger.warning(
            "scraper_queries_truncated",
            candidate_id=candidate_id,
            original=len(queries),
            cap=cap,
        )
        queries = queries[:cap]

    semaphore = asyncio.Semaphore(MAX_CONCURRENT_SCRAPES)
    tasks = [
        execute_query(
            q,
            active_registry,
            semaphore,
            candidate_id=candidate_id,
            policy_engine=policy_engine,
        )
        for q in queries
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    tracker.record_tool_calls(len(queries))
    state["run_usage"] = tracker.to_dict()

    audit_log = list(state.get("policy_audit") or [])
    new_jobs: List[Dict] = []
    for r in results:
        if isinstance(r, Exception):
            logger.error("scraper_task_failed", error=str(r))
        elif isinstance(r, ToolExecutionResult):
            if r.policy_decisions:
                audit_log.extend(r.policy_decisions)
            if r.ok:
                new_jobs.extend(r.items)
    if audit_log:
        state["policy_audit"] = audit_log[-200:]  # cap checkpoint growth

    accumulated_jobs = list(state.get("jobs_list") or [])
    accumulated_jobs = _ensure_search_job_ids(accumulated_jobs)

    before_count = len(accumulated_jobs)
    accumulated_jobs = _merge_jobs(accumulated_jobs, new_jobs)
    new_unique = len(accumulated_jobs) - before_count

    # Update immutable EvidenceLedger (canonical URL dedup + src-NNN IDs)
    ledger = EvidenceLedger(state.get("evidence_ledger"))
    for job in accumulated_jobs:
        ev = ledger.add_job(job)
        job.setdefault("source_id", ev.source_id)
        job.setdefault("canonical_url", ev.canonical_url)

    state["jobs_list"] = accumulated_jobs
    state["evidence_ledger"] = ledger.to_dicts()

    logger.info(
        "scraper_node_completed",
        candidate_id=candidate_id,
        new_unique_jobs=new_unique,
        total_jobs=len(accumulated_jobs),
        evidence_count=len(ledger.all_items()),
        tool_calls_used=tracker.tool_calls,
    )
    return state
