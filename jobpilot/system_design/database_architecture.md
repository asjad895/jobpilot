# Database Architecture — Normalized Multi-User Schema

> **Last updated:** 2026-12-23  
> **Engine:** PostgreSQL (Neon Serverless or local `pgvector/pgvector:pg16`)  
> **ORM:** SQLModel (SQLAlchemy core)  
> **Auth:** Salted `scrypt` password hashes stored in `user.auth_provider_id` (`local:scrypt$<salt>$<hash>`) + HS256 JWT (`/api/auth/signup`, `/login`, `/me`, `/logout`)  
> **Migration strategy:** Drop + `create_all` (dev / demo only; no Alembic)

---

## 1. Design Goals

| Goal | Mechanism |
|---|---|
| Multi-user isolation | Every app row scoped by `user_id` via FK chain + `verify_campaign_ownership()` (`403` on cross-user access) |
| Decoupled login vs. resume email | **Auth `User.id` / `User.email` owns all campaigns & profiles.** PDF-extracted email is stored ONLY on `CandidateProfile.email` (outreach contact info) — never creates, looks up, or reassigns a `User` when `state["user_id"]` is authenticated |
| Session portability | Frontend holds `candidate_id` (= LangGraph `thread_id`) in `sessionStorage` and HS256 JWT in `localStorage` (`jobpilot_access_token`), verified on boot via `GET /api/auth/me` |
| Auth-ready & active | Real `/api/auth/*` endpoints using `User.auth_provider_id` (zero breaking migration); enforce everywhere via `AUTH_REQUIRED=true` + `JWT_SECRET` |
| Hybrid RAG storage | Optional `research_rag_documents` table with `pgvector` + FTS GIN index (`deep_research/harness/pgvector_rag.py`, `ensure_rag_table_sql()`), strictly scoped by parameterized `user_id` |
| No orphaned queries | `storage/identity.py` helpers replace ad-hoc `limit(1)` fetches |
| Outreach lifecycle | `OutreachThread` 1:1 with `SourcedOpportunity`; JSONB for draft payloads |
| Profile queryability | Hybrid: scalar columns for filtering + JSONB for list sub-entities |
| Pipeline / UI split | LangGraph checkpoint holds ephemeral run state; Neon holds durable outcomes |

---

## 2. ERD

```mermaid
erDiagram
    USER ||--o{ AGENTCAMPAIGN : "owns (1:N)"
    USER ||--o{ CANDIDATEPROFILE : "has (1:N, one active)"
    AGENTCAMPAIGN ||--o{ SOURCEDOPPORTUNITY : "sources (1:N, cascade delete)"
    SOURCEDOPPORTUNITY ||--o| OUTREACHTHREAD : "outreach (1:0..1)"

    USER {
        uuid id PK
        text email UK "resume email — global identity"
        text name
        text phone
        text location
        text tone_preference
        bool remote_only
        text auth_provider_id "nullable — future JWT/Neon Auth"
        timestamptz created_at
    }
    CANDIDATEPROFILE {
        uuid id PK
        uuid user_id FK
        text langgraph_thread_id "indexed — soft link to campaign/checkpoint"
        bool is_active "DB partial UNIQUE: one true per user_id"
        text name
        text email
        text phone
        text location
        text linkedin_url
        text github_url
        text portfolio_url
        text summary
        text seniority_level
        float total_years_experience
        jsonb skills
        jsonb experience
        jsonb projects
        jsonb education
        jsonb certifications
        jsonb languages
        jsonb target_roles
        jsonb industries
        timestamptz created_at
    }
    AGENTCAMPAIGN {
        uuid id PK
        uuid user_id FK
        text langgraph_thread_id UK "= frontend candidate_id"
        text prompt
        text base_resume_path
        text status "running|completed|paused|failed"
        text schedule_mode "manual|daily|weekly"
        timestamptz next_run_at
        timestamptz created_at
    }
    SOURCEDOPPORTUNITY {
        uuid id PK
        uuid campaign_id FK
        text platform
        text url "UNIQUE per campaign_id with campaign"
        text title
        text company
        text description
        text location
        text salary_range
        text ai_match_rationale
        float match_score
        text search_job_id "sj-NNN from agent pool"
        timestamptz created_at
    }
    OUTREACHTHREAD {
        uuid id PK
        uuid opportunity_id FK UK
        text status "HUMAN_APPROVED|DRAFTED|APPLIED|…"
        text sub_thread_id "nullable — future per-job graph"
        jsonb generated_payload
        timestamptz created_at
        timestamptz updated_at
    }
```

