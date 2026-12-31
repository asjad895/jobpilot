# Deep Research v2 — Strategy & Factory Architecture Plan

> **Status:** Planned (Design Spec)  
> **Created:** 2026-12-23  
> **Builds on:** [deep_research_harness_architecture.md](./deep_research_harness_architecture.md) (P0–P3 harness already implemented & verified)  
> **Prompts Folder:** [prompts/](./prompts/) (plus runtime prompts in `jobpilot/deep_research/prompts.py` & `jobpilot/intelligence/prompt_templates/`)  
> **External Resources:** [resources.md](./resources.md)

---

## 1. Goal

Upgrade JobPilot from a single fixed pipeline (**v1**) to a **pluggable, Google / Perplexity-style Deep Research engine (v2)** using the **Strategy** and **Factory** design patterns — so you can switch between execution engines and LLM model tiers with a single config/policy flag **without touching graph, API, UI, or harness code**.

### Non-Goals
- Do **not** rewrite the P0–P3 harness (`guardrails.py`, `ToolRegistry`, `PolicyEngine`, `RunBudgetTracker`, `EvidenceLedger`, `MCPToolAdapter`, `HybridRAGSearchTool`, `LiteLLMClient`). Every v2 strategy sits **on top of** the exact same harness.
- Do **not** break existing v1 campaigns or API contracts (`/api/agentic_workflow/*`, WebSocket telemetry, `SourcedJobs`).

---

## 2. Design Patterns: Strategy + Factory

### 2.1 Execution Strategy Pattern (`ResearchStrategy`)
All research modes implement a single async interface:

```python
from typing import Protocol, Any, Dict
from jobpilot.core.state import CandidateState
from jobpilot.deep_research.harness.policy import EffectivePolicy
from jobpilot.deep_research.harness.budget import RunBudgetTracker
from jobpilot.deep_research.harness.tool_registry import ToolRegistry

class ResearchStrategy(Protocol):
    name: str  # "static" | "dynamic" | "hybrid"

    async def execute(
        self,
        state: CandidateState,
        *,
        registry: ToolRegistry,
        policy: EffectivePolicy,
        budget: RunBudgetTracker,
    ) -> CandidateState: ...
```

| Strategy | Behavior | Best For | Relative Cost |
|---|---|---|---|
| **`StaticGraphStrategy` (v1 default)** | Fixed `planner → scraper → evaluator → context_engine → reporter` | Predictable daily hunts, lowest cost | `$` |
| **`DynamicSubAgentStrategy` (v2)** | Lead Orchestrator spawns isolated, tool-scoped sub-agents in parallel + gap-driven follow-up | Deep market research, company/salary intel | `$$$` |
| **`HybridStrategy` (v2 recommended)** | Runs fast v1 breadth pass first, then spawns **targeted sub-agents only for detected evidence gaps** (e.g., missing salary bands or thin company intel) | Best quality-to-cost ratio | `$$` |

### 2.2 Strategy Factory (`ResearchStrategyFactory`)
```python
class ResearchStrategyFactory:
    _registry: Dict[str, type[ResearchStrategy]] = {
        "static": StaticGraphStrategy,
        "dynamic": DynamicSubAgentStrategy,
        "hybrid": HybridStrategy,
    }

    @classmethod
    def create(cls, mode: str | None = None, *, policy: EffectivePolicy | None = None) -> ResearchStrategy:
        selected = (
            mode
            or (policy.agent.research_strategy if policy else None)
            or get_settings().DEEP_RESEARCH_STRATEGY
            or "static"
        ).lower()
        strategy_cls = cls._registry.get(selected)
        if not strategy_cls:
            raise ValueError(f"Unknown research strategy: {selected}. Use: {list(cls._registry)}")
        return strategy_cls()
```

### 2.3 Model-Tier Strategy / Factory (`ModelTierRouter`)
Decouples **which LLM model** each role uses via `LiteLLMClient`:

