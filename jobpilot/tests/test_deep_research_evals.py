"""Phase 2 unit tests & Golden Eval Harness (Budget, Cancel, MCP, Hybrid RAG, E2E)."""
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


class _FakeCache:
    def __init__(self):
        self.store = {}

    async def get_cache(self, key):
        return self.store.get(key)

    async def set_cache(self, key, value, ttl):
        self.store[key] = value
        return True


# ---------------------------------------------------------------------------
# Budget & Cooperative Cancellation
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_budget_tracker_enforces_all_hard_caps():
    from jobpilot.deep_research.harness.governance.budget import RunBudgetPolicy, RunBudgetTracker

    policy = RunBudgetPolicy(
        max_cost_usd=0.10,
        max_total_tokens=1000,
        max_tool_calls=5,
        max_wall_time_sec=30.0,
    )

    t = RunBudgetTracker(policy=policy)
    assert t.check_limits() == (True, None)

    t.record_llm_usage(prompt_tokens=600, completion_tokens=500, cost_usd=0.02)
    ok, reason = t.check_limits()
    assert ok is False and "token_budget_exceeded" in reason

    t_cost = RunBudgetTracker(policy=policy)
    t_cost.record_llm_usage(prompt_tokens=10, completion_tokens=10, cost_usd=0.15)
    ok, reason = t_cost.check_limits()
    assert ok is False and "cost_budget_exceeded" in reason

    t_tools = RunBudgetTracker(policy=policy)
    t_tools.record_tool_calls(6)
    ok, reason = t_tools.check_limits()
    assert ok is False and "tool_call_budget_exceeded" in reason

    t_time = RunBudgetTracker(policy=policy, initial_state={"started_at": time.time() - 60.0})
    ok, reason = t_time.check_limits()
    assert ok is False and "wall_time_budget_exceeded" in reason


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scraper_stops_on_cancellation_flag():
    from jobpilot.deep_research.harness.governance.budget import is_run_cancelled, request_run_cancellation
    from jobpilot.deep_research.nodes.scraper import parallel_scraper_node

    cache = _FakeCache()
    assert await is_run_cancelled("c-cancel", cache_client=cache) is False
    await request_run_cancellation("c-cancel", cache_client=cache)
    assert await is_run_cancelled("c-cancel", cache_client=cache) is True

    mock_registry = MagicMock()
    with patch("jobpilot.deep_research.nodes.scraper.emit_node_status", new=AsyncMock()):
        out = await parallel_scraper_node(
            {"candidate_id": "c-cancel", "search_plan": {"queries": [{"tool": "exa", "parameters": {"query": "ai"}}]}},
            registry=mock_registry,
            cancel_cache=cache,
        )

    assert out["status"] == "RUN_CANCELLED"
    mock_registry.execute.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scraper_stops_on_budget_exceeded():
    from jobpilot.deep_research.harness.governance.budget import RunBudgetPolicy
    from jobpilot.deep_research.nodes.scraper import parallel_scraper_node

    mock_registry = MagicMock()
    policy = RunBudgetPolicy(max_cost_usd=0.05)

    with patch("jobpilot.deep_research.nodes.scraper.emit_node_status", new=AsyncMock()):
        out = await parallel_scraper_node(
            {
                "candidate_id": "c-budget",
                "search_plan": {"queries": [{"tool": "exa", "parameters": {"query": "ai"}}]},
                "run_usage": {"cost_usd": 0.12},
            },
            registry=mock_registry,
            budget_policy=policy,
            cancel_cache=_FakeCache(),
        )

    assert out["status"] == "BUDGET_EXCEEDED"
    assert "cost_budget_exceeded" in out["run_usage"]["stop_reason"]
    mock_registry.execute.assert_not_called()


