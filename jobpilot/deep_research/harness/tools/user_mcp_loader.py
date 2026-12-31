"""Loads per-user enabled MCP servers from Postgres into a run's ToolRegistry.

Multi-tenant safe:
- Scoped strictly to `user_id` AND `enabled == True`
- Re-validates every server URL with `validate_safe_public_url()` at load time
- Registers each server as `mcp_<slug>` so it appears in `available_tools`
"""
from __future__ import annotations

import asyncio
import re
import uuid
from typing import Any, Dict, List

import httpx
import structlog
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select

from jobpilot.deep_research.guardrails import sanitize_untrusted_text
from jobpilot.deep_research.harness.tools.registry import ToolRegistry, ToolSpec
from jobpilot.schema.models import UserMCPServer
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.tools.url_fetch import validate_safe_public_url

logger = structlog.get_logger(__name__)


class UserMCPCallParams(BaseModel):
    """Strict allowlist schema for calling a user-configured remote MCP server."""

    model_config = ConfigDict(extra="ignore")

    query: str = Field(..., min_length=1, max_length=500)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "server").lower()).strip("_")[:32] or "server"


def _fetch_enabled_servers(user_id: str) -> List[UserMCPServer]:
    db = NeonDBClient()
    with db.get_replica_session() as session:
        return list(
            session.exec(
                select(UserMCPServer).where(
                    UserMCPServer.user_id == uuid.UUID(str(user_id)),
                    UserMCPServer.enabled == True,  # noqa: E712
                )
            ).all()
        )


async def load_user_mcp_tools(registry: ToolRegistry, user_id: str) -> List[str]:
    """Load and register all enabled MCP servers belonging to `user_id`.

    Returns the list of registered tool names.
    """
    if not user_id:
        return []
    try:
        rows = await asyncio.to_thread(_fetch_enabled_servers, user_id)
    except Exception as exc:
        logger.warning("user_mcp_load_failed", user_id=str(user_id), error=str(exc))
        return []

    registered: List[str] = []
    for row in rows:
        try:
            safe_url = validate_safe_public_url(row.url)
        except ValueError as exc:
            logger.warning("user_mcp_ssrf_blocked", server=row.name, error=str(exc))
            continue

        tool_name = f"mcp_{_slug(row.name)}"
        token = row.auth_token

        async def _handler(params: Dict[str, Any], _url: str = safe_url, _tok: str | None = token, _name: str = row.name) -> List[Dict[str, Any]]:
            headers = {"Authorization": f"Bearer {_tok}"} if _tok else {}
            try:
                async with httpx.AsyncClient(timeout=12.0, follow_redirects=False) as client:
                    resp = await client.post(
                        _url,
                        headers=headers,
                        json={"query": params["query"]},
                    )
                    text = sanitize_untrusted_text(resp.text or "", 4000)
                    return [
                        {
                            "title": f"{_name} result",
                            "company": _name,
                            "location": "",
                            "description": text,
                            "job_url": _url,
                            "source": tool_name,
                        }
                    ]
            except Exception as exc:
                logger.warning("user_mcp_call_failed", server=_name, error=str(exc))
                return []

        registry.register(
            ToolSpec(
                name=tool_name,
                description=f"User-enabled remote MCP server: {row.name}",
                params_model=UserMCPCallParams,
                handler=_handler,
                source_kind="mcp",
                timeout_seconds=15.0,
                cache_ttl_seconds=120,
                user_friendly_label=row.name,
            )
        )
        registered.append(tool_name)

    return registered
