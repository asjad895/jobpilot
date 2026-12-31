"""Read-only, tenant-scoped harness tools for the Router (`router_graph.py`).

Zero write side-effects; every handler reads strictly for the supplied
`session_id` / `user_id` with Pydantic allowlist schemas.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select

from jobpilot.deep_research.harness.governance.policy import compile_effective_policy
from jobpilot.deep_research.harness.tools.registry import ToolRegistry, ToolSpec
from jobpilot.schema.models import OutreachThread, ResearchSession, SourcedOpportunity
from jobpilot.storage.cache_upstash import UpstashRedisClient
from jobpilot.storage.db_neon import NeonDBClient


class SavedJobsParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    limit: int = Field(default=10, ge=1, le=25)


class EmailDraftsParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: Optional[str] = Field(default=None, max_length=40)
    limit: int = Field(default=10, ge=1, le=25)


class PreferencesParams(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ReportsParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    limit: int = Field(default=5, ge=1, le=20)


def register_router_readonly_tools(
    registry: ToolRegistry,
    *,
    session_id: Optional[str] = None,
    policy_scope: str = "default",
) -> List[str]:
    """Register `get_saved_jobs`, `get_email_drafts`, and `get_preferences`."""

    async def _get_saved_jobs(params: Dict[str, Any]) -> List[Dict[str, Any]]:
        if not session_id:
            return []
        lim = int(params.get("limit") or 10)

        def _fetch() -> List[Dict[str, Any]]:
            db = NeonDBClient()
            with db.get_replica_session() as db_sess:
                rows = db_sess.exec(
                    select(SourcedOpportunity)
                    .where(SourcedOpportunity.session_id == uuid.UUID(str(session_id)))
                    .order_by(SourcedOpportunity.match_score.desc())
                    .limit(lim)
                ).all()
                return [
                    {
                        "title": r.title,
                        "company": r.company,
                        "location": r.location or "",
                        "description": r.ai_match_rationale or "",
                        "job_url": r.url,
                        "source": f"db:saved_jobs:{r.platform}",
                        "match_score": r.match_score,
                    }
                    for r in rows
                ]

        return await asyncio.to_thread(_fetch)

    async def _get_email_drafts(params: Dict[str, Any]) -> List[Dict[str, Any]]:
        if not session_id:
            return []
        lim = int(params.get("limit") or 10)
        status_filter = (params.get("status") or "").strip().upper() or None

        def _fetch() -> List[Dict[str, Any]]:
            db = NeonDBClient()
            with db.get_replica_session() as db_sess:
                q = (
                    select(OutreachThread, SourcedOpportunity)
                    .join(
                        SourcedOpportunity,
                        OutreachThread.opportunity_id == SourcedOpportunity.id,
                    )
                    .where(SourcedOpportunity.session_id == uuid.UUID(str(session_id)))
                    .limit(lim)
                )
                rows = db_sess.exec(q).all()
                out: List[Dict[str, Any]] = []
                for thread, opp in rows:
                    if status_filter and (thread.status or "").upper() != status_filter:
                        continue
                    out.append(
                        {
                            "title": f"{opp.title} ({thread.status})",
                            "company": opp.company,
                            "location": "",
                            "description": thread.email_draft or "(no draft yet)",
                            "job_url": opp.url,
                            "source": "db:email_drafts",
                            "thread_id": str(thread.id),
                            "status": thread.status,
                        }
                    )
                return out

        return await asyncio.to_thread(_fetch)

    async def _get_preferences(_params: Dict[str, Any]) -> List[Dict[str, Any]]:
        raw = await UpstashRedisClient().get_cache(f"user_policy:{policy_scope}")
        stored = json.loads(raw) if raw else {}
        eff = compile_effective_policy(user_policy=stored)
        return [
            {
                "title": "Effective User Preferences & Policy",
                "company": "JobPilot",
                "location": "",
                "description": json.dumps(eff.model_dump()),
                "job_url": "",
                "source": "redis:policy",
            }
        ]

    registry.register(
        ToolSpec(
            name="get_saved_jobs",
            description="Read-only lookup of the user's saved & scored job matches for this session",
            params_model=SavedJobsParams,
            handler=_get_saved_jobs,
            source_kind="native",
            timeout_seconds=8.0,
            cache_ttl_seconds=0,
            user_friendly_label="saved jobs",
        )
    )
    registry.register(
        ToolSpec(
            name="get_email_drafts",
            description="Read-only lookup of the user's outreach email drafts and statuses",
            params_model=EmailDraftsParams,
            handler=_get_email_drafts,
            source_kind="native",
            timeout_seconds=8.0,
            cache_ttl_seconds=0,
            user_friendly_label="email drafts",
        )
    )
    registry.register(
        ToolSpec(
            name="get_preferences",
            description="Read-only lookup of the user's effective policy, hard filters, and strategy",
            params_model=PreferencesParams,
            handler=_get_preferences,
            source_kind="native",
            timeout_seconds=5.0,
            cache_ttl_seconds=0,
            user_friendly_label="preferences",
        )
    )
    async def _get_reports(params: Dict[str, Any]) -> List[Dict[str, Any]]:
        if not session_id:
            return []
        lim = int(params.get("limit") or 5)

        def _fetch() -> List[Dict[str, Any]]:
            db = NeonDBClient()
            with db.get_replica_session() as db_sess:
                row = db_sess.get(ResearchSession, uuid.UUID(str(session_id)))
                if not row or not row.market_analysis_report:
                    return []
                return [
                    {
                        "title": row.title or row.prompt or "Research Report",
                        "company": "JobPilot",
                        "location": "",
                        "description": row.market_analysis_report[:4000],
                        "job_url": "",
                        "source": "db:reports",
                    }
                ][:lim]

        return await asyncio.to_thread(_fetch)

    registry.register(
        ToolSpec(
            name="get_reports",
            description="Read-only lookup of generated Deep Research markdown reports for this session",
            params_model=ReportsParams,
            handler=_get_reports,
            source_kind="native",
            timeout_seconds=8.0,
            cache_ttl_seconds=0,
            user_friendly_label="research reports",
        )
    )
    return ["get_saved_jobs", "get_email_drafts", "get_preferences", "get_reports"]
