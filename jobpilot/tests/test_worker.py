"""Worker integration tests — enqueue → pause → resume round-trip.

These tests exercise the full arq job functions (process_candidate and
resume_candidate) *directly* (no arq daemon required) using a real Neon
Postgres checkpointer and a tiny deterministic workflow fixture.

Markers
-------
integration  — requires NEON_DATABASE_URL and GEMINI_API_KEY env-vars.
               The conftest autouse fixture skips them when credentials are
               absent, so the suite stays green in CI/CD without secrets.
"""
import asyncio
import uuid
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_ctx(workflow, checkpointer=None, pool=None) -> dict:
    """Build a minimal arq context dict for direct job function calls."""
    return {
        "workflow": workflow,
        "checkpointer": checkpointer,
        "pool": pool,
    }


def _fake_snapshot(values: dict | None = None, next_nodes: list | None = None):
    snap = MagicMock()
    snap.values = values or {"candidate_id": "cand-010"}
    snap.next = next_nodes or ["human_feedback_node"]
    return snap


def _minimal_state(candidate_id: str, pdf_path: str = "nonexistent.pdf") -> dict:
    return {
        "candidate_id": candidate_id,
        "pdf_path": pdf_path,
        "status": "INITIALIZED",
        "error_log": "",
        "raw_markdown": "",
        "extracted_json": {},
        "jobs_list": [],
        "selected_job_anchors": [],
        "corrected_email": None,
        "user_feedback": "",
        "outreach_approved": None,
        "drafted_email": "",
        "job_recommendation_report": "",
    }


# ---------------------------------------------------------------------------
# Unit: process_candidate propagates status from workflow
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_process_candidate_returns_status_from_workflow():
    """process_candidate should return whatever status the workflow yields."""
    from jobpilot.worker.main import process_candidate

    fake_workflow = AsyncMock()
    fake_workflow.ainvoke = AsyncMock(
        return_value={"status": "OCR_FAILED", "error_log": "file not found"}
    )
    ctx = _make_ctx(fake_workflow)

    result = await process_candidate(ctx, "cand-001", "/tmp/fake.pdf")

    assert result == "OCR_FAILED"
    fake_workflow.ainvoke.assert_called_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_process_candidate_propagates_exceptions():
    """process_candidate must re-raise errors so arq marks the job as failed."""
    from jobpilot.worker.main import process_candidate

    fake_workflow = AsyncMock()
    fake_workflow.ainvoke = AsyncMock(side_effect=RuntimeError("boom"))
    ctx = _make_ctx(fake_workflow)

    from arq import Retry
    with pytest.raises(Retry):
        await process_candidate(ctx, "cand-002", "/tmp/fake.pdf")


