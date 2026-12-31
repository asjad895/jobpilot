"""P0 unit tests — no external services required.

Covers:
  - JOB_SCORER prompt schema injection (was broken by double-brace bug)
  - Upload validation (size, magic bytes, extension)
  - API auth guard (token accepted / rejected)
  - Graph failure routing (OCR_FAILED / SCORING_FAILED / EXTRACTION_FAILED -> END)
"""
import io
import os
import pytest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient


# ---------------------------------------------------------------------------
# Prompt schema injection
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_job_scorer_prompt_contains_schema():
    """After the double-brace fix, the JOB_SCORER prompt must contain the
    actual JSON schema string, not the literal source text."""
    from jobpilot.intelligence.prompts import SYSTEM_PROMPTS

    prompt = SYSTEM_PROMPTS["JOB_SCORER"]
    assert "json.dumps" not in prompt, (
        "JOB_SCORER prompt still contains un-evaluated 'json.dumps' text — "
        "double-brace bug not fixed."
    )
    assert "top_jobs" in prompt, "JOB_SCORER prompt missing 'top_jobs' schema key."
    assert "match_score" in prompt, "JOB_SCORER prompt missing 'match_score' schema key."


@pytest.mark.unit
def test_ats_extractor_prompt_contains_schema():
    """ATS_EXTRACTOR prompt must still have the schema (regression guard)."""
    from jobpilot.intelligence.prompts import SYSTEM_PROMPTS

    prompt = SYSTEM_PROMPTS["ATS_EXTRACTOR"]
    assert "email" in prompt.lower()
    assert "skills" in prompt.lower()


# ---------------------------------------------------------------------------
# Upload validation helpers (now live in api/deps.py)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_validate_pdf_bytes_accepts_valid_pdf():
    from jobpilot.api.deps import validate_pdf_bytes

    validate_pdf_bytes(b"%PDF-1.4 body content")


@pytest.mark.unit
def test_validate_pdf_bytes_rejects_non_pdf():
    from fastapi import HTTPException
    from jobpilot.api.deps import validate_pdf_bytes

    with pytest.raises(HTTPException) as exc_info:
        validate_pdf_bytes(b"PK\x03\x04this is a zip file")
    assert exc_info.value.status_code == 422


@pytest.mark.unit
def test_validate_pdf_bytes_rejects_oversized():
    from fastapi import HTTPException
    from jobpilot.api.deps import validate_pdf_bytes, MAX_UPLOAD_BYTES

    oversized = b"%PDF" + b"x" * (MAX_UPLOAD_BYTES + 1)
    with pytest.raises(HTTPException) as exc_info:
        validate_pdf_bytes(oversized)
    assert exc_info.value.status_code == 413


@pytest.mark.unit
def test_candidate_upload_path_is_deterministic():
    from jobpilot.api.deps import candidate_upload_path, UPLOAD_DIR

    path = candidate_upload_path("abc123")
    assert path == os.path.join(UPLOAD_DIR, "abc123.pdf")


# ---------------------------------------------------------------------------
# Auth guard  (patch deps at the module where they are used)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_upload_local_requires_token():
    """POST /api/upload/local without a token returns 401 when API_TOKEN is set."""
    import jobpilot.core.config as config_module
    import jobpilot.api.auth as auth_module

    mock_settings = MagicMock()
    mock_settings.API_TOKEN = "supersecret"

    with patch.object(config_module, "get_settings", return_value=mock_settings), \
         patch.object(auth_module, "get_settings", return_value=mock_settings):

        from fastapi import FastAPI
        from jobpilot.api.routers.upload import router
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post(
            "/api/upload/local",
            files={"file": ("resume.pdf", io.BytesIO(b"%PDF-1.4"), "application/pdf")},
        )
        assert resp.status_code == 401


@pytest.mark.unit
def test_upload_local_accepts_valid_token(tmp_path):
    """POST /api/upload/local with the correct token and a valid PDF succeeds."""
    import jobpilot.core.config as config_module
    import jobpilot.api.auth as auth_module
    import jobpilot.api.routers.upload as upload_module

    mock_settings = MagicMock()
    mock_settings.API_TOKEN = "supersecret"

    import jobpilot.api.deps as deps_module

    with patch.object(config_module, "get_settings", return_value=mock_settings), \
         patch.object(auth_module, "get_settings", return_value=mock_settings), \
         patch.object(deps_module, "UPLOAD_DIR", str(tmp_path)), \
         patch.object(upload_module, "UPLOAD_DIR", str(tmp_path)):

        from fastapi import FastAPI
        from jobpilot.api.routers.upload import router
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app, raise_server_exceptions=True)

        resp = client.post(
            "/api/upload/local?candidate_id=12345678-1234-5678-1234-567812345678",
            files={"file": ("resume.pdf", io.BytesIO(b"%PDF-1.4 minimal"), "application/pdf")},
            headers={"Authorization": "Bearer supersecret"},
        )
        assert resp.status_code == 200
        assert "candidate_id" in resp.json()


