"""Agentic workflow router — /api/agentic_workflow/*

Orchestrates the LangGraph pipeline lifecycle:
  - Start a new campaign run
  - Submit HITL feedback to resume a paused run
  - Query sourced job opportunities
  - Query arq job status

The API never executes the graph in-process. Every action is dispatched
to the arq worker via Redis (enqueue_job). The worker owns the
long-lived Postgres checkpointer pool.

Sync DB reads are wrapped in asyncio.to_thread so the async handlers
don't block the event loop. Mutating endpoints are rate-limited to
5 requests/minute per IP via slowapi.
"""
import asyncio
import os
import structlog

logger = structlog.get_logger(__name__)

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlmodel import select

from pydantic import BaseModel

from jobpilot.api.auth import require_api_token
from jobpilot.api.deps import candidate_upload_path, get_arq_pool
from jobpilot.api.rate_limit import RATE_WORKFLOW_MUTATE, limiter
from jobpilot.models.api import FeedbackRequest
from sqlalchemy import func

from jobpilot.schema.models import (
    AgentCampaign,
    CandidateProfile,
    OutreachThread,
    SourcedOpportunity,
    User,
)
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.storage.identity import resolve_campaign_by_thread

router = APIRouter(prefix="/api/agentic_workflow", tags=["agentic_workflow"])


@router.post("/start", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def start_workflow(request: Request, candidate_id: str):
    """Enqueue a new agentic pipeline run for an uploaded resume.

    The PDF path is resolved server-side from ``candidate_id`` — clients
    never supply a filesystem path.
    """
    file_path = candidate_upload_path(candidate_id)
    if not os.path.exists(file_path):
        raise HTTPException(
            status_code=404,
            detail="Resume not found. Upload the PDF first via /api/upload/local.",
        )

    from fastapi.security import HTTPAuthorizationCredentials
    from jobpilot.api.auth import get_optional_current_user

    auth_header = request.headers.get("authorization") or ""
    creds = (
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=auth_header[7:].strip())
        if auth_header.lower().startswith("bearer ")
        else None
    )
    current_user = get_optional_current_user(creds)
    auth_user_id = current_user.id if current_user is not None else None

    try:
        from jobpilot.deep_research.harness.governance.budget import clear_run_cancellation

        await clear_run_cancellation(candidate_id)
    except Exception:
        pass

    try:
        pool = await get_arq_pool()
        logger.info("enqueue_workflow", candidate_id=candidate_id, user_id=auth_user_id)
        await pool.enqueue_job("process_candidate", candidate_id, file_path, auth_user_id)
        await pool.aclose()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to enqueue workflow: {e}")

    return {"status": "Workflow enqueued", "candidate_id": candidate_id}


@router.post("/start_demo", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def start_workflow_demo(
    request: Request,
    candidate_id: str,
):
    """Enqueue a pipeline run using the configured demo resume (dev only).

    Requires ``DEMO_RESUME_PATH`` to be set in the environment — the endpoint
    returns 503 if the variable is absent so it is safely disabled in production
    by simply not setting the variable.

    ``candidate_id`` is required and must be the browser-generated UUID so each
    session owns its own campaign row in the DB.
    """
    from jobpilot.core.config import get_settings
    import uuid as _uuid

    config = get_settings()
    if not config.DEMO_RESUME_PATH:
        raise HTTPException(
            status_code=503,
            detail="Demo endpoint is disabled. Set DEMO_RESUME_PATH in your environment to enable it.",
        )

    # Validate candidate_id is a proper UUID (prevents path traversal / injection)
    try:
        _uuid.UUID(candidate_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="candidate_id must be a valid UUID v4.")

    pdf_path = os.path.abspath(config.DEMO_RESUME_PATH)
    if not os.path.exists(pdf_path):
        raise HTTPException(
            status_code=404,
            detail=f"Demo resume not found at DEMO_RESUME_PATH={config.DEMO_RESUME_PATH}",
        )

    from fastapi.security import HTTPAuthorizationCredentials
    from jobpilot.api.auth import get_optional_current_user

    auth_header = request.headers.get("authorization") or ""
    creds = (
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=auth_header[7:].strip())
        if auth_header.lower().startswith("bearer ")
        else None
    )
    current_user = get_optional_current_user(creds)
    auth_user_id = current_user.id if current_user is not None else None

    try:
        pool = await get_arq_pool()
        logger.info("enqueue_workflow_demo", candidate_id=candidate_id, user_id=auth_user_id)
        await pool.enqueue_job("process_candidate", candidate_id, pdf_path, auth_user_id)
        await pool.aclose()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to enqueue demo: {e}")

    return {"status": "Demo workflow enqueued", "candidate_id": candidate_id}


