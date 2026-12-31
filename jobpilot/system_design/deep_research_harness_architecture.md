# Deep Research Harness Architecture (P0–P3)

> **Last updated:** 2026-12-23  
> **Implementation:** `jobpilot/deep_research/guardrails.py`, `jobpilot/deep_research/harness/*`, `jobpilot/deep_research/nodes/*`  
> **Tests:** `test_deep_research_p0.py`, `test_deep_research_p1.py`, `test_deep_research_evals.py`, `test_deep_research_prod.py`, `test_policy_engine.py`

---

## 1. Overview

JobPilot's Deep Research agent is wrapped in an **enterprise-grade Agent Harness Layer** separating deterministic security, budgets, policy enforcement, provenance, and observability from LLM reasoning.

```mermaid
flowchart TB
    subgraph Client["Frontend & API"]
        UI["Agent Radar (React)\nReport Streaming + Stop Button"]
        WS["WS /progress?token=&last_event_id=\n(Redis Streams replay + Pub/Sub)"]
        CAN["POST /api/agentic_workflow/{id}/cancel"]
    end

    subgraph Harness["Enterprise Harness Layer (jobpilot/deep_research/harness/)"]
        G1["Guardrails (guardrails.py)\nXML untrusted tags, injection screen,\nPydantic param allowlists, auth user_id"]
        POL["Policy Engine (policy.py)\nPDP: monotonic EffectivePolicy\nPEP-2/3/4 + PolicyDecision audit"]
        BUD["Budget & Cancel (budget.py)\nmax_cost_usd, max_tokens,\nmax_tool_calls, max_wall_time_sec"]
        REG["ToolRegistry (tool_registry.py)\nSchema check, circuit breaker,\ntimeout, short-TTL query cache"]
        LED["EvidenceLedger (evidence.py)\nCanonical URLs, src-NNN IDs,\ndeterministic Python market stats,\ncitation verifier"]
        LLM["LLMFactory (llm_factory.py)\nDeterministic fallback + LiteLLMClient\n+ opt-in Langfuse callbacks"]
    end

    subgraph Backends["Pluggable Tool Backends"]
        NAT["Native: jobspy, exa, yc"]
        MCP["MCPToolAdapter (mcp_adapter.py)\nDefault-deny allowlist + MCP_SERVERS_JSON"]
        RAG["HybridRAGSearchTool (rag_tool.py)\nRRF fusion + NeonPgVectorRAGStore"]
    end

    UI <--> WS
    UI --> CAN --> BUD
    G1 --> POL --> REG
    BUD --> REG
    REG --> NAT & MCP & RAG
    NAT & MCP & RAG --> LED
    LED --> LLM
```

---

## 2. Core Harness Modules

### 2.1 Guardrails & Prompt Boundaries (`deep_research/guardrails.py`)
- **System / Data Separation:** All nodes pass immutable `*_SYSTEM_PROMPT` templates separately from untrusted inputs wrapped in `<untrusted_*>` XML-like delimiters (`sanitize_untrusted_text`, `wrap_untrusted_block`).
- **Injection Screening:** `sanitize_user_feedback()` screens HITL feedback for instruction override, system prompt exfiltration, role hijacks, and privileged-parameter injection before persisting to semantic memory.
- **Privileged Parameter Lockdown:** `proxies`, `ca_cert`, `user_agent`, and `verbose` are strictly excluded from `JobSpyQueryParams`, `JOBSPY_LLM_SAFE_KEYS`, and `ToolRegistry`.
- **Authenticated Tenant Scoping:** `resolve_scoped_user_id()` prioritizes explicit `state["user_id"]` → DB `User.id` UUID → `candidate_id` (never trusting unverified resume email).
- **Loop & Wave Caps:**
  - `MAX_QUERIES_PER_WAVE = 8`, `MAX_CONCURRENT_SCRAPES = 3`.
  - Autonomous evaluator retries (`retry_count <= 3`, including empty-jobs results) bypass HITL `interrupt()` in `planner.py`.
  - `context_engine.py` exits cleanly (`DEPTH_COMPLETE`) when `jobs_list` is empty.

### 2.2 Unified `ToolRegistry` (`harness/tool_registry.py`)
Replaces hardcoded `if/elif` tool branching in `scraper.py` with a single extension point:
- Registers **`jobspy`**, **`exa`**, and **`yc`** (`YCSearchTool`) by default.
- Enforces **PEP-3 pre-call policy**, strict Pydantic schema validation, **per-tool circuit breakers**, hard timeouts, **short-TTL query caching** (`UpstashRedisClient` supporting REST, local TCP Redis, or in-memory fallback), and **PEP-4 post-call/post-cache filtering**.

