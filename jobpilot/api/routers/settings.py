"""Settings router — /api/user/*

Per-user preferences (tone_preference, schedule_mode), scoped by candidate_id.

Identity resolution chain:
    candidate_id (frontend sessionStorage key)
        → AgentCampaign.langgraph_thread_id
        → AgentCampaign.user_id
        → User row

Templates are GLOBAL (same for all users); only the selected template_id
(User.tone_preference) is per-user.  GET /api/templates/email serves the
full registry with a 1-hour Cache-Control header — no per-user variance.

If no candidate_id is supplied (or pipeline has not run yet), defaults are
returned and writes are no-ops.  We never create placeholder User rows here
— the canonical user creation path is critic_node → upsert_user_campaign_profile().
"""
import asyncio
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlmodel import select

from jobpilot.api.auth import require_api_token
from jobpilot.schema.models import AgentCampaign, User
from jobpilot.storage.cache_upstash import UpstashRedisClient
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.storage.email_validation import is_valid_email, normalize_email
from jobpilot.storage.identity import (
    list_campaigns_by_email,
    resolve_campaign_by_thread,
    resolve_latest_campaign_by_email,
    resolve_user_by_thread,
)
from jobpilot.storage.user_data import delete_all_data_for_candidate, invalidate_caches_for_threads

router = APIRouter(prefix="/api/user", tags=["settings"])

_CACHE_TTL = 3600  # 1 hour


# ---------------------------------------------------------------------------
# Lightweight user status — called once at app load
# ---------------------------------------------------------------------------


def _read_user_status(candidate_id: str) -> dict:
    """Return minimal flags needed for global app state.

    Never reads the LangGraph checkpoint — only checks the DB tables.
    Called once on app mount via UserContext; all pages react to the result.
    """
    db = NeonDBClient()
    with db.get_replica_session() as session:
        campaign = resolve_campaign_by_thread(session, candidate_id)
        if not campaign:
            return {
                "has_campaign": False,
                "has_profile": False,
                "campaign_status": None,
                "user_name": None,
                "user_email": None,
            }

        user = resolve_user_by_thread(session, candidate_id)
        from jobpilot.schema.models import CandidateProfile
        profile = session.exec(
            select(CandidateProfile).where(
                CandidateProfile.user_id == campaign.user_id
            )
        ).first() if campaign.user_id else None

        return {
            "has_campaign": True,
            "has_profile": profile is not None,
            "campaign_status": campaign.status,
            "user_name": user.name if user else None,
            "user_email": user.email if user else None,
        }


def _restore_session_by_email(email: str) -> dict:
    """Look up the latest campaign for a resume email (cross-browser restore)."""
    normalized = normalize_email(email)
    if not is_valid_email(normalized):
        return {
            "found": False,
            "candidate_id": None,
            "has_campaign": False,
            "has_profile": False,
            "campaign_status": None,
            "user_name": None,
            "user_email": None,
            "error": "invalid_email_format",
        }

    db = NeonDBClient()
    with db.get_replica_session() as session:
        campaign = resolve_latest_campaign_by_email(session, normalized)
        if campaign is None:
            return {
                "found": False,
                "candidate_id": None,
                "has_campaign": False,
                "has_profile": False,
                "campaign_status": None,
                "user_name": None,
                "user_email": normalized,
            }

        candidate_id = campaign.langgraph_thread_id
        status = _read_user_status(candidate_id)
        return {
            "found": True,
            "candidate_id": candidate_id,
            **status,
        }


