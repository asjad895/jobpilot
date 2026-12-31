"""Identity resolution — single source of truth for user scoping.

All DB write paths (critic_node, scorer, composer) call these helpers
instead of doing their own select(User).limit(1) queries.

Every function is synchronous so it can be called via asyncio.to_thread
from async LangGraph nodes or async FastAPI handlers without blocking
the event loop.

Scoping model:
    candidate_id (= LangGraph thread_id, held by the frontend in sessionStorage)
        → AgentCampaign.langgraph_thread_id
        → AgentCampaign.user_id
        → User row
"""
from __future__ import annotations

import structlog
from sqlalchemy import desc
from sqlmodel import Session, select

from jobpilot.schema.models import (
    AgentCampaign,
    CandidateProfile,
    SourcedOpportunity,
    User,
)
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.storage.email_validation import is_valid_email, normalize_email

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Read helpers  (accept an open Session so callers control transactions)
# ---------------------------------------------------------------------------


def resolve_campaign_by_thread(
    session: Session, thread_id: str
) -> AgentCampaign | None:
    """Return the AgentCampaign whose langgraph_thread_id matches thread_id."""
    return session.exec(
        select(AgentCampaign).where(
            AgentCampaign.langgraph_thread_id == thread_id
        )
    ).first()


def resolve_user_by_thread(session: Session, thread_id: str) -> User | None:
    """Return the User who owns the campaign identified by thread_id."""
    campaign = resolve_campaign_by_thread(session, thread_id)
    if campaign is None:
        return None
    return session.get(User, campaign.user_id)


def resolve_latest_campaign_by_email(
    session: Session, email: str
) -> AgentCampaign | None:
    """Return the most recent AgentCampaign for a user identified by email."""
    normalized = normalize_email(email)
    if not is_valid_email(normalized):
        return None

    user = session.exec(select(User).where(User.email == normalized)).first()
    if user is None:
        return None

    return session.exec(
        select(AgentCampaign)
        .where(AgentCampaign.user_id == user.id)
        .order_by(desc(AgentCampaign.created_at))
    ).first()


def list_campaigns_by_email(
    session: Session, email: str
) -> list[AgentCampaign]:
    """Return ALL AgentCampaign rows for a user identified by email, newest-first.

    Returns an empty list when the email is invalid or the user has no prior
    campaigns.  Never raises — safe to call from an async handler via
    ``asyncio.to_thread``.
    """
    normalized = normalize_email(email)
    if not is_valid_email(normalized):
        return []

    user = session.exec(select(User).where(User.email == normalized)).first()
    if user is None:
        return []

    return list(
        session.exec(
            select(AgentCampaign)
            .where(AgentCampaign.user_id == user.id)
            .order_by(desc(AgentCampaign.created_at))
        ).all()
    )


# ---------------------------------------------------------------------------
# Write helper  (opens its own primary session)
# ---------------------------------------------------------------------------


