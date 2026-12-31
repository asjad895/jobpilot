"""Real authentication router — /api/auth/* (signup, login, me, logout).

Endpoints:
  POST /api/auth/signup  — Create account with salted scrypt password hash, return JWT
  POST /api/auth/login   — Verify password in constant time, return JWT
  GET  /api/auth/me      — Return authenticated user's profile (strict JWT required)
  POST /api/auth/logout  — Stateless logout acknowledgment (client drops token)
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Optional

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlmodel import select

from jobpilot.api.auth import (
    AuthenticatedUser,
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
)
from jobpilot.api.rate_limit import RATE_WORKFLOW_MUTATE, limiter
from jobpilot.schema.models import User
from jobpilot.storage.db_neon import NeonDBClient
from jobpilot.storage.email_validation import is_valid_email, normalize_email

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------

class SignupRequest(BaseModel):
    email: str = Field(..., max_length=254)
    password: str = Field(..., min_length=8, max_length=128)
    name: Optional[str] = Field(default=None, max_length=120)


class LoginRequest(BaseModel):
    email: str = Field(..., max_length=254)
    password: str = Field(..., min_length=1, max_length=128)


class AuthUserPayload(BaseModel):
    id: str
    email: str
    name: Optional[str] = None
    tone_preference: str = "professional"
    remote_only: bool = False


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: AuthUserPayload


# ---------------------------------------------------------------------------
# Sync DB helpers (called via asyncio.to_thread)
# ---------------------------------------------------------------------------

def _create_user_sync(email: str, password_hash: str, name: Optional[str]) -> User:
    db = NeonDBClient()
    with db.get_primary_session() as session:
        existing = session.exec(select(User).where(User.email == email)).first()
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists.",
            )
        user = User(
            email=email,
            name=(name or "").strip() or None,
            auth_provider_id=password_hash,
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        return user


def _get_user_by_email_sync(email: str) -> Optional[User]:
    db = NeonDBClient()
    with db.get_primary_session() as session:
        return session.exec(select(User).where(User.email == email)).first()


def _get_user_by_id_sync(user_id: str) -> Optional[User]:
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        return None
    db = NeonDBClient()
    with db.get_primary_session() as session:
        return session.get(User, uid)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def signup(request: Request, body: SignupRequest):
    """Register a new user account and issue a Bearer access JWT."""
    email = normalize_email(body.email)
    if not is_valid_email(email):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please provide a valid email address.",
        )

    pw_hash = await asyncio.to_thread(hash_password, body.password)
    user = await asyncio.to_thread(_create_user_sync, email, pw_hash, body.name)
    token = create_access_token(str(user.id), user.email, name=user.name)

    logger.info("auth_signup_succeeded", user_id=str(user.id), email=user.email)
    return AuthResponse(
        access_token=token,
        user=AuthUserPayload(
            id=str(user.id),
            email=user.email,
            name=user.name,
            tone_preference=user.tone_preference,
            remote_only=user.remote_only,
        ),
    )


@router.post("/login", response_model=AuthResponse)
@limiter.limit(RATE_WORKFLOW_MUTATE)
async def login(request: Request, body: LoginRequest):
    """Authenticate with email + password and issue a Bearer access JWT."""
    email = normalize_email(body.email)
    invalid_exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not is_valid_email(email):
        raise invalid_exc

    user = await asyncio.to_thread(_get_user_by_email_sync, email)
    if user is None:
        raise invalid_exc

    ok = await asyncio.to_thread(verify_password, body.password, user.auth_provider_id)
    if not ok:
        raise invalid_exc

    token = create_access_token(str(user.id), user.email, name=user.name)
    logger.info("auth_login_succeeded", user_id=str(user.id), email=user.email)
    return AuthResponse(
        access_token=token,
        user=AuthUserPayload(
            id=str(user.id),
            email=user.email,
            name=user.name,
            tone_preference=user.tone_preference,
            remote_only=user.remote_only,
        ),
    )


@router.get("/me", response_model=AuthUserPayload)
async def get_me(current_user: AuthenticatedUser = Depends(get_current_user)):
    """Return the authenticated user's profile."""
    user = await asyncio.to_thread(_get_user_by_id_sync, current_user.id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account no longer exists.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return AuthUserPayload(
        id=str(user.id),
        email=user.email,
        name=user.name,
        tone_preference=user.tone_preference,
        remote_only=user.remote_only,
    )


@router.post("/logout")
async def logout():
    """Acknowledge logout (stateless JWT — client clears stored token)."""
    return {"status": "logged_out"}