| Tier | Role | Env Override | Default Fallback |
|---|---|---|---|
| **`fast`** | Lead planner, evaluator, gap detector, JSON extraction | `LITELLM_FAST_MODELS` | `gemini/gemini-2.5-flash-lite` |
| **`researcher`** | Sub-agent tool loops & snippet compression | `LITELLM_RESEARCHER_MODELS` | `gemini/gemini-2.5-flash-lite,gemini/gemini-2.5-flash` |
| **`synthesis`** | Final cited Market Analysis Report & outreach | `LITELLM_SYNTHESIS_MODELS` | `gemini/gemini-2.5-flash,gemini/gemini-2.5-flash-lite` |

Switching providers (OpenAI / Gemini / Anthropic / Groq / Ollama) requires **zero code changes** — only env vars.

---

## 3. Architecture Diagram

```mermaid
classDiagram
    class ResearchStrategyFactory {
        +create(mode, policy) ResearchStrategy
    }
    class ResearchStrategy {
        <<Protocol>>
        +name: str
        +execute(state, registry, policy, budget) CandidateState
    }
    class StaticGraphStrategy {
        +execute(...)
    }
    class DynamicSubAgentStrategy {
        +execute(...)
    }
    class HybridStrategy {
        +execute(...)
    }
    class SubAgentSpec {
        +role: str
        +allowed_tools: list~str~
        +max_tool_calls: int
        +max_wall_time_sec: float
        +model_tier: str
    }
    class ModelTierRouter {
        +get_client(tier) BaseLLMClient
    }

    ResearchStrategyFactory --> ResearchStrategy : creates
    ResearchStrategy <|.. StaticGraphStrategy
    ResearchStrategy <|.. DynamicSubAgentStrategy
    ResearchStrategy <|.. HybridStrategy
    DynamicSubAgentStrategy --> SubAgentSpec : spawns parallel
    HybridStrategy --> StaticGraphStrategy : phase 1 breadth
    HybridStrategy --> SubAgentSpec : phase 2 gap-fill
    ResearchStrategy --> ModelTierRouter : selects LLM tier
```

---

## 4. Dynamic Sub-Agent Contract (v2)

Every sub-agent runs inside an **isolated mini-context** so raw scraped pages never bloat the Lead Orchestrator's prompt:

```python
class SubAgentTask(BaseModel):
    task_id: str
    role: Literal["role_finder", "company_intel", "salary_benchmarker", "interview_prep"]
    question: str
    allowed_tools: list[str]         # subset of PolicyEngine-approved tools
    max_tool_calls: int = 4          # carved from RunBudgetTracker
    max_wall_time_sec: float = 30.0
    model_tier: Literal["fast", "researcher"] = "researcher"

class SubAgentResult(BaseModel):
    task_id: str
    role: str
    summary: str                     # compressed finding (< 300 tokens)
    source_ids: list[str]            # immutable src-NNN IDs in EvidenceLedger
    discovered_jobs: list[dict] = [] # optional normalized listings
    remaining_gaps: list[str] = []   # signals for Lead Orchestrator
    tool_calls_used: int = 0
    cost_usd: float = 0.0
```

### Specialized Sub-Agents
| Role | Tool Subset | Returns |
|---|---|---|
| **`role_finder`** | `jobspy`, `exa`, `yc`, `rag_search` | Deduplicated job listings + `src-NNN` IDs |
| **`company_intel`** | `exa`, `mcp:crunchbase:*`, `rag_search` | Hiring signals, funding stage, tech stack notes |
| **`salary_benchmarker`** | `exa`, `rag_search` | Verified salary range snippets for target role + location |
| **`interview_prep`** | `exa`, `rag_search` | Common interview topics & study links grounded in `src-NNN` |

### Reflective Gap-Driven Loop (Termination Rules)
The Lead Orchestrator stops spawning sub-agents as soon as **any** of these is true:
1. All required report sections have grounded `src-NNN` evidence (`remaining_gaps == []`).
2. `max_orchestrator_rounds` reached (default `2`).
3. `RunBudgetTracker.check_limits()` returns `False` (cost, token, tool-call, or wall-time cap).
4. `is_run_cancelled(candidate_id)` is `True`.

