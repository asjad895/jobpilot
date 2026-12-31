"""Upload router — /api/upload/*

Handles resume PDF ingestion via two paths:
  - Local disk upload (dev / no-R2)
  - Presigned R2 URL (production direct-to-CDN upload)

Clients receive only a candidate_id back; filesystem paths are never exposed.
Endpoints are rate-limited to 10 requests/minute per IP.
"""
import os
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile

from jobpilot.api.auth import require_api_token
import jobpilot.api.deps as deps
from jobpilot.api.deps import ALLOWED_EXTENSIONS, UPLOAD_DIR, validate_pdf_bytes
from jobpilot.api.rate_limit import RATE_UPLOAD, limiter
from jobpilot.models.api import UploadRequest
from jobpilot.storage.r2_client import CloudflareR2Client

router = APIRouter(prefix="/api/upload", tags=["upload"])


@router.post("/presigned-url", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_UPLOAD)
async def get_presigned_url(request: Request, body: UploadRequest):
    """Generate a presigned R2 URL for direct-to-storage upload.

    The R2 key is server-generated and namespaced under ``resumes/`` to prevent
    path traversal or key collisions.
    """
    try:
        candidate_id = uuid.uuid4().hex
        safe_key = f"resumes/{candidate_id}.pdf"
        r2 = CloudflareR2Client()
        r2_response = r2.generate_presigned_url(safe_key)
        return {
            "url": r2_response["url"],
            "file_name": safe_key,
            "candidate_id": candidate_id,
            "mock": r2_response["mock"],
            "warning": r2_response["warning"],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/local", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_UPLOAD)
async def upload_file_locally(
    request: Request,
    file: UploadFile = File(...),
    candidate_id: str = Query(..., description="Browser session UUID from the frontend"),
):
    """Upload a resume PDF directly to the API server (dev / R2-less path).

    The ``candidate_id`` is supplied by the frontend session — never generated
    server-side — so the same id flows through upload, LangGraph, and DB.
    """
    import uuid as _uuid

    try:
        _uuid.UUID(candidate_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="candidate_id must be a valid UUID.")

    # Path safety — only hex digits and hyphens allowed
    if not all(c in "0123456789abcdefABCDEF-" for c in candidate_id):
        raise HTTPException(status_code=400, detail="Invalid candidate_id characters.")

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail=f"Only PDF files are accepted (got '{ext}').",
        )

    content = await file.read()
    validate_pdf_bytes(content)

    # Use client-supplied session UUID — do not generate a new id here
    os.makedirs(deps.UPLOAD_DIR, exist_ok=True)

    with open(deps.candidate_upload_path(candidate_id), "wb") as f:
        f.write(content)

    return {"message": "File uploaded successfully", "candidate_id": candidate_id}


@router.post("/job-input", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_UPLOAD)
async def upload_job_input(
    request: Request,
    url_or_text: str | None = Query(default=None, description="Job posting URL or pasted text"),
    file: UploadFile | None = File(default=None),
):
    """Ingest a job URL, screenshot image, or pasted text via the v2.6 input router."""
    from jobpilot.deep_research.harness.tools.input_router import classify_user_input
    from jobpilot.deep_research.harness.tools.url_fetch import URLFetchTool
    from jobpilot.deep_research.harness.tools.vision_ingest import extract_job_from_screenshot

    content_bytes: bytes | None = None
    filename: str | None = None
    if file is not None:
        filename = file.filename or ""
        content_bytes = await file.read()

    kind = classify_user_input(
        text=url_or_text,
        filename=filename,
        content_bytes=content_bytes,
    )

    try:
        if kind == "image" and content_bytes:
            extracted = await extract_job_from_screenshot(content_bytes)
            return {"kind": "image", "items": [extracted]}

        if kind == "url" and url_or_text:
            items = await URLFetchTool().fetch(url_or_text.strip())
            return {"kind": "url", "items": items}

        if kind == "file" and content_bytes and (filename or "").lower().endswith(".pdf"):
            import tempfile
            from jobpilot.tools.resume_extract import extract_resume_text

            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
                tmp.write(content_bytes)
                tmp_path = tmp.name
            try:
                pdf_text = extract_resume_text(tmp_path)
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            return {
                "kind": "file",
                "items": [
                    {
                        "title": filename or "Uploaded PDF",
                        "company": "User Upload",
                        "description": pdf_text[:4000],
                        "source": "user:pdf",
                    }
                ],
            }

        return {
            "kind": kind,
            "items": [
                {
                    "title": "Pasted Job Description",
                    "company": "User Input",
                    "description": (url_or_text or "").strip()[:4000],
                    "source": "user:text",
                }
            ]
            if (url_or_text or "").strip()
            else [],
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