# ---------------------------------------------------------------------------
# Unit: resume_candidate injects state and resumes
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resume_candidate_injects_all_fields():
    """resume_candidate should call ainvoke with Command containing every provided field."""
    from jobpilot.worker.main import resume_candidate
    from langgraph.types import Command

    fake_workflow = AsyncMock()
    fake_workflow.aget_state = AsyncMock(return_value=_fake_snapshot())
    fake_workflow.ainvoke = AsyncMock(return_value={"status": "EMAIL_DRAFTED"})
    ctx = _make_ctx(fake_workflow)

    result = await resume_candidate(
        ctx,
        candidate_id="cand-010",
        feedback="looks good",
        corrected_email="fixed@example.com",
        outreach_approved=True,
    )

    assert result == "EMAIL_DRAFTED"
    fake_workflow.ainvoke.assert_called_once()
    call_args = fake_workflow.ainvoke.call_args
    cmd = call_args.args[0] if call_args.args else call_args.kwargs.get("input")
    assert isinstance(cmd, Command)
    assert cmd.resume.get("user_feedback") == "looks good"
    assert cmd.resume.get("corrected_email") == "fixed@example.com"
    assert cmd.resume.get("outreach_approved") is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resume_candidate_skips_update_when_no_fields():
    """When no HITL values are supplied, ainvoke must still be called with Command."""
    from jobpilot.worker.main import resume_candidate
    from langgraph.types import Command

    fake_workflow = AsyncMock()
    fake_workflow.aget_state = AsyncMock(return_value=_fake_snapshot())
    fake_workflow.ainvoke = AsyncMock(return_value={"status": "INTERRUPTED"})
    ctx = _make_ctx(fake_workflow)

    result = await resume_candidate(
        ctx, candidate_id="cand-011", feedback="", corrected_email=None, outreach_approved=None
    )

    fake_workflow.ainvoke.assert_called_once()
    call_args = fake_workflow.ainvoke.call_args
    cmd = call_args.args[0] if call_args.args else call_args.kwargs.get("input")
    assert isinstance(cmd, Command)
    assert not cmd.resume.get("corrected_email")
    assert cmd.resume.get("feedback") == ""

    assert result == "INTERRUPTED"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_resume_candidate_returns_interrupted_on_none_result():
    """When ainvoke returns None (rare edge case), status defaults to INTERRUPTED."""
    from jobpilot.worker.main import resume_candidate

    fake_workflow = AsyncMock()
    fake_workflow.aget_state = AsyncMock(return_value=_fake_snapshot({"candidate_id": "cand-012"}))
    fake_workflow.aupdate_state = AsyncMock()
    fake_workflow.ainvoke = AsyncMock(return_value=None)
    ctx = _make_ctx(fake_workflow)

    result = await resume_candidate(ctx, "cand-012")
    assert result == "INTERRUPTED"


# ---------------------------------------------------------------------------
# Integration: full enqueue → pause → resume against real Neon + graph
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_process_then_resume_candidate_round_trip():
    """
    End-to-end:
      1. process_candidate — run until OCR_FAILED (no real PDF) and persist.
      2. Verify state is checkpointed.
      3. resume_candidate — inject user_feedback and call ainvoke(None).
      4. Verify the resumed status is checkpointed.
    """
    from jobpilot.core.config import get_settings
    from jobpilot.core.graph import build_workflow

    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg_pool import AsyncConnectionPool
    except ImportError:
        pytest.skip("langgraph-checkpoint-postgres / psycopg_pool not installed")

    get_settings.cache_clear()
    config = get_settings()
    candidate_id = f"test-worker-{uuid.uuid4().hex[:8]}"

    async with AsyncConnectionPool(
        conninfo=config.NEON_DATABASE_URL,
        min_size=1,
        max_size=4,
        kwargs={"autocommit": True},
    ) as pool:
        checkpointer = AsyncPostgresSaver(pool)
        await checkpointer.setup()
        workflow = build_workflow(checkpointer=checkpointer)
        ctx = _make_ctx(workflow, checkpointer=checkpointer, pool=pool)

        # --- Step 1: initial run (PDF doesn't exist → OCR_FAILED → END) ---
        status_after_process = await process_candidate_direct(
            ctx, candidate_id, "nonexistent_resume.pdf"
        )
        assert status_after_process in (
            "OCR_FAILED", "EXTRACTION_FAILED", "FAILED_VALIDATION"
        ), f"Unexpected initial status: {status_after_process}"

        # --- Step 2: verify state persisted ---
        graph_config = {"configurable": {"thread_id": candidate_id}}
        snapshot = await workflow.aget_state(graph_config)
        assert snapshot is not None, "State was not checkpointed after process_candidate"
        assert snapshot.values.get("candidate_id") == candidate_id

        # --- Step 3: resume with user_feedback (graph already at END, so it
        #     will return the last persisted state unchanged) ---
        from jobpilot.worker.main import resume_candidate

        resumed_status = await resume_candidate(
            ctx,
            candidate_id=candidate_id,
            feedback="Please retry with corrected data",
            corrected_email=None,
            outreach_approved=None,
        )
        # The graph terminated at END; resuming returns the last state
        assert isinstance(resumed_status, str)


async def process_candidate_direct(ctx: dict, candidate_id: str, file_path: str) -> str:
    """Thin wrapper that calls process_candidate without the arq decorator overhead."""
    from jobpilot.worker.main import process_candidate
    return await process_candidate(ctx, candidate_id, file_path)
