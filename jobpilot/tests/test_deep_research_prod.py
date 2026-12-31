"""Production follow-up tests: Cancel API, pgvector RAG scoping, MCP env loader, LiteLLM Langfuse."""
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------------
# Cancel API endpoint
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_cancel_workflow_endpoint_sets_flag_and_emits_event():
    from types import SimpleNamespace
    from jobpilot.api.main import app

    fake_settings = SimpleNamespace(API_TOKEN="", JWT_SECRET="test-secret", JWT_EXPIRE_MINUTES=60, AUTH_REQUIRED=False)
    client = TestClient(app)
    with (
        patch("jobpilot.api.auth.get_settings", return_value=fake_settings),
        patch(
            "jobpilot.deep_research.harness.governance.budget.request_run_cancellation",
            new=AsyncMock(return_value=True),
        ) as mock_cancel,
        patch(
            "jobpilot.core.callbacks.emit_node_status",
            new=AsyncMock(),
        ) as mock_emit,
    ):
        resp = client.post("/api/agentic_workflow/cand-xyz/cancel")

    assert resp.status_code == 200
    assert resp.json() == {
        "status": "cancel_requested",
        "candidate_id": "cand-xyz",
        "cancelled": True,
    }
    mock_cancel.assert_awaited_once_with("cand-xyz")
    mock_emit.assert_awaited_once()


# ---------------------------------------------------------------------------
# Neon pgvector RAG store: parameterized tenant-scoped SQL
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_ensure_rag_table_sql_validates_dimension():
    from jobpilot.deep_research.harness.backends.pgvector_rag import ensure_rag_table_sql

    sql = ensure_rag_table_sql(1536)
    assert "CREATE EXTENSION IF NOT EXISTS vector" in sql
    assert "vector(1536)" in sql
    assert "idx_rag_docs_user_collection" in sql

    with pytest.raises(ValueError):
        ensure_rag_table_sql(2)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pgvector_rag_store_scopes_sql_by_tenant_user_id():
    from jobpilot.deep_research.harness.backends.pgvector_rag import NeonPgVectorRAGStore

    captured = []

    class FakeSession:
        def exec(self, sql, params=None):
            captured.append((str(sql), params))
            res = MagicMock()
            res.all.return_value = [
                {
                    "doc_id": "d1",
                    "user_id": "tenant-1",
                    "collection": "jobs",
                    "title": "Python AI",
                    "company": "Acme",
                    "location": "Remote",
                    "url": "https://acme.example/1",
                    "body_text": "FastAPI pgvector",
                    "salary_range": "$160k",
                }
            ]
            return res

    @contextmanager
    def fake_session_factory():
        yield FakeSession()

    store = NeonPgVectorRAGStore(session_factory=fake_session_factory)
    lex = await store.lexical_search("tenant-1", "python", "jobs", 5)
    vec = await store.vector_search("tenant-1", [0.1, 0.2], "jobs", 5)

    assert len(lex) == 1 and lex[0].user_id == "tenant-1"
    assert len(vec) == 1 and vec[0].doc_id == "d1"

    # Both lexical and vector SQL must bind :user_id and :collection parameters
    for sql_text, params in captured:
        assert "user_id = :user_id" in sql_text
        assert "collection = :collection" in sql_text
        assert params["user_id"] == "tenant-1"
        assert params["collection"] == "jobs"


# ---------------------------------------------------------------------------
# MCP declarative env loader
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_load_mcp_configs_from_env_valid_and_invalid():
    from jobpilot.deep_research.harness.tools.mcp_adapter import load_mcp_configs_from_env

    assert load_mcp_configs_from_env("") == []
    assert load_mcp_configs_from_env("{not-json") == []
    assert load_mcp_configs_from_env('{"not": "a list"}') == []

    cfgs = load_mcp_configs_from_env(
        '[{"server_name": "github", "allowed_tools": ["search_repos"], "user_friendly_label": "GitHub"}, {"bad": true}]'
    )
    assert len(cfgs) == 1
    assert cfgs[0].server_name == "github"
    assert cfgs[0].allowed_tools == frozenset({"search_repos"})


# ---------------------------------------------------------------------------
# LiteLLM observability callback hook & LITELLM_MODELS override
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_configure_litellm_observability_registers_langfuse_once():
    from jobpilot.intelligence.llm_factory import configure_litellm_observability

    fake_litellm = MagicMock()
    fake_litellm.success_callback = []
    fake_litellm.failure_callback = []

    with patch.dict("sys.modules", {"litellm": fake_litellm}):
        configure_litellm_observability(langfuse_enabled=False)
        assert fake_litellm.success_callback == []

        configure_litellm_observability(langfuse_enabled=True)
        configure_litellm_observability(langfuse_enabled=True)
        assert fake_litellm.success_callback == ["langfuse"]
        assert fake_litellm.failure_callback == ["langfuse"]


# ---------------------------------------------------------------------------
# Local TCP Redis cache mode (non-Upstash redis:// DSN)
# ---------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.asyncio
async def test_upstash_redis_client_supports_local_tcp_redis():
    from jobpilot.storage.cache_upstash import UpstashRedisClient

    fake_tcp = MagicMock()
    fake_tcp.set = AsyncMock(return_value=True)
    fake_tcp.get = AsyncMock(return_value="cached-val")
    fake_tcp.delete = AsyncMock(return_value=1)

    client = UpstashRedisClient.__new__(UpstashRedisClient)
    client._use_rest = False
    client._use_tcp = True
    client._tcp_url = "redis://localhost:6379"
    client._tcp_client = fake_tcp
    client._cache = {}

    assert await client.set_cache("dr_cancel:c1", "1", ttl=60) is True
    assert await client.get_cache("dr_cancel:c1") == "cached-val"
    assert await client.delete_cache("dr_cancel:c1") is True

    fake_tcp.set.assert_awaited_once_with("dr_cancel:c1", "1", ex=60)
    fake_tcp.get.assert_awaited_once_with("dr_cancel:c1")
    fake_tcp.delete.assert_awaited_once_with("dr_cancel:c1")
