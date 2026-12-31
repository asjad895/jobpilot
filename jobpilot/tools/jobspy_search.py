"""JobSpy search tool.

Wraps the synchronous jobspy.scrape_jobs call in asyncio.to_thread with a
30-second asyncio.wait_for timeout so a hung LinkedIn/Indeed request doesn't
stall the agentic search loop indefinitely.
"""
import asyncio
from typing import Any, Dict, List

import structlog

logger = structlog.get_logger(__name__)


def _cell_str(value: Any, default: str = "") -> str:
    """Coerce JobSpy/pandas cells to str; NaN/None become default."""
    if value is None:
        return default
    if isinstance(value, float) and value != value:  # NaN
        return default
    if isinstance(value, str):
        return value
    text = str(value)
    return default if text.lower() == "nan" else text

_TIMEOUT = 30.0  # seconds
DEFAULT_JOB_COUNTRY = "india"

# JobSpy always forwards user_agent to site scrapers; BDJobs.__init__ rejects it
# and aborts the whole multi-site scrape. Strip until upstream fixes it.
_BROKEN_SITES = frozenset({"bdjobs"})

_DEFAULT_SITES_BY_COUNTRY: dict[str, list[str]] = {
    "india": ["linkedin", "indeed", "naukri"],
    "usa": ["linkedin", "indeed", "glassdoor"],
    "uk": ["linkedin", "indeed"],
    "canada": ["linkedin", "indeed"],
}

# Optional scrape_jobs parameters the LLM/agent may safely supply (nested under "jobspy").
# Privileged transport/TLS parameters (proxies, ca_cert, user_agent, verbose) are
# intentionally EXCLUDED from LLM control — supply them server-side only.
JOBSPY_LLM_SAFE_KEYS = frozenset(
    {
        "site_name",
        "google_search_term",
        "distance",
        "is_remote",
        "job_type",
        "easy_apply",
        "description_format",
        "linkedin_fetch_description",
        "offset",
        "hours_old",
        "enforce_annual_salary",
        "limit",
    }
)

# Backwards-compatible alias kept for callers/tests; strictly LLM-safe keys only.
JOBSPY_OPTIONAL_KEYS = JOBSPY_LLM_SAFE_KEYS


def normalize_jobspy_sites(
    site_name: str | List[str] | None,
    country: str = DEFAULT_JOB_COUNTRY,
) -> list[str]:
    """Default boards by country and drop known-broken JobSpy sites (e.g. bdjobs)."""
    if site_name is None:
        key = (country or DEFAULT_JOB_COUNTRY).strip().lower()
        sites = list(_DEFAULT_SITES_BY_COUNTRY.get(key, ["linkedin", "indeed"]))
    elif isinstance(site_name, str):
        sites = [site_name]
    else:
        sites = [str(s) for s in site_name if s]

    filtered = [s for s in sites if s.lower() not in _BROKEN_SITES]
    if len(filtered) < len(sites):
        logger.warning(
            "jobspy_broken_sites_stripped",
            removed=sorted(_BROKEN_SITES.intersection(s.lower() for s in sites)),
        )
    if not filtered:
        filtered = ["linkedin", "indeed"]
    return filtered


