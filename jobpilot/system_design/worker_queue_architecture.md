# Worker & Queue Architecture

> **Last updated:** 2026-07-09  
> **Queue backend:** Upstash Redis (TLS — `rediss://`)  
> **Worker runtime:** `arq` (async Python job queue)  
> **Pipeline engine:** LangGraph with `AsyncPostgresSaver` (Neon Postgres checkpoint)

---

## 1. Why a Separate Worker?

The LangGraph pipeline is **long-running** (30 s – 10 min), **blocks the event loop** during LLM calls, and **survives server restarts** via Postgres checkpoints. Running it inside the FastAPI process would exhaust worker threads, block HTTP handlers, and lose state on any restart.

The worker owns all LangGraph execution **and** standalone outreach jobs. The API is a **thin command bus** (enqueue, query status, read/write DB rows).

---

## 2. Component Map

```
┌─────────────────────────────────────────────────────────────────────┐
│  Browser / Frontend (React + Vite)                                  │
│                                                                     │
│  1. Upload PDF  ──► POST /api/upload/local                          │
│  2. Start run   ──► POST /api/agentic_workflow/start                │
│  3. Pipeline WS ──► WS  /ws/agentic_workflow/{id}/progress          │
│                     (OCR → search → score only; closes at COMPLETED)│
│  4. Swipe jobs  ──► GET  /api/agentic_workflow/{id}/opportunities  │
│  5. Approve job ──► POST /api/agentic_workflow/threads              │
│  6. Draft ready ──► GET  /api/agentic_workflow/{id}/threads (poll)  │
│  7. Job feedback► POST /api/agentic_workflow/threads/{id}/feedback  │
│  8. Refine hunt ► POST /api/agentic_workflow/refine-search          │
│  9. Email fix   ──► PUT  /api/agentic_workflow/threads/{id}         │
│ 10. HITL email  ──► POST /api/agentic_workflow/feedback             │
│                     (corrected_email only — validation interrupt)   │
└────────────────────────────┬────────────────────────────────────────┘
                             │ HTTP / WebSocket
                             ▼
┌─────────────────────────────────────────────────────────────────────┐
│  FastAPI API Server  (jobpilot/api/main.py)                    │
│                                                                     │
│  Routers: workflow.py, progress.py, settings.py, health.py        │
│  Does NOT execute LangGraph. Dispatches to arq via Redis.           │
└──────────┬──────────────────────────────────────────────────────────┘
           │  enqueue_job("process_candidate" | "resume_candidate"
           │              | "draft_outreach_email")
           ▼
┌─────────────────────────────────────────────────────────────────────┐
│  Upstash Redis  (TLS  rediss://)                                    │
└──────────┬──────────────────────────────────────────────────────────┘
           ▼
┌─────────────────────────────────────────────────────────────────────┐
│  arq Worker  (jobpilot/worker/main.py)                         │
│                                                                     │
│  Jobs:                                                              │
│    process_candidate(candidate_id, file_path)     → LangGraph       │
│    resume_candidate(...)                          → LangGraph resume│
│    draft_outreach_email(candidate_id, opp_id)     → standalone LLM  │
    refine_search(candidate_id, message, opp_id?)  → search + score  │
│                                                                     │
│  Config:  max_jobs=10, job_timeout=600 s                            │
└──────────┬───────────────────────────────┬──────────────────────────┘
           │ LangGraph checkpoint            │ OutreachThread rows
           ▼                                 ▼
┌──────────────────────────┐    ┌─────────────────────────────────────┐
│  LangGraph workflow      │    │  Neon relational tables             │
│  thread_id = candidate_id│    │  SourcedOpportunity, OutreachThread │
└──────────────────────────┘    └─────────────────────────────────────┘
```

---

## 3. Event Lifecycle — Who Fires, Who Consumes

### 3.1 New Pipeline Run (resume → scored jobs in DB)

```
Actor         Action                       Transport       Consumer
──────────────────────────────────────────────────────────────────────
Frontend      POST /api/upload/local       HTTP            API — saves PDF
Frontend      POST /api/agentic_workflow   HTTP            API — enqueue
              /start?candidate_id=X
API           enqueue_job(                  Redis           arq Worker
              "process_candidate", ...)
Worker        process_candidate()          —               workflow.ainvoke()
LangGraph     ocr → extract → critic →     Neon checkpoint status updates
              agentic_job_search → score
LangGraph     status = COMPLETED → END     Checkpoint      Graph terminates
Worker        scoring_agent_node also       Neon primary    Top 5 → SourcedOpportunity
              inserts SourcedOpportunity                    campaign.status = completed
Frontend      WS receives COMPLETED         WebSocket       Agent Radar / Profile;
                                                           socket closes (terminal)
Frontend      GET /opportunities            HTTP            SourcedJobs swipe UI
```