@router.get("/restore")
async def restore_session_by_email(
    email: str = Query(..., description="Resume email used to reconnect a prior session"),
):
    """Restore the latest campaign for a returning user (email-based persistence).

    The frontend stores the resume email in localStorage after the first successful
    pipeline run, and calls this endpoint on later visits to recover the
    LangGraph ``candidate_id`` (``langgraph_thread_id``).
    """
    try:
        result = await asyncio.to_thread(_restore_session_by_email, email)
        if result.get("error") == "invalid_email_format":
            raise HTTPException(
                status_code=400,
                detail="Enter a valid email address (same as on your resume).",
            )
        return JSONResponse(content=result, headers={"Cache-Control": "private, no-store"})
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sessions")
async def list_user_campaigns(
    email: str = Query(..., description="Account email used to list all prior research sessions"),
):
    """List ALL research sessions for a returning user, newest-first.

    Served at both ``/api/user/sessions`` (canonical) and ``/api/user/campaigns``
    (legacy alias). Returns an empty list when the email is unknown — never 404.
    """
    def _fetch() -> list[dict]:
        normalized = normalize_email(email)
        if not is_valid_email(normalized):
            return []
        db = NeonDBClient()
        with db.get_replica_session() as session:
            campaigns = list_campaigns_by_email(session, normalized)
            return [
                {
                    "candidate_id": c.langgraph_thread_id,
                    "title": getattr(c, "title", None) or c.prompt,
                    "status": c.status,
                    "schedule_mode": c.schedule_mode,
                    "created_at": c.created_at.replace(tzinfo=__import__("datetime").timezone.utc).isoformat() if c.created_at else None,
                    "prompt": c.prompt,
                }
                for c in campaigns
            ]

    try:
        items = await asyncio.to_thread(_fetch)
        return JSONResponse(
            content={"sessions": items, "campaigns": items, "count": len(items)},
            headers={"Cache-Control": "private, no-store"},
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))



@router.get("/status")
async def get_user_status(
    candidate_id: str = Query(..., description="Browser session UUID"),
):
    """Lightweight status check called once on app load.

    Returns flags that drive the global UserContext — no per-page DB calls needed.
    Response is intentionally not cached (changes as pipeline progresses).
    """
    try:
        status = await asyncio.to_thread(_read_user_status, candidate_id)
        return JSONResponse(content=status, headers={"Cache-Control": "private, no-store"})
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

_DEFAULT_SETTINGS = {"tone_preference": "professional", "schedule_mode": "manual"}


class SettingsUpdate(BaseModel):
    tone_preference: str
    schedule_mode: str
    candidate_id: Optional[str] = None


class ClearUserDataRequest(BaseModel):
    candidate_id: str
    confirm_email: str


# ---------------------------------------------------------------------------
# Sync DB helpers (called via asyncio.to_thread)
# ---------------------------------------------------------------------------


def _read_settings_from_db(candidate_id: str | None) -> dict:
    """Return settings for the user resolved from candidate_id.

    Falls back to defaults when:
    - candidate_id is None (no active session)
    - no AgentCampaign exists yet for this candidate_id (pipeline not started)
    - no User row exists (critic_node hasn't run yet)

    Never creates placeholder rows.
    """
    if not candidate_id:
        return dict(_DEFAULT_SETTINGS)

    db = NeonDBClient()
    with db.get_replica_session() as session:
        user = resolve_user_by_thread(session, candidate_id)
        if not user:
            return dict(_DEFAULT_SETTINGS)

        campaign = resolve_campaign_by_thread(session, candidate_id)
        return {
            "tone_preference": user.tone_preference,
            "schedule_mode": campaign.schedule_mode if campaign else "manual",
        }


def _write_settings_to_db(
    candidate_id: str | None,
    tone_preference: str,
    schedule_mode: str,
) -> bool:
    """Persist settings to the correct user resolved from candidate_id.

    Returns True on success, False when the user does not exist yet
    (pipeline has not run — caller should not treat this as an error).
    Never creates placeholder User rows.
    """
    if not candidate_id:
        return False

    db = NeonDBClient()
    with db.get_primary_session() as session:
        user = resolve_user_by_thread(session, candidate_id)
        if not user:
            # Pipeline hasn't run yet — no user to update; return gracefully
            return False

        user.tone_preference = tone_preference

        campaign = resolve_campaign_by_thread(session, candidate_id)
        if campaign:
            campaign.schedule_mode = schedule_mode

        session.commit()
        return True


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------


