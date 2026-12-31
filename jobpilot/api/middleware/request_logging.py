"""HTTP request logging middleware — structured access logs for every API call."""

import time

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = structlog.get_logger("jobpilot.api.access")

# Health probes are polled frequently — log at debug to avoid noise
_QUIET_PATHS = frozenset({"/health", "/health/live", "/health/ready"})


def _extract_candidate_id(request: Request) -> str | None:
    """Pull candidate_id from path (/api/agentic_workflow/{id}/...) or query string."""
    qp = request.query_params.get("candidate_id")
    if qp:
        return qp

    parts = request.url.path.strip("/").split("/")
    # .../agentic_workflow/{candidate_id}/opportunities
    for i, part in enumerate(parts):
        if part == "agentic_workflow" and i + 1 < len(parts):
            nxt = parts[i + 1]
            if nxt not in ("feedback", "start", "start_demo", "threads"):
                return nxt
    # .../ws/agentic_workflow/{candidate_id}/progress
    if "agentic_workflow" in parts:
        idx = parts.index("agentic_workflow")
        if idx + 1 < len(parts):
            return parts[idx + 1]
    return None


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Log method, path, status, duration, and candidate_id for every HTTP request."""

    async def dispatch(self, request: Request, call_next) -> Response:
        start = time.perf_counter()
        candidate_id = _extract_candidate_id(request)
        client_ip = request.client.host if request.client else None

        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            logger.error(
                "http_request_failed",
                method=request.method,
                path=request.url.path,
                query=str(request.query_params) or None,
                duration_ms=duration_ms,
                client_ip=client_ip,
                candidate_id=candidate_id,
            )
            raise

        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        path = request.url.path
        log = logger.debug if path in _QUIET_PATHS else logger.info

        log(
            "http_request",
            method=request.method,
            path=path,
            status_code=response.status_code,
            duration_ms=duration_ms,
            client_ip=client_ip,
            candidate_id=candidate_id,
        )
        return response
