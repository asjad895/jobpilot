"""Phase 1 unit tests — ToolRegistry, EvidenceLedger, Citations, Redis Streams & LiteLLM."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# ToolRegistry: YC wiring, caching, circuit breaker, privileged param block
# ---------------------------------------------------------------------------

class _FakeCache:
    def __init__(self):
        self.store = {}

    async def get_cache(self, key):
        return self.store.get(key)

    async def set_cache(self, key, value, ttl):
        self.store[key] = value
        return True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tool_registry_wires_yc_and_caches_results():
    from jobpilot.deep_research.harness.tools.registry import build_default_registry

    cache = _FakeCache()
    yc = MagicMock()
    yc.search = AsyncMock(
        return_value=[{"title": "Founding Eng", "job_url": "https://workatastartup.com/jobs/1", "source": "YCombinator"}]
    )
    registry = build_default_registry(
        jobspy_tool=MagicMock(), exa_tool=MagicMock(), yc_tool=yc, cache_client=cache
    )

    r1 = await registry.execute("yc", {"keywords": "python ai", "limit": 3})
    r2 = await registry.execute("yc", {"keywords": "python ai", "limit": 3})

    assert r1.ok is True and r1.cached is False and len(r1.items) == 1
    assert r2.ok is True and r2.cached is True and len(r2.items) == 1
    assert yc.search.call_count == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tool_registry_circuit_breaker_opens_after_failures():
    from jobpilot.deep_research.guardrails import ExaQueryParams
    from jobpilot.deep_research.harness.tools.registry import CircuitBreaker, ToolRegistry, ToolSpec

    failing_handler = AsyncMock(side_effect=RuntimeError("boom"))
    reg = ToolRegistry(cache_client=None)
    reg.register(
        ToolSpec(
            name="flaky",
            description="test",
            params_model=ExaQueryParams,
            handler=failing_handler,
            breaker=CircuitBreaker(failure_threshold=2, cooldown_seconds=60.0),
        )
    )

    res1 = await reg.execute("flaky", {"query": "test"})
    res2 = await reg.execute("flaky", {"query": "test"})
    res3 = await reg.execute("flaky", {"query": "test"})

    assert res1.ok is False and res2.ok is False and res3.ok is False
    assert "Circuit breaker open" in res3.error
    assert failing_handler.call_count == 2


# ---------------------------------------------------------------------------
# EvidenceLedger, URL canonicalization, deterministic stats & citation check
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_canonicalize_url_strips_tracking_params():
    from jobpilot.deep_research.harness.evidence.ledger import canonicalize_url

    u1 = canonicalize_url("https://Example.COM/jobs/123/?utm_source=linkedin&gclid=abc#apply")
    u2 = canonicalize_url("https://example.com/jobs/123")
    assert u1 == u2 == "https://example.com/jobs/123"


@pytest.mark.unit
def test_evidence_ledger_deduplicates_canonical_urls():
    from jobpilot.deep_research.harness.evidence.ledger import EvidenceLedger

    ledger = EvidenceLedger()
    e1 = ledger.add_job({"title": "AI Eng", "company": "Acme", "job_url": "https://acme.com/j/1?utm_source=x"})
    e2 = ledger.add_job({"title": "AI Eng", "company": "Acme", "job_url": "https://acme.com/j/1"})
    e3 = ledger.add_job({"title": "ML Eng", "company": "Beta", "job_url": "https://beta.com/j/2"})

    assert e1.source_id == e2.source_id == "src-001"
    assert e3.source_id == "src-002"
    assert len(ledger.all_items()) == 2


@pytest.mark.unit
def test_compute_market_stats_is_deterministic_and_accurate():
    from jobpilot.deep_research.harness.evidence.ledger import compute_market_stats

    jobs = [
        {"title": "Python AI Engineer", "company": "Acme", "description": "Python FastAPI AWS $150k - $180k", "source": "JobSpy"},
        {"title": "Backend Engineer", "company": "Acme", "description": "Python AWS Kubernetes $160k", "source": "Exa_AI"},
    ]
    stats = compute_market_stats(jobs, candidate_skills=["Python"])
    assert stats["total_jobs"] == 2
    assert stats["top_companies"] == [{"company": "Acme", "count": 2}]
    assert stats["salary_summary"] == {
        "sample_count": 3,
        "min_usd": 150000,
        "median_usd": 160000,
        "max_usd": 180000,
    }
    aws_row = next(s for s in stats["skill_demand"] if s["skill"] == "aws")
    assert aws_row["share_pct"] == 100 and aws_row["in_resume"] is False
    assert any(s["skill"] == "aws" for s in stats["missing_high_demand_skills"])


@pytest.mark.unit
def test_verify_citations_keeps_valid_and_strips_hallucinated():
    from jobpilot.deep_research.harness.evidence.ledger import EvidenceLedger, verify_citations

    ledger = EvidenceLedger.from_jobs(
        [{"title": "Role A", "company": "Acme", "job_url": "https://acme.com/1"}]
    )
    md = "Acme is hiring Python devs [src-001]. FakeCo is hiring [src-999]."
    out = verify_citations(md, ledger)

    assert "[src-001]" in out["cleaned_markdown"]
    assert "[src-999]" not in out["cleaned_markdown"]
    assert out["citation_count"] == 1
    assert out["dropped_citations"] == ["src-999"]


# ---------------------------------------------------------------------------
# Reporter: passes verified stats + source_ids & strips invalid citations
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.asyncio
async def test_reporter_verifies_citations_and_persists_stats():
    from jobpilot.deep_research.nodes.reporter import reporting_node

    fake_llm = MagicMock()
    fake_llm.process_message = AsyncMock(
        return_value="Acme hires Python devs [src-001] [src-999].\n\n## Executive Summary\nGood market."
    )
    state = {
        "candidate_id": "c1",
        "extracted_json": {"skills": ["Python"]},
        "jobs_list": [
            {
                "title": "Senior Python Engineer",
                "company": "Acme",
                "description": "Python FastAPI AWS $150k-$170k",
                "job_url": "https://acme.com/1?utm_medium=social",
                "source": "JobSpy",
            }
        ],
    }

    with (
        patch("jobpilot.deep_research.nodes.reporter.LLMFactory.get_client", return_value=fake_llm),
        patch("jobpilot.deep_research.nodes.reporter.resolve_scoped_user_id", new=AsyncMock(return_value="u-1")),
        patch("jobpilot.intelligence.memory.semantic_manager.retrieve_relevant_memories", new=AsyncMock(return_value=[])),
        patch("jobpilot.core.callbacks.StreamingPubSubCallback"),
        patch("jobpilot.deep_research.nodes.reporter.emit_node_status", new=AsyncMock()),
        patch("jobpilot.storage.identity.save_campaign_market_report"),
    ):
        out = await reporting_node(state, {})

    assert out["status"] == "REPORT_GENERATED"
    assert "[src-001]" in out["market_analysis_report"]
    assert "[src-999]" not in out["market_analysis_report"]
    assert len(out["citations"]) == 1
    assert out["citations"][0]["canonical_url"] == "https://acme.com/1"
    assert out["market_stats"]["total_jobs"] == 1


# ---------------------------------------------------------------------------
# Redis Streams: dual-write + replay after last_event_id
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.asyncio
async def test_event_publisher_dual_writes_and_replays_stream():
    from jobpilot.schema.telemetry import AgentTelemetryPayload, EventType
    from jobpilot.storage.events import EventPublisher, replay_stream_events

    fake_redis = MagicMock()
    fake_redis.publish = AsyncMock(return_value=1)
    fake_redis.xadd = AsyncMock(return_value="100-0")
    fake_redis.expire = AsyncMock(return_value=True)

    payload = AgentTelemetryPayload(
        event_type=EventType.TOOL_CALL,
        node_name="DEEP_RESEARCH_SCRAPER",
        payload={"message": "Searching YC", "data": {"status": "started"}},
    )
    pub = EventPublisher("c1", redis_client=fake_redis)
    stream_id = await pub.publish(payload)

    assert stream_id == "100-0"
    fake_redis.publish.assert_awaited_once()
    fake_redis.xadd.assert_awaited_once()

    fake_redis.xrange = AsyncMock(return_value=[("101-0", {"data": payload.model_dump_json()})])
    replayed = await replay_stream_events("c1", last_event_id="100-0", redis_client=fake_redis)
    assert len(replayed) == 1
    assert replayed[0][0] == "101-0"
    assert replayed[0][1].event_type == EventType.TOOL_CALL
    fake_redis.xrange.assert_awaited_once_with(
        "agent_stream_log:c1", min="(100-0", max="+", count=100
    )


# ---------------------------------------------------------------------------
# StreamingPubSubCallback: suppresses raw JSON tokens when stream_tokens=False
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.asyncio
async def test_callback_suppresses_tokens_when_disabled():
    from jobpilot.core.callbacks import StreamingPubSubCallback

    fake_pub = MagicMock()
    fake_pub.publish = AsyncMock()
    fake_pub.close = AsyncMock()

    with patch("jobpilot.core.callbacks.EventPublisher", return_value=fake_pub):
        cb = StreamingPubSubCallback("c1", "DEEP_RESEARCH_PLANNER", flush_interval=1, stream_tokens=False)
        await cb.on_llm_new_token('{"secret_json": true}')
        await cb.on_llm_end(None)

    emitted_types = [call.args[0].event_type.value for call in fake_pub.publish.call_args_list]
    assert "token_delta" not in emitted_types
    assert emitted_types == ["node_status"]


# ---------------------------------------------------------------------------
# LiteLLMClient: deterministic fallback + token & USD cost tracking
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.asyncio
async def test_litellm_client_tracks_usage_and_falls_back():
    from jobpilot.intelligence.llm_factory import LiteLLMClient

    client = LiteLLMClient(models=["openai/gpt-4.1-mini", "gemini/gemini-2.5-flash-lite"])

    fake_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150),
    )

    fake_litellm = MagicMock()
    fake_litellm.acompletion = AsyncMock(side_effect=[RuntimeError("rate limited"), fake_resp])
    fake_litellm.completion_cost = MagicMock(return_value=0.0025)

    with patch.dict("sys.modules", {"litellm": fake_litellm}):
        result = await client.process_message("sys", "user", response_schema=True)

    assert result == {"ok": True}
    assert client.last_usage["model"] == "gemini/gemini-2.5-flash-lite"
    assert client.last_usage["total_tokens"] == 150
    assert client.last_usage["cost_usd"] == 0.0025
    assert client.total_usage["calls"] == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_llm_factory_defaults_to_litellm_and_passes_provider_keys():
    from types import SimpleNamespace
    from jobpilot.intelligence.llm_factory import LiteLLMClient, LLMFactory, resolve_llm_provider

    fake_settings = SimpleNamespace(
        LLM_PROVIDER="",
        OPENAI_API_KEY="",
        GEMINI_API_KEY="gem-key-from-dotenv",
        OPENAI_MODEL="gpt-4.1-mini",
        LITELLM_MODELS="",
        LANGFUSE_ENABLED=False,
    )
    seen_kwargs = {}
    fake_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )

    async def fake_acompletion(**kwargs):
        seen_kwargs.update(kwargs)
        return fake_resp

    fake_litellm = MagicMock()
    fake_litellm.acompletion = fake_acompletion
    fake_litellm.completion_cost = MagicMock(return_value=0.0)

    with (
        patch("jobpilot.core.config.get_settings", return_value=fake_settings),
        patch.dict("os.environ", {"OPENAI_API_KEY": "", "GEMINI_API_KEY": ""}, clear=False),
        patch.dict("sys.modules", {"litellm": fake_litellm}),
    ):
        assert resolve_llm_provider() == "litellm"
        client = LLMFactory.get_client()
        assert isinstance(client, LiteLLMClient)
        assert client.models == ["gemini/gemini-2.5-flash-lite"]
        out = await client.process_message("sys", "user", response_schema=True)

    assert out == {"ok": True}
    assert seen_kwargs["model"] == "gemini/gemini-2.5-flash-lite"
    assert seen_kwargs["api_key"] == "gem-key-from-dotenv"