@router.get("/settings")
async def get_user_settings(
    candidate_id: Optional[str] = Query(
        default=None,
        description="Session key from resume upload (= LangGraph thread_id)",
    )
):
    """Return settings for the user resolved from candidate_id.

    Response is cached per candidate in Upstash (1 hour TTL).
    Returns defaults when the candidate_id has no associated user yet.
    """
    _NO_STORE = {"Cache-Control": "private, no-store"}
    cache_key = f"user_settings:{candidate_id or 'anon'}"
    try:
        cache = UpstashRedisClient()
        cached = await cache.get_cache(cache_key)
        if cached:
            return JSONResponse(content=json.loads(cached), headers=_NO_STORE)

        result = await asyncio.to_thread(_read_settings_from_db, candidate_id)
        await cache.set_cache(cache_key, json.dumps(result), ttl=_CACHE_TTL)
        return JSONResponse(content=result, headers=_NO_STORE)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/settings", dependencies=[Depends(require_api_token)])
async def update_user_settings(settings: SettingsUpdate):
    """Persist updated preferences for the user identified by candidate_id.

    If the user does not exist yet (pipeline not run), returns 202 Accepted
    with a message instead of 500, so the frontend can proceed without error.
    Invalidates the per-candidate cache on success.
    """
    try:
        saved = await asyncio.to_thread(
            _write_settings_to_db,
            settings.candidate_id,
            settings.tone_preference,
            settings.schedule_mode,
        )

        cache_key = f"user_settings:{settings.candidate_id or 'anon'}"
        cache = UpstashRedisClient()

        if saved:
            await cache.delete_cache(cache_key)
            return {"status": "success"}
        else:
            # User does not exist yet — pipeline hasn't run.
            # Return 202 so the frontend knows it was accepted but not persisted.
            return {
                "status": "deferred",
                "detail": "No pipeline run found for this candidate_id. "
                          "Settings will apply after the first upload + run.",
            }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _clear_user_data_sync(candidate_id: str, confirm_email: str) -> dict:
    """Verify confirm_email matches the user, then delete all rows."""
    normalized = normalize_email(confirm_email)
    if not is_valid_email(normalized):
        return {"error": "invalid_email_format"}

    db = NeonDBClient()
    with db.get_replica_session() as session:
        user = resolve_user_by_thread(session, candidate_id)
        if user is None:
            return {"deleted": False, "reason": "no_user", "thread_ids": []}
        if normalize_email(user.email) != normalized:
            return {"error": "email_mismatch"}

    return delete_all_data_for_candidate(candidate_id)


@router.post("/clear-data", dependencies=[Depends(require_api_token)])
async def clear_user_data(body: ClearUserDataRequest):
    """Delete all persisted data for the user tied to ``candidate_id``.

    Requires ``confirm_email`` to match the account email (same as resume login).
    LangGraph checkpoints are not deleted here — run ``reset_db --langgraph`` in
    dev or add a checkpoint purge job for production.
    """
    result = await asyncio.to_thread(
        _clear_user_data_sync, body.candidate_id, body.confirm_email
    )
    if result.get("error") == "invalid_email_format":
        raise HTTPException(status_code=400, detail="Invalid email format.")
    if result.get("error") == "email_mismatch":
        raise HTTPException(
            status_code=403,
            detail="Confirmation email does not match your account login email.",
        )

    thread_ids = result.get("thread_ids") or []
    if thread_ids:
        try:
            await invalidate_caches_for_threads(thread_ids)
        except Exception:
            pass

    return result


# ---------------------------------------------------------------------------
# Configurable Deep Research Policy (Hard Rules, Tool Controls & Recommendations)
# ---------------------------------------------------------------------------

_POLICY_TTL = 60 * 60 * 24 * 30  # 30 days


def _policy_cache_key(scope_key: str) -> str:
    return f"user_policy:{scope_key}"