def upsert_user_campaign_profile(
    thread_id: str,
    pdf_path: str,
    extracted_json: dict,
    authenticated_user_id: str | None = None,
) -> str:
    """Persist AgentCampaign + CandidateProfile scoped to the owning User.

    Identity model:
      - When `authenticated_user_id` is supplied (preferred / real auth flow),
        ALL rows are attached strictly to that `User.id`. The email extracted
        from the PDF is stored ONLY on `CandidateProfile.email` (contact info
        for outreach drafts) — it NEVER creates, looks up, or reassigns a User!
      - When `authenticated_user_id` is None (legacy anonymous/dev flow),
        falls back to resolving/creating `User` by normalized resume email.
    """
    import uuid as _uuid

    resume_email: str = normalize_email(
        extracted_json.get("email") or extracted_json.get("Email") or ""
    )
    valid_resume_email = is_valid_email(resume_email)
    name: str = extracted_json.get("name") or extracted_json.get("Name") or ""

    db = NeonDBClient()
    with db.get_primary_session() as session:
        user: User | None = None

        # ── 1. Resolve User (auth UUID wins — never hijack by PDF email) ─
        if authenticated_user_id:
            try:
                auth_uuid = _uuid.UUID(str(authenticated_user_id))
                user = session.get(User, auth_uuid)
            except ValueError:
                logger.warning("invalid_authenticated_user_id", user_id=authenticated_user_id)
            if user is None:
                raise ValueError(f"Authenticated user {authenticated_user_id!r} not found")
            # Enrich empty optional profile fields only (never overwrite login email)
            if name and not user.name:
                user.name = name
            if extracted_json.get("phone") and not user.phone:
                user.phone = extracted_json.get("phone")
            if extracted_json.get("location") and not user.location:
                user.location = extracted_json.get("location")
            session.commit()
            logger.info("user_resolved_from_auth", user_id=str(user.id))
        else:
            if not valid_resume_email:
                raise ValueError(f"Cannot persist identity: invalid email {resume_email!r}")

            user = session.exec(
                select(User).where(User.email == resume_email)
            ).first()

            if user is None:
                user = User(
                    email=resume_email,
                    name=name,
                    phone=extracted_json.get("phone"),
                    location=extracted_json.get("location"),
                )
                session.add(user)
                session.commit()
                session.refresh(user)
                logger.info("user_created", email=resume_email, user_id=str(user.id))
            else:
                if name and not user.name:
                    user.name = name
                if extracted_json.get("phone") and not user.phone:
                    user.phone = extracted_json.get("phone")
                if extracted_json.get("location") and not user.location:
                    user.location = extracted_json.get("location")
                session.commit()
                logger.info("user_found", email=resume_email, user_id=str(user.id))

        contact_email = resume_email if valid_resume_email else (user.email or None)

        # ── 2. Upsert AgentCampaign ──────────────────────────────────────
        campaign = resolve_campaign_by_thread(session, thread_id)
        if campaign is None:
            campaign = AgentCampaign(
                user_id=user.id,
                langgraph_thread_id=thread_id,
                base_resume_path=pdf_path,
            )
            session.add(campaign)
            session.commit()
            session.refresh(campaign)
            logger.info("campaign_created", thread_id=thread_id)
        else:
            # Ensure FK is correct in case user was merged
            if campaign.user_id != user.id:
                campaign.user_id = user.id
                session.commit()

        # ── 3. Upsert CandidateProfile ───────────────────────────────────
        # Deactivate any older profiles for this user so only one is active
        old_profiles = session.exec(
            select(CandidateProfile).where(
                CandidateProfile.user_id == user.id,
                CandidateProfile.is_active == True,  # noqa: E712
                CandidateProfile.langgraph_thread_id != thread_id,
            )
        ).all()
        for old in old_profiles:
            old.is_active = False
        if old_profiles:
            session.commit()

        profile = session.exec(
            select(CandidateProfile).where(
                CandidateProfile.langgraph_thread_id == thread_id
            )
        ).first()

        profile_data = dict(
            user_id=user.id,
            langgraph_thread_id=thread_id,
            is_active=True,
            name=extracted_json.get("name"),
            email=contact_email,
            phone=extracted_json.get("phone"),
            location=extracted_json.get("location"),
            linkedin_url=extracted_json.get("linkedin_url"),
            github_url=extracted_json.get("github_url"),
            portfolio_url=extracted_json.get("portfolio_url"),
            summary=extracted_json.get("summary"),
            seniority_level=extracted_json.get("seniority_level"),
            total_years_experience=extracted_json.get("total_years_experience"),
            skills=extracted_json.get("skills") or [],
            experience=[
                e.model_dump() if hasattr(e, "model_dump") else dict(e)
                for e in (extracted_json.get("experience") or [])
            ],
            projects=[
                p.model_dump() if hasattr(p, "model_dump") else dict(p)
                for p in (extracted_json.get("projects") or [])
            ],
            education=[
                e.model_dump() if hasattr(e, "model_dump") else dict(e)
                for e in (extracted_json.get("education") or [])
            ],
            certifications=[
                c.model_dump() if hasattr(c, "model_dump") else dict(c)
                for c in (extracted_json.get("certifications") or [])
            ],
            languages=extracted_json.get("languages") or [],
            target_roles=extracted_json.get("target_roles") or [],
            industries=extracted_json.get("industries") or [],
        )

        if profile is None:
            profile = CandidateProfile(**profile_data)
            session.add(profile)
        else:
            for key, val in profile_data.items():
                setattr(profile, key, val)

        session.commit()
        logger.info(
            "profile_upserted",
            thread_id=thread_id,
            user_id=str(user.id),
            seniority=extracted_json.get("seniority_level"),
        )

        return str(user.id)


def save_campaign_market_report(thread_id: str, report_markdown: str) -> bool:
    """Persist the AI Career Coach report onto AgentCampaign (optional column).

    Returns True when a campaign row was updated. Never raises to callers —
    report generation should not fail the pipeline if DB write flakes.
    """
    if not thread_id or not (report_markdown or "").strip():
        return False
    try:
        db = NeonDBClient()
        with db.get_primary_session() as session:
            campaign = resolve_campaign_by_thread(session, thread_id)
            if campaign is None:
                logger.warning(
                    "campaign_report_no_campaign",
                    thread_id=thread_id,
                )
                return False
            campaign.market_analysis_report = report_markdown
            session.add(campaign)
            session.commit()
            logger.info(
                "campaign_report_saved",
                thread_id=thread_id,
                report_len=len(report_markdown),
            )
            return True
    except Exception as e:
        logger.error(
            "campaign_report_save_failed",
            thread_id=thread_id,
            error=str(e),
        )
        return False


# ---------------------------------------------------------------------------
# Convenience: fetch active profile by thread_id (read replica)
# ---------------------------------------------------------------------------


def fetch_active_profile(thread_id: str) -> CandidateProfile | None:
    """Return the active CandidateProfile for a given thread (replica read)."""
    db = NeonDBClient()
    with db.get_replica_session() as session:
        return session.exec(
            select(CandidateProfile).where(
                CandidateProfile.langgraph_thread_id == thread_id,
                CandidateProfile.is_active == True,  # noqa: E712
            )
        ).first()


def fetch_sourced_opportunity(
    session: Session, thread_id: str, company: str, title: str
) -> SourcedOpportunity | None:
    """Find a SourcedOpportunity by campaign + approximate company/title match."""
    campaign = resolve_campaign_by_thread(session, thread_id)
    if campaign is None:
        return None

    # Exact match first
    opp = session.exec(
        select(SourcedOpportunity).where(
            SourcedOpportunity.session_id == campaign.id,
            SourcedOpportunity.company == company,
            SourcedOpportunity.title == title,
        )
    ).first()
    if opp:
        return opp

    # Fuzzy: company contains or title contains (covers minor casing diffs)
    company_lower = company.lower()
    title_lower = title.lower()
    candidates = session.exec(
        select(SourcedOpportunity).where(
            SourcedOpportunity.session_id == campaign.id
        )
    ).all()
    for c in candidates:
        if company_lower in c.company.lower() or title_lower in c.title.lower():
            return c
    return None
