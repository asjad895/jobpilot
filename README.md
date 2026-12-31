# JobPilot

**JobPilot** is an agentic career search and outreach platform built with **LangGraph**, **FastAPI**, **arq (Redis)**, **PostgreSQL (`pgvector`)**, and **React + TypeScript + Vite**.

It ingests a candidate's resume PDF, plans and executes multi-source deep research across job boards and semantic search, evaluates and scores opportunities with deterministic guardrails and citation verification, streams live telemetry over WebSockets, and drafts tailored outreach emails with human-in-the-loop (HITL) approval.

---

## Architecture

- **Excalidraw Diagram:** [`jobpilot/assets/jobpilot_architecture.excalidraw`](jobpilot/assets/jobpilot_architecture.excalidraw) (open in [excalidraw.com](https://excalidraw.com) or the VS Code Excalidraw extension)
- **Event-Driven Overview:** [`jobpilot/assets/job_pilot_arch_event_driven.png`](jobpilot/assets/job_pilot_arch_event_driven.png)

```mermaid
flowchart TB
    UI["Frontend (React 19 + Vite)\nAgent Radar · Swipe UI · Outreach Hub"]
    API["FastAPI Command Bus (jobpilot/api/main.py)\nscrypt + HS256 JWT · slowapi · CORS · WS"]
    RED["Redis (Upstash / Local TCP)\narq Queue · Streams Replay · Pub/Sub · Cache"]
    WRK["arq Worker (jobpilot/worker/main.py)\nLangGraph Runner & Outreach Jobs"]
    HAR["Enterprise Harness & LangGraph\nGuardrails · Policy Engine · Budget · ToolRegistry · EvidenceLedger"]
    TOOLS["Tool Backends\nJobSpy · Exa · YC · MCPToolAdapter · HybridRAG"]
    DB["PostgreSQL + pgvector\nAsyncPostgresSaver · SQLModel · RAG Vectors"]

    UI <-->|"REST + WS"| API
    API -->|"enqueue_job"| RED
    RED --> WRK
    WRK --> HAR
    HAR --> TOOLS
    HAR --> DB
    API --> DB
```

### Deep-Dive Design Docs
- [Deep Research Harness Architecture](jobpilot/system_design/deep_research_harness_architecture.md)
- [Agentic Job Search Architecture](jobpilot/system_design/agentic_job_search_architecture.md)
- [Worker & Queue Architecture](jobpilot/system_design/worker_queue_architecture.md)
- [Database Architecture](jobpilot/system_design/database_architecture.md)
- [Cache Architecture](jobpilot/system_design/cache_architecture.md)
- [Memory Architecture](jobpilot/system_design/memory_architecture.md)
- [Template Architecture](jobpilot/system_design/template_architecture.md)

---

## Repository Layout

```text
.
├── jobpilot/                 # Python backend (FastAPI, LangGraph, arq worker, harness)
│   ├── api/                  # REST routers, WebSocket progress, auth, rate limiting
│   ├── assets/               # Architecture diagrams (Excalidraw + PNG)
│   ├── core/                 # Config, LangGraph workflow, state, callbacks
│   ├── deep_research/        # Planner, parallel scraper, evaluator, reporter, harness/
│   ├── intelligence/         # LiteLLM & provider factory, scoring, extraction
│   ├── models/               # SQLModel & Pydantic schemas
│   ├── outreach/             # Email drafting & tone templates
│   ├── storage/              # Postgres, Redis Streams/PubSub, R2, memory
│   ├── system_design/        # Architecture & prompt specs
│   ├── tests/                # Unit & integration test suites
│   ├── worker/               # arq background worker settings & tasks
│   ├── .env.example          # Backend environment template
│   └── requirements.txt      # Python dependencies
├── frontend/                 # React 19 + TypeScript + Vite + Tailwind UI
│   ├── .env.example          # Frontend environment template
│   └── README.md
└── run_server.py             # Local Uvicorn entry-point (Windows selector-loop safe)
```

---

## Local Development Setup

### Prerequisites
- **Python 3.11+**
- **Node.js 20+** and `npm`
- **PostgreSQL 16 with `pgvector`** (e.g., Neon or local Docker `pgvector/pgvector:pg16`)
- **Redis** (e.g., Upstash or local Docker `redis:7`)

### 1. Configure Environment Variables

**Backend:**
```bash
cp jobpilot/.env.example jobpilot/.env
```
Edit `jobpilot/.env` and set at minimum:
- `NEON_DATABASE_URL`
- `UPSTASH_REDIS_URL` (e.g. `redis://localhost:6379`)
- `LLM_PROVIDER` (`litellm` by default) and `LITELLM_MODELS` + your API key (`GEMINI_API_KEY` or `OPENAI_API_KEY`)
- `EXA_API_KEY` (for semantic search)

**Frontend:**
```bash
cp frontend/.env.example frontend/.env.local
```
Leave `VITE_API_BASE_URL` empty for local dev — Vite proxies `/api` and `/ws` to `http://localhost:8000`.

### 2. Install Dependencies

**Backend:**
```bash
python -m venv env
# Windows PowerShell: .\env\Scripts\Activate.ps1
# macOS/Linux: source env/bin/activate
pip install -r jobpilot/requirements.txt
```

**Frontend:**
```bash
cd frontend
npm install
```

### 3. Run Locally (3 Terminals)

1. **FastAPI Server** (from repo root):
   ```bash
   python run_server.py
   ```
2. **arq Worker** (from repo root):
   ```bash
   arq jobpilot.worker.main.WorkerSettings
   ```
3. **Frontend Dev Server**:
   ```bash
   cd frontend
   npm run dev
   ```

---

## Verification

**Backend unit tests (no external services required):**
```bash
pytest -m unit jobpilot/tests -q
```

**Frontend lint & production build check:**
```bash
cd frontend
npm run lint
npm run build
```
