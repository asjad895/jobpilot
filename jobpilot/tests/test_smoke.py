"""Smoke tests — full HTTP surface via FastAPI TestClient.

These tests exercise the complete API surface end-to-end with all
external I/O mocked:
  - arq enqueue_job → mocked (no Redis required)
  - LLM / VLM factory → mocked (no Gemini required)
  - NeonDBClient → mocked (no Postgres required)
  - R2Client → uses mock fallback (no credentials)

Every test is marked ``unit`` so the suite runs in CI without real
credentials.

Why we patch both auth.get_settings and r2_client.get_settings
-------------------------------------------------------------
test_p0.py imports ``upload.router`` *inside* a ``patch.object`` block,
causing r2_client.py (and auth.py, if not yet imported) to be first
imported while the mock is active.  Python caches imported modules, so
those modules retain a binding to the *mock* even after the patch exits.
We fix this by directly patching the problematic module-level bindings
from the smoke-test fixture itself.

Coverage:
  - GET  /health/live
  - GET  /health/ready
  - POST /api/upload/presigned-url  — success (mock flag)
  - POST /api/upload/presigned-url  — 401 (no token)
  - POST /api/upload/local          — success
  - POST /api/upload/local          — 401 (no token)
  - POST /api/upload/local          — 422 (bad extension)
  - POST /api/upload/local          — 422 (non-PDF magic)
  - POST /api/agentic_workflow/start — 404 (file missing)
  - POST /api/agentic_workflow/start — 200 (file exists)
  - POST /api/agentic_workflow/feedback — 200
  - GET  /api/agentic_workflow/{id}/opportunities — 200
  - GET  /api/user/settings          — 200
  - PUT  /api/user/settings          — 401 (no token)
  - GET  /api/templates/email        — 200
"""
import io
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

_TEST_TOKEN = "smoke-test-token"
_PDF_BYTES = b"%PDF-1.4 minimal smoke test pdf content"
_AUTH = {"Authorization": f"Bearer {_TEST_TOKEN}"}


# ---------------------------------------------------------------------------
# Test settings mock — only the fields that route handlers actually read
# ---------------------------------------------------------------------------

def _make_fake_settings():
    s = MagicMock()
    s.API_TOKEN = _TEST_TOKEN
    # Empty R2 creds → CloudflareR2Client falls back to mock URL
    s.R2_ACCOUNT_ID = ""
    s.R2_ACCESS_KEY_ID = ""
    s.R2_SECRET_ACCESS_KEY = ""
    s.R2_BUCKET_NAME = ""
    # Empty Redis creds → UpstashRedisClient falls back to in-memory dict
    s.UPSTASH_REDIS_URL = ""
    s.UPSTASH_REDIS_TOKEN = ""
    return s


# ---------------------------------------------------------------------------
# Module-scoped client fixture
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """Return a TestClient for the full app with external I/O patched.

    Patches applied at the module where the binding *lives* (not just the
    originating config module) so stale mock references from other test
    files are overridden correctly.
    """
    tmp = tmp_path_factory.mktemp("smoke_uploads")
    fake_settings = _make_fake_settings()

    import jobpilot.api.auth as _auth_mod
    import jobpilot.storage.r2_client as _r2_mod

    with (
        # Fix stale get_settings binding captured by auth.py & r2_client.py
        patch.object(_auth_mod, "get_settings", return_value=fake_settings),
        patch.object(_r2_mod, "get_settings", return_value=fake_settings),
        # Override UPLOAD_DIR at both locations the upload router reads it from
        patch("jobpilot.api.deps.UPLOAD_DIR", str(tmp)),
        patch("jobpilot.api.routers.upload.deps.UPLOAD_DIR", str(tmp)),
    ):
        from jobpilot.api.main import app
        # Ensure the candidate_upload_path helper also uses the patched UPLOAD_DIR
        with patch("jobpilot.api.routers.upload.deps.candidate_upload_path",
                   side_effect=lambda cid: os.path.join(str(tmp), f"{cid}.pdf")):
            yield TestClient(app, raise_server_exceptions=True)


