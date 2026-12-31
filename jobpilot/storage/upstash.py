"""Shared Upstash Redis URL helpers.

Upstash provides a single DSN like:
    redis://default:<token>@<host>.upstash.io:6379

Two consumers need different shapes:
  - arq / redis-py  → rediss:// (TLS required; plain redis:// is rejected)
  - REST cache API  → https://<host>.upstash.io  + Bearer <token>

When UPSTASH_REDIS_TOKEN is not set separately, the password embedded in
the DSN is used as the REST bearer token (Upstash convention).
"""
from __future__ import annotations

from urllib.parse import urlparse, urlunparse


def is_upstash_host(hostname: str | None) -> bool:
    return bool(hostname and hostname.endswith(".upstash.io"))


def normalize_arq_redis_dsn(redis_url: str) -> str:
    """Return a TLS DSN suitable for arq / redis-py against Upstash."""
    if not redis_url:
        return redis_url

    parsed = urlparse(redis_url)
    if parsed.scheme == "redis" and is_upstash_host(parsed.hostname):
        return urlunparse(parsed._replace(scheme="rediss"))
    return redis_url


def derive_rest_url(redis_url: str) -> str | None:
    """Return the https REST base URL from an Upstash redis/rediss/https DSN."""
    if not redis_url:
        return None
    if redis_url.startswith("https://"):
        return redis_url.rstrip("/")

    parsed = urlparse(redis_url)
    if parsed.scheme in ("redis", "rediss") and is_upstash_host(parsed.hostname):
        return f"https://{parsed.hostname}"
    return None


def resolve_rest_token(redis_url: str, explicit_token: str = "") -> str:
    """Return the REST bearer token — explicit env var wins, else DSN password."""
    if explicit_token:
        return explicit_token
    if not redis_url:
        return ""
    parsed = urlparse(redis_url)
    return parsed.password or ""
