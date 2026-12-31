"""Shared email normalization and format validation."""
from __future__ import annotations

import re

# Practical RFC-like check — not exhaustive, blocks obvious garbage.
_EMAIL_RE = re.compile(
    r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$"
)


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def is_valid_email(email: str) -> bool:
    normalized = normalize_email(email)
    if not normalized or len(normalized) > 254:
        return False
    return _EMAIL_RE.match(normalized) is not None


def require_valid_email(email: str) -> str:
    """Return normalized email or raise ValueError."""
    normalized = normalize_email(email)
    if not is_valid_email(normalized):
        raise ValueError(f"Invalid email format: {email!r}")
    return normalized
