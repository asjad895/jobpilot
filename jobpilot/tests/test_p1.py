"""P1 tests — architecture coherence.

Unit tests (always run):
  - Agentic search dedup logic
  - ReAct loop stops on "finalize" decision
  - HITL human_input_node reads injected corrected_email
  - HITL human_input_node without corrected_email stays FAILED_VALIDATION
  - HITL outreach_approval_node reads injected outreach_approved
  - Graph OUTREACH_DECLINED routes to END
  - WebSocket status-diff helper
  - Scorer _persist_scored_jobs skips duplicate URLs

Integration tests (requires NEON_DATABASE_URL + GEMINI_API_KEY):
  - Gemini LLM extractor returns a dict with expected keys
  - Neon checkpointer: workflow persists state across invocations
  - Worker resume_candidate injects state and resumes
"""
import asyncio
import json
import os
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# ---------------------------------------------------------------------------
# Unit: Dedup helper
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_dedup_removes_duplicates_by_url():
    from jobpilot.tools.agentic_search import _dedup

    jobs = [
        {"title": "A", "job_url": "https://example.com/1"},
        {"title": "B", "job_url": "https://example.com/2"},
        {"title": "A-dup", "job_url": "https://example.com/1"},
        {"title": "C", "job_url": ""},  # empty URL — kept
        {"title": "D", "job_url": ""},  # empty URL — also kept (no dedup on empty)
    ]
    result = _dedup(jobs)
    urls = [j["job_url"] for j in result if j["job_url"]]
    assert len(urls) == len(set(urls)), "Duplicate URLs survived dedup"
    assert any(j["title"] == "A" for j in result)
    assert not any(j["title"] == "A-dup" for j in result)


@pytest.mark.unit
def test_dedup_preserves_insertion_order():
    from jobpilot.tools.agentic_search import _dedup

    jobs = [
        {"job_url": "https://a.com"},
        {"job_url": "https://b.com"},
        {"job_url": "https://c.com"},
    ]
    result = _dedup(jobs)
    assert [j["job_url"] for j in result] == [
        "https://a.com",
        "https://b.com",
        "https://c.com",
    ]


@pytest.mark.unit
def test_merge_jobs_assigns_search_job_id_and_dedupes():
    from jobpilot.tools.agentic_search import _merge_jobs

    existing = [
        {
            "search_job_id": "sj-001",
            "title": "Existing",
            "job_url": "https://example.com/1",
        }
    ]
    incoming = [
        {"title": "Duplicate", "job_url": "https://example.com/1"},
        {"title": "New", "job_url": "https://example.com/2", "company": "Acme"},
    ]

    merged = _merge_jobs(existing, incoming)

    assert len(merged) == 2
    assert merged[0]["search_job_id"] == "sj-001"
    assert merged[1]["search_job_id"] == "sj-002"
    assert merged[1]["title"] == "New"


@pytest.mark.unit
def test_format_jobs_markdown_includes_search_job_id():
    from jobpilot.tools.agentic_search import format_jobs_markdown

    md = format_jobs_markdown(
        [
            {
                "search_job_id": "sj-003",
                "title": "Backend Engineer",
                "company": "Indros",
                "location": "Remote",
                "source": "JobSpy",
                "job_url": "https://jobs.example/3",
                "description": "Python, FastAPI",
            }
        ]
    )

    assert "### sj-003" in md
    assert "**Title:** Backend Engineer" in md
    assert "**Company:** Indros" in md
    assert "https://jobs.example/3" in md