**Cardinality summary**

| Relationship | Cardinality | FK enforced | On delete |
|---|---|---|---|
| User → AgentCampaign | 1:N | `agentcampaign.user_id` | — (no cascade from user in schema today) |
| User → CandidateProfile | 1:N | `candidateprofile.user_id` | — |
| AgentCampaign → SourcedOpportunity | 1:N | `sourcedopportunity.campaign_id` | **CASCADE** (ORM `cascade_delete=True`) |
| SourcedOpportunity → OutreachThread | 1:0..1 | `outreachthread.opportunity_id` UNIQUE | **CASCADE** from opportunity |

There is **no direct FK** from `CandidateProfile` → `AgentCampaign`. Correlation is via `langgraph_thread_id` (same value as `agentcampaign.langgraph_thread_id`). This is intentional: profiles are user-scoped snapshots; campaigns are run-scoped containers.

---

## 3. What Lives Where (Postgres vs LangGraph)

| Data | Store | Why |
|---|---|---|
| User identity, preferences | `user` | Durable, email-keyed |
| Extracted resume (display) | `candidateprofile` | Queryable profile for UI |
| Campaign run metadata | `agentcampaign` | One row per upload / pipeline run |
| Scored jobs | `sourcedopportunity` | Swipe UI, stats, refine anchors |
| Email drafts, feedback | `outreachthread.generated_payload` | Per-job outreach, worker-written |
| Raw markdown, `jobs_list`, refine counters | LangGraph checkpoint | Ephemeral pipeline state; not duplicated in app tables |
| `refine_search_count` (max 3) | LangGraph checkpoint | Campaign steer limit — not a DB column |
| `extracted_json` (live) | LangGraph checkpoint | `GET /profile` reads checkpoint for freshest extraction |

After scoring the graph reaches **COMPLETED**; outreach HITL was removed from LangGraph. Approve → draft → send is **DB + arq workers only**.

---

## 4. Identity & Session Model

### 4.1 Two frontend keys

| Key | Storage | Purpose |
|---|---|---|
| `candidate_id` | `sessionStorage` (`current_candidate_id`) | LangGraph `thread_id` for this tab's active campaign |
| Resume email | `localStorage` (`rta_user_email`) | Cross-session / cross-browser restore |

### 4.2 Resolution paths

**By campaign (normal API calls)**

```
candidate_id (sessionStorage)
    → AgentCampaign.langgraph_thread_id  [UNIQUE index]
    → AgentCampaign.user_id
    → User
```

Helpers: `resolve_campaign_by_thread()`, `resolve_user_by_thread()`

### 4.2 Returning visitor (email restore)

```
localStorage email (must pass format validation)
    → GET /api/user/restore?email=
    → User.email  [UNIQUE index, normalized lowercase]
    → latest AgentCampaign ORDER BY created_at DESC
    → candidate_id → sessionStorage
```

**Rules communicated in UI:**

- Login email **must match** the email on the uploaded resume.
- Format is validated (pattern) on restore, HITL correction, critic, and identity upsert.
- Anyone can upload any PDF; invalid or fake emails block persistence until corrected.
- **Settings → Start fresh** calls `POST /api/user/clear-data` with email confirmation — deletes all rows for that user (campaigns, jobs, threads, profiles, user).

Helpers: `resolve_latest_campaign_by_email()`, `storage/email_validation.py`, `storage/user_data.delete_all_data_for_candidate()`

**Upload → first persist**

```
Upload PDF → candidate_id (UUID)
    → critic_node (VALIDATED)
    → upsert_user_campaign_profile(thread_id, pdf_path, extracted_json)
        ├── Upsert User by email (unique key)
        ├── Upsert AgentCampaign (langgraph_thread_id = thread_id, user_id FK)
        └── Upsert CandidateProfile (user_id FK, is_active=True; deactivate older)
```

### 4.3 Multi-campaign per user