@pytest.mark.unit
def test_upload_local_rejects_non_pdf_extension(tmp_path):
    """Non-PDF extensions are rejected even with auth disabled."""
    import jobpilot.core.config as config_module
    import jobpilot.api.auth as auth_module
    import jobpilot.api.routers.upload as upload_module

    mock_settings = MagicMock()
    mock_settings.API_TOKEN = ""  # guard disabled — testing extension check only

    import jobpilot.api.deps as deps_module

    with patch.object(config_module, "get_settings", return_value=mock_settings), \
         patch.object(auth_module, "get_settings", return_value=mock_settings), \
         patch.object(deps_module, "UPLOAD_DIR", str(tmp_path)), \
         patch.object(upload_module, "UPLOAD_DIR", str(tmp_path)):

        from fastapi import FastAPI
        from jobpilot.api.routers.upload import router
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post(
            "/api/upload/local",
            files={"file": ("malware.exe", io.BytesIO(b"MZ\x90"), "application/octet-stream")},
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Graph failure routing
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_route_after_ocr_failed_returns_end():
    from langgraph.graph import END
    from jobpilot.core.graph import route_after_ocr

    assert route_after_ocr({"status": "OCR_FAILED", "error_log": "boom"}) == END


@pytest.mark.unit
def test_route_after_ocr_ok_continues():
    from jobpilot.core.graph import route_after_ocr

    assert route_after_ocr({"status": "PARSED"}) == "json_extractor_node"


@pytest.mark.unit
def test_route_after_extraction_failed_returns_end():
    from langgraph.graph import END
    from jobpilot.core.graph import route_after_extraction

    assert route_after_extraction({"status": "EXTRACTION_FAILED"}) == END


@pytest.mark.unit
def test_route_after_extraction_ok_continues():
    from jobpilot.core.graph import route_after_extraction

    assert route_after_extraction({"status": "EXTRACTED"}) == "critic_node"


@pytest.mark.unit
def test_route_after_scoring_failed_returns_end():
    from langgraph.graph import END
    from jobpilot.core.graph import route_after_scoring

    assert route_after_scoring({"status": "SCORING_FAILED"}) == END


@pytest.mark.unit
def test_route_after_scoring_ok_continues():
    from langgraph.graph import END
    from jobpilot.core.graph import route_after_scoring

    assert route_after_scoring({"status": "COMPLETED"}) == END


@pytest.mark.unit
def test_route_after_critic_validation_failed():
    from langgraph.graph import END
    from jobpilot.core.graph import route_after_critic

    assert route_after_critic({"status": "FAILED_VALIDATION"}) == END



@pytest.mark.unit
def test_route_after_critic_validated():
    from jobpilot.core.graph import route_after_critic
    from jobpilot.core.config import get_settings
    
    config = get_settings()
    expected_node = "search_planner_node" if getattr(config, "USE_DEEP_RESEARCH_AGENTS", False) else "agentic_job_search_node"
    assert route_after_critic({"status": "VALIDATED"}) == expected_node


@pytest.mark.unit
def test_route_start_with_extracted_json():
    from jobpilot.core.graph import route_start
    from jobpilot.core.config import get_settings

    config = get_settings()
    expected_node = "search_planner_node" if getattr(config, "USE_DEEP_RESEARCH_AGENTS", False) else "agentic_job_search_node"
    assert route_start({"extracted_json": {"name": "test"}, "status": "VALIDATED"}) == expected_node


@pytest.mark.unit
def test_route_start_failed_validation():
    from jobpilot.core.graph import route_start

    assert route_start({"extracted_json": {"name": "test"}, "status": "FAILED_VALIDATION"}) == "human_input_node"


@pytest.mark.unit
def test_route_start_without_extracted_json():
    from jobpilot.core.graph import route_start

    assert route_start({}) == "ocr_parser_node"


# ---------------------------------------------------------------------------
# Deep Research Graph routing
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_route_after_evaluator_rejected():
    from jobpilot.deep_research.graph import route_after_evaluator

    assert route_after_evaluator({"status": "EVALUATOR_REJECTED"}) == "search_planner_node"


@pytest.mark.unit
def test_route_after_evaluator_accepted():
    from jobpilot.deep_research.graph import route_after_evaluator

    assert route_after_evaluator({"status": "EVALUATOR_ACCEPTED"}) == "context_engine_node"


@pytest.mark.unit
def test_route_after_context_depth_complete():
    from jobpilot.deep_research.graph import route_after_context

    assert route_after_context({"status": "DEPTH_COMPLETE"}) == "reporting_node"


@pytest.mark.unit
def test_route_after_context_continue():
    from jobpilot.deep_research.graph import route_after_context

    assert route_after_context({"status": "CONTEXT_UPDATED"}) == "search_planner_node"
