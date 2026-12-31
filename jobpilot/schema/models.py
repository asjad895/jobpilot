"""Normalized multi-user SQLModel schema.

Relationship hierarchy:
    User (1) ──< AgentCampaign (many)
    User (1) ──< CandidateProfile (many, is_active flag marks current)
    AgentCampaign (1) ──< SourcedOpportunity (many)
    SourcedOpportunity (1) ──o OutreachThread (one)

Identity resolution:
    candidate_id (LangGraph thread_id) → AgentCampaign.langgraph_thread_id → user_id
    All service-layer queries resolve user_id via this chain; no limit(1) anywhere.

Auth readiness:
    User.auth_provider_id is nullable — drop in real auth (Neon Auth / JWT) later
    without any schema migration: just populate the column.
"""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import Index, text
from sqlmodel import Column, Field, JSON, Relationship, SQLModel, UniqueConstraint


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# User
# ---------------------------------------------------------------------------


class User(SQLModel, table=True):
    """One row per real person, keyed by their resume email (unique)."""

    __tablename__ = "user"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    created_at: datetime = Field(default_factory=_utcnow)

    # Natural identity key — populated from extracted resume data
    email: str = Field(index=True, unique=True, sa_column_kwargs={"nullable": False})
    name: Optional[str] = Field(default=None)
    phone: Optional[str] = Field(default=None)
    location: Optional[str] = Field(default=None)

    # Preferences
    tone_preference: str = Field(default="professional")
    remote_only: bool = Field(default=False)

    # Future auth hook — populate without schema change
    auth_provider_id: Optional[str] = Field(default=None, index=True)

    campaigns: List["ResearchSession"] = Relationship(back_populates="user")
    profiles: List["CandidateProfile"] = Relationship(back_populates="user")


# ---------------------------------------------------------------------------
# CandidateProfile  (hybrid: scalar identity + JSONB list sub-entities)
# ---------------------------------------------------------------------------


