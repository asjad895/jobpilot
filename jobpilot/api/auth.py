"""Real authentication utilities — scrypt password hashing, HS256 JWT & FastAPI guards.

Uses Python standard library crypto (`hashlib.scrypt`, `hmac`, `secrets`) so it
requires zero extra native dependencies while maintaining strong security:
  - Per-user random 16-byte salt with scrypt (n=16384, r=8, p=1, dklen=32)
  - Constant-time hash & signature comparisons (`hmac.compare_digest`)
  - HS256 JWTs with `sub` (user UUID), `email`, `iat`, `exp`, `typ="access"`
  - Stores password hash in existing nullable `User.auth_provider_id` column
    (`local:scrypt$<salt_b64>$<hash_b64>`) — zero breaking DB migration needed!

Modes:
  - `AUTH_REQUIRED=False` (default local dev): valid JWTs are still verified and
    enforced for ownership; anonymous requests pass unless `API_TOKEN` is set.
  - `AUTH_REQUIRED=True` (production): valid JWT required on all protected
    HTTP and WebSocket routes.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

import structlog
from fastapi import Depends, HTTPException, Security, WebSocket, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import Session

from jobpilot.core.config import get_settings

logger = structlog.get_logger(__name__)

_bearer = HTTPBearer(auto_error=False)

# Process-local ephemeral fallback secret when neither JWT_SECRET nor API_TOKEN
# is configured in local dev (warned on startup; tokens reset on restart).
_DEV_EPHEMERAL_SECRET = secrets.token_urlsafe(32)
_HASH_PREFIX = "local:scrypt$"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


@dataclass(frozen=True)
class AuthenticatedUser:
    """Verified identity extracted from a valid access JWT."""

    id: str
    email: str
    name: Optional[str] = None


# ---------------------------------------------------------------------------
# Password hashing (OWASP-recommended scrypt)
# ---------------------------------------------------------------------------

def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def hash_password(password: str) -> str:
    """Hash a plaintext password with a random salt using scrypt."""
    if not password or len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"{_HASH_PREFIX}{_b64url_encode(salt)}${_b64url_encode(derived)}"


def verify_password(password: str, stored_hash: Optional[str]) -> bool:
    """Constant-time verification of password against stored scrypt hash."""
    if not password or not stored_hash or not stored_hash.startswith(_HASH_PREFIX):
        return False
    try:
        payload = stored_hash[len(_HASH_PREFIX):]
        salt_b64, expected_b64 = payload.split("$", 1)
        salt = _b64url_decode(salt_b64)
        expected = _b64url_decode(expected_b64)
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=_SCRYPT_N,
            r=_SCRYPT_R,
            p=_SCRYPT_P,
            dklen=len(expected),
        )
        return hmac.compare_digest(candidate, expected)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# HS256 JWT creation & verification (stdlib only)
# ---------------------------------------------------------------------------

def _get_jwt_secret() -> str:
    settings = get_settings()
    if settings.JWT_SECRET:
        return settings.JWT_SECRET
    if settings.API_TOKEN:
        return settings.API_TOKEN
    logger.warning(
        "jwt_secret_missing_using_ephemeral_dev_secret",
        hint="Set JWT_SECRET in .env so tokens survive restarts and scale across workers.",
    )
    return _DEV_EPHEMERAL_SECRET


def create_access_token(
    user_id: str,
    email: str,
    *,
    name: Optional[str] = None,
    expires_minutes: Optional[int] = None,
) -> str:
    """Sign a short-lived HS256 access JWT."""
    settings = get_settings()
    ttl_min = expires_minutes if expires_minutes is not None else int(settings.JWT_EXPIRE_MINUTES or 1440)
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "email": str(email).strip().lower(),
        "typ": "access",
        "iat": now,
        "exp": now + max(60, ttl_min * 60),
    }
    if name:
        payload["name"] = str(name)

    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(_get_jwt_secret().encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> dict[str, Any]:
    """Verify and decode an HS256 access JWT. Raises HTTP 401 on any issue."""
    if not token or token.count(".") != 2:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    h_b64, p_b64, sig_b64 = token.split(".")
    try:
        header = json.loads(_b64url_decode(h_b64).decode("utf-8"))
        if header.get("alg") != "HS256":
            raise ValueError("Unsupported algorithm")
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        expected_sig = hmac.new(
            _get_jwt_secret().encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(provided_sig, expected_sig):
            raise ValueError("Signature mismatch")
        payload = json.loads(_b64url_decode(p_b64).decode("utf-8"))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if payload.get("typ") != "access" or not payload.get("sub") or not payload.get("email"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    exp = int(payload.get("exp") or 0)
    if exp <= int(time.time()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


def _user_from_token(token: str) -> AuthenticatedUser:
    payload = decode_access_token(token)
    return AuthenticatedUser(
        id=str(payload["sub"]),
        email=str(payload["email"]),
        name=payload.get("name"),
    )


# ---------------------------------------------------------------------------
# FastAPI dependencies & ownership checks
# ---------------------------------------------------------------------------

def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> AuthenticatedUser:
    """Strict auth dependency — always requires a valid user access JWT."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _user_from_token(credentials.credentials)