One **User** (email) can have many **AgentCampaign** rows (re-uploads, new runs). Restore always picks the **most recent** campaign by `created_at`. Older campaigns remain in DB but are not auto-selected. A future “campaign picker” UI would list `AgentCampaign` rows for `user_id` without schema changes.

---

## 5. Relational Integrity & Scoping

### 5.1 Tenant isolation chain

All mutating API paths verify ownership through the campaign chain:

```
OutreachThread → SourcedOpportunity → AgentCampaign → User
```

Example: `POST /threads` checks `opportunity_id` belongs to `resolve_campaign_by_thread(candidate_id)`.

`OutreachThread` has **no** `user_id` column — isolation is always via the 3-hop join. This avoids redundant FKs but requires consistent use of identity helpers in every write path.

### 5.2 Enforced in DB today

| Constraint | Table | Notes |
|---|---|---|
| PK | all | UUID v4 |
| UNIQUE | `user.email` | Global identity |
| UNIQUE | `agentcampaign.langgraph_thread_id` | One checkpoint thread per campaign |
| UNIQUE | `outreachthread.opportunity_id` | One outreach row per job |
| FK | `agentcampaign.user_id` → `user.id` | |
| FK | `candidateprofile.user_id` → `user.id` | |
| FK | `sourcedopportunity.campaign_id` → `agentcampaign.id` | |
| FK | `outreachthread.opportunity_id` → `sourcedopportunity.id` | |

### 5.3 Enforced in DB (schema + migrations)

| Constraint / index | Table | Definition |
|---|---|---|
| One active profile per user | `candidateprofile` | Partial UNIQUE `(user_id) WHERE is_active IS TRUE` |
| No duplicate job URL per campaign | `sourcedopportunity` | UNIQUE `(campaign_id, url)` |
| Latest campaign by user (email restore) | `agentcampaign` | INDEX `(user_id, created_at)` |
| One outreach row per job | `outreachthread` | UNIQUE `opportunity_id` |
| Global user identity | `user` | UNIQUE `email` |
| Session / campaign key | `agentcampaign` | UNIQUE `langgraph_thread_id` |

Defined in `schema/models.py` via `__table_args__`. Fresh deploys get them from `create_all`; existing Neon DBs use `scripts/migrate_production_constraints.sql` after deduping violations.

### 5.4 App-enforced (remaining)

| Rule | Where enforced |
|---|---|
| Email normalization (lowercase) | `identity.py`, API restore endpoint |
| Status enum strings | Application layer (no Postgres ENUM yet) |

### 5.5 JSONB: `outreachthread.generated_payload`

| Key | Written by | Purpose |
|---|---|---|
| `email_draft` | `draft_outreach_email` / `redraft_outreach_email` workers | LLM output |
| `user_feedback` | `POST /threads/{id}/feedback` | Notes for redraft |
| `corrected_email` | `PUT /threads/{id}` | User-edited body before send |

Payload merges on redraft (feedback preserved when draft updated).

---

## 6. Table Reference

### 6.1 `user`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | auto-generated |
| `email` | TEXT | **UNIQUE + indexed** — identity key from resume |
| `name` / `phone` / `location` | TEXT | from extraction |
| `tone_preference` | TEXT | default `professional` |
| `remote_only` | BOOL | default `false` |
| `auth_provider_id` | TEXT | nullable — Neon Auth / JWT later |
| `created_at` | TIMESTAMPTZ | UTC |

### 6.2 `candidateprofile`

Hybrid normalization: scalar fields for display/filter; JSONB for lists.

| Column | Type | Notes |
|---|---|---|
| `user_id` | UUID FK | → `user.id`, indexed |
| `langgraph_thread_id` | TEXT | indexed — correlates to campaign/checkpoint (no FK) |
| `is_active` | BOOL | indexed — one `true` per user (app-enforced) |
| `skills` / `experience` / … | JSONB | list sub-entities |

### 6.3 `agentcampaign`

One row per resume upload / pipeline run.

| Column | Type | Notes |
|---|---|---|
| `langgraph_thread_id` | TEXT | **UNIQUE + indexed** — frontend `candidate_id` |
| `user_id` | UUID FK | indexed |
| `status` | TEXT | `running` → `completed` when scoring finishes |
| `base_resume_path` | TEXT | uploaded PDF path |
| `schedule_mode` | TEXT | `manual` / `daily` / `weekly` |
| `created_at` | TIMESTAMPTZ | used for email restore (latest campaign) |

