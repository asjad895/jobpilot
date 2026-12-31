"""Zero-config Gmail Compose URL provider (no OAuth required)."""
from __future__ import annotations

from urllib.parse import urlencode

from jobpilot.integrations.email.base import DraftResult, EmailDraft


class GmailComposeProvider:
    """Builds a one-click Gmail web compose link for any approved draft."""

    name = "gmail_compose"

    async def create_draft(self, draft: EmailDraft) -> DraftResult:
        params = {
            "view": "cm",
            "fs": "1",
            "to": draft.to,
            "su": draft.subject,
            "body": draft.body,
        }
        if draft.cc:
            params["cc"] = draft.cc
        url = f"https://mail.google.com/mail/?{urlencode(params)}"
        return DraftResult(provider=self.name, status="compose_ready", url=url)