@router.post("/{candidate_id}/cancel", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def cancel_workflow(request: Request, candidate_id: str):
    """Set the cooperative cancellation flag for an active Deep Research run."""
    from jobpilot.api.auth import get_optional_current_user, verify_campaign_ownership
    from fastapi.security import HTTPAuthorizationCredentials
    from jobpilot.core.callbacks import emit_node_status
    from jobpilot.deep_research.harness.governance.budget import request_run_cancellation

    auth_header = request.headers.get("authorization") or ""
    creds = (
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=auth_header[7:].strip())
        if auth_header.lower().startswith("bearer ")
        else None
    )
    current_user = get_optional_current_user(creds)
    if current_user is not None:
        def _check_owner() -> None:
            db = NeonDBClient()
            with db.get_primary_session() as session:
                verify_campaign_ownership(session, candidate_id, current_user)
        await asyncio.to_thread(_check_owner)

    cancelled = await request_run_cancellation(candidate_id)
    try:
        await emit_node_status(
            candidate_id,
            "DEEP_RESEARCH_SCRAPER",
            "Cancellation requested by user",
            status="cancel_requested",
        )
    except Exception as exc:
        logger.debug("cancel_event_emit_failed", candidate_id=candidate_id, error=str(exc))

    if not cancelled:
        raise HTTPException(status_code=503, detail="Unable to record cancellation request.")

    return {"status": "cancel_requested", "candidate_id": candidate_id, "cancelled": True}


