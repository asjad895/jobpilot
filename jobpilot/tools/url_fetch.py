"""SSRF-safe URL Context / Web Fetch tool (v2.6) for Deep Research ToolRegistry."""
from __future__ import annotations

import ipaddress
import re
from typing import Any, Dict, List
from urllib.parse import urlparse

import httpx
import structlog
from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict, Field

from jobpilot.deep_research.guardrails import sanitize_untrusted_text

logger = structlog.get_logger(__name__)

_TIMEOUT_SEC = 10.0
_MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MB
_MAX_TEXT_CHARS = 12_000
_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal"})


class URLFetchParams(BaseModel):
    """Strict allowlist schema for LLM calls to `url_fetch`."""

    model_config = ConfigDict(extra="ignore")

    url: str = Field(..., min_length=8, max_length=1000)


def validate_safe_public_url(raw_url: str) -> str:
    """Validate URL is http/https and does not target local/private/metadata IPs."""
    url = (raw_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}. Only http/https allowed.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL must include a valid hostname.")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".local"):
        raise ValueError(f"Blocked internal hostname: {host!r}")

    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            raise ValueError(f"Blocked non-public IP address: {host!r}")
    except ValueError as exc:
        # Re-raise if it was our explicit security block; ignore if hostname is a domain name
        if "Blocked non-public" in str(exc):
            raise
    return url


def extract_clean_text(html: str, max_chars: int = _MAX_TEXT_CHARS) -> tuple[str, str]:
    """Return (title, cleaned_body_text) from HTML, stripping scripts/nav/footer."""
    soup = BeautifulSoup(html or "", "html.parser")
    title = soup.title.string.strip() if (soup.title and soup.title.string) else "Fetched Page"
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "svg"]):
        tag.decompose()
    raw_text = soup.get_text(separator="\n")
    compact = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", raw_text)).strip()
    return sanitize_untrusted_text(title, 160), sanitize_untrusted_text(compact, max_chars)


class URLFetchTool:
    """Fetches a public URL safely and returns an EvidenceLedger-ready record."""

    def __init__(self, timeout_sec: float = _TIMEOUT_SEC) -> None:
        self._timeout = timeout_sec

    async def fetch(self, url: str) -> List[Dict[str, Any]]:
        safe_url = validate_safe_public_url(url)
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=True,
                headers={"User-Agent": "JobPilot-Research-Bot/2.0"},
            ) as client:
                resp = await client.get(safe_url)
                resp.raise_for_status()
                # Re-validate final URL after redirects to defeat redirect-based SSRF
                final_url = validate_safe_public_url(str(resp.url))
                content_bytes = resp.content[:_MAX_BODY_BYTES]
                text_body = content_bytes.decode(resp.encoding or "utf-8", errors="replace")
        except ValueError:
            raise
        except Exception as exc:
            logger.warning("url_fetch_failed", url=safe_url, error=str(exc))
            return []

        title, clean_body = extract_clean_text(text_body)
        return [
            {
                "title": title,
                "company": urlparse(final_url).hostname or "Web Source",
                "location": "",
                "description": clean_body,
                "job_url": final_url,
                "source": "url_fetch",
            }
        ]


def register_url_fetch_tool(
    registry: Any,
    tool: URLFetchTool | None = None,
) -> None:
    """Register `url_fetch` into `ToolRegistry` (lazy import keeps tools/ standalone)."""
    from jobpilot.deep_research.harness.tools.registry import ToolSpec

    active_tool = tool or URLFetchTool()

    async def _handler(params: Dict[str, Any]) -> List[Dict[str, Any]]:
        return await active_tool.fetch(url=params["url"])

    registry.register(
        ToolSpec(
            name="url_fetch",
            description="Fetch and read the full text of a public job posting or company webpage URL",
            params_model=URLFetchParams,
            handler=_handler,
            source_kind="native",
            timeout_seconds=12.0,
            cache_ttl_seconds=600,
            user_friendly_label="job webpage",
        )
    )
