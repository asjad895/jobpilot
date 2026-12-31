"""Unit tests for real authentication: scrypt hashing, HS256 JWT, endpoints & guards."""
import time
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient


@pytest.mark.unit
def test_scrypt_password_hash_and_verify():
    from jobpilot.api.auth import hash_password, verify_password

    h1 = hash_password("StrongPass123!")
    h2 = hash_password("StrongPass123!")

    assert h1 != h2  # unique random salt per hash
    assert h1.startswith("local:scrypt$")
    assert verify_password("StrongPass123!", h1) is True
    assert verify_password("WrongPass123!", h1) is False
    assert verify_password("StrongPass123!", "not-a-valid-hash") is False

    with pytest.raises(ValueError):
        hash_password("short")


@pytest.mark.unit
def test_jwt_create_decode_tamper_and_expiry():
    from jobpilot.api.auth import create_access_token, decode_access_token

    fake_settings = SimpleNamespace(JWT_SECRET="unit-test-secret-key", API_TOKEN="", JWT_EXPIRE_MINUTES=60)
    with patch("jobpilot.api.auth.get_settings", return_value=fake_settings):
        token = create_access_token("u-123", "alice@example.com", name="Alice")
        payload = decode_access_token(token)
        assert payload["sub"] == "u-123"
        assert payload["email"] == "alice@example.com"
        assert payload["name"] == "Alice"
        assert payload["typ"] == "access"

        # Tampered signature must raise 401
        parts = token.split(".")
        tampered = f"{parts[0]}.{parts[1]}.AAAA"
        with pytest.raises(HTTPException) as exc_info:
            decode_access_token(tampered)
        assert exc_info.value.status_code == 401

        # Expired token must raise 401
        with patch("jobpilot.api.auth.time.time", return_value=time.time() + 10_000):
            with pytest.raises(HTTPException) as exp_exc:
                decode_access_token(token)
            assert exp_exc.value.status_code == 401


@pytest.mark.unit
def test_auth_signup_login_me_flow():
    from jobpilot.api.auth import hash_password
    from jobpilot.api.main import app

    fake_settings = SimpleNamespace(
        JWT_SECRET="unit-test-secret-key",
        API_TOKEN="",
        JWT_EXPIRE_MINUTES=60,
        AUTH_REQUIRED=False,
    )
    user_id = uuid.uuid4()
    fake_user = SimpleNamespace(
        id=user_id,
        email="alice@example.com",
        name="Alice",
        tone_preference="professional",
        remote_only=False,
        auth_provider_id=hash_password("StrongPass123!"),
    )

    client = TestClient(app)

    with (
        patch("jobpilot.api.auth.get_settings", return_value=fake_settings),
        patch("jobpilot.api.routers.auth._create_user_sync", return_value=fake_user),
        patch("jobpilot.api.routers.auth._get_user_by_email_sync", return_value=fake_user),
        patch("jobpilot.api.routers.auth._get_user_by_id_sync", return_value=fake_user),
    ):
        # Signup success
        r_signup = client.post(
            "/api/auth/signup",
            json={"email": "Alice@Example.com", "password": "StrongPass123!", "name": "Alice"},
        )
        assert r_signup.status_code == 201
        token = r_signup.json()["access_token"]
        assert r_signup.json()["user"]["email"] == "alice@example.com"

        # Weak password rejected
        r_weak = client.post(
            "/api/auth/signup",
            json={"email": "bob@example.com", "password": "123"},
        )
        assert r_weak.status_code == 422

        # Login success
        r_login = client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "StrongPass123!"},
        )
        assert r_login.status_code == 200
        assert r_login.json()["token_type"] == "bearer"

        # Login wrong password -> 401
        r_bad = client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "wrong"},
        )
        assert r_bad.status_code == 401

        # /me without token -> 401
        assert client.get("/api/auth/me").status_code == 401

        # /me with valid JWT -> 200
        r_me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r_me.status_code == 200
        assert r_me.json()["id"] == str(user_id)

        # Logout -> 200
        assert client.post("/api/auth/logout").status_code == 200


@pytest.mark.unit
def test_auth_required_enforces_jwt_and_ownership():
    from jobpilot.api.auth import (
        AuthenticatedUser,
        create_access_token,
        require_api_token,
        verify_campaign_ownership,
    )

    fake_settings = SimpleNamespace(
        JWT_SECRET="unit-test-secret-key",
        API_TOKEN="",
        JWT_EXPIRE_MINUTES=60,
        AUTH_REQUIRED=True,
    )
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()
    fake_campaign = SimpleNamespace(user_id=owner_id)

    with patch("jobpilot.api.auth.get_settings", return_value=fake_settings):
        # Missing creds when AUTH_REQUIRED=True -> 401
        with pytest.raises(HTTPException) as exc:
            require_api_token(None)
        assert exc.value.status_code == 401

        # Valid JWT passes
        tok = create_access_token(str(owner_id), "owner@example.com")
        require_api_token(HTTPAuthorizationCredentials(scheme="Bearer", credentials=tok))

    with patch("jobpilot.storage.identity.resolve_campaign_by_thread", return_value=fake_campaign):
        # Owner allowed
        verify_campaign_ownership(MagicMock(), "cand-1", AuthenticatedUser(id=str(owner_id), email="o@ex.com"))
        # Different user -> 403 Forbidden
        with pytest.raises(HTTPException) as f_exc:
            verify_campaign_ownership(MagicMock(), "cand-1", AuthenticatedUser(id=str(other_id), email="x@ex.com"))
        assert f_exc.value.status_code == 403


@pytest.mark.unit
def test_websocket_auth_rejects_missing_or_invalid_when_required():
    from jobpilot.api.auth import authenticate_websocket, create_access_token

    fake_settings = SimpleNamespace(
        JWT_SECRET="unit-test-secret-key",
        API_TOKEN="",
        JWT_EXPIRE_MINUTES=60,
        AUTH_REQUIRED=True,
    )
    ws_missing = SimpleNamespace(query_params={}, headers={})
    ws_bad = SimpleNamespace(query_params={"token": "bad.jwt.sig"}, headers={})
    with patch("jobpilot.api.auth.get_settings", return_value=fake_settings):
        with pytest.raises(HTTPException):
            authenticate_websocket(ws_missing)
        with pytest.raises(HTTPException):
            authenticate_websocket(ws_bad)
        tok = create_access_token("u-1", "a@b.com")
        ws_ok = SimpleNamespace(query_params={"token": tok}, headers={})
        user = authenticate_websocket(ws_ok)
        assert user is not None and user.id == "u-1"