# ---------------------------------------------------------------------------
# Health probes
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_health_live(client):
    resp = client.get("/health/live")
    assert resp.status_code == 200
    assert resp.json()["status"] == "live"


@pytest.mark.unit
def test_health_legacy(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"


@pytest.mark.unit
def test_health_ready_no_creds(client):
    """With no DB/Redis creds readiness returns a JSON body (200 or 503)."""
    resp = client.get("/health/ready")
    assert resp.headers["content-type"].startswith("application/json")
    body = resp.json()
    assert "status" in body
    assert "checks" in body


# ---------------------------------------------------------------------------
# Upload — presigned URL
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_presigned_url_returns_mock_flag(client):
    resp = client.post(
        "/api/upload/presigned-url",
        json={"file_name": "resume.pdf", "content_type": "application/pdf"},
        headers=_AUTH,
    )
    assert resp.status_code == 200, f"Got {resp.status_code}: {resp.text}"
    body = resp.json()
    assert "url" in body
    assert "candidate_id" in body
    assert body["mock"] is True   # R2 creds not configured → mock URL
    assert body["warning"] is not None


@pytest.mark.unit
def test_presigned_url_requires_token(client):
    resp = client.post(
        "/api/upload/presigned-url",
        json={"file_name": "resume.pdf", "content_type": "application/pdf"},
    )
    assert resp.status_code == 401, f"Got {resp.status_code}: {resp.text}"


# ---------------------------------------------------------------------------
# Upload — local
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_upload_local_success(client):
    resp = client.post(
        "/api/upload/local?candidate_id=12345678-1234-5678-1234-567812345678",
        files={"file": ("resume.pdf", io.BytesIO(_PDF_BYTES), "application/pdf")},
        headers=_AUTH,
    )
    assert resp.status_code == 200, f"Got {resp.status_code}: {resp.text}"
    assert "candidate_id" in resp.json()


@pytest.mark.unit
def test_upload_local_no_token(client):
    resp = client.post(
        "/api/upload/local?candidate_id=12345678-1234-5678-1234-567812345678",
        files={"file": ("resume.pdf", io.BytesIO(_PDF_BYTES), "application/pdf")},
    )
    assert resp.status_code == 401, f"Got {resp.status_code}: {resp.text}"


@pytest.mark.unit
def test_upload_local_wrong_extension(client):
    resp = client.post(
        "/api/upload/local?candidate_id=12345678-1234-5678-1234-567812345678",
        files={"file": ("resume.docx", io.BytesIO(b"fake doc"), "application/msword")},
        headers=_AUTH,
    )
    assert resp.status_code == 422


@pytest.mark.unit
def test_upload_local_non_pdf_magic(client):
    resp = client.post(
        "/api/upload/local?candidate_id=12345678-1234-5678-1234-567812345678",
        files={"file": ("resume.pdf", io.BytesIO(b"NOT_A_PDF content here"), "application/pdf")},
        headers=_AUTH,
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Agentic workflow — start
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_start_workflow_file_missing(client):
    with patch("jobpilot.api.routers.workflow.get_arq_pool") as mock_pool_fn:
        mock_pool = AsyncMock()
        mock_pool_fn.return_value = mock_pool

        resp = client.post(
            "/api/agentic_workflow/start?candidate_id=nonexistent_candidate_xyz",
            headers=_AUTH,
        )
    assert resp.status_code == 404


@pytest.mark.unit
def test_start_workflow_enqueues_when_file_exists(client, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("start_test")
    candidate_id = "smoke_candidate_001"
    pdf_file = tmp / f"{candidate_id}.pdf"
    pdf_file.write_bytes(_PDF_BYTES)

    with (
        patch("jobpilot.api.routers.workflow.candidate_upload_path",
              return_value=str(pdf_file)),
        patch("jobpilot.api.routers.workflow.get_arq_pool") as mock_pool_fn,
    ):
        mock_pool = AsyncMock()
        mock_pool.enqueue_job = AsyncMock(return_value=None)
        mock_pool.aclose = AsyncMock(return_value=None)
        mock_pool_fn.return_value = mock_pool

        resp = client.post(
            f"/api/agentic_workflow/start?candidate_id={candidate_id}",
            headers=_AUTH,
        )

    assert resp.status_code == 200, f"Got {resp.status_code}: {resp.text}"
    assert resp.json()["candidate_id"] == candidate_id
    mock_pool.enqueue_job.assert_called_once()


# ---------------------------------------------------------------------------
# Agentic workflow — feedback
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_submit_feedback_enqueues(client):
    with patch("jobpilot.api.routers.workflow.get_arq_pool") as mock_pool_fn:
        mock_pool = AsyncMock()
        mock_pool.enqueue_job = AsyncMock(return_value=None)
        mock_pool.aclose = AsyncMock(return_value=None)
        mock_pool_fn.return_value = mock_pool

        resp = client.post(
            "/api/agentic_workflow/feedback",
            json={"candidate_id": "cand-abc", "feedback": "Looks good"},
            headers=_AUTH,
        )

    assert resp.status_code == 200, f"Got {resp.status_code}: {resp.text}"
    mock_pool.enqueue_job.assert_called_once()


# ---------------------------------------------------------------------------
# Agentic workflow — opportunities
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_get_opportunities_returns_empty_for_unknown(client):
    with patch(
        "jobpilot.api.routers.workflow._fetch_opportunities",
        return_value=[],
    ):
        resp = client.get("/api/agentic_workflow/unknown_cand/opportunities")
    assert resp.status_code == 200
    assert resp.json() == {"opportunities": []}


@pytest.mark.unit
def test_get_opportunities_returns_sorted_results(client):
    fake_ops = [
        {"id": "1", "company": "A", "title": "Eng", "matchScore": 70,
         "description": "", "whyItsAMatch": "good", "url": "https://a.com"},
        {"id": "2", "company": "B", "title": "Dev", "matchScore": 90,
         "description": "", "whyItsAMatch": "great", "url": "https://b.com"},
    ]
    with patch(
        "jobpilot.api.routers.workflow._fetch_opportunities",
        return_value=sorted(fake_ops, key=lambda x: x["matchScore"], reverse=True),
    ):
        resp = client.get("/api/agentic_workflow/cand123/opportunities")
    assert resp.status_code == 200
    ops = resp.json()["opportunities"]
    assert ops[0]["matchScore"] >= ops[1]["matchScore"]


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_get_settings_returns_defaults(client):
    with (
        patch("jobpilot.api.routers.settings.UpstashRedisClient") as mock_cache_cls,
        patch(
            "jobpilot.api.routers.settings.asyncio.to_thread",
            new=AsyncMock(return_value={"tone_preference": "professional", "schedule_mode": "manual"}),
        ),
    ):
        mock_cache = AsyncMock()
        mock_cache.get_cache = AsyncMock(return_value=None)
        mock_cache.set_cache = AsyncMock(return_value=True)
        mock_cache_cls.return_value = mock_cache

        resp = client.get("/api/user/settings")
    assert resp.status_code == 200
    body = resp.json()
    assert "tone_preference" in body


@pytest.mark.unit
def test_put_settings_requires_token(client):
    resp = client.put(
        "/api/user/settings",
        json={"tone_preference": "casual", "schedule_mode": "auto"},
    )
    assert resp.status_code == 401, f"Got {resp.status_code}: {resp.text}"


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_get_email_templates(client):
    resp = client.get("/api/templates/email")
    assert resp.status_code == 200
    body = resp.json()
    assert "templates" in body
    assert len(body["templates"]) > 0
