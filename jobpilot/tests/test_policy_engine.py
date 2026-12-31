"""Phase 3 unit tests — PolicyEngine (PDP/PEPs), monotonic merge, recommendations & audit."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.unit
def test_compile_effective_policy_enforces_monotonic_tightening():
    from jobpilot.deep_research.harness.governance.policy import compile_effective_policy

    effective = compile_effective_policy(
        org_policy={
            "budget": {"max_cost_usd": 0.25, "max_tool_calls": 10},
            "tools": {"allowed_tools": ["jobspy", "exa", "yc"], "denied_tools": ["yc"]},
            "filters": {"remote_only": True, "excluded_companies": ["BlockedOrg"], "min_salary_usd": 120000},
            "agent": {"max_depth": 1, "citation_mode": "strict"},
        },
        user_policy={
            # Attempts to loosen org caps — MUST NOT succeed!
            "budget": {"max_cost_usd": 5.00, "max_tool_calls": 50},
            "tools": {
                "allowed_tools": ["jobspy", "exa", "yc", "mcp:unapproved"],
                "force_params": {"jobspy": {"proxies": "http://evil", "hours_old": 48}},
            },
            "filters": {
                "remote_only": False,
                "excluded_companies": ["SpamCo"],
                "min_salary_usd": 80000,
            },
            "agent": {"max_depth": 4, "citation_mode": "inline"},
        },
    )

    assert effective.budget.max_cost_usd == 0.25
    assert effective.budget.max_tool_calls == 10
    assert "yc" in effective.tools.denied_tools
    assert "mcp:unapproved" not in effective.tools.allowed_tools
    assert "proxies" not in effective.tools.force_params.get("jobspy", {})
    assert effective.tools.force_params["jobspy"]["hours_old"] == 48
    assert effective.filters.remote_only is True
    assert effective.filters.excluded_companies == ["BlockedOrg", "SpamCo"]
    assert effective.filters.min_salary_usd == 120000
    assert effective.agent.max_depth == 1
    assert effective.agent.citation_mode == "strict"


@pytest.mark.unit
def test_pep3_check_and_transform_tool_call():
    from jobpilot.deep_research.harness.governance.policy import PolicyEngine, compile_effective_policy

    policy = compile_effective_policy(
        user_policy={
            "tools": {
                "allowed_tools": ["jobspy", "mcp:*"],
                "denied_tools": ["mcp:danger:*"],
            },
            "filters": {"remote_only": True},
        }
    )
    engine = PolicyEngine(policy)

    # Denied wins over wildcard allow
    ok, _, dec = engine.check_and_transform_tool_call("mcp:danger:wipe", {"query": "x"})
    assert ok is False and dec[0].action == "DENY"

    # Not in allowlist
    ok, _, dec = engine.check_and_transform_tool_call("exa", {"query": "ai"})
    assert ok is False and dec[0].rule_id == "tools.allowed_tools"

    # Allowed wildcard MCP
    ok, params, _ = engine.check_and_transform_tool_call("mcp:github:search", {"query": "py"})
    assert ok is True and params["query"] == "py"

    # Privileged params stripped + is_remote clamped True
    ok, params, dec = engine.check_and_transform_tool_call(
        "jobspy",
        {"search_term": "Python", "is_remote": False, "ca_cert": "/tmp/evil.pem"},
    )
    assert ok is True
    assert "ca_cert" not in params
    assert params["is_remote"] is True
    assert {d.rule_id for d in dec} >= {"security.blocked_params", "filters.remote_only"}


@pytest.mark.unit
def test_pep4_filter_results_drops_violations_and_keeps_ambiguous():
    from jobpilot.deep_research.harness.governance.policy import PolicyEngine, compile_effective_policy

    engine = PolicyEngine(
        compile_effective_policy(
            user_policy={
                "tools": {"blocked_domains": ["spamjobs.example"]},
                "filters": {
                    "remote_only": True,
                    "excluded_companies": ["Acme"],
                    "min_salary_usd": 140000,
                },
            }
        )
    )
    jobs = [
        {"title": "Good Role", "company": "Nova", "location": "Remote", "description": "Python $160k", "job_url": "https://nova.example/1"},
        {"title": "Ambiguous Salary", "company": "Beta", "location": "Remote", "description": "Python role", "job_url": "https://beta.example/2"},
        {"title": "Excluded Co", "company": "Acme", "location": "Remote", "description": "$180k", "job_url": "https://acme.example/3"},
        {"title": "Blocked Domain", "company": "Gamma", "location": "Remote", "description": "$180k", "job_url": "https://spamjobs.example/4"},
        {"title": "Onsite Only", "company": "Delta", "location": "New York On-site", "description": "In-office 5 days $180k", "job_url": "https://delta.example/5"},
        {"title": "Underpaid", "company": "LowPay", "location": "Remote", "description": "Salary $90k - $110k", "job_url": "https://low.example/6"},
    ]

    kept, decisions = engine.filter_results(jobs)
    assert [j["company"] for j in kept] == ["Nova", "Beta"]
    denied_rules = {d.rule_id for d in decisions if d.action == "DENY"}
    assert denied_rules == {
        "filters.excluded_companies",
        "tools.blocked_domains",
        "filters.remote_only",
        "filters.min_salary_usd",
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scraper_and_registry_enforce_policy_and_record_audit():
    from jobpilot.deep_research.harness.governance.policy import PolicyEngine, compile_effective_policy
    from jobpilot.deep_research.harness.tools.registry import build_default_registry
    from jobpilot.deep_research.nodes.scraper import parallel_scraper_node

    jobspy = MagicMock()
    jobspy.search = AsyncMock(
        return_value=[
            {"title": "Good", "company": "GoodCo", "location": "Remote", "description": "Python", "job_url": "https://good.example/1"},
            {"title": "Bad", "company": "BadCo", "location": "Remote", "description": "Python", "job_url": "https://bad.example/2"},
        ]
    )
    registry = build_default_registry(
        jobspy_tool=jobspy, exa_tool=MagicMock(), yc_tool=MagicMock(), cache_client=None
    )
    engine = PolicyEngine(
        compile_effective_policy(
            user_policy={
                "tools": {"denied_tools": ["exa"]},
                "filters": {"remote_only": True, "excluded_companies": ["BadCo"]},
            }
        )
    )

    plan = {
        "queries": [
            {"tool": "jobspy", "parameters": {"search_term": "Python", "location": "Remote", "country": "usa"}},
            {"tool": "exa", "parameters": {"query": "Python"}},
        ]
    }
    with (
        patch("jobpilot.deep_research.nodes.scraper.emit_tool_event", new=AsyncMock()),
        patch("jobpilot.deep_research.nodes.scraper.emit_node_status", new=AsyncMock()),
    ):
        out = await parallel_scraper_node(
            {"candidate_id": "p-1", "search_plan": plan, "jobs_list": []},
            registry=registry,
            policy_engine=engine,
        )

    assert jobspy.search.call_args.kwargs["is_remote"] is True
    assert [j["company"] for j in out["jobs_list"]] == ["GoodCo"]
    assert any(d["rule_id"] == "tools.denied_tools" for d in out["policy_audit"])
    assert any(d["rule_id"] == "filters.excluded_companies" for d in out["policy_audit"])
    assert any(d["rule_id"] == "filters.remote_only" for d in out["policy_audit"])


@pytest.mark.unit
def test_recommend_policy_updates_promotes_repeated_signals():
    from jobpilot.deep_research.harness.governance.policy import (
        compile_effective_policy,
        recommend_policy_updates,
    )

    events = [
        {"action": "reject", "company": "ToxicCorp", "location": "NYC On-site", "source": "jobspy"},
        {"action": "reject", "company": "ToxicCorp", "location": "SF On-site", "source": "jobspy"},
        {"action": "reject", "company": "ToxicCorp", "location": "Austin In-office", "source": "jobspy"},
        {"action": "approve", "company": "YC1", "location": "Remote", "source": "yc"},
        {"action": "approve", "company": "YC2", "location": "Remote", "source": "yc"},
        {"action": "approve", "company": "YC3", "location": "Remote", "source": "yc"},
    ]

    recs = recommend_policy_updates(events, compile_effective_policy())
    rec_ids = {r.rec_id for r in recs}
    assert "rec:remote_only" in rec_ids
    assert "rec:exclude_company:toxiccorp" in rec_ids
    assert "rec:boost_tool:yc" in rec_ids

    # Already-active rules must NOT be recommended again
    already_set = compile_effective_policy(
        user_policy={
            "filters": {"remote_only": True, "excluded_companies": ["ToxicCorp"]},
            "tools": {"priority_weights": {"yc": 1.5}},
        }
    )
    assert recommend_policy_updates(events, already_set) == []


@pytest.mark.unit
def test_policy_api_get_put_and_recommendations():
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from jobpilot.api.main import app

    fake_store = {}

    class FakeCache:
        async def get_cache(self, key):
            return fake_store.get(key)

        async def set_cache(self, key, value, ttl=0):
            fake_store[key] = value
            return True

    fake_settings = SimpleNamespace(
        API_TOKEN="", JWT_SECRET="test-secret", JWT_EXPIRE_MINUTES=60, AUTH_REQUIRED=False
    )
    client = TestClient(app)

    with (
        patch("jobpilot.api.auth.get_settings", return_value=fake_settings),
        patch("jobpilot.api.routers.settings._resolve_policy_scope", new=AsyncMock(return_value="u-policy-1")),
        patch("jobpilot.api.routers.settings.UpstashRedisClient", return_value=FakeCache()),
    ):
        r_put = client.put(
            "/api/user/policy",
            json={
                "candidate_id": "cand-1",
                "filters": {"remote_only": True, "excluded_companies": ["BadCo"]},
                "tools": {"denied_tools": ["exa"]},
                "budget": {"max_cost_usd": 0.2},
            },
        )
        assert r_put.status_code == 200
        saved = r_put.json()["policy"]
        assert saved["filters"]["remote_only"] is True
        assert saved["tools"]["denied_tools"] == ["exa"]
        assert saved["budget"]["max_cost_usd"] == 0.2

        r_get = client.get("/api/user/policy?candidate_id=cand-1")
        assert r_get.status_code == 200
        assert r_get.json()["policy"]["filters"]["excluded_companies"] == ["BadCo"]

        r_recs = client.get("/api/user/policy/recommendations")
        assert r_recs.status_code == 200
        assert isinstance(r_recs.json()["recommendations"], list)
