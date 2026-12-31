"""YC (Work at a Startup) search tool.

Uses a DuckDuckGo HTML search dork because the WAAS API requires login.
A 10-second timeout is enforced on the HTTP request so a slow DDG
response never hangs the agentic search loop.
"""
import urllib.parse
from typing import Dict, List

import httpx
import structlog
from bs4 import BeautifulSoup

logger = structlog.get_logger(__name__)

_HTTP_TIMEOUT = 10.0  # seconds


class YCSearchTool:
    """Scrapes 'Work at a Startup' (YCombinator) for high-growth roles."""

    def __init__(self) -> None:
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            )
        }

    async def search(self, keywords: str, limit: int = 5) -> List[Dict]:
        """Return up to *limit* YC job listings matching *keywords*."""
        try:
            encoded_query = urllib.parse.quote(
                f"site:workatastartup.com/jobs {keywords}"
            )
            url = f"https://html.duckduckgo.com/html/?q={encoded_query}"

            jobs: List[Dict] = []
            async with httpx.AsyncClient(
                follow_redirects=True, timeout=_HTTP_TIMEOUT
            ) as client:
                response = await client.get(url, headers=self.headers)

                if response.status_code == 200:
                    soup = BeautifulSoup(response.text, "html.parser")
                    results = soup.find_all(
                        "div", class_="result__body", limit=limit
                    )

                    for res in results:
                        title_elem = res.find("a", class_="result__snippet")
                        url_elem = res.find("a", class_="result__url")

                        desc = title_elem.text.strip() if title_elem else ""
                        job_url = url_elem.get("href", "") if url_elem else ""

                        if job_url:
                            jobs.append(
                                {
                                    "title": "YC Startup Role",
                                    "company": "YCombinator Network",
                                    "location": "Remote / On-site",
                                    "description": desc,
                                    "job_url": job_url,
                                    "source": "YCombinator",
                                }
                            )
                else:
                    logger.warning(
                        "yc_search_http_error",
                        status_code=response.status_code,
                    )

            return jobs
        except httpx.TimeoutException:
            logger.warning("yc_search_timeout", keywords=keywords)
            return []
        except Exception as e:
            logger.error("yc_search_error", error=str(e))
            return []
