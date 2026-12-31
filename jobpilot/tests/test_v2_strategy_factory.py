"""Phase v2.1 unit tests — Strategy protocol, Factory, SubAgent contracts & ModelTierRouter."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import ValidationError


@pytest.mark.unit
def test_strategy_factory_defaults_to_static_and_supports_registration():
    from jobpilot.deep_research.strategies import (
        ResearchStrategy,
        ResearchStrategyFactory,
        StaticGraphStrategy,
    )

    fake_settings = SimpleNamespace(DEEP_RESEARCH_STRATEGY="")
    with patch("jobpilot.core.config.get_settings", return_value=fake_settings):
        strat = ResearchStrategyFactory.create()
    assert isinstance(strat, StaticGraphStrategy)
    assert isinstance(strat, ResearchStrategy)
    assert strat.name == "static"

    with pytest.raises(ValueError, match="Unknown research strategy"):
        ResearchStrategyFactory.create("nonexistent")

    class _DummyStrategy:
        name = "dummy_v2"

        async def execute(self, state, *, registry, policy, budget):
            return state

    ResearchStrategyFactory.register("dummy_v2", _DummyStrategy)
    try:
        assert "dummy_v2" in ResearchStrategyFactory.available()
        assert isinstance(ResearchStrategyFactory.create("dummy_v2"), _DummyStrategy)
    finally:
        ResearchStrategyFactory._registry.pop("dummy_v2", None)


@pytest.mark.unit
def test_sub_agent_task_and_result_contracts():
    from jobpilot.deep_research.strategies import SubAgentResult, SubAgentTask

    task = SubAgentTask(
        task_id="t-1",
        role="company_intel",
        objective="Check funding stage and engineering stack for Acme.",
        allowed_tools=["exa", "rag_search"],
        task_boundaries="Do not search generic job boards.",
        max_tool_calls=5,
        max_wall_time_sec=25.0,
    )
    assert task.model_tier == "researcher"

    with pytest.raises(ValidationError):
        SubAgentTask(task_id="t-bad", role="role_finder", objective="x", max_tool_calls=999)

    res = SubAgentResult(
        task_id="t-1",
        role="company_intel",
        summary="Acme raised Series A and uses FastAPI + pgvector [src-001].",
        source_ids=["src-001"],
        remaining_gaps=["salary band"],
    )
    assert res.source_ids == ["src-001"]


@pytest.mark.unit
def test_model_tier_router_selects_tier_models_and_validates():
    from jobpilot.intelligence.llm_factory import LiteLLMClient, ModelTierRouter

    fake_settings = SimpleNamespace(
        LLM_PROVIDER="litellm",
        LITELLM_FAST_MODELS="gemini/gemini-2.5-flash-lite",
        LITELLM_RESEARCHER_MODELS="gemini/gemini-2.5-flash-lite,gemini/gemini-2.5-flash",
        LITELLM_SYNTHESIS_MODELS="gemini/gemini-2.5-flash,gemini/gemini-2.5-flash-lite",
        LITELLM_MODELS="",
        OPENAI_API_KEY="",
        GEMINI_API_KEY="fake-gem-key",
        OPENAI_MODEL="gpt-4.1-mini",
        LANGFUSE_ENABLED=False,
    )

    with patch("jobpilot.core.config.get_settings", return_value=fake_settings):
        fast = ModelTierRouter.get_client("fast")
        researcher = ModelTierRouter.get_client("researcher")
        synthesis = ModelTierRouter.get_client("synthesis")

        assert isinstance(fast, LiteLLMClient)
        assert fast.models == ["gemini/gemini-2.5-flash-lite"]
        assert researcher.models == ["gemini/gemini-2.5-flash-lite", "gemini/gemini-2.5-flash"]
        assert synthesis.models == ["gemini/gemini-2.5-flash", "gemini/gemini-2.5-flash-lite"]

        with pytest.raises(ValueError, match="Unknown model tier"):
            ModelTierRouter.get_client("invalid_tier")
