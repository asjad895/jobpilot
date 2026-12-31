# Template & API Architecture

> **Last updated:** 2026-07-09  
> Covers email template registry design and the full HTTP + WebSocket API surface.

---

## Part 1 — Email Template Registry

### 1.1 Design

The email template registry is a **class-based singleton** defined in
`jobpilot/intelligence/templates.py`.

```
intelligence/templates.py
  ├── EmailTemplate (dataclass)
  │     id, name, description, prompt_injection, example_output
  │
  └── TemplateRegistry (singleton)
        .register(template)
        .get(template_id) → EmailTemplate
        .list_templates() → list[dict]

email_template_registry = TemplateRegistry()   ← module-level singleton
```

Four templates are registered at module load time:

| ID | Name | Character |
|---|---|---|
| `professional` | Professional Networker | Formal, structured, achievement-focused |
| `enthusiastic` | Enthusiastic Applicant | High energy, company-research-forward |
| `direct` | Direct & Concise | Short, bullet-point clarity |
| `casual` | Casual & Conversational` | Warm, human-first tone |

### 1.2 How templates flow into the agent

```
User selects tone in Settings UI
  │
  ▼
PUT /api/user/settings  {tone_preference: "enthusiastic"}
  │
  ▼
User.tone_preference persisted in Neon
  │
  ▼
draft_outreach_email worker (standalone — not LangGraph)
  └── outreach/composer.py → draft_email_for_opportunity()
        ├── _fetch_tone_preference(thread_id) from Neon replica
        ├── email_template_registry.get(tone_preference)
        ├── render_email_writer_prompt(template)  ← Jinja .j2
        ├── LLM call
        └── _persist_draft_to_thread() → OutreachThread DRAFTED
```

### 1.3 API endpoint

`GET /api/templates/email`

- Returns all templates as JSON (id, name, description, example_output).
- `prompt_injection` is **not** returned to the frontend (server-side only).
- Response header: `Cache-Control: public, max-age=3600` — browser and CDN cache for 1 hour.

---

## Part 2 — Full API Surface

### 2.1 Architecture

```
React Frontend (Vite + React Router)
        │
        │ HTTP / WebSocket
        ▼
Vite Dev Proxy → FastAPI (Uvicorn)
                   │
         ┌─────────┴──────────┐
         │                    │
     Routers              Middleware
  /api/upload          slowapi rate-limit
  /api/agentic_workflow  CORSMiddleware
  /api/user             SlowAPIMiddleware
  /api/templates
  /health
  /ws/agentic_workflow/{id}/progress
                   │
         ┌─────────┴──────────┐
         │                    │
   arq Redis Queue       Neon Postgres
   (job enqueue)         (replica reads)
         │
    arq Worker
    ├── process_candidate / resume_candidate → LangGraph
    └── draft_outreach_email → composer (DB-backed)