@router.post("/feedback", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def submit_hitl_feedback(request: Request, body: FeedbackRequest):
    """Submit HITL feedback to resume a paused agentic workflow.

    The worker injects the supplied values (job feedback, corrected email,
    or outreach consent) into the LangGraph persisted state and calls
    ``ainvoke(None)`` to continue from the current interrupt point.
    """
    try:
        pool = await get_arq_pool()
        await pool.enqueue_job(
            "resume_candidate",
            body.candidate_id,
            body.feedback,
            body.corrected_email,
            body.outreach_approved,
        )
        await pool.aclose()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to enqueue resume: {e}")

    return {"status": "Feedback received. Workflow resuming."}


@router.get("/{candidate_id}/status")
async def get_job_status(candidate_id: str):
    """Return the arq job lifecycle status for a candidate's pipeline run.

    Queries the arq result key stored in Redis so the frontend can poll
    without opening a WebSocket.  Possible status values:

      queued       — job is in the arq queue, not yet picked up
      in_progress  — worker has started processing
      complete     — worker finished; ``result`` contains the terminal status
      not_found    — no arq job found for this candidate (not yet enqueued)
    """
    try:
        pool = await get_arq_pool()
        # arq stores results under the key arq:result:{job_id}
        # The job_id for a named job defaults to the function name + args hash.
        # We store the candidate_id as a predictable lookup via the job's
        # kwargs; instead, we scan known arq result keys for this candidate.
        # Simpler: look up by the arq job_id == candidate_id (we set _job_id
        # when enqueueing). For now, return a best-effort status from the
        # most recent result key matching the candidate_id prefix.
        job = await pool.job(candidate_id)
        await pool.aclose()

        if job is None:
            return {"candidate_id": candidate_id, "job_status": "not_found"}

        job_status_val = await job.status()
        result_val = None
        try:
            result_val = await job.result(timeout=0)
        except Exception:
            pass

        return {
            "candidate_id": candidate_id,
            "job_status": str(job_status_val),
            "result": result_val,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


_OPPORTUNITIES_TTL = 60  # seconds — short TTL; data changes as pipeline scores jobs


def _fetch_opportunities(candidate_id: str) -> list:
    """Sync DB read — called via asyncio.to_thread."""
    db = NeonDBClient()
    with db.get_replica_session() as session:
        campaign = session.exec(
            select(AgentCampaign).where(
                AgentCampaign.langgraph_thread_id == candidate_id
            )
        ).first()
        if not campaign:
            return []

        jobs = session.exec(
            select(SourcedOpportunity).where(
                SourcedOpportunity.session_id == campaign.id
            )
        ).all()

        result = [
            {
                "id": str(job.id),
                "company": job.company,
                "title": job.title,
                "location": getattr(job, "location", "") or "",
                "salary_range": getattr(job, "salary_range", "") or "",
                "matchScore": int(job.match_score) if job.match_score else 0,
                "description": job.description,
                "whyItsAMatch": job.ai_match_rationale,
                "url": job.url,
                "searchJobId": getattr(job, "search_job_id", None) or "",
            }
            for job in jobs
        ]
        result.sort(key=lambda x: x["matchScore"], reverse=True)
        return result


@router.get("/{candidate_id}/profile")
async def get_candidate_profile(candidate_id: str):
    """Return the structured candidate profile extracted from the resume.

    Reads ``extracted_json`` directly from the LangGraph Postgres checkpoint so
    the frontend always reflects the latest extraction without a separate DB table.
    Returns 404 if the pipeline hasn't run yet or extraction hasn't completed.
    """
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from jobpilot.core.graph import build_workflow
    from jobpilot.core.config import get_settings
    from jobpilot.storage.checkpoint_pool import create_checkpoint_pool
    from jobpilot.storage.checkpoint_retry import with_checkpoint_retry

    config = get_settings()

    try:
        pool = create_checkpoint_pool(
            config.NEON_DATABASE_URL,
            min_size=1,
            max_size=2,
        )
        async with pool:
            checkpointer = AsyncPostgresSaver(pool)
            workflow = build_workflow(checkpointer=checkpointer)
            graph_config = {"configurable": {"thread_id": candidate_id}}
            snapshot = await with_checkpoint_retry(
                lambda: workflow.aget_state(graph_config),
                pool,
            )
    except ImportError:
        raise HTTPException(
            status_code=503,
            detail="Persistence layer not installed (langgraph-checkpoint-postgres).",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Checkpoint read error: {e}")

    if snapshot is None or not snapshot.values:
        raise HTTPException(
            status_code=404,
            detail="No workflow state found for this candidate. Run the pipeline first.",
        )

    extracted = snapshot.values.get("extracted_json") or {}
    status = snapshot.values.get("status", "UNKNOWN")
    report = snapshot.values.get("market_analysis_report") or ""

    # Prefer durable campaign-row copy when present (checkpoint may be pruned)
    try:
        from jobpilot.storage.identity import resolve_campaign_by_thread
        from jobpilot.storage.db_neon import NeonDBClient
        import asyncio

        def _load_campaign_report() -> str:
            db = NeonDBClient()
            with db.get_replica_session() as session:
                campaign = resolve_campaign_by_thread(session, candidate_id)
                return (campaign.market_analysis_report or "") if campaign else ""

        db_report = await asyncio.to_thread(_load_campaign_report)
        if db_report:
            report = db_report
    except Exception:
        pass

    return JSONResponse(
        content={
            "candidate_id": candidate_id,
            "pipeline_status": status,
            "profile": extracted,
            "market_analysis_report": report,
            "search_plan": snapshot.values.get("search_plan"),
            "citations": snapshot.values.get("citations") or [],
            "market_stats": snapshot.values.get("market_stats"),
            "policy_audit": snapshot.values.get("policy_audit") or [],
            "report_updated_at": snapshot.values.get("report_updated_at"),
        },
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/{candidate_id}/opportunities")
async def get_sourced_opportunities(candidate_id: str):
    """Return AI-scored job opportunities for a completed or in-progress run.

    Read-through cache: checks Upstash Redis first (60 s TTL), falls back to
    the ``SourcedOpportunity`` Neon replica table on a cache miss.  The cache
    key is invalidated automatically after TTL expires (pipeline continues
    to append new rows as scoring runs).
    """
    import json

    from jobpilot.storage.cache_upstash import UpstashRedisClient

    cache_key = f"opportunities:{candidate_id}"
    cache = UpstashRedisClient()

    _BROWSER_CACHE = "private, max-age=30"  # matches Upstash TTL (60 s) but conservative

    try:
        cached = await cache.get_cache(cache_key)
        if cached is not None:
            return JSONResponse(
                content={"opportunities": json.loads(cached)},
                headers={"Cache-Control": _BROWSER_CACHE},
            )
    except Exception:
        pass  # cache miss — proceed to DB

    try:
        opportunities = await asyncio.to_thread(_fetch_opportunities, candidate_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    try:
        await cache.set_cache(cache_key, json.dumps(opportunities), ttl=_OPPORTUNITIES_TTL)
    except Exception:
        pass  # non-fatal if cache write fails

    return JSONResponse(
        content={"opportunities": opportunities},
        headers={"Cache-Control": _BROWSER_CACHE},
    )


# ---------------------------------------------------------------------------
# Dashboard stats endpoint
# ---------------------------------------------------------------------------


def _fetch_stats(candidate_id: str) -> dict:
    """Return rich dashboard stats: funnel counts, action items, avg score, activity."""
    db = NeonDBClient()
    with db.get_replica_session() as session:
        campaign = resolve_campaign_by_thread(session, candidate_id)
        if not campaign:
            return {
                "total_sourced": 0,
                "total_reviewed": 0,
                "total_approved": 0,
                "total_drafted": 0,
                "total_applied": 0,
                "pending_review_count": 0,
                "pending_draft_count": 0,
                "avg_match_score": None,
                "campaign_status": None,
                "campaign_created_at": None,
                "recent_activity": [],
            }

        opps = session.exec(
            select(SourcedOpportunity).where(
                SourcedOpportunity.session_id == campaign.id
            )
        ).all()

        total_sourced = len(opps)
        opp_ids = [o.id for o in opps]

        scores = [o.match_score for o in opps if o.match_score is not None]
        avg_match_score = round(sum(scores) / len(scores), 1) if scores else None

        # Thread-based funnel counts
        threads: list = []
        if opp_ids:
            threads = session.exec(
                select(OutreachThread).where(
                    OutreachThread.opportunity_id.in_(opp_ids)  # type: ignore[attr-defined]
                ).order_by(OutreachThread.updated_at.desc())
            ).all()

        # Opportunities that have any thread entry = "reviewed"
        reviewed_opp_ids = {t.opportunity_id for t in threads}
        total_reviewed = len(reviewed_opp_ids)

        approved_statuses = {"HUMAN_APPROVED", "DRAFTED", "FINAL_APPROVED", "APPLIED"}
        drafted_statuses = {"DRAFTED", "FINAL_APPROVED", "APPLIED"}

        total_approved = sum(1 for t in threads if t.status in approved_statuses)
        total_drafted  = sum(1 for t in threads if t.status in drafted_statuses)
        total_applied  = sum(1 for t in threads if t.status == "APPLIED")

        # Action items: jobs without any thread = still need review
        pending_review_count = total_sourced - total_reviewed

        # Jobs approved but email not yet drafted
        pending_draft_count = sum(
            1 for t in threads if t.status == "HUMAN_APPROVED"
        )

        # Activity feed
        opp_map = {str(o.id): o for o in opps}
        recent_activity = []
        for t in threads[:5]:
            opp = opp_map.get(str(t.opportunity_id))
            if not opp:
                continue
            label = {
                "HUMAN_APPROVED": "Approved",
                "DRAFTED":        "Email Drafted",
                "FINAL_APPROVED": "Final Approved",
                "APPLIED":        "Applied",
                "REJECTED":       "Rejected",
                "SOURCED":        "Sourced",
            }.get(t.status, t.status)
            recent_activity.append({
                "timestamp": t.updated_at.replace(tzinfo=__import__("datetime").timezone.utc).isoformat() if t.updated_at else None,
                "action": f"{label}: {opp.title} at {opp.company}",
                "status": t.status,
                "url": opp.url,
            })

        return {
            "total_sourced": total_sourced,
            "total_reviewed": total_reviewed,
            "total_approved": total_approved,
            "total_drafted": total_drafted,
            "total_applied": total_applied,
            "pending_review_count": pending_review_count,
            "pending_draft_count": pending_draft_count,
            "avg_match_score": avg_match_score,
            "campaign_status": campaign.status,
            "campaign_created_at": campaign.created_at.replace(tzinfo=__import__("datetime").timezone.utc).isoformat() if campaign.created_at else None,
            "recent_activity": recent_activity,
        }


@router.get("/{candidate_id}/stats")
async def get_campaign_stats(candidate_id: str):
    """Return real dashboard stats for a candidate's active campaign."""
    try:
        stats = await asyncio.to_thread(_fetch_stats, candidate_id)
        return JSONResponse(content=stats, headers={"Cache-Control": "private, no-store"})
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# OutreachThread endpoints
# ---------------------------------------------------------------------------


class ApproveOpportunityRequest(BaseModel):
    candidate_id: str
    opportunity_id: str


class UpdateThreadRequest(BaseModel):
    status: str | None = None
    corrected_email: str | None = None


class ThreadFeedbackRequest(BaseModel):
    feedback: str
    regenerate: bool = True
    candidate_id: str | None = None


class RefineSearchRequest(BaseModel):
    candidate_id: str
    message: str
    opportunity_id: str | None = None


@router.post("/refine-search", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def refine_search_endpoint(request: Request, body: RefineSearchRequest):
    """Enqueue a campaign-level search refinement (Agent Radar chat).

    Re-runs agentic search + scoring against the existing checkpoint.
    Returns immediately; poll GET /{id}/profile for pipeline_status or
    refresh GET /opportunities when status returns to COMPLETED.
    """
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="message must not be empty")

    from jobpilot.tools.refine_search import (
        MAX_REFINE_SEARCHES,
        read_checkpoint_values,
        refine_search_count_from_state,
    )

    checkpoint = await read_checkpoint_values(body.candidate_id)
    if checkpoint is None:
        raise HTTPException(
            status_code=404,
            detail="No workflow state found for this candidate. Run the pipeline first.",
        )
    if refine_search_count_from_state(checkpoint) >= MAX_REFINE_SEARCHES:
        raise HTTPException(
            status_code=429,
            detail=f"Maximum {MAX_REFINE_SEARCHES} search refinements per campaign reached.",
        )

    try:
        pool = await get_arq_pool()
        await pool.enqueue_job(
            "refine_search",
            body.candidate_id,
            message,
            body.opportunity_id,
        )
        await pool.aclose()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to enqueue refine search: {e}")

    return {"status": "queued", "candidate_id": body.candidate_id}


def _thread_feedback_context_sync(thread_id: str) -> dict:
    """Load thread + linked opportunity for feedback/redraft."""
    import uuid

    db = NeonDBClient()
    with db.get_primary_session() as session:
        thread = session.exec(
            select(OutreachThread).where(OutreachThread.id == uuid.UUID(thread_id))
        ).first()
        if thread is None:
            return {"error": "thread_not_found"}

        opp = session.get(SourcedOpportunity, thread.opportunity_id)
        if opp is None:
            return {"error": "opportunity_not_found"}

        return {
            "thread_id": thread_id,
            "opportunity_id": str(opp.id),
            "status": thread.status,
        }


def _mark_thread_redrafting_sync(thread_id: str) -> None:
    import uuid

    db = NeonDBClient()
    with db.get_primary_session() as session:
        thread = session.exec(
            select(OutreachThread).where(OutreachThread.id == uuid.UUID(thread_id))
        ).first()
        if thread is None:
            return
        thread.status = "HUMAN_APPROVED"
        thread.updated_at = __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        )
        session.commit()


def _approve_opportunity_sync(candidate_id: str, opportunity_id: str) -> dict:
    """Create or update OutreachThread to HUMAN_APPROVED (idempotent)."""
    import uuid
    db = NeonDBClient()
    with db.get_primary_session() as session:
        # Verify opportunity belongs to this candidate's campaign
        campaign = resolve_campaign_by_thread(session, candidate_id)
        if campaign is None:
            return {"error": "campaign_not_found"}

        opp = session.exec(
            select(SourcedOpportunity).where(
                SourcedOpportunity.id == uuid.UUID(opportunity_id),
                SourcedOpportunity.session_id == campaign.id,
            )
        ).first()
        if opp is None:
            return {"error": "opportunity_not_found_in_campaign"}

        existing = session.exec(
            select(OutreachThread).where(
                OutreachThread.opportunity_id == opp.id
            )
        ).first()

        if existing:
            if existing.status == "SOURCED":
                existing.status = "HUMAN_APPROVED"
                session.commit()
            return {"thread_id": str(existing.id), "status": existing.status}

        thread = OutreachThread(
            opportunity_id=opp.id,
            status="HUMAN_APPROVED",
        )
        session.add(thread)
        session.commit()
        session.refresh(thread)
        return {"thread_id": str(thread.id), "status": thread.status}


def _fetch_threads(candidate_id: str) -> list:
    """Fetch all OutreachThreads for a candidate's campaign."""
    from datetime import timezone
    db = NeonDBClient()
    with db.get_replica_session() as session:
        campaign = resolve_campaign_by_thread(session, candidate_id)
        if campaign is None:
            return []

        opps = session.exec(
            select(SourcedOpportunity).where(
                SourcedOpportunity.session_id == campaign.id
            )
        ).all()
        opp_map = {str(o.id): o for o in opps}

        # Fetch threads for those opportunities
        opp_ids = list(opp_map.keys())
        if not opp_ids:
            return []

        import uuid
        threads = session.exec(
            select(OutreachThread).where(
                OutreachThread.opportunity_id.in_(  # type: ignore[attr-defined]
                    [uuid.UUID(oid) for oid in opp_ids]
                )
            )
        ).all()

        result = []
        for t in threads:
            opp = opp_map.get(str(t.opportunity_id))
            payload = t.generated_payload or {}
            result.append({
                "thread_id": str(t.id),
                "opportunity_id": str(t.opportunity_id),
                "company": opp.company if opp else "",
                "title": opp.title if opp else "",
                "url": opp.url if opp else "",
                "match_score": opp.match_score if opp else None,
                "status": t.status,
                "email_draft": payload.get("email_draft"),
                "corrected_email": payload.get("corrected_email"),
                "user_feedback": payload.get("user_feedback"),
                "created_at": t.created_at.replace(tzinfo=__import__("datetime").timezone.utc).isoformat() if t.created_at else None,
                "updated_at": t.updated_at.replace(tzinfo=__import__("datetime").timezone.utc).isoformat() if t.updated_at else None,
            })
        result.sort(key=lambda x: x["created_at"] or "", reverse=True)
        return result


def _update_thread_sync(thread_id: str, status: str | None, corrected_email: str | None) -> dict:
    import uuid
    from datetime import timezone
    db = NeonDBClient()
    with db.get_primary_session() as session:
        thread = session.exec(
            select(OutreachThread).where(
                OutreachThread.id == uuid.UUID(thread_id)
            )
        ).first()
        if thread is None:
            return {"error": "thread_not_found"}

        if status:
            thread.status = status
        if corrected_email:
            payload = dict(thread.generated_payload or {})
            payload["corrected_email"] = corrected_email
            thread.generated_payload = payload
        thread.updated_at = __import__("datetime").datetime.now(timezone.utc)
        session.commit()
        return {"thread_id": thread_id, "status": thread.status}


def _submit_thread_feedback_sync(thread_id: str, feedback: str) -> dict:
    import uuid

    db = NeonDBClient()
    with db.get_primary_session() as session:
        thread = session.exec(
            select(OutreachThread).where(OutreachThread.id == uuid.UUID(thread_id))
        ).first()
        if thread is None:
            return {"error": "thread_not_found"}

        payload = dict(thread.generated_payload or {})
        payload["user_feedback"] = feedback.strip()
        thread.generated_payload = payload
        thread.updated_at = __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        )
        session.commit()
        return {
            "thread_id": thread_id,
            "status": thread.status,
            "user_feedback": payload["user_feedback"],
        }


@router.post("/threads", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def approve_opportunity(request: Request, body: ApproveOpportunityRequest):
    """Create an OutreachThread (HUMAN_APPROVED) for an approved job.

    Idempotent — safe to call multiple times for the same opportunity.
    Verifies the opportunity belongs to the candidate's campaign before creating.
    """
    result = await asyncio.to_thread(
        _approve_opportunity_sync, body.candidate_id, body.opportunity_id
    )
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])

    # Swipe approval: draft email via standalone worker job (not LangGraph HITL).
    if result.get("status") == "HUMAN_APPROVED":
        try:
            pool = await get_arq_pool()
            await pool.enqueue_job(
                "draft_outreach_email",
                body.candidate_id,
                body.opportunity_id,
            )
            await pool.aclose()
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Thread created but failed to enqueue email draft: {e}",
            )

    return result


@router.get("/{candidate_id}/threads")
async def get_outreach_threads(candidate_id: str):
    """Return all OutreachThreads for a candidate, with opportunity details joined."""
    threads = await asyncio.to_thread(_fetch_threads, candidate_id)
    return {"threads": threads}


@router.put("/threads/{thread_id}", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def update_outreach_thread(
    request: Request, thread_id: str, body: UpdateThreadRequest
):
    """Update an OutreachThread lifecycle (status, corrected email)."""
    result = await asyncio.to_thread(
        _update_thread_sync, thread_id, body.status, body.corrected_email
    )
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.post("/threads/{thread_id}/feedback", dependencies=[Depends(require_api_token)])
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def submit_thread_feedback(
    request: Request, thread_id: str, body: ThreadFeedbackRequest
):
    """Store job-specific user feedback on an outreach thread.

    When ``regenerate`` is true (default), enqueues ``redraft_outreach_email``
    so the LLM revises the draft using the saved feedback.
    """
    if not body.feedback.strip():
        raise HTTPException(status_code=400, detail="feedback must not be empty")

    ctx = await asyncio.to_thread(_thread_feedback_context_sync, thread_id)
    if "error" in ctx:
        raise HTTPException(status_code=404, detail=ctx["error"])

    result = await asyncio.to_thread(
        _submit_thread_feedback_sync, thread_id, body.feedback
    )
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])

    if body.regenerate:
        candidate_id = body.candidate_id
        if not candidate_id:
            raise HTTPException(
                status_code=400,
                detail="candidate_id is required when regenerate is true",
            )
        await asyncio.to_thread(_mark_thread_redrafting_sync, thread_id)
        try:
            pool = await get_arq_pool()
            await pool.enqueue_job(
                "redraft_outreach_email",
                candidate_id,
                ctx["opportunity_id"],
            )
            await pool.aclose()
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Feedback saved but failed to enqueue redraft: {e}",
            )
        result["regenerate"] = "queued"

    return result