async def _resolve_policy_scope(candidate_id: Optional[str]) -> str:
    cid = (candidate_id or "").strip()
    if not cid:
        return "default"
    try:
        def _lookup() -> Optional[str]:
            db = NeonDBClient()
            with db.get_replica_session() as session:
                user = resolve_user_by_thread(session, cid)
                return str(user.id) if user else None

        uid = await asyncio.to_thread(_lookup)
        if uid:
            return uid
    except Exception:
        pass
    return cid


class PolicyUpdateRequest(BaseModel):
    candidate_id: Optional[str] = None
    tools: Optional[dict] = None
    filters: Optional[dict] = None
    agent: Optional[dict] = None
    budget: Optional[dict] = None


@router.get("/policy")
async def get_user_policy(candidate_id: Optional[str] = Query(default=None)):
    """Return the user's effective Deep Research policy."""
    from jobpilot.deep_research.harness.governance.policy import compile_effective_policy

    scope = await _resolve_policy_scope(candidate_id)
    raw = await UpstashRedisClient().get_cache(_policy_cache_key(scope))
    stored = json.loads(raw) if raw else {}
    effective = compile_effective_policy(user_policy=stored)
    return JSONResponse(
        content={"policy": effective.model_dump(), "scope": scope},
        headers={"Cache-Control": "private, no-store"},
    )


@router.put("/policy", dependencies=[Depends(require_api_token)])
async def save_user_policy(payload: PolicyUpdateRequest):
    """Validate (via monotonic PolicyCompiler) and save the user's policy."""
    from jobpilot.deep_research.harness.governance.policy import compile_effective_policy

    scope = await _resolve_policy_scope(payload.candidate_id)
    user_layer = {
        k: v
        for k, v in {
            "tools": payload.tools,
            "filters": payload.filters,
            "agent": payload.agent,
            "budget": payload.budget,
        }.items()
        if isinstance(v, dict)
    }
    effective = compile_effective_policy(user_policy=user_layer)
    await UpstashRedisClient().set_cache(
        _policy_cache_key(scope),
        json.dumps(effective.model_dump()),
        ttl=_POLICY_TTL,
    )
    return {"status": "saved", "policy": effective.model_dump()}


@router.get("/policy/recommendations")
async def get_policy_recommendations(candidate_id: Optional[str] = Query(default=None)):
    """Generate HITL policy recommendations from recent outreach/swipe activity."""
    from jobpilot.deep_research.harness.governance.policy import (
        compile_effective_policy,
        recommend_policy_updates,
    )
    from jobpilot.schema.models import OutreachThread, SourcedOpportunity

    scope = await _resolve_policy_scope(candidate_id)
    raw = await UpstashRedisClient().get_cache(_policy_cache_key(scope))
    effective = compile_effective_policy(user_policy=json.loads(raw) if raw else {})

    events: list[dict] = []
    cid = (candidate_id or "").strip()
    if cid:
        try:
            def _load_events() -> list[dict]:
                db = NeonDBClient()
                with db.get_replica_session() as session:
                    campaign = resolve_campaign_by_thread(session, cid)
                    if not campaign:
                        return []
                    rows = session.exec(
                        select(OutreachThread, SourcedOpportunity)
                        .join(
                            SourcedOpportunity,
                            OutreachThread.opportunity_id == SourcedOpportunity.id,
                        )
                        .where(SourcedOpportunity.session_id == campaign.id)
                    ).all()
                    out = []
                    for thread, opp in rows:
                        status_upper = (thread.status or "").upper()
                        action = (
                            "reject"
                            if status_upper == "REJECTED"
                            else "approve"
                            if status_upper in {"HUMAN_APPROVED", "DRAFTED", "FINAL_APPROVED", "APPLIED"}
                            else ""
                        )
                        if action:
                            out.append(
                                {
                                    "action": action,
                                    "company": opp.company or "",
                                    "location": opp.location or "",
                                    "source": opp.platform or "",
                                }
                            )
                    return out

            events = await asyncio.to_thread(_load_events)
        except Exception:
            events = []

    recs = recommend_policy_updates(events, effective)
    return {"recommendations": [r.model_dump() for r in recs]}