```

### 2.2 Complete Endpoint Reference

#### Upload — `/api/upload/*`

| Method | Path | Auth | Rate limit | Description |
|---|---|---|---|---|
| POST | `/api/upload/presigned-url` | Bearer token | 10/min | Generate R2 presigned upload URL |
| POST | `/api/upload/local` | Bearer token | 10/min | Upload PDF directly to server filesystem |

#### Agentic Workflow — `/api/agentic_workflow/*`

| Method | Path | Auth | Rate limit | Cache | Description |
|---|---|---|---|---|---|
| POST | `/api/agentic_workflow/start` | Bearer token | 5/min | — | Enqueue pipeline for uploaded resume |
| POST | `/api/agentic_workflow/start_demo` | Bearer token | 5/min | — | Enqueue demo resume pipeline |
| POST | `/api/agentic_workflow/refine-search` | Bearer token | 5/min | — | Enqueue search refinement (Agent Radar) |
| POST | `/api/agentic_workflow/feedback` | Bearer token | 5/min | — | Resume graph at `human_input_node` only (`corrected_email`) |
| GET | `/api/agentic_workflow/{id}/status` | — | — | — | Poll arq job lifecycle status |
| GET | `/api/agentic_workflow/{id}/opportunities` | — | — | Redis 60 s | AI-scored jobs from `SourcedOpportunity` |
| GET | `/api/agentic_workflow/{id}/profile` | — | — | — | Extracted resume JSON from LangGraph checkpoint |
| GET | `/api/agentic_workflow/{id}/stats` | — | — | — | Dashboard funnel counts |
| GET | `/api/agentic_workflow/{id}/threads` | — | — | — | Outreach threads + email drafts (Outreach Hub poll source) |
| POST | `/api/agentic_workflow/threads` | Bearer token | 5/min | — | Approve job → `HUMAN_APPROVED` + enqueue draft worker |
| PUT | `/api/agentic_workflow/threads/{id}` | Bearer token | 5/min | — | Update status / corrected email |
| POST | `/api/agentic_workflow/threads/{id}/feedback` | Bearer token | 5/min | — | Job-specific notes → `generated_payload.user_feedback` |

#### User — `/api/user/*`

| Method | Path | Auth | Rate limit | Cache | Description |
|---|---|---|---|---|---|
| GET | `/api/user/settings` | — | — | Redis 3600 s | Return user tone + schedule settings |
| PUT | `/api/user/settings` | Bearer token | — | Invalidates cache | Update tone + schedule settings |

#### Templates — `/api/templates/*`

| Method | Path | Auth | Cache | Description |
|---|---|---|---|---|
| GET | `/api/templates/email` | — | `Cache-Control: public, max-age=3600` | All email tone templates |

#### Health — `/health/*`

| Method | Path | Description |
|---|---|---|
| GET | `/health/live` | Liveness probe — always 200 while process runs |
| GET | `/health/ready` | Readiness probe — 200 if Neon + Upstash reachable; 503 if not |
| GET | `/health` | Legacy alias — backward compat only (`include_in_schema=False`) |

#### WebSocket

| Path | Auth | Description |
|---|---|---|
| `ws://host/ws/agentic_workflow/{candidate_id}/progress` | — | LangGraph checkpoint status stream (pipeline phase only) |

**Scope:** OCR → extract → validate → search → score. Closes when graph reaches a terminal state (`COMPLETED`, `*_FAILED`). Does **not** stream outreach draft completion — use `GET /threads` instead.

**WS message schema:**

```json
{
  "type": "workflow_progress",
  "candidate_id": "string",
  "status": "INITIALIZED | EXTRACTED | VALIDATED | JOBS_RETRIEVED | COMPLETED | SCORING_FAILED | ...",
  "next": ["node_name", ...],
  "error": "string or empty",
  "extracted_profile": { "...": "present on EXTRACTED / VALIDATED" }
}
```

`drafted_email` is only present if legacy checkpoint state still holds it; the current draft path writes to `OutreachThread`, not checkpoint.

### 2.3 Auth

Mutating endpoints require `Authorization: Bearer <API_TOKEN>` when `API_TOKEN`
is non-empty in `.env`.  In local dev with `API_TOKEN=""` all endpoints are open.

Frontend reads the token from `VITE_API_TOKEN` (Vite env variable set in `.env.local`).

### 2.4 Rate Limiting

Implemented via `slowapi` (thin `starlette` wrapper over `limits`).

| Constant | Value | Applied to |
|---|---|---|
| `RATE_WORKFLOW_MUTATE` | 5/minute | POST `/start`, `/start_demo`, `/feedback`, `/threads`, `/threads/*/feedback` |
| `RATE_UPLOAD` | 10/minute | POST `/upload/*` |
| `RATE_READ` | 60/minute | Available constant, not yet applied to GET endpoints |

Key function: `get_remote_address` (IP-based).

### 2.5 CORS

Configured in `api/main.py` via `CORSMiddleware`.  Origins are read from
`CORS_ORIGINS` env var (comma-separated).  Defaults to `*` if unset.

---

## Part 3 — Frontend Integration

The React frontend uses a centralized API client at `frontend/src/lib/api.ts`.

| Helper | Method | Endpoint | Used by |
|---|---|---|---|
| `uploadResume(file, id)` | POST | `/api/upload/local` | Upload flow |
| `startWorkflow(id)` | POST | `/api/agentic_workflow/start` | Agent Radar |
| `refineSearch(payload)` | POST | `/api/agentic_workflow/refine-search` | Agent Radar refine chat |
| `getOpportunities(id)` | GET | `/api/agentic_workflow/{id}/opportunities` | SourcedJobs swipe UI |
| `approveOpportunity(id, oppId)` | POST | `/api/agentic_workflow/threads` | Approve + enqueue draft |
| `getOutreachThreads(id)` | GET | `/api/agentic_workflow/{id}/threads` | Outreach Hub (poll 4 s) |
| `updateOutreachThread(id, …)` | PUT | `/api/agentic_workflow/threads/{id}` | Mark APPLIED / save edits |
| `submitThreadFeedback(id, text)` | POST | `/api/agentic_workflow/threads/{id}/feedback` | Per-job notes in drawer |
| `makeWsUrl(id)` | — | WebSocket progress | Agent Radar, Profile (not drafts) |

### Outreach Hub draft detection

Outreach Hub does **not** use WebSocket for draft readiness. It polls `GET /threads` every 4 seconds while any card has `emailStatus === 'drafting'` (DB `HUMAN_APPROVED`). When the worker sets `DRAFTED`, the next poll flips the card to "Draft Ready".

`sessionStorage.approved_jobs` is an optimistic cache only; DB rows are authoritative after the first fetch.
