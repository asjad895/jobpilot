"""Backward-compatibility shim.

The monolithic routes.py has been split into semantic router modules under
``jobpilot/api/routers/``.  Import from there going forward:

    from jobpilot.api.routers.upload   import router as upload_router
    from jobpilot.api.routers.workflow import router as workflow_router
    ...

This file re-exports a combined ``router`` for any code that still imports
``from jobpilot.api.routes import router``.

Also re-exports shared helpers so existing tests importing from here continue
to work without changes.
"""
from fastapi import APIRouter

from jobpilot.api.routers import upload, workflow, progress, settings, templates
from jobpilot.api.deps import (  # noqa: F401 — re-exported for tests
    UPLOAD_DIR,
    MAX_UPLOAD_BYTES,
    ALLOWED_EXTENSIONS,
    PDF_MAGIC,
    candidate_upload_path as _candidate_upload_path,
    validate_pdf_bytes as _validate_pdf_bytes,
)

# Re-expose private-named helpers that tests import directly
_candidate_upload_path = _candidate_upload_path  # noqa: F811
_validate_pdf_bytes = _validate_pdf_bytes        # noqa: F811

router = APIRouter()
for _r in (upload.router, workflow.router, progress.router, settings.router, templates.router):
    router.include_router(_r)