### 6.4 `sourcedopportunity`

| Column | Type | Notes |
|---|---|---|
| `campaign_id` | UUID FK | indexed; cascade delete with campaign |
| `url` | TEXT | deduped per campaign in scorer |
| `match_score` | FLOAT | 0–100, LLM-assigned |
| `ai_match_rationale` | TEXT | “why it’s a match” for UI |
| `search_job_id` | TEXT | nullable, indexed — e.g. `sj-001` |
| `platform` / `title` | TEXT | indexed for filtering |

### 6.5 `outreachthread`

| Column | Type | Notes |
|---|---|---|
| `opportunity_id` | UUID FK | **UNIQUE** — one thread per job |
| `status` | TEXT | `HUMAN_APPROVED` → `DRAFTED` → `APPLIED` / `REJECTED` |
| `generated_payload` | JSONB | draft, feedback, corrections |
| `updated_at` | TIMESTAMPTZ | touch on every transition |

---

## 7. Consumer Idempotency & Conflict Resolution

Because the system uses event-driven queues (arq) and live broadcasts (Redis Pub/Sub), background workers may execute the same job or message multiple times due to retries or temporary network partitions.

**The Rule:** All Postgres write operations performed by consumers *must* be idempotent.

### 7.1 UPSERTs (ON CONFLICT DO UPDATE)