### 3.2 HITL — Missing Email (only graph interrupt)

```
Actor         Action                       Transport       Consumer
──────────────────────────────────────────────────────────────────────
LangGraph     FAILED_VALIDATION →          Checkpoint      interrupt_before
              human_input_node                              human_input_node
Frontend      POST /feedback               HTTP            enqueue resume_candidate
              {corrected_email: "..."}
Worker        resume_candidate()           —               aupdate_state + ainvoke(None)
LangGraph     human_input_node →           —               json_extractor_node (retry)
              critic → search → score → COMPLETED
```

`POST /feedback` with `feedback` or `outreach_approved` is **legacy** — the graph no longer pauses for job search or outreach consent.

### 3.3 Job Approval & Email Draft (DB-driven, not LangGraph)

```
Actor         Action                       Transport       Consumer
──────────────────────────────────────────────────────────────────────
Frontend      Swipe approve                —               SourcedJobs.tsx
Frontend      POST /threads                HTTP            API creates OutreachThread
              {candidate_id,                              status = HUMAN_APPROVED
               opportunity_id}                             enqueues draft_outreach_email
API           enqueue_job(                  Redis           arq Worker
              "draft_outreach_email",
              candidate_id, opportunity_id)
Worker        draft_outreach_email()       —               composer.draft_email_for_opportunity()
              ├── load SourcedOpportunity + CandidateProfile from Neon
              ├── LLM (EMAIL_WRITER template + tone_preference)
              └── _persist_draft_to_thread() → status DRAFTED, generated_payload.email_draft
Frontend      GET /threads (poll 4 s)      HTTP            OutreachHub.tsx
              while status = HUMAN_APPROVED                 maps DRAFTED → "Draft Ready"
```

**Important:** Draft completion is **not** written to the LangGraph checkpoint. WebSocket will **not** emit `EMAIL_DRAFTED` or `drafted_email` for this path. Outreach Hub polls the DB.

### 3.5 Campaign-level refine search (Agent Radar chat)

```
Actor         Action                       Transport       Consumer
──────────────────────────────────────────────────────────────────────
Frontend      POST /refine-search          HTTP            API validates + enqueue
              {candidate_id, message,
               opportunity_id?}
API           enqueue_job("refine_search") Redis           arq Worker
Worker        refine_search()              —               Load checkpoint
              ├── inject refine_search_message            agentic_job_search_node
              ├── optional anchor from opportunity_id     rank_and_score_jobs
              └── aupdate_state → COMPLETED               SourcedOpportunity upsert
Frontend      Poll GET /profile            HTTP            pipeline_status → COMPLETED
              or refresh /opportunities
```

**Why enqueue, not sync API:** search + score takes 1–10 minutes (LLM + JobSpy). Same pattern as `process_candidate` and `draft_outreach_email`.

Per-job email feedback remains `POST /threads/{id}/feedback` (Outreach Hub).

### 3.6 Job-specific email feedback & send

```
Actor         Action                       Transport       Consumer
──────────────────────────────────────────────────────────────────────
Frontend      POST /threads/{id}/feedback  HTTP            Stores user_feedback in
              {feedback: "..."}                             OutreachThread.generated_payload
Frontend      PUT /threads/{id}            HTTP            Updates corrected_email,
              {status: "APPLIED",                           status = APPLIED
               corrected_email: "..."}
```

Feedback persistence triggers **`redraft_outreach_email`** when `POST /threads/{id}/feedback` is called with `regenerate: true` (default). The worker reads `user_feedback` + previous `email_draft` from `generated_payload` and rewrites via the LLM.

**Refine search limits:** max **3** refinements per campaign (`refine_search_count` in checkpoint). API returns **429** when exceeded. Worker invalidates `opportunities:{candidate_id}` cache after each refine/score.

---

## 4. LangGraph Graph — Current Nodes

```
START
  │
  ▼
ocr_parser_node              OCR (VLM or PyMuPDF)
  │ OCR_FAILED → END
  ▼
json_extractor_node          LLM → ResumeSchema
  │ EXTRACTION_FAILED → END
  ▼
critic_node                  Validates email; upsert User + Campaign + Profile
  │ FAILED_VALIDATION → human_input_node ◄── INTERRUPT (only HITL pause)
  │                     └──► json_extractor_node (after corrected email)
  ▼
agentic_job_search_node      ReAct loop (up to 3 turns)
  │                          • LLM decides search vs finalize
  │                          • Parallel tools: JobSpy + Exa + YC (5 results each)
  │                          • search_job_id per unique job; markdown catalog to LLM
  │                          • Dedupe by URL; up to ~45 raw → unique pool
  ▼
scoring_agent_node           LLM ranks top 5; persists SourcedOpportunity
  │ SCORING_FAILED → END
  ▼
COMPLETED → END              Pipeline done; UI uses DB from here
```