class JobSpySearchTool:
    """Searches mainstream job boards (LinkedIn, Indeed, Glassdoor) via JobSpy."""

    async def search(
        self,
        keywords: str,
        location: str | None = "Remote",
        limit: int = 5,
        country: str = DEFAULT_JOB_COUNTRY,
        *,
        site_name: str | List[str] | None = None,
        google_search_term: str | None = None,
        distance: int | None = None,
        is_remote: bool = False,
        job_type: str | None = None,
        easy_apply: bool | None = None,
        proxies: List[str] | str | None = None,
        ca_cert: str | None = None,
        description_format: str = "markdown",
        linkedin_fetch_description: bool | None = False,
        linkedin_company_ids: List[int] | None = None,
        offset: int | None = 0,
        hours_old: int | None = None,
        enforce_annual_salary: bool = False,
        verbose: int = 0,
        user_agent: str | None = None,
    ) -> List[Dict]:
        """Return up to *limit* job listings matching *keywords*."""
        try:
            jobs_df = await asyncio.wait_for(
                asyncio.to_thread(
                    self._sync_scrape,
                    keywords=keywords,
                    location=location,
                    limit=limit,
                    country=country,
                    site_name=site_name,
                    google_search_term=google_search_term,
                    distance=distance,
                    is_remote=is_remote,
                    job_type=job_type,
                    easy_apply=easy_apply,
                    proxies=proxies,
                    ca_cert=ca_cert,
                    description_format=description_format,
                    linkedin_fetch_description=linkedin_fetch_description,
                    linkedin_company_ids=linkedin_company_ids,
                    offset=offset,
                    hours_old=hours_old,
                    enforce_annual_salary=enforce_annual_salary,
                    verbose=verbose,
                    user_agent=user_agent,
                ),
                timeout=_TIMEOUT,
            )
            return [
                {
                    "title": _cell_str(row.get("title"), "Unknown"),
                    "company": _cell_str(row.get("company"), "Unknown"),
                    "location": _cell_str(row.get("location"), location or ""),
                    "description": _cell_str(row.get("description")),
                    "job_url": _cell_str(row.get("job_url")),
                    "source": "JobSpy",
                }
                for _, row in jobs_df.iterrows()
            ]
        except asyncio.TimeoutError:
            logger.warning("jobspy_search_timeout", keywords=keywords, location=location)
            return []
        except Exception as e:
            logger.error("jobspy_search_error", error=str(e))
            return []

    @staticmethod
    def _sync_scrape(
        keywords: str,
        location: str | None,
        limit: int,
        country: str,
        site_name: str | List[str] | None = None,
        google_search_term: str | None = None,
        distance: int | None = None,
        is_remote: bool = False,
        job_type: str | None = None,
        easy_apply: bool | None = None,
        proxies: List[str] | str | None = None,
        ca_cert: str | None = None,
        description_format: str = "markdown",
        linkedin_fetch_description: bool | None = False,
        linkedin_company_ids: List[int] | None = None,
        offset: int | None = 0,
        hours_old: int | None = None,
        enforce_annual_salary: bool = False,
        verbose: int = 0,
        user_agent: str | None = None,
    ):
        from jobspy import scrape_jobs

        sites = normalize_jobspy_sites(site_name, country)

        scrape_kwargs: Dict = {
            "search_term": keywords,
            "location": location,
            "results_wanted": limit,
            "country_indeed": country,
            "is_remote": is_remote,
            "description_format": description_format,
            "enforce_annual_salary": enforce_annual_salary,
            "verbose": verbose,
            "site_name": sites,
        }

        if google_search_term is not None:
            scrape_kwargs["google_search_term"] = google_search_term
        if distance is not None:
            scrape_kwargs["distance"] = distance
        if job_type is not None:
            scrape_kwargs["job_type"] = job_type
        if easy_apply is not None:
            scrape_kwargs["easy_apply"] = easy_apply
        if proxies is not None:
            scrape_kwargs["proxies"] = proxies
        if ca_cert is not None:
            scrape_kwargs["ca_cert"] = ca_cert
        if linkedin_fetch_description:
            scrape_kwargs["linkedin_fetch_description"] = linkedin_fetch_description
        if linkedin_company_ids is not None:
            scrape_kwargs["linkedin_company_ids"] = linkedin_company_ids
        if offset is not None:
            scrape_kwargs["offset"] = offset
        if hours_old is not None:
            scrape_kwargs["hours_old"] = hours_old
        if user_agent is not None:
            scrape_kwargs["user_agent"] = user_agent

        return scrape_jobs(**scrape_kwargs)


def extract_jobspy_kwargs(decision: dict) -> dict:
    """Pull LLM-safe optional JobSpy filters from an agentic-search decision payload.

    Explicitly blocks privileged transport/TLS parameters (proxies, ca_cert,
    user_agent, verbose, linkedin_company_ids) from LLM-generated JSON.
    """
    jobspy_block = decision.get("jobspy")
    if not isinstance(jobspy_block, dict):
        jobspy_block = {}

    kwargs: dict = {}
    for key in JOBSPY_LLM_SAFE_KEYS:
        if key in jobspy_block:
            kwargs[key] = jobspy_block[key]
    return kwargs