Instead of checking for existence and then inserting (`if not exists: insert`), workers must use Postgres `INSERT ... ON CONFLICT DO UPDATE` (or SQLModel's equivalent). 

| Table | Conflict Target | Action on Conflict |
|---|---|---|
| `user` | `email` | Update name, phone, location |
| `candidateprofile` | `user_id WHERE is_active IS TRUE` | Overwrite extracted JSON/skills |
| `agentcampaign` | `langgraph_thread_id` | Update status, next_run_at |
| `sourcedopportunity` | `(campaign_id, url)` | Update match_score, rationale |
| `outreachthread` | `opportunity_id` | Update generated_payload, status |

This ensures that if an `arq` worker crashes midway through an LLM call and retries, it gracefully overwrites the prior partial DB state without raising unique constraint violations or creating duplicate records.

---

## 8. Read / Write Routing

| Operation | Session | Cache |
|---|---|---|
| `GET /api/user/status` | Read replica | no-store |
| `GET /api/user/restore` | Read replica | no-store |
| Candidate profile read (`GET /profile`) | LangGraph checkpoint | no-store |
| Settings read | Read replica | Upstash 1 h |
| Opportunities read | Read replica | Upstash 60 s; invalidated on score/refine |
| Threads read | Read replica | none |
| Identity upsert (critic) | Primary | — |
| Opportunity insert (scorer) | Primary | invalidate opportunities cache |
| Thread create / update / feedback | Primary | — |
| Settings write | Primary | invalidate settings cache |

---

## 9. Indexes

### 8.1 SQLModel / `create_all` (includes production constraints)

| Table | Index / constraint | Type |
|---|---|---|
| `user` | `email` | UNIQUE btree |
| `user` | `auth_provider_id` | btree |
| `agentcampaign` | `langgraph_thread_id` | UNIQUE btree |
| `agentcampaign` | `user_id` | btree |
| `agentcampaign` | `(user_id, created_at)` | btree — email restore |
| `agentcampaign` | `status`, `prompt` | btree |
| `candidateprofile` | `user_id`, `langgraph_thread_id`, `is_active` | btree |
| `candidateprofile` | `user_id WHERE is_active IS TRUE` | partial UNIQUE |
| `sourcedopportunity` | `(campaign_id, url)` | UNIQUE |
| `sourcedopportunity` | `campaign_id`, `platform`, `title`, `search_job_id` | btree |
| `outreachthread` | `opportunity_id` | UNIQUE btree |
| `outreachthread` | `status`, `sub_thread_id` | btree |

Source: `schema/models.py` → `__table_args__` on `CandidateProfile`, `AgentCampaign`, `SourcedOpportunity`, `OutreachThread`.

---

## 10. LangGraph Checkpointer Tables (separate from app schema)

Managed by `langgraph-checkpoint-postgres`, not SQLModel:

| Table | Purpose |
|---|---|
| `checkpoints` | Serialized graph state per `thread_id` |
| `checkpoint_blobs` | Large binary payloads |
| `checkpoint_writes` | Pending writes |
| `checkpoint_migrations` | Checkpointer version |

Wiped with `reset_db --langgraph`. **`thread_id` = `candidate_id` = `agentcampaign.langgraph_thread_id`**.

---

## 11. Migration Strategy

No Alembic. Dev/demo uses **drop + recreate**:

```bash
python -m jobpilot.scripts.reset_db --confirm [--langgraph]
```

- `--confirm`: guard against accidental runs  
- `--langgraph`: also drops LangGraph checkpoint tables  

`SQLModel.metadata.create_all` on API startup only **creates missing tables** — it does not add new columns to existing tables.

**Incremental fix for existing Neon DB** (when not using full reset):

```bash
# Review dedupe notes inside the file first, then:
psql "$NEON_DATABASE_URL" -f jobpilot/scripts/migrate_production_constraints.sql
```

Or apply manually:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_sourcedopportunity_campaign_url
  ON sourcedopportunity (campaign_id, url);
CREATE UNIQUE INDEX IF NOT EXISTS uq_candidateprofile_one_active
  ON candidateprofile (user_id) WHERE is_active IS TRUE;
CREATE INDEX IF NOT EXISTS ix_agentcampaign_user_created
  ON agentcampaign (user_id, created_at DESC);
ALTER TABLE sourcedopportunity ADD COLUMN IF NOT EXISTS search_job_id TEXT;
CREATE INDEX IF NOT EXISTS ix_sourcedopportunity_search_job_id ON sourcedopportunity (search_job_id);
```

**Production path:** Add Alembic for versioned migrations. Real auth populates `auth_provider_id` without structural changes.

---

## 12. NeonDBClient

```python
db = NeonDBClient()
with db.get_primary_session() as session:   # writes
    ...
with db.get_replica_session() as session:   # reads
    ...
```

Pools are lazy singletons on `NeonDBClient`. Both primary and replica engines use `pool_pre_ping=True` so stale connections are dropped after Neon scale-to-zero or idle timeouts.

LangGraph checkpoint pools (worker, WebSocket, profile reads) use `storage/checkpoint_pool.py`:

- `check=AsyncConnectionPool.check_connection` before checkout
- `max_idle=300s`, `max_lifetime=1800s`
- `with_checkpoint_retry()` in the worker retries up to 3× on `psycopg.OperationalError`

---

## 13. Scaling Considerations

| Concern | Current | Next step |
|---|---|---|
| Connection limits | Single pool per engine | Neon pooler / pgBouncer; cap pool size per replica |
| Read scaling | One read replica | Route all GETs + restore/status to replica; primary for writes only |
| Hot paths | `langgraph_thread_id`, `user.email` lookups | Already indexed UNIQUE |
| Email restore | `ORDER BY created_at DESC` per user | Composite index `(user_id, created_at)` in schema |
| Job dedupe | Scorer SELECT + UNIQUE constraint | `(campaign_id, url)` enforced at DB |
| Opportunities API | Upstash 60 s TTL | Invalidated on score/refine; safe for read-heavy swipe UI |
| Multi-campaign UX | Restore = latest only | Campaign list API on `user_id` (no schema change) |
| Auth | Email-only restore (demo) | Magic link / Neon Auth → JWT → `auth_provider_id` |
| Multi-tenancy | FK chain | Postgres RLS on `user_id` when auth lands |
| JSONB payloads | Flexible outreach fields | GIN index on `generated_payload` only if querying inside JSON |
| Checkpoint growth | Unbounded per thread | TTL/archive policy for old checkpoints; separate from app tables |
| User deletion | No cascade from `user` | Add `ON DELETE CASCADE` or soft-delete policy before GDPR needs |

---

## 14. Consistency Checklist (for new features)

Before adding tables or columns:

1. Can the row be scoped to `user_id` directly or via `campaign_id`?
2. Does every new write path call `resolve_campaign_by_thread()` (or email equivalent)?
3. Should reads use replica + cache with explicit invalidation?
4. Is the data durable (Neon) or ephemeral (checkpoint)?
5. If 1:N from User, do you need a “latest only” or “list all” API?

Following this keeps the schema normalized, relationally correct, and ready to scale without redesign.
