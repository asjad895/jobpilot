"""Per-user Integrations router — /api/integrations/mcp/*.

Multi-tenant safe:
- Scoped strictly to `AuthenticatedUser.id`
- Remote `http` / `sse` MCP URLs only (validated with SSRF guard)
- `auth_token` is write-only and never returned in API responses
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import select

from jobpilot.api.auth import AuthenticatedUser, get_current_user
from jobpilot.schema.models import UserMCPServer
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.tools.url_fetch import validate_safe_public_url

router = APIRouter(prefix="/api/integrations", tags=["integrations"])


class CreateMCPServerRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    url: str = Field(..., min_length=8, max_length=500)
    transport: str = Field(default="http")
    auth_token: Optional[str] = Field(default=None, max_length=1000)


class ToggleMCPServerRequest(BaseModel):
    enabled: bool


def _serialize(row: UserMCPServer) -> dict:
    try:
        tools = json.loads(row.discovered_tools_json or "[]")
    except Exception:
        tools = []
    return {
        "id": str(row.id),
        "name": row.name,
        "url": row.url,
        "transport": row.transport,
        "has_token": bool(row.auth_token),
        "enabled": row.enabled,
        "last_test_status": row.last_test_status,
        "discovered_tools": tools,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/mcp")
async def list_user_mcp_servers(user: AuthenticatedUser = Depends(get_current_user)):
    def _load():
        db = NeonDBClient()
        with db.get_replica_session() as session:
            rows = session.exec(
                select(UserMCPServer)
                .where(UserMCPServer.user_id == uuid.UUID(str(user.id)))
                .order_by(UserMCPServer.created_at.desc())
            ).all()
            return [_serialize(r) for r in rows]

    return {"servers": await asyncio.to_thread(_load)}


@router.post("/mcp")
async def create_user_mcp_server(
    body: CreateMCPServerRequest,
    user: AuthenticatedUser = Depends(get_current_user),
):
    if body.transport not in {"http", "sse"}:
        raise HTTPException(status_code=400, detail="Only 'http' and 'sse' transports are allowed.")
    try:
        safe_url = validate_safe_public_url(body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    def _create():
        db = NeonDBClient()
        with db.get_primary_session() as session:
            row = UserMCPServer(
                user_id=uuid.UUID(str(user.id)),
                name=body.name.strip(),
                url=safe_url,
                transport=body.transport,
                auth_token=body.auth_token.strip() if body.auth_token else None,
                enabled=False,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return _serialize(row)

    return {"server": await asyncio.to_thread(_create)}


@router.post("/mcp/{server_id}/toggle")
async def toggle_user_mcp_server(
    server_id: str,
    body: ToggleMCPServerRequest,
    user: AuthenticatedUser = Depends(get_current_user),
):
    def _toggle():
        db = NeonDBClient()
        with db.get_primary_session() as session:
            row = session.get(UserMCPServer, uuid.UUID(server_id))
            if not row or str(row.user_id) != str(user.id):
                return None
            row.enabled = body.enabled
            session.commit()
            session.refresh(row)
            return _serialize(row)

    out = await asyncio.to_thread(_toggle)
    if out is None:
        raise HTTPException(status_code=404, detail="MCP server not found.")
    return {"server": out}


@router.post("/mcp/{server_id}/test")
async def test_user_mcp_server(
    server_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
):
    def _get():
        db = NeonDBClient()
        with db.get_replica_session() as session:
            row = session.get(UserMCPServer, uuid.UUID(server_id))
            if not row or str(row.user_id) != str(user.id):
                return None
            return row.url, row.auth_token

    found = await asyncio.to_thread(_get)
    if found is None:
        raise HTTPException(status_code=404, detail="MCP server not found.")

    url, token = found
    try:
        safe_url = validate_safe_public_url(url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    t0 = time.perf_counter()
    status_label = "error"
    detail = ""
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
            resp = await client.get(safe_url, headers=headers)
            status_label = "ok" if resp.status_code < 500 else "error"
            detail = f"HTTP {resp.status_code}"
    except Exception as exc:
        detail = str(exc)
    latency_ms = round((time.perf_counter() - t0) * 1000, 1)

    def _save_status():
        db = NeonDBClient()
        with db.get_primary_session() as session:
            row = session.get(UserMCPServer, uuid.UUID(server_id))
            if row and str(row.user_id) == str(user.id):
                row.last_test_status = status_label
                session.commit()

    await asyncio.to_thread(_save_status)
    return {"ok": status_label == "ok", "status": status_label, "latency_ms": latency_ms, "detail": detail}


@router.delete("/mcp/{server_id}")
async def delete_user_mcp_server(
    server_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
):
    def _delete() -> bool:
        db = NeonDBClient()
        with db.get_primary_session() as session:
            row = session.get(UserMCPServer, uuid.UUID(server_id))
            if not row or str(row.user_id) != str(user.id):
                return False
            session.delete(row)
            session.commit()
            return True

    if not await asyncio.to_thread(_delete):
        raise HTTPException(status_code=404, detail="MCP server not found.")
    return {"deleted": True}