### 2.3 Evidence Ledger, Deterministic Stats & Citation Verification (`harness/evidence.py`)
- `canonicalize_url()` strips tracking params (`utm_*`, `fbclid`, `gclid`, `ref`, `trk`, fragments, trailing slashes).
- `EvidenceLedger` assigns immutable `src-001` IDs with SHA-256 content hashes and metadata.
- `compute_market_stats()` computes top companies, skill demand percentages, missing skills, and salary min/median/max **deterministically in Python** so the reporter LLM never guesses math.
- `verify_citations()` validates every `[src-NNN]` token in generated Markdown, strips hallucinated IDs, and returns structured `valid_citations` + `dropped_citations`.

### 2.4 Budget & Cooperative Cancellation (`harness/budget.py`)
- `RunBudgetPolicy` enforces `max_cost_usd`, `max_total_tokens`, `max_tool_calls`, and `max_wall_time_sec`.
- Cooperative cancel flag (`dr_cancel:{candidate_id}`) is set via `POST /api/agentic_workflow/{id}/cancel` and checked before each scrape wave (emitting `RUN_CANCELLED` / `BUDGET_EXCEEDED` cleanly).

### 2.5 Configurable Policy Engine — PDP / PEPs (`harness/policy.py`)
Separates **Hard Policy** (deterministic Python enforcement) from **Soft Preferences** (planner/ranking steering):
- **Monotonic Precedence:** `Platform Security` > `Org/Tenant` > `User Hard Policy` > `Campaign Override` > `Soft/Learned Preferences`. Lower layers can only *tighten* budgets, deny-lists, `remote_only`, `excluded_companies`, `min_salary_usd`, `max_depth`, and `citation_mode`.
- **Audit Trail:** Every `ALLOW | MODIFY | DENY | WARN` decision emits a `PolicyDecision` recorded in `CandidateState["policy_audit"]`.
- **HITL Policy Recommendations:** `recommend_policy_updates()` detects repeated swipe/rejection patterns (e.g., 3+ onsite rejections, repeated company rejections, strongly approved tool sources) and proposes explicit rule promotions without silently mutating hard policy.

### 2.6 Extensible Tools: MCP & Hybrid RAG
- **MCP Adapter (`harness/mcp_adapter.py`):** Wraps external MCP servers behind `ToolRegistry` (`source_kind="mcp"`) with default-deny `allowed_tools`, server-enforced `_tenant_user_id`, output normalization, and declarative `MCP_SERVERS_JSON` env loading (`load_mcp_configs_from_env()`).
- **Hybrid RAG (`harness/rag_tool.py`, `harness/pgvector_rag.py`):** Lexical + dense-vector retrieval fused with Reciprocal Rank Fusion (RRF), strictly scoped by parameterized `user_id` + `collection`. Production backend `NeonPgVectorRAGStore` uses Postgres FTS + `pgvector` `<=>` cosine distance (`ensure_rag_table_sql()` DDL helper).

---

## 3. Telemetry, Streaming & Multi-Provider LLM

- **Shared Redis Pool & Streams Replay (`storage/events.py`, `api/routers/progress.py`):** Dual-writes events to Pub/Sub and capped Redis Streams (`agent_stream_log:{id}`, 1h TTL). WebSocket clients reconnect with `?last_event_id=` to replay missed events.
- **Clean UI Signals (`core/callbacks.py`, `frontend/src/pages/AgentRadar.tsx`):** `scraper.py` emits live `TOOL_CALL` events; internal JSON nodes set `stream_tokens=False` so raw JSON never floods chat; only `DEEP_RESEARCH_REPORTER` streams Markdown token deltas.
- **LLM Factory (`intelligence/llm_factory.py`):** Deterministic primary-first fallback (removed random round-robin), native Gemini `response_mime_type="application/json"`, and `LiteLLMClient` (`LLM_PROVIDER=litellm`, `LITELLM_MODELS`, token/USD usage tracking, opt-in `LANGFUSE_ENABLED=true` callbacks).

---

## 4. Environment Configuration Summary

| Env Var | Purpose | Default |
|---|---|---|
| `LLM_PROVIDER` | `litellm` (default), `openai`, or `gemini` | `litellm` |
| `LITELLM_MODELS` | Comma-separated fallback list for `LiteLLMClient` | `""` |
| `LANGFUSE_ENABLED` | Enable opt-in Langfuse callbacks in LiteLLM | `false` |
| `RAG_BACKEND` | `memory` or `pgvector` | `memory` |
| `MCP_SERVERS_JSON` | Declarative JSON list of `MCPServerConfig` entries | `""` |
| `AUTH_REQUIRED` | Require valid HS256 JWT on protected HTTP & WS routes | `false` |
| `JWT_SECRET` | HS256 signing secret (required in production) | `""` |
| `JWT_EXPIRE_MINUTES` | Access JWT lifetime | `1440` |