# ---------------------------------------------------------------------------
# MCP Client Adapter: allowlist, tenant scoping, normalization, ToolRegistry
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.asyncio
async def test_mcp_adapter_enforces_allowlist_and_normalizes():
    from jobpilot.deep_research.harness.tools.mcp_adapter import (
        MCPServerConfig,
        MCPToolAdapter,
        register_mcp_tools,
    )
    from jobpilot.deep_research.harness.tools.registry import ToolRegistry

    captured_calls = []

    async def fake_mcp_caller(tool_name: str, args: dict):
        captured_calls.append((tool_name, args))
        return SimpleNamespace(
            content=[
                {
                    "title": "Series A AI Startup",
                    "company": "NeuralOps",
                    "description": "Hiring Python + LangGraph engineers $170k-$200k",
                    "url": "https://neuralops.example/jobs/1?utm_source=mcp",
                }
            ]
        )

    cfg = MCPServerConfig(
        server_name="crunchbase",
        allowed_tools=frozenset({"search_startups"}),
        user_friendly_label="startup funding database",
    )

    # Direct invocation of non-allowlisted tool MUST raise PermissionError
    adapter = MCPToolAdapter(cfg, fake_mcp_caller, tenant_user_id="tenant-u1")
    with pytest.raises(PermissionError):
        await adapter.invoke("delete_account", {"query": "x"})

    # Register into ToolRegistry and execute through full validation + normalization
    registry = ToolRegistry(cache_client=None)
    registered = register_mcp_tools(registry, cfg, fake_mcp_caller, tenant_user_id="tenant-u1")
    assert registered == ["mcp:crunchbase:search_startups"]

    res = await registry.execute(
        "mcp:crunchbase:search_startups",
        {"query": "AI startups", "limit": 5, "proxies": "http://evil", "_tenant_user_id": "attacker"},
    )
    assert res.ok is True
    assert "proxies" in res.blocked_params
    assert len(res.items) == 1
    assert res.items[0]["source"] == "mcp:crunchbase:search_startups"
    assert res.items[0]["company"] == "NeuralOps"
    # Tenant ID must be server-enforced, NEVER overridden by LLM JSON
    assert captured_calls[0][1]["_tenant_user_id"] == "tenant-u1"


# ---------------------------------------------------------------------------
# Hybrid RAG Search Tool: RRF fusion & strict multi-tenant isolation
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.asyncio
async def test_hybrid_rag_enforces_strict_tenant_isolation_and_rrf():
    from jobpilot.deep_research.harness.tools.rag_tool import (
        HybridRAGSearchTool,
        InMemoryHybridRAGStore,
        RAGDocument,
        register_rag_tool,
    )
    from jobpilot.deep_research.harness.tools.registry import ToolRegistry

    store = InMemoryHybridRAGStore(
        [
            RAGDocument(
                doc_id="d1",
                user_id="user-A",
                collection="jobs",
                title="Staff Python AI Engineer",
                company="AlphaAI",
                url="https://alpha.example/1",
                text="Python FastAPI pgvector AWS RAG",
                embedding=[1.0, 0.0],
            ),
            RAGDocument(
                doc_id="d2",
                user_id="user-B",  # DIFFERENT TENANT — must NEVER leak!
                collection="jobs",
                title="Secret Python AI Engineer",
                company="SecretCorp",
                url="https://secret.example/2",
                text="Python FastAPI pgvector AWS RAG confidential",
                embedding=[1.0, 0.0],
            ),
        ]
    )

    async def fake_embed(text: str):
        return [1.0, 0.0]

    rag_tool = HybridRAGSearchTool(store, tenant_user_id="user-A", embedder=fake_embed)
    registry = ToolRegistry(cache_client=None)
    register_rag_tool(registry, rag_tool)

    res = await registry.execute("rag_search", {"query": "Python FastAPI", "collection": "jobs", "limit": 5})
    assert res.ok is True
    assert len(res.items) == 1
    assert res.items[0]["company"] == "AlphaAI"
    assert res.items[0]["source"] == "rag:jobs"
    assert all("SecretCorp" not in str(item) for item in res.items)