---

## 5. Production Principles (from Anthropic Multi-Agent Research Guide)

Every phase of v2 explicitly incorporates these battle-tested lessons for **reliability, cost efficiency, and prompt quality**:

| Principle | What We Build in JobPilot v2 |
|---|---|
| **Scale effort to complexity** | Multi-agent burns ~15× chat tokens; Lead prompt encodes explicit budgets (simple hunt → 1 agent / 3–5 calls; normal → 2–3 sub-agents; deep market study → 3–5 sub-agents). |
| **Teach the orchestrator to delegate** | Every `SubAgentTask` MUST include: objective, output schema, allowed tool subset, and strict task boundaries (prevents duplicate scraping). |
| **Start wide, then narrow down** | Prompt heuristic: short broad queries first → evaluate results → progressively narrow focus (interleaved thinking). |
| **2-level parallelism** | Lead runs sub-agents in parallel (`asyncio.gather`); each sub-agent executes parallel tool calls inside `ToolRegistry`. |
| **Artifact handoffs (no "game of telephone")** | Sub-agents write raw listings & evidence straight to `EvidenceLedger` / Postgres / Redis and return only lightweight `source_ids` + compressed `< 300 token` summaries to Lead. |
| **Dedicated `CitationAgent` pass** | Separate report synthesis from claim-level citation attribution, then run deterministic `verify_citations()` to strip any invalid `[src-NNN]`. |
| **Tool ergonomics** | Distinct, unambiguous tool/MCP descriptions; optional tool-testing pass to catch and rewrite confusing MCP descriptions before prod rollout. |
| **End-state evals (start with 20 queries)** | Single LLM-as-judge prompt scoring `0.0–1.0` + pass/fail on **factual accuracy, citation accuracy, completeness, source quality, and tool efficiency** — judging final state, not rigid step order. |
| **Graceful failure & resumability** | Pass tool error summaries back to the sub-agent so it can adapt (e.g., Naukri 406 / Glassdoor 403 → pivot to LinkedIn/Exa) without restarting the entire run. |

---

## 6. Phase-Wise v2 Implementation Plan

