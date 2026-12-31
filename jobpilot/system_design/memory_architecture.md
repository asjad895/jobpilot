# Memory Architecture

> **Last updated:** 2026-07-20

JobPilot utilizes a hybrid memory architecture for long-term state persistence. Memory is distinctly separated into two systems based on the required retrieval mechanics: **Semantic Memory** for LLM prompt context, and **Deterministic Cache (BaseStore)** for exact-match deduplication.

---

## 1. The Dual-System Architecture

### 1.1 Semantic Memory (`SemanticMemoryManager`)

- **Underlying Tech**: SQLite Vector Database (`experiture-context` wrapper).
- **Purpose**: To store and retrieve fuzzy, semantic context that is injected into LLM prompts.
- **Why**: Traditional SQL or key-value stores require exact keyword matches. When an agent needs to know "What did the user think about startup jobs?", a vector database can semantically match that intent against past feedback like "I don't want to work at early-stage companies anymore."
- **Data Stored**:
  - `SWIPE_PREFERENCES`: Deduces career preferences constraints (rules based on what jobs you liked/disliked).
  - `PLANNER_FEEDBACK`: Direct user feedback given to the search planner to avoid repeating mistakes.
  - `EMAIL_FEEDBACK`: Feedback on email draft tones/styles.
  - `CAMPAIGN_SUMMARY`: Executive summaries of past market reports to prevent the AI Career Coach from repeating the same advice.

### 1.2 Deterministic Cache (`BaseStore`)

- **Underlying Tech**: LangGraph's native Cross-Thread Persistence (`BaseStore`).
- **Purpose**: To store binary, exact-match data that requires 100% accurate recall.
- **Why**: Vector databases are terrible at exact-match deduplication of thousands of URLs. If we ask a vector DB "Have we seen this exact job URL?", it might return a false positive based on semantic similarity of the URL string.
- **Data Stored**:
  - `seen_jobs`: A massive `Set` of every job URL the system has ever recommended to the user. The system checks this list before surfacing new roles, guaranteeing it never wastes time pitching the exact same job twice across entirely different sessions.

---

## 2. Integration with Agent Nodes

The `jobpilot/intelligence/memory/__init__.py` module exports the global `semantic_manager` singleton, alongside the legacy `BaseStore` cache functions.

### How Nodes Use Memory

1. **Extractor Node (`extractor.py`)**:
   - Evaluates a user's swiped jobs and distills them into core career rules.
   - Saves these rules using `semantic_manager.save_memory(..., module=SWIPE_PREFERENCES)`.

2. **Planner Node (`planner.py`)**:
   - Before generating a search plan, retrieves semantic context.
   - Calls `retrieve_relevant_memories` for `SWIPE_PREFERENCES` (what rules to follow), `PLANNER_FEEDBACK` (past mistakes to avoid), and `CAMPAIGN_SUMMARY` (past reports).

3. **Reporter Node (`reporter.py`)**:
   - Retrieves `CAMPAIGN_SUMMARY` to ensure the new market report offers fresh insights rather than repeating last week's summary.

4. **Scorer Node (`scorer.py`)**:
   - Parses the generated report for the `## Executive Summary`.
   - Saves it using `semantic_manager.save_memory(..., module=CAMPAIGN_SUMMARY)`.
   - Before scoring, it also checks the `seen_jobs` cache (via `BaseStore`) and marks newly approved jobs as seen.

---

## 3. Migration and State Boundaries

- **State Isolation**: Semantic memory is completely isolated from the standard relational Postgres database (`user`, `candidateprofile`, etc.). It lives in a local `.jobpilot_memories.db` SQLite file (which should be backed by a persistent volume in production).
- **No Automatic Porting**: Data saved in the native LangGraph `BaseStore` (the old approach for LLM memory) is not automatically ported into the vector database. When a user switches to the new Semantic Memory system, their past context starts fresh, though their deterministic `seen_jobs` cache remains intact.
