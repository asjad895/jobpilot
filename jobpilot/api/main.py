"""Canonical FastAPI application entry-point.

Run locally with:
    uvicorn jobpilot.api.main:app --reload

Router layout
─────────────
  /api/upload/*                   upload.py      — PDF ingestion
  /api/agentic_workflow/*         workflow.py    — pipeline lifecycle + opportunities + status
  /ws/agentic_workflow/*/progress progress.py    — real-time state stream
  /api/user/*                     settings.py    — user preferences
  /api/templates/*                templates.py   — email tone templates
  /health/*                       health.py      — liveness + readiness probes

Rate limiting (slowapi):
  Mutating workflow endpoints   5 req/min per IP
  Upload endpoints              10 req/min per IP

The Windows selector-loop shim is applied as the very first side-effect
so psycopg can use async Postgres before any other import touches asyncio.
"""
from jobpilot.core.compat import apply_windows_selector_loop

apply_windows_selector_loop()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from jobpilot.api.middleware import RequestLoggingMiddleware
from jobpilot.api.rate_limit import limiter
from jobpilot.api.routers import auth, chat, health, integrations, progress, settings, templates, upload, workflow
from jobpilot.core.config import get_settings
from jobpilot.core.observability.logging import configure_logging

configure_logging(environment="development")

_settings = get_settings()
_origins = _settings.cors_origins_list   # parsed by Settings.cors_origins_list property

app = FastAPI(
    title="Jobpilot API",
    description=(
        "Jobpilot — Agentic Career Search and Outreach. "
        "Powered by LangGraph, FastAPI, and Neon Postgres."
    ),
    version="1.0.0",
)

# ── Rate limiting ──────────────────────────────────────────────────────────
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# ── CORS ───────────────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Request logging (outermost — logs every HTTP call with duration + candidate_id) ──
app.add_middleware(RequestLoggingMiddleware)

# ── Routers ────────────────────────────────────────────────────────────────
app.include_router(auth.router)
app.include_router(upload.router)
app.include_router(workflow.router)
app.include_router(chat.router)
app.include_router(progress.router)
app.include_router(settings.router)
app.include_router(integrations.router)
app.include_router(templates.router)
app.include_router(health.router)


@app.get("/health", tags=["health"], include_in_schema=False)
async def health_check_legacy():
    """Backward-compatible health endpoint (kept for existing monitors)."""
    return {"status": "healthy", "service": "jobpilot-api"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("jobpilot.api.main:app", host="0.0.0.0", port=8000, reload=True)