# ---------------------------------------------------------------------------
# Golden Eval Harness: multi-tool (native + YC + RAG + MCP) -> Evidence -> Report
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.asyncio
async def test_golden_harness_eval_multi_tool_grounding_and_citations():
    from jobpilot.deep_research.harness.evidence.ledger import (
        EvidenceLedger,
        compute_market_stats,
        verify_citations,
    )
    from jobpilot.deep_research.harness.tools.mcp_adapter import MCPServerConfig, register_mcp_tools
    from jobpilot.deep_research.harness.tools.rag_tool import (
        HybridRAGSearchTool,
        InMemoryHybridRAGStore,
        RAGDocument,
        register_rag_tool,
    )
    from jobpilot.deep_research.harness.tools.registry import build_default_registry
    from jobpilot.deep_research.nodes.scraper import parallel_scraper_node

    jobspy = MagicMock()
    jobspy.search = AsyncMock(
        return_value=[{"title": "Python Engineer", "company": "Acme", "description": "Python AWS $150k", "job_url": "https://acme.example/1?utm_source=li", "source": "JobSpy"}]
    )
    exa = MagicMock()
    exa.search = AsyncMock(
        return_value=[{"title": "LLM Engineer", "company": "Nova", "description": "Python FastAPI pgvector $180k", "job_url": "https://nova.example/2", "source": "Exa_AI"}]
    )
    yc = MagicMock()
    yc.search = AsyncMock(
        return_value=[{"title": "Founding AI Eng", "company": "YCStartup", "description": "Python AWS Kubernetes $170k", "job_url": "https://workatastartup.com/jobs/3", "source": "YCombinator"}]
    )

    registry = build_default_registry(jobspy_tool=jobspy, exa_tool=exa, yc_tool=yc, cache_client=_FakeCache())

    rag_store = InMemoryHybridRAGStore(
        [
            RAGDocument(doc_id="r1", user_id="u-eval", collection="jobs", title="Saved AI Role", company="Acme", url="https://acme.example/1", text="Duplicate canonical URL"),
            RAGDocument(doc_id="r2", user_id="u-other", collection="jobs", title="Leak Test", company="OtherTenant", url="https://leak.example/9", text="Python AWS"),
        ]
    )
    register_rag_tool(registry, HybridRAGSearchTool(rag_store, tenant_user_id="u-eval"))

    async def mcp_caller(name, args):
        return [{"title": "Series A Role", "company": "PulseAI", "description": "Python AWS LangGraph", "url": "https://pulse.example/4"}]

    register_mcp_tools(
        registry,
        MCPServerConfig(server_name="crunchbase", allowed_tools=frozenset({"search_startups"})),
        mcp_caller,
        tenant_user_id="u-eval",
    )

    plan = {
        "queries": [
            {"tool": "jobspy", "parameters": {"search_term": "Python Engineer", "location": "Remote", "country": "usa", "proxies": "http://bad"}},
            {"tool": "exa", "parameters": {"query": "LLM Engineer FastAPI"}},
            {"tool": "yc", "parameters": {"keywords": "Founding AI"}},
            {"tool": "rag_search", "parameters": {"query": "Python AWS"}},
            {"tool": "mcp:crunchbase:search_startups", "parameters": {"query": "Series A AI"}},
        ]
    }

    with (
        patch("jobpilot.deep_research.nodes.scraper.emit_tool_event", new=AsyncMock()),
        patch("jobpilot.deep_research.nodes.scraper.emit_node_status", new=AsyncMock()),
    ):
        state = await parallel_scraper_node(
            {"candidate_id": "eval-1", "search_plan": plan, "jobs_list": []},
            registry=registry,
            cancel_cache=_FakeCache(),
        )

    # Golden assertions:
    # 1. Zero cross-tenant leakage
    assert all(j.get("company") != "OtherTenant" for j in state["jobs_list"])
    # 2. Privileged param stripped from jobspy call
    assert "proxies" not in jobspy.search.call_args.kwargs
    # 3. Canonical URL dedup merged Acme duplicate (4 unique sources, not 5)
    ledger = EvidenceLedger(state["evidence_ledger"])
    assert len(ledger.all_items()) == 4
    # 4. Deterministic stats match ground truth
    stats = compute_market_stats(state["jobs_list"], candidate_skills=["Python"])
    assert stats["total_jobs"] == 4
    assert stats["salary_summary"]["min_usd"] == 150000
    assert stats["salary_summary"]["max_usd"] == 180000
    # 5. Citation verifier keeps 100% valid IDs and drops fabricated ID
    report = "Top roles: [src-001], [src-002], [src-003], [src-004], and fake [src-888]."
    verified = verify_citations(report, ledger)
    assert verified["citation_count"] == 4
    assert verified["dropped_citations"] == ["src-888"]
    assert "[src-888]" not in verified["cleaned_markdown"]