**Removed from graph (2026-07-09):** `human_feedback_node`, `feedback_processor_node`, `outreach_approval_node`, `email_writer_node`.

| Node | Triggered by | Unblocked by |
|---|---|---|
| `human_input_node` | Missing email on resume | `resume_candidate(corrected_email=...)` |

---

## 5. Agentic Search — Tool & LLM Parameters

The search agent (`AGENTIC_SEARCH_DECISION` prompt) receives each turn:

| Payload field | Source |
|---|---|
| `candidate_profile` | `extracted_json` |
| `selected_job_anchors` | Prior liked jobs (legacy field; re-search loop removed) |
| `accumulated_jobs_markdown` | Jobs with `search_job_id`, title, company, description preview |
| `search_history` | Prior turns: query, location, country, jobspy filters, counts |
| `remaining_turns` | Max 3 minus current turn |

**JobSpy** (`jobspy.scrape_jobs`) filters come from optional LLM `jobspy` object:

`site_name`, `google_search_term`, `distance`, `is_remote`, `job_type`, `easy_apply`, `limit`, `hours_old`, `offset`, `linkedin_fetch_description`, `linkedin_company_ids`, `enforce_annual_salary`, `description_format`, `proxies`, `ca_cert`, `verbose`, `user_agent`.

Defaults: `country = india`; agent must choose `site_name` (e.g. India → `linkedin`, `indeed`, `naukri`). No hardcoded boards in Python.

**Volume:** 5 results per tool per turn × 3 tools ≈ 15 raw/turn; up to ~45 raw across 3 turns before URL dedupe.

---

## 6. Queue Message Format (arq internals)

**Enqueue (API → Redis):**
```json
{
  "function": "draft_outreach_email",
  "args": ["<candidate_id>", "<opportunity_uuid>"],
  "kwargs": {}
}
```

**Result key** after `process_candidate`:
```json
{ "success": true, "result": "COMPLETED" }
```

---

## 7. Failure Cases & Resilience (Smart Retries & DLQ)

| Scenario | What happens | Recovery |
|---|---|---|
| Worker crash mid-job | LangGraph checkpoint preserved | Restart worker; re-enqueue if needed |
| Draft job fails (Network) | Transient failure (`httpx.ConnectError`) | **Smart Retries:** Exponential backoff with jitter (e.g. 2s, 4s, 8s, up to max retries) |
| Draft job fails (Auth/Validation) | Permanent failure (`401`, `400`) | **Dead Letter Queue (DLQ):** Do not retry. Move job payload and stack trace to a DLQ Redis list for manual inspection. |
| Graph already COMPLETED | `resume_candidate` with feedback is noop / returns last state | Use thread APIs for outreach |
| JobSpy timeout (30 s) | Empty partial results; other tools still contribute | Agent may search again next turn |
| Duplicate approve | POST /threads is idempotent | Safe to retry |

**Smart Retries Implementation:**
Wrap external API calls (e.g., LangChain LLM calls, SendGrid) using the `tenacity` library or `arq` built-in retry mechanisms, configuring exponential backoff to prevent thundering herd problems on third-party services.

**DLQ Implementation:**
If a job exceeds maximum retries or encounters a non-recoverable exception, `arq` should route it to a `dlq:jobs` Redis list instead of silently discarding it.

### 7.1 Complete Event-Driven Architecture Flow

![Event-Driven JobPilot Architecture](../assets/job_pilot_arch_event_driven.png)

---

## 8. Concurrency Model & Telemetry Buffering

### 8.1 Execution Concurrency
Same as before: single asyncio loop, `max_jobs=10`, shared Neon pool. `draft_outreach_email` jobs run concurrently with `process_candidate` on different candidates.

### 8.2 Token Buffering (High-Frequency Streams)
When streaming LLM generation token-by-token (e.g., writing the draft email or reasoning via ReAct), publishing every single token directly to Redis Pub/Sub saturates the connection and overloads the frontend WebSocket.

**The Rule:** Buffer high-frequency streams before publishing.

**Implementation:**
* Instead of `yield token`, use a chunked buffer: `buffer += token`.
* Flush and publish to Redis every `N` milliseconds (e.g., 50ms-100ms) or `M` tokens (e.g., 10 tokens), and strictly on the final token.
* The frontend React components then render these chunks smoothly.

---

## 9. How to Run

```bash
python run_server.py
arq jobpilot.worker.main.WorkerSettings
python -m jobpilot.scripts.reset_db --confirm --langgraph
```

**Required env vars:** `NEON_DATABASE_URL`, `UPSTASH_REDIS_URL`, `GEMINI_API_KEY` (or OpenAI), `API_TOKEN` (prod).
