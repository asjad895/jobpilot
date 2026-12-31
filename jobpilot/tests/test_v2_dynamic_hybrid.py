"""Phase v2.3 unit tests — CitationAgent, DynamicSubAgentStrategy & HybridStrategy."""
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.unit
@pytest.mark.asyncio
async def test_citation_agent_extracts_and_verifies_citations():
    from jobpilot.deep_research.harness.evidence.ledger import EvidenceLedger
    from jobpilot.deep_research.nodes.citation_agent import add_citations

    ledger = EvidenceLedger.from_jobs(
        [{"title": "AI Eng", "company": "Acme", "job_url": "https://acme.example/1", "description": "Python AWS"}]
    )
    fake_llm = MagicMock()
    fake_llm.process_message = AsyncMock(
        return_value=(
            "Reasoning first.\n"
            "<exact_text_with_citation>\n"
            "Acme is hiring Python AWS engineers [src-001]. FakeCo [src-999].\n"
            "</exact_text_with_citation>"
        )
    )

    out = await add_citations("Acme is hiring Python AWS engineers. FakeCo.", ledger, llm_client=fake_llm)
    assert "[src-001]" in out["cleaned_markdown"]
    assert "[src-999]" not in out["cleaned_markdown"]
    assert out["citation_count"] == 1
    assert out["dropped_citations"] == ["src-999"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_factory_registers_static_hybrid_and_dynamic():
    from jobpilot.deep_research.strategies import (
        DynamicSubAgentStrategy,
        HybridStrategy,
        ResearchStrategyFactory,
        StaticGraphStrategy,
    )

    assert set(ResearchStrategyFactory.available()) >= {"static", "hybrid", "dynamic"}
    assert isinstance(ResearchStrategyFactory.create("static"), StaticGraphStrategy)
    assert isinstance(ResearchStrategyFactory.create("hybrid"), HybridStrategy)
    assert isinstance(ResearchStrategyFactory.create("dynamic"), DynamicSubAgentStrategy)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_dynamic_strategy_spawns_parallel_sub_agents_and_cites():
    from jobpilot.deep_research.harness.governance.budget import RunBudgetTracker
    from jobpilot.deep_research.harness.governance.policy import EffectivePolicy
    from jobpilot.deep_research.harness.tools.registry import build_default_registry
    from jobpilot.deep_research.strategies import DynamicSubAgentStrategy

    exa = MagicMock()
    exa.search = AsyncMock(
        return_value=[{"title": "LLM Eng", "company": "Nova", "description": "Python $180k", "job_url": "https://nova.example/1", "source": "Exa_AI"}]
    )
    registry = build_default_registry(
        jobspy_tool=MagicMock(), exa_tool=exa, yc_tool=MagicMock(), cache_client=None
    )

    lead_llm = MagicMock()
    lead_llm.process_message = AsyncMock(
        return_value={
            "action": "delegate",
            "query_type": "breadth_first",
            "tasks": [
                {"task_id": "t-1", "role": "role_finder", "objective": "Find LLM roles", "allowed_tools": ["exa"], "max_tool_calls": 2},
                {"task_id": "t-2", "role": "company_intel", "objective": "Check startup intel", "allowed_tools": ["exa"], "max_tool_calls": 2},
            ],
        }
    )

    sub_llm = MagicMock()
    sub_llm.last_usage = {"cost_usd": 0.001}
    sub_llm.process_message = AsyncMock(
        side_effect=[
            {"action": "search", "calls": [{"tool": "exa", "parameters": {"query": "LLM Engineer"}}]},
            {"action": "search", "calls": [{"tool": "exa", "parameters": {"query": "AI Startup funding"}}]},
            {"action": "complete", "summary": "Found Nova LLM Eng.", "remaining_gaps": []},
            {"action": "complete", "summary": "Nova is hiring actively.", "remaining_gaps": []},
        ]
    )

    cite_llm = MagicMock()
    cite_llm.process_message = AsyncMock(
        return_value="<exact_text_with_citation>Found Nova LLM Eng [src-001].</exact_text_with_citation>"
    )

    strategy = DynamicSubAgentStrategy(
        lead_llm=lead_llm,
        sub_agent_llm=sub_llm,
        citation_llm=cite_llm,
    )
    out = await strategy.execute(
        {"candidate_id": "dyn-1", "extracted_json": {"skills": ["Python"]}},
        registry=registry,
        policy=EffectivePolicy(),
        budget=RunBudgetTracker(),
    )

    assert out["status"] == "REPORT_GENERATED"
    assert len(out["jobs_list"]) == 1
    assert out["jobs_list"][0]["company"] == "Nova"
    assert "[src-001]" in out["market_analysis_report"]
    assert len(out["citations"]) == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_hybrid_strategy_fills_salary_and_role_gaps():
    from jobpilot.deep_research.harness.governance.budget import RunBudgetTracker
    from jobpilot.deep_research.harness.governance.policy import EffectivePolicy
    from jobpilot.deep_research.harness.tools.registry import build_default_registry
    from jobpilot.deep_research.strategies import HybridStrategy

    fake_static = MagicMock()
    fake_static.execute = AsyncMock(
        return_value={
            "candidate_id": "hyb-1",
            "extracted_json": {"skills": ["Python"]},
            "jobs_list": [{"title": "Dev", "company": "Acme", "job_url": "https://acme.example/1", "description": "Python"}],
            "market_analysis_report": "## Market Analysis Report\nInitial findings.",
            "status": "REPORT_GENERATED",
        }
    )

    exa = MagicMock()
    exa.search = AsyncMock(
        return_value=[{"title": "Salary Guide", "company": "Levels", "description": "Median $175k", "job_url": "https://levels.example/ai", "source": "Exa_AI"}]
    )
    registry = build_default_registry(
        jobspy_tool=MagicMock(), exa_tool=exa, yc_tool=MagicMock(), cache_client=None
    )

    sub_llm = MagicMock()
    sub_llm.last_usage = {}
    sub_llm.process_message = AsyncMock(
        return_value={"action": "complete", "summary": "Salary benchmark ~$175k.", "remaining_gaps": []}
    )
    cite_llm = MagicMock()
    cite_llm.process_message = AsyncMock(
        return_value="<exact_text_with_citation>## Gap-Fill Findings\nSalary ~$175k [src-001].</exact_text_with_citation>"
    )

    strategy = HybridStrategy(
        static_strategy=fake_static,
        sub_agent_llm=sub_llm,
        citation_llm=cite_llm,
    )
    out = await strategy.execute(
        {"candidate_id": "hyb-1"},
        registry=registry,
        policy=EffectivePolicy(),
        budget=RunBudgetTracker(),
    )

    fake_static.execute.assert_awaited_once()
    assert "Gap-Fill Findings" in out["market_analysis_report"]
    assert "[src-001]" in out["market_analysis_report"]