class CandidateProfile(SQLModel, table=True):
    """Extracted resume profile, persisted after critic_node validates the email.

    Scalar columns hold the fields most useful for filtering / display.
    JSONB columns carry list sub-entities (skills, experience, projects …)
    so the schema stays flat and queryable without a join explosion.

    Multiple profiles per user are allowed (one per resume upload);
    ``is_active`` flags the current one.
    """

    __tablename__ = "candidateprofile"
    __table_args__ = (
        Index(
            "uq_candidateprofile_one_active",
            "user_id",
            unique=True,
            postgresql_where=text("is_active IS TRUE"),
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    created_at: datetime = Field(default_factory=_utcnow)

    user_id: uuid.UUID = Field(foreign_key="user.id", index=True)
    # Links this profile snapshot to the LangGraph checkpoint for deep reads
    langgraph_thread_id: str = Field(index=True)

    is_active: bool = Field(default=True, index=True)

    # Scalar identity fields (duplicated from User for quick profile reads)
    name: Optional[str] = Field(default=None)
    email: Optional[str] = Field(default=None)
    phone: Optional[str] = Field(default=None)
    location: Optional[str] = Field(default=None)

    # Social / web presence
    linkedin_url: Optional[str] = Field(default=None)
    github_url: Optional[str] = Field(default=None)
    portfolio_url: Optional[str] = Field(default=None)

    # Narrative / career summary
    summary: Optional[str] = Field(default=None)
    seniority_level: Optional[str] = Field(default=None)
    total_years_experience: Optional[float] = Field(default=None)

    # JSONB columns for list sub-entities
    skills: Optional[List[Any]] = Field(
        default=None, sa_column=Column(JSON)
    )
    experience: Optional[List[Any]] = Field(
        default=None, sa_column=Column(JSON)
    )
    projects: Optional[List[Any]] = Field(
        default=None, sa_column=Column(JSON)
    )
    education: Optional[List[Any]] = Field(
        default=None, sa_column=Column(JSON)
    )
    certifications: Optional[List[Any]] = Field(
        default=None, sa_column=Column(JSON)
    )
    languages: Optional[List[Any]] = Field(
        default=None, sa_column=Column(JSON)
    )
    target_roles: Optional[List[Any]] = Field(
        default=None, sa_column=Column(JSON)
    )
    industries: Optional[List[Any]] = Field(
        default=None, sa_column=Column(JSON)
    )

    user: Optional["User"] = Relationship(back_populates="profiles")


# ---------------------------------------------------------------------------
# ResearchSession
# ---------------------------------------------------------------------------


class ResearchSession(SQLModel, table=True):
    """One research/chat session. Scoped to a user_id."""

    __tablename__ = "researchsession"
    __table_args__ = (
        Index("ix_researchsession_user_created", "user_id", "created_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    created_at: datetime = Field(default_factory=_utcnow)

    user_id: uuid.UUID = Field(foreign_key="user.id", index=True)

    # This IS the candidate_id the frontend holds; unique per run
    langgraph_thread_id: str = Field(unique=True, index=True)

    prompt: str = Field(default="Default search", index=True)
    title: Optional[str] = Field(default=None, index=True)
    base_resume_path: Optional[str] = Field(default=None)

    status: str = Field(default="running", index=True)  # running, completed, paused, failed
    schedule_mode: str = Field(default="manual")          # manual, daily, weekly
    next_run_at: Optional[datetime] = Field(default=None)

    # AI Career Coach markdown report (optional; filled by deep-research reporting_node)
    market_analysis_report: Optional[str] = Field(default=None)

    user: Optional["User"] = Relationship(back_populates="campaigns")
    opportunities: List["SourcedOpportunity"] = Relationship(
        back_populates="campaign", cascade_delete=True
    )


class ChatMessage(SQLModel, table=True):
    """Persisted message within a ResearchSession conversation."""

    __tablename__ = "chatmessage"
    __table_args__ = (
        Index("ix_chatmessage_session_created", "session_id", "created_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    created_at: datetime = Field(default_factory=_utcnow)
    session_id: uuid.UUID = Field(foreign_key="researchsession.id", index=True)
    role: str = Field(index=True)  # "user" | "agent" | "system"
    content: str
    kind: str = Field(default="text")  # "text" | "step" | "thinking"


class UserMCPServer(SQLModel, table=True):
    """Per-user remote MCP server (http/sse only — never arbitrary stdio commands)."""

    __tablename__ = "usermcpserver"
    __table_args__ = (
        Index("ix_usermcpserver_user_enabled", "user_id", "enabled"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    created_at: datetime = Field(default_factory=_utcnow)
    user_id: uuid.UUID = Field(foreign_key="user.id", index=True)
    name: str
    url: str
    transport: str = Field(default="http")  # "http" | "sse"
    auth_token: Optional[str] = Field(default=None)  # write-only; never returned by API
    enabled: bool = Field(default=False)
    last_test_status: Optional[str] = Field(default=None)  # "ok" | "error"
    discovered_tools_json: str = Field(default="[]")

AgentCampaign = ResearchSession


# ---------------------------------------------------------------------------
# SourcedOpportunity
# ---------------------------------------------------------------------------


class SourcedOpportunity(SQLModel, table=True):
    """A job listing found and scored by the agent for a specific campaign."""

    __tablename__ = "sourcedopportunity"
    __table_args__ = (
        UniqueConstraint(
            "session_id",
            "url",
            name="uq_sourcedopportunity_session_url",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    created_at: datetime = Field(default_factory=_utcnow)

    session_id: uuid.UUID = Field(foreign_key="researchsession.id", index=True)

    platform: str = Field(index=True)
    url: str
    title: str = Field(index=True)
    company: str
    description: str

    location: Optional[str] = Field(default=None)
    salary_range: Optional[str] = Field(default=None)

    ai_match_rationale: Optional[str] = Field(default=None)
    match_score: Optional[float] = Field(default=None)
    search_job_id: Optional[str] = Field(default=None, index=True)

    campaign: Optional["ResearchSession"] = Relationship(back_populates="opportunities")
    thread: Optional["OutreachThread"] = Relationship(
        back_populates="opportunity", cascade_delete=True
    )


# ---------------------------------------------------------------------------
# OutreachThread
# ---------------------------------------------------------------------------


class OutreachThread(SQLModel, table=True):
    """Tracks the full outreach lifecycle for one job application.

    Status lifecycle:
        SOURCED → HUMAN_APPROVED → DRAFTED → FINAL_APPROVED → APPLIED
                                                             ↘ REJECTED
    One-to-one with SourcedOpportunity (unique FK enforced).
    """

    __tablename__ = "outreachthread"
    __table_args__ = (
        UniqueConstraint("opportunity_id", name="uq_outreachthread_opportunity"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    opportunity_id: uuid.UUID = Field(foreign_key="sourcedopportunity.id", index=True)

    status: str = Field(default="SOURCED", index=True)

    # LangGraph sub-thread if per-job outreach revision is added later
    sub_thread_id: Optional[str] = Field(default=None, index=True)

    # email_draft, corrected_email, sent_at, subject …
    generated_payload: Optional[Dict[str, Any]] = Field(
        default=None, sa_column=Column(JSON)
    )

    opportunity: Optional["SourcedOpportunity"] = Relationship(back_populates="thread")
