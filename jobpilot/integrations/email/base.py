"""Email provider protocol (DIP) so Gmail, Outlook, Resend, or fallback adapters are swappable."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, runtime_checkable


@dataclass
class EmailDraft:
    to: str
    subject: str
    body: str
    cc: Optional[str] = None


@dataclass
class DraftResult:
    provider: str
    status: str  # "draft_created" | "compose_ready" | "sent"
    url: Optional[str] = None
    external_id: Optional[str] = None


@runtime_checkable
class EmailProvider(Protocol):
    """Contract for any connected email provider."""

    name: str

    async def create_draft(self, draft: EmailDraft) -> DraftResult: ...
