<div align="center">

# JobPilot

**Agentic career search, deep-research harness, and human-in-the-loop outreach platform.**

Ingests candidate resumes, plans and executes parallel multi-source job discovery across job boards and semantic search, enforces deterministic guardrails, budgets, and policy governance, verifies every report citation, streams live WebSocket telemetry, and drafts tailored outreach with human approval.

[![FastAPI](https://img.shields.io/badge/Backend-FastAPI_%2B_LangGraph-0f766e?style=flat-square)](#quickstart)
[![Frontend](https://img.shields.io/badge/Frontend-React_19_%2B_Vite-0b3eb5?style=flat-square)](#quickstart)
[![Storage](https://img.shields.io/badge/Data-PostgreSQL_%2B_pgvector_%2B_Redis-334155?style=flat-square)](#architecture)
[![License: MIT](https://img.shields.io/badge/License-MIT-15803d?style=flat-square)](LICENSE)

</div>

---

## Architecture

JobPilot separates **deterministic security, policy governance, budgets, provenance, and observability** (the Enterprise Harness) from LLM reasoning and asynchronous worker execution.

![JobPilot — Event-Driven Architecture](jobpilot/assets/job_pilot_arch_event_driven.png)

> Open the editable architecture blueprint in Excalidraw: **[`jobpilot/assets/jobpilot_architecture.excalidraw`](jobpilot/assets/jobpilot_architecture.excalidraw)**

```mermaid
graph TD
    UI["Frontend (React 19 + Vite)<br/>Agent Radar, Swipe UI, Outreach Hub"]
    API["FastAPI Command Bus (api/main.py)<br/>scrypt + HS256 JWT, slowapi, CORS, WS"]
    RED["Redis (Upstash / Local TCP)<br/>arq Queue, Streams Replay, Pub/Sub, Cache"]
    WRK["arq Worker (worker/main.py)<br/>LangGraph Runner and Outreach Jobs"]
    HAR["Enterprise Harness & LangGraph<br/>Guardrails, Policy Engine, Budget, ToolRegistry, EvidenceLedger"]
    TOOLS["Tool Backends<br/>JobSpy, Exa, YC, MCPToolAdapter, HybridRAG"]
    DB["PostgreSQL + pgvector<br/>AsyncPostgresSaver, SQLModel, RAG Vectors"]

    UI <-->|REST and WS| API
    API -->|enqueue_job| RED
    RED --> WRK
    WRK --> HAR
    HAR --> TOOLS
    HAR --> DB
    API --> DB
```

---

## Core Capabilities

| Area | What it does |
| :--- | :--- |
| **Multi-Source Deep Research** | LangGraph `StateGraph` (`jobpilot/core/graph.py`) orchestrates resume extraction, tool-aware planning, parallel scraping (`JobSpy`, `Exa`, `YC`), fact-checking evaluation, context-engineering depth pivots, and cited GFM reporting. |
| **Enterprise Agent Harness** | Wraps research nodes with `<untrusted_*>` XML prompt boundaries & injection screening (`guardrails.py`), monotonic PDP/PEP policy enforcement (`policy.py`), cost/token/wall-time caps & cooperative cancellation (`budget.py`), and `ToolRegistry` circuit breakers & short-TTL query caching. |
| **Evidence & Citation Gate** | Canonicalizes URLs, tracks `src-NNN` SHA-256 hashes in `EvidenceLedger`, computes market statistics deterministically in Python (`compute_market_stats()`), and strips hallucinated citations via `verify_citations()`. |
| **Pluggable MCP & Hybrid RAG** | `MCPToolAdapter` enforces default-deny tool allowlists and tenant scoping; `HybridRAGSearchTool` fuses lexical FTS and `pgvector` cosine similarity via Reciprocal Rank Fusion (RRF). |
| **Async Worker & Live Telemetry** | `arq` worker (`jobpilot/worker/main.py`) executes long-running LangGraph runs outside FastAPI, dual-writing `TOOL_CALL`, `NODE_STATUS`, and `TOKEN_DELTA` events to Redis Pub/Sub and capped Redis Streams (`?last_event_id=` replay). |
| **HITL Review & Outreach** | Interactive Search Plan approval, Tinder-style **Sourced Jobs** swipe UI, and **Outreach Hub** email drafting with human feedback loops and tone templates. |
| **Auth & Upload Security** | Salted `scrypt` password hashes + HS256 JWTs (`AUTH_REQUIRED`), `slowapi` rate limiting, UUID path validation, and PDF magic-byte verification. |

---

## Quickstart

### Prerequisites

- **Python 3.11+**
- **Node.js 20+** and `npm`
- **PostgreSQL 16 with `pgvector`** (e.g., Neon or local `pgvector/pgvector:pg16`)
- **Redis** (e.g., Upstash or local `redis:7`)

### 1. Configure Environment Variables

```bash
git clone https://github.com/asjad895/jobpilot.git
cd jobpilot

cp jobpilot/.env.example jobpilot/.env
cp frontend/.env.example frontend/.env.local
```

Edit `jobpilot/.env` and set at minimum:
- `NEON_DATABASE_URL` — PostgreSQL connection string
- `UPSTASH_REDIS_URL` — Redis DSN (e.g., `redis://localhost:6379`)
- `LLM_PROVIDER` (`litellm` default) and `LITELLM_MODELS` + your provider key (`GEMINI_API_KEY` or `OPENAI_API_KEY`)
- `EXA_API_KEY` — for semantic job & company search

Leave `VITE_API_BASE_URL` empty in `frontend/.env.local` for local dev — Vite proxies `/api` and `/ws` to `http://localhost:8000`.

### 2. Backend (FastAPI + arq Worker)

```bash
python -m venv env
# Windows PowerShell: .\env\Scripts\Activate.ps1
# macOS/Linux: source env/bin/activate
pip install -r jobpilot/requirements.txt
```

Start the API server and `arq` worker in separate terminals from the repo root:

```bash
python run_server.py
```

```bash
arq jobpilot.worker.main.WorkerSettings
```

Run unit tests (no external services required for pure unit tests):

```bash
pytest -m unit jobpilot/tests -q
```

### 3. Frontend (React + Vite)

```bash
cd frontend
npm ci
npm run dev     # http://localhost:5173
```

Lint and build checks:

```bash
cd frontend
npm run lint
npm run build
```

---

## Documentation

| Document | Purpose |
| :--- | :--- |
| [jobpilot/assets/jobpilot_architecture.excalidraw](jobpilot/assets/jobpilot_architecture.excalidraw) | Editable Excalidraw system & harness blueprint |
| [jobpilot/system_design/deep_research_harness_architecture.md](jobpilot/system_design/deep_research_harness_architecture.md) | Guardrails, Policy Engine, Budget, `ToolRegistry`, `EvidenceLedger`, MCP & RAG |
| [jobpilot/system_design/agentic_job_search_architecture.md](jobpilot/system_design/agentic_job_search_architecture.md) | Multi-agent LangGraph topology, HITL interrupts & smart depth |
| [jobpilot/system_design/worker_queue_architecture.md](jobpilot/system_design/worker_queue_architecture.md) | `arq` worker, Redis Streams replay & lifecycle |
| [jobpilot/system_design/database_architecture.md](jobpilot/system_design/database_architecture.md) | Multi-user SQLModel schema, `pgvector` & `AsyncPostgresSaver` |
| [jobpilot/system_design/cache_architecture.md](jobpilot/system_design/cache_architecture.md) | Upstash REST / local TCP Redis / in-memory cache modes |
| [jobpilot/system_design/memory_architecture.md](jobpilot/system_design/memory_architecture.md) | Candidate & campaign semantic memory |
| [jobpilot/system_design/template_architecture.md](jobpilot/system_design/template_architecture.md) | Outreach email tone templates |

---

## License

Released under the [MIT License](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and [SECURITY.md](SECURITY.md) before opening a pull request or reporting issues.
