"""Templates router — /api/templates/*

Serves the email-drafting template registry to the frontend.
Templates are registered at module load time as a singleton; this
endpoint is read-only and requires no auth.
"""
from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api/templates", tags=["templates"])

_TEMPLATES_CACHE_MAX_AGE = 3600  # 1 hour — registry is immutable at runtime


@router.get("/email")
async def get_email_templates():
    """Return all registered email outreach tone templates.

    The template registry is an immutable in-process singleton, so responses
    are safe to cache for one hour (``Cache-Control: public, max-age=3600``).
    """
    try:
        from jobpilot.intelligence.templates import email_template_registry

        return JSONResponse(
            content={"templates": email_template_registry.list_templates()},
            headers={"Cache-Control": f"public, max-age={_TEMPLATES_CACHE_MAX_AGE}"},
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