# ---------------------------------------------------------------------------
# Unit: ReAct loop stops on "finalize"
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agentic_search_finalizes_on_llm_decision():
    """When the LLM returns action='finalize' on turn 1, no tools are called."""
    from jobpilot.tools.agentic_search import agentic_job_search_node
    import jobpilot.tools.agentic_search as search_module

    fake_decision = {
        "action": "finalize",
        "search_term": "",
        "location": "",
        "country": "",
        "reasoning": "Already have enough results.",
    }

    state = {
        "candidate_id": "test",
        "extracted_json": {"skills": ["Python"]},
        "selected_job_anchors": [],
        "jobs_list": [{"title": "Existing", "job_url": "https://x.com/1"}],
        "status": "VALIDATED",
        "error_log": "",
        "pdf_path": "",
        "raw_markdown": "",
        "corrected_email": None,
        "user_feedback": "",
        "outreach_approved": None,
        "drafted_email": "",
        "job_recommendation_report": "",
    }

    mock_llm = AsyncMock()
    mock_llm.process_message = AsyncMock(return_value=fake_decision)

    with patch.object(search_module, "_run_tools", new_callable=AsyncMock) as mock_tools, \
         patch("jobpilot.intelligence.llm_factory.LLMFactory.get_client", return_value=mock_llm):
        result = await agentic_job_search_node(state)

    mock_tools.assert_not_called()
    assert result["status"] == "JOBS_RETRIEVED"
    # Pre-existing job preserved
    assert any(j["job_url"] == "https://x.com/1" for j in result["jobs_list"])


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agentic_search_accumulates_across_turns():
    """Each 'search' turn appends new jobs; dedup is applied."""
    from jobpilot.tools.agentic_search import agentic_job_search_node, MAX_TURNS
    import jobpilot.tools.agentic_search as search_module

    call_count = 0

    async def mock_llm_decision(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        # Finalize after 2 searches so we don't hit max turns
        if call_count >= 3:
            return {"action": "finalize", "reasoning": "done"}
        return {
            "action": "search",
            "search_term": "Python Engineer",
            "location": "Remote",
            "country": "usa",
            "reasoning": "keep searching",
        }

    tool_call_count = 0

    async def mock_run_tools(*args, **kwargs):
        nonlocal tool_call_count
        tool_call_count += 1
        return [{"title": f"Job from turn {tool_call_count}", "job_url": f"https://job.com/{tool_call_count}"}]

    state = {
        "candidate_id": "test",
        "extracted_json": {"skills": ["Python"]},
        "selected_job_anchors": [],
        "jobs_list": [],
        "status": "VALIDATED",
        "error_log": "",
        "pdf_path": "",
        "raw_markdown": "",
        "corrected_email": None,
        "user_feedback": "",
        "outreach_approved": None,
        "drafted_email": "",
        "job_recommendation_report": "",
    }

    mock_llm = AsyncMock()
    mock_llm.process_message = mock_llm_decision

    with patch("jobpilot.tools.agentic_search._run_tools", side_effect=mock_run_tools), \
         patch("jobpilot.intelligence.llm_factory.LLMFactory.get_client", return_value=mock_llm):
        result = await agentic_job_search_node(state)

    assert tool_call_count == 2, f"Expected 2 tool runs, got {tool_call_count}"
    assert len(result["jobs_list"]) == 2
    assert result["status"] == "JOBS_RETRIEVED"


# ---------------------------------------------------------------------------
# Unit: HITL nodes
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_human_input_node_reads_corrected_email():
    from jobpilot.intelligence.decider import human_input_node

    state = {
        "candidate_id": "c1",
        "corrected_email": "real@email.com",
        "extracted_json": {"name": "Alice"},
        "status": "FAILED_VALIDATION",
        "error_log": "missing email",
        "pdf_path": "",
        "raw_markdown": "",
        "jobs_list": [],
        "selected_job_anchors": [],
        "user_feedback": "",
        "outreach_approved": None,
        "drafted_email": "",
        "job_recommendation_report": "",
    }
    result = await human_input_node(state)
    assert result["status"] == "HUMAN_CORRECTED"
    assert result["extracted_json"]["email"] == "real@email.com"
    assert result["corrected_email"] is None  # consumed


@pytest.mark.unit
@pytest.mark.asyncio
async def test_human_input_node_without_email_stays_failed():
    from jobpilot.intelligence.decider import human_input_node

    state = {
        "candidate_id": "c2",
        "corrected_email": None,
        "extracted_json": {},
        "status": "FAILED_VALIDATION",
        "error_log": "missing email",
        "pdf_path": "",
        "raw_markdown": "",
        "jobs_list": [],
        "selected_job_anchors": [],
        "user_feedback": "",
        "outreach_approved": None,
        "drafted_email": "",
        "job_recommendation_report": "",
    }
    result = await human_input_node(state)
    assert result["status"] == "FAILED_VALIDATION"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_outreach_approval_approved():
    from jobpilot.intelligence.decider import outreach_approval_node

    state = {
        "candidate_id": "c3",
        "outreach_approved": True,
        "status": "EXIT",
        "error_log": "",
        "pdf_path": "",
        "raw_markdown": "",
        "extracted_json": {},
        "jobs_list": [],
        "selected_job_anchors": [],
        "corrected_email": None,
        "user_feedback": "",
        "drafted_email": "",
        "job_recommendation_report": "",
    }
    result = await outreach_approval_node(state)
    assert result["status"] == "OUTREACH_APPROVED"
    assert result["outreach_approved"] is None  # consumed


@pytest.mark.unit
@pytest.mark.asyncio
async def test_outreach_approval_declined():
    from jobpilot.intelligence.decider import outreach_approval_node

    state = {
        "candidate_id": "c4",
        "outreach_approved": False,
        "status": "EXIT",
        "error_log": "",
        "pdf_path": "",
        "raw_markdown": "",
        "extracted_json": {},
        "jobs_list": [],
        "selected_job_anchors": [],
        "corrected_email": None,
        "user_feedback": "",
        "drafted_email": "",
        "job_recommendation_report": "",
    }
    result = await outreach_approval_node(state)
    assert result["status"] == "OUTREACH_DECLINED"


# ---------------------------------------------------------------------------
# Unit: Graph ends after scoring (outreach is DB-driven)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_build_workflow_has_no_feedback_nodes():
    from jobpilot.core.graph import build_workflow

    workflow = build_workflow()
    node_names = set(workflow.get_graph().nodes.keys())
    assert "human_feedback_node" not in node_names
    assert "feedback_processor_node" not in node_names
    assert "outreach_approval_node" not in node_names
    assert "email_writer_node" not in node_names
    assert "scoring_agent_node" in node_names


# ---------------------------------------------------------------------------
# Unit: Scorer — duplicate URL guard
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_persist_scored_jobs_upserts_duplicate_url(tmp_path):
    """_persist_scored_jobs must upsert a row if the URL already exists."""
    from unittest.mock import MagicMock, patch
    import jobpilot.intelligence.scorer as scorer_module

    mock_session = MagicMock()
    mock_session.__enter__ = lambda s: s
    mock_session.__exit__ = MagicMock(return_value=False)

    mock_db = MagicMock()
    mock_db.get_primary_session.return_value = mock_session

    with patch.object(scorer_module, "NeonDBClient", return_value=mock_db):
        saved = scorer_module._persist_scored_jobs(
                thread_id="t1",
                raw_jobs=[{
                    "search_job_id": "sj-001",
                    "job_url": "https://dup.com",
                    "title": "A",
                    "company": "B",
                    "description": "",
                    "source": "test",
                }],
                top_jobs=[{
                    "job_url": "https://dup.com",
                    "search_job_id": "sj-001",
                    "match_score": 80,
                    "why_its_a_match": "good",
                }],
            )

    assert saved == 1, "Duplicate URL should be upserted"
    mock_session.exec.assert_called()


# ---------------------------------------------------------------------------
# Integration: Gemini LLM extractor
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_gemini_extractor_returns_structured_data():
    """Calls real Gemini API; expects a dict with at least name + skills keys."""
    from jobpilot.intelligence.llm_factory import LLMFactory
    from jobpilot.intelligence.prompts import SYSTEM_PROMPTS

    llm = LLMFactory.get_client(provider="gemini")
    sample_resume = (
        "John Doe\njohn@example.com\n+1-555-000-1234\n\n"
        "Skills: Python, FastAPI, PostgreSQL\n\n"
        "Experience:\n  Senior Engineer at Acme Corp, 2020-2024\n\n"
        "Education:\n  BSc Computer Science, MIT, 2019"
    )
    result = await llm.process_message(
        SYSTEM_PROMPTS["ATS_EXTRACTOR"],
        f"Extract the following resume data carefully:\n\n{sample_resume}",
        response_schema=True,
    )

    assert isinstance(result, dict), f"Expected dict, got {type(result)}"
    assert "name" in result or "Name" in result, f"Missing 'name' key: {list(result.keys())}"
    skills = result.get("skills") or result.get("Skills") or []
    assert len(skills) > 0, "No skills extracted from sample resume"


# ---------------------------------------------------------------------------
# Integration: Neon Postgres checkpointer persists state
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_neon_checkpointer_persists_status():
    """Runs 2 graph turns and verifies state is durable across invocations."""
    import uuid
    from jobpilot.core.config import get_settings
    from jobpilot.core.graph import build_workflow

    # Clear the lru_cache so the settings re-read with stripped URLs
    get_settings.cache_clear()
    config = get_settings()
    thread_id = f"test-persist-{uuid.uuid4().hex[:8]}"

    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg_pool import AsyncConnectionPool
    except ImportError:
        pytest.skip("langgraph-checkpoint-postgres not installed")

    async with AsyncConnectionPool(
        conninfo=config.NEON_DATABASE_URL,
        min_size=1,
        max_size=4,
        kwargs={"autocommit": True},
    ) as pool:
        checkpointer = AsyncPostgresSaver(pool)
        await checkpointer.setup()
        workflow = build_workflow(checkpointer=checkpointer)
        graph_config = {"configurable": {"thread_id": thread_id}}

        initial_state = {
            "candidate_id": thread_id,
            "pdf_path": "nonexistent.pdf",
            "status": "INITIALIZED",
            "error_log": "",
        }

        # Invoke — will hit OCR_FAILED because the PDF doesn't exist, then END
        result = await workflow.ainvoke(initial_state, config=graph_config)
        assert result["status"] in ("OCR_FAILED", "EXTRACTION_FAILED", "FAILED_VALIDATION")

        # Verify state was persisted in Postgres
        snapshot = await workflow.aget_state(graph_config)
        assert snapshot is not None
        assert snapshot.values.get("candidate_id") == thread_id


@pytest.mark.unit
def test_restore_session_by_email_rejects_invalid():
    from jobpilot.api.routers.settings import _restore_session_by_email

    result = _restore_session_by_email("not-an-email")
    assert result["found"] is False
    assert result.get("error") == "invalid_email_format"
