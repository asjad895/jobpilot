"""Exa AI search tool — native async via httpx.

Replaces the blocking exa_py SDK call with a direct call to Exa's
documented REST API so no thread-pool threads are consumed and the
asyncio event loop stays responsive under load.

Reference: https://docs.exa.ai/reference/search-and-contents
Endpoint:  POST https://api.exa.ai/search
           POST https://api.exa.ai/contents  (combined via search with contents)

A 20-second timeout is enforced on each request.
"""
from typing import Dict, List

import httpx
import structlog

logger = structlog.get_logger(__name__)

_EXA_BASE = "https://api.exa.ai"
_TIMEOUT = 20.0  # seconds


class ExaSearchTool:
    """Uses Exa AI to find hidden-gem roles and niche startup job postings."""

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self._headers = {
            "x-api-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def search(self, query: str, limit: int = 5) -> List[Dict]:
        """Return up to *limit* job listings from Exa matching *query*."""
        payload = {
            "query": query,
            "numResults": limit,
            "useAutoprompt": True,
            "contents": {
                "text": {"maxCharacters": 1000},
            },
        }

        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.post(
                    f"{_EXA_BASE}/search",
                    headers=self._headers,
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()

            results = data.get("results") or []
            jobs = [
                {
                    "title": r.get("title") or "Startup Role (Exa)",
                    "company": "See URL",
                    "location": "Varies",
                    "description": (r.get("text") or "")[:1000],
                    "job_url": r.get("url", ""),
                    "source": "Exa_AI",
                }
                for r in results
            ]
            return jobs

        except httpx.TimeoutException:
            logger.warning("exa_search_timeout", query=query, timeout=_TIMEOUT)
            return []
        except httpx.HTTPStatusError as e:
            logger.error(
                "exa_search_http_error",
                status_code=e.response.status_code,
                detail=e.response.text[:200],
            )
            return []
        except Exception as e:
            logger.error("exa_search_error", error=str(e))
            return []