| Phase | Goal | Key Deliverables | Files | Exit Criteria / Verification |
|---|---|---|---|---|
| **v2.1 — Strategy, Factory & Model Tiers** | Decouple execution engine and LLM roles | `ResearchStrategy` protocol, `StaticGraphStrategy` (wraps v1), `ResearchStrategyFactory`, `ModelTierRouter` (`fast` / `researcher` / `synthesis`), `DEEP_RESEARCH_STRATEGY` config flag | `deep_research/strategies/{__init__,base,static,factory}.py`, `intelligence/llm_factory.py`, `core/config.py` | All 121 existing unit tests pass + factory & tier-routing tests |
| **v2.2 — Guided Sub-Agent Runner & Artifact Handoffs** | Build safe, cost-bounded sub-agents | `SubAgentRunner` with isolated context, mandatory delegation fields (objective/format/tools/boundaries), mini-budget carving from `RunBudgetTracker`, graceful tool-error feedback, direct write to `EvidenceLedger` (lightweight refs returned to Lead) | `deep_research/strategies/sub_agent.py`, `deep_research/prompts.py`, `tests/test_v2_sub_agents.py` | Unit tests verify isolation, mini-budget caps, artifact handoff, and `PolicyEngine` enforcement |
| **v2.3 — Dynamic & Hybrid Strategies + `CitationAgent`** | Google/Perplexity-style orchestration + dedicated citation pass | `DynamicSubAgentStrategy` (Lead decomposes → 2–5 parallel sub-agents → gap check → loop), `HybridStrategy` (v1 breadth → gap-fill sub-agents), effort-scaling prompt rules ("start wide, narrow down"), dedicated `CitationAgent` before deterministic `verify_citations()` | `deep_research/strategies/{dynamic,hybrid}.py`, `deep_research/nodes/citation_agent.py` | End-to-end mocked tests for gap-driven termination, budget stop, cancellation, and citation accuracy |
| **v2.4 — Evals & Observability (20-Query Golden Suite)** | Measure quality, cost & tool efficiency | 20 real resume/query eval set, single-prompt LLM-as-judge (`0.0–1.0` + pass/fail across 5 criteria), end-state checks (no duplicate work, cost per run, source quality), plus optional MCP tool-description tester | `tests/test_v2_evals.py`, `scripts/run_v2_evals.py` | Baseline comparison table: `static` vs `hybrid` vs `dynamic` (cost, latency, citation accuracy, judge score) |
| **v2.5 — UI Controls & Rainbow Rollout** | Safe user-facing rollout | Strategy selector (`Standard / Hybrid / Deep`) in `Settings.tsx`, live sub-agent status cards in `AgentRadar.tsx`, checkpoint-safe feature-flag rollout (`DEEP_RESEARCH_STRATEGY=static` rollback) | `frontend/src/pages/{Settings,AgentRadar}.tsx`, `api/routers/settings.py` | `tsc -b && vite build` clean + manual end-to-end review |
| **v2.6 — Multimodal Input Tools (`url_fetch`, `file_search`, `screenshot_ingest`)** | Let users drop any URL, file, or job screenshot | SSRF-safe `url_fetch` tool, `file_search` over user docs via `HybridRAGSearchTool` (`pgvector`), `screenshot_ingest` via vision `LiteLLMClient`, unified Input Router in Agent Radar (`Ctrl+V` / drag-drop) | `deep_research/harness/{url_fetch_tool,file_search_tool,vision_ingest}.py`, `api/routers/upload.py`, `frontend/src/pages/AgentRadar.tsx` | SSRF, MIME/size, tenant-isolation & extraction unit tests |

---

## 7. Multimodal Input Tools Spec (v2.6)

All three plug directly into `ToolRegistry`, `PolicyEngine`, and `EvidenceLedger`:

| Tool | Input | Backend | Security Guardrails |
|---|---|---|---|
| **`url_fetch`** | Any job/company/blog URL | Async `httpx` → clean Markdown | SSRF block (RFC1918, `127.0.0.1`, `169.254.169.254`), `http/https` only, `10s` timeout, `2 MB` max body, `12k` char cap, `blocked_domains` |
| **`file_search`** | User PDFs / DOCX / TXT / MD | `PyMuPDF` → chunk → `HybridRAGSearchTool` (`pgvector`, `collection="files"`) | Hard `user_id` scoping, extension allowlist, `10 MB` max file |
| **`screenshot_ingest`** | Job post screenshot (`PNG`/`JPEG`/`WEBP`) | Vision `LiteLLMClient` → structured `{title, company, location, salary_range, description, skills, job_url?, contact_email?}` | Magic-byte MIME check, `5 MB` max image, `<untrusted_screenshot>` prompt boundary |

```text
[URL] | [Screenshot] | [PDF/Notes] | [Free Text]
                  │
                  ▼
      Unified Input Router ──► EvidenceLedger (src-NNN) + PolicyEngine
```

---

## 8. Feature Flag & Rollout

```env
# Default safe mode (v1 — instant rollback)
DEEP_RESEARCH_STRATEGY=static     # static | hybrid | dynamic

# Optional per-tier LiteLLM model routing
LITELLM_FAST_MODELS=gemini/gemini-2.5-flash-lite
LITELLM_RESEARCHER_MODELS=gemini/gemini-2.5-flash-lite,gemini/gemini-2.5-flash
LITELLM_SYNTHESIS_MODELS=gemini/gemini-2.5-flash,gemini/gemini-2.5-flash-lite
```

Switching back to `static` instantly rolls back with **zero code or DB changes**.
