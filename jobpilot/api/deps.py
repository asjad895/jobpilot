"""Shared API-layer dependencies and helpers.

These are imported by every router module so logic stays DRY.
"""
import os

from arq.connections import ArqRedis, create_pool
from fastapi import HTTPException

from jobpilot.core.config import get_settings

# ---------------------------------------------------------------------------
# Upload storage
# ---------------------------------------------------------------------------

UPLOAD_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "uploads")
)
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_EXTENSIONS = {".pdf"}
PDF_MAGIC = b"%PDF"


def candidate_upload_path(candidate_id: str) -> str:
    """Return the deterministic server-side file path for a candidate's resume."""
    return os.path.join(UPLOAD_DIR, f"{candidate_id}.pdf")


def validate_pdf_bytes(content: bytes) -> None:
    """Raise HTTPException if the bytes are not a valid PDF within the size limit."""
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.",
        )
    if not content.startswith(PDF_MAGIC):
        raise HTTPException(
            status_code=422,
            detail="Uploaded file does not appear to be a valid PDF.",
        )


# ---------------------------------------------------------------------------
# arq / Redis
# ---------------------------------------------------------------------------


async def get_arq_pool() -> ArqRedis:
    """Open a short-lived arq Redis connection for enqueueing a single job."""
    from arq.connections import RedisSettings

    from jobpilot.storage.upstash import normalize_arq_redis_dsn

    config = get_settings()
    try:
        dsn = normalize_arq_redis_dsn(config.UPSTASH_REDIS_URL)
        redis_settings = RedisSettings.from_dsn(dsn) if dsn else RedisSettings()
    except Exception:
        redis_settings = RedisSettings()
    return await create_pool(redis_settings)
