"""Phase v2.2 unit tests — SubAgentRunner isolation, tool scope, mini-budget & artifact handoffs."""
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sub_agent_runner_executes_ooda_and_writes_evidence_ledger():
    from jobpilot.deep_research.harness.governance.budget import RunBudgetTracker
    from jobpilot.deep_research.harness.evidence.ledger import EvidenceLedger
    from jobpilot.deep_research.harness.governance.policy import PolicyEngine
    from jobpilot.deep_research.harness.tools.registry import build_default_registry
    from jobpilot.deep_research.strategies import SubAgentRunner, SubAgentTask

    exa = MagicMock()
    exa.search = AsyncMock(
        return_value=[
            {
                "title": "AI Engineer",
                "company": "NeuralCo",
                "description": "Python FastAPI pgvector $170k",
                "job_url": "https://neuralco.example/jobs/1?utm_source=x",
                "source": "Exa_AI",
            }
        ]
    )
    registry = build_default_registry(
        jobspy_tool=MagicMock(), exa_tool=exa, yc_tool=MagicMock(), cache_client=None
    )
    ledger = EvidenceLedger()
    budget = RunBudgetTracker()
    fake_llm = MagicMock()
    fake_llm.last_usage = {"cost_usd": 0.0012}
    fake_llm.process_message = AsyncMock(
        side_effect=[
            {"action": "search", "calls": [{"tool": "exa", "parameters": {"query": "AI Engineer"}}]},
            {"action": "complete", "summary": "Found NeuralCo AI Engineer [src-001].", "remaining_gaps": ["interview prep"]},
        ]
    )

    runner = SubAgentRunner(
        registry=registry,
        policy_engine=PolicyEngine(),
        ledger=ledger,
        parent_budget=budget,
        llm_client=fake_llm,
    )
    task = SubAgentTask(
        task_id="sub-1",
        role="company_intel",
        objective="Find AI engineering roles at startups.",
        allowed_tools=["exa"],
        max_tool_calls=3,
    )

    result = await runner.run(task)
    assert result.task_id == "sub-1"
    assert result.source_ids == ["src-001"]
    assert result.tool_calls_used == 1
    assert result.remaining_gaps == ["interview prep"]
    assert ledger.get("src-001").canonical_url == "https://neuralco.example/jobs/1"
    assert budget.tool_calls == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sub_agent_runner_blocks_disallowed_tool_and_adapts_on_error():
    from jobpilot.deep_research.harness.governance.budget import RunBudgetTracker
    from jobpilot.deep_research.harness.evidence.ledger import EvidenceLedger
    from jobpilot.deep_research.harness.governance.policy import PolicyEngine
    from jobpilot.deep_research.harness.tools.registry import build_default_registry
    from jobpilot.deep_research.strategies import SubAgentRunner, SubAgentTask

    jobspy = MagicMock()
    jobspy.search = AsyncMock(side_effect=AssertionError("Must NOT call disallowed jobspy!"))
    exa = MagicMock()
    exa.search = AsyncMock(side_effect=RuntimeError("403 forbidden"))
    registry = build_default_registry(
        jobspy_tool=jobspy, exa_tool=exa, yc_tool=MagicMock(), cache_client=None
    )

    fake_llm = MagicMock()
    fake_llm.last_usage = {}
    fake_llm.process_message = AsyncMock(
        side_effect=[
            {
                "action": "search",
                "calls": [
                    {"tool": "jobspy", "parameters": {"search_term": "Python"}},
                    {"tool": "exa", "parameters": {"query": "Python"}},
                ],
            },
            {"action": "complete", "summary": "Exa returned 403; no sources found.", "remaining_gaps": ["retry later"]},
        ]
    )

    runner = SubAgentRunner(
        registry=registry,
        policy_engine=PolicyEngine(),
        ledger=EvidenceLedger(),
        parent_budget=RunBudgetTracker(),
        llm_client=fake_llm,
    )
    task = SubAgentTask(
        task_id="sub-2",
        role="salary_benchmarker",
        objective="Check salary bands.",
        allowed_tools=["exa"],  # jobspy NOT allowed
        max_tool_calls=2,
    )

    result = await runner.run(task)
    assert result.error is None
    assert result.tool_calls_used == 1  # only exa ran
    jobspy.search.assert_not_called()