def get_optional_current_user(
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> Optional[AuthenticatedUser]:
    """Optional auth dependency.

    - If a Bearer token is supplied (and isn't the legacy shared API_TOKEN),
      it is strictly verified as a JWT (invalid/expired => 401).
    - If no token is supplied and `AUTH_REQUIRED=True`, raises 401.
    """
    settings = get_settings()
    if credentials is None or not credentials.credentials:
        if settings.AUTH_REQUIRED is True:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return None

    token = credentials.credentials
    if settings.API_TOKEN and hmac.compare_digest(token, settings.API_TOKEN):
        return None
    return _user_from_token(token)


def require_api_token(
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> None:
    """Guard for mutating endpoints.

    Accepts either:
      - A valid user JWT (preferred), OR
      - The configured shared `API_TOKEN` (service/admin calls)
    When neither `API_TOKEN` nor `AUTH_REQUIRED` is set, allows local dev.
    """
    settings = get_settings()
    expected = settings.API_TOKEN
    auth_required = settings.AUTH_REQUIRED is True

    if not expected and not auth_required:
        if credentials and credentials.credentials:
            # If caller sent a token anyway, validate it rather than silently ignoring bad JWTs
            _user_from_token(credentials.credentials)
        return

    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials
    if expected and hmac.compare_digest(token, expected):
        return

    # Otherwise validate as a real user JWT
    _user_from_token(token)


def verify_campaign_ownership(
    session: Session,
    candidate_id: str,
    user: Optional[AuthenticatedUser],
) -> None:
    """Ensure an authenticated user cannot access or mutate another user's campaign."""
    if user is None:
        return
    from jobpilot.storage.identity import resolve_campaign_by_thread

    campaign = resolve_campaign_by_thread(session, candidate_id)
    if campaign is None:
        return
    try:
        user_uuid = uuid.UUID(user.id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid user id in token.")
    if campaign.user_id != user_uuid:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have access to this campaign.",
        )


def authenticate_websocket(websocket: WebSocket) -> Optional[AuthenticatedUser]:
    """Authenticate a WebSocket handshake via `?token=` or Authorization header.

    Raises HTTPException(401) when token is invalid or missing while `AUTH_REQUIRED=True`.
    """
    settings = get_settings()
    token = websocket.query_params.get("token")
    if not token:
        auth_header = websocket.headers.get("authorization") or ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()

    if not token:
        if settings.AUTH_REQUIRED is True:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
        return None

    if settings.API_TOKEN and hmac.compare_digest(token, settings.API_TOKEN):
        return None

    return _user_from_token(token)
