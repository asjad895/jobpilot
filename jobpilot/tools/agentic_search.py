"""Agentic job search node — genuine ReAct-style multi-turn loop.

The LLM decides:
  - Which search terms / location / country to use each turn
  - Whether to run another search or finalize the results

Up to MAX_TURNS searches are executed.  Results are accumulated and
deduplicated across turns.  Each unique job receives a stable
``search_job_id`` and is listed in markdown for the query agent to review
before deciding the next action.

Anchor jobs (liked by the candidate from a previous pipeline run) bias
the search toward similar roles.
"""
import asyncio
import json
import structlog
from typing import Dict, List

from jobpilot.core.config import get_settings
from jobpilot.core.state import CandidateState
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider
from jobpilot.intelligence.prompts import SYSTEM_PROMPTS
from jobpilot.tools.exa_search import ExaSearchTool
from jobpilot.tools.jobspy_search import (
    DEFAULT_JOB_COUNTRY,
    JobSpySearchTool,
    extract_jobspy_kwargs,
)
from jobpilot.tools.yc_search import YCSearchTool

logger = structlog.get_logger(__name__)

MAX_TURNS = 3
RESULTS_PER_TOOL = 5
_DESCRIPTION_PREVIEW_CHARS = 500


def _next_search_job_id(counter: int) -> str:
    return f"sj-{counter:03d}"


def _parse_id_counter(jobs: List[Dict]) -> int:
    """Return the next unused numeric suffix for search_job_id assignment."""
    max_num = 0
    for job in jobs:
        sid = job.get("search_job_id", "")
        if isinstance(sid, str) and sid.startswith("sj-"):
            try:
                max_num = max(max_num, int(sid[3:]))
            except ValueError:
                continue
    return max_num + 1


def _job_url_key(job: Dict) -> str:
    return job.get("job_url") or job.get("url") or ""


def _ensure_search_job_ids(jobs: List[Dict]) -> List[Dict]:
    """Assign search_job_id to any job that does not already have one."""
    counter = _parse_id_counter(jobs)
    tagged: List[Dict] = []
    for job in jobs:
        row = dict(job)
        if not row.get("search_job_id"):
            row["search_job_id"] = _next_search_job_id(counter)
            counter += 1
        tagged.append(row)
    return tagged


def _dedup(jobs: List[Dict]) -> List[Dict]:
    """Remove duplicate listings by job_url; keep insertion order."""
    seen: set = set()
    unique: List[Dict] = []
    for job in jobs:
        key = _job_url_key(job)
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        unique.append(job)
    return unique


def _merge_jobs(existing: List[Dict], incoming: List[Dict]) -> List[Dict]:
    """Append new tool results, dedupe by URL, assign search_job_id to new rows."""
    merged = list(existing)
    seen_urls = {_job_url_key(job) for job in merged if _job_url_key(job)}
    counter = _parse_id_counter(merged)

    for job in incoming:
        url = _job_url_key(job)
        if url and url in seen_urls:
            continue
        if url:
            seen_urls.add(url)

        row = dict(job)
        if not row.get("search_job_id"):
            row["search_job_id"] = _next_search_job_id(counter)
            counter += 1
        merged.append(row)

    return merged


def _truncate(text, limit: int = _DESCRIPTION_PREVIEW_CHARS) -> str:
    if not isinstance(text, str):
        text = str(text) if text is not None else ""
        if text.lower() == "nan":
            text = ""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def format_jobs_markdown(jobs: List[Dict]) -> str:
    """Render accumulated jobs as markdown for the search decision agent."""
    if not jobs:
        return "_No jobs accumulated yet._"

    sections: List[str] = []
    for job in jobs:
        description = _truncate(job.get("description", ""))
        sections.append(
            "\n".join(
                [
                    f"### {job.get('search_job_id', 'sj-???')}",
                    f"- **Title:** {job.get('title', 'Unknown')}",
                    f"- **Company:** {job.get('company', 'Unknown')}",
                    f"- **Location:** {job.get('location', 'Unknown')}",
                    f"- **Source:** {job.get('source', 'Unknown')}",
                    f"- **URL:** {job.get('job_url') or job.get('url') or 'N/A'}",
                    f"- **Description:** {description or 'N/A'}",
                ]
            )
        )
    return "\n\n".join(sections)


async def _run_tools(
    search_term: str,
    location: str,
    country: str,
    jobspy: JobSpySearchTool,
    exa: ExaSearchTool,
    yc: YCSearchTool,
    jobspy_kwargs: dict | None = None,
) -> List[Dict]:
    """Execute all three search tools in parallel and return combined results."""
    jobspy_opts = dict(jobspy_kwargs or {})
    jobspy_limit = jobspy_opts.pop("limit", RESULTS_PER_TOOL)

    results = await asyncio.gather(
        jobspy.search(
            search_term,
            location=location,
            limit=jobspy_limit,
            country=country,
            **jobspy_opts,
        ),
        exa.search(f"Hiring {search_term} startup {location}", limit=RESULTS_PER_TOOL),
        yc.search(search_term, limit=RESULTS_PER_TOOL),
        return_exceptions=True,
    )
    combined: List[Dict] = []
    tool_names = ["JobSpy", "Exa", "YCombinator"]
    for tool_name, result in zip(tool_names, results):
        if isinstance(result, Exception):
            logger.warning("search_tool_error", tool=tool_name, error=str(result))
        else:
            combined.extend(result)
    return combined


async def agentic_job_search_node(state: CandidateState) -> CandidateState:
    """ReAct loop: LLM decides what to search → tools execute → repeat up to MAX_TURNS.

    The loop:
      1. Present accumulated jobs (with search_job_id) to the LLM in markdown.
      2. Ask the LLM (AGENTIC_SEARCH_DECISION prompt) for the next action.
      3. If action == "search": run the tools, merge + dedup + assign IDs.
      4. If action == "finalize" or turn limit reached: stop.
    """
    candidate_id = state.get("candidate_id", "?")
    logger.info("agentic_search_started", candidate_id=candidate_id)

    config = get_settings()
    llm = LLMFactory.get_client(provider=resolve_llm_provider())
    jobspy = JobSpySearchTool()
    exa = ExaSearchTool(api_key=config.EXA_API_KEY or "")
    yc = YCSearchTool()

    extracted_json = state.get("extracted_json") or {}
    anchors = state.get("selected_job_anchors") or []
    refine_instructions = (state.get("refine_search_message") or "").strip()
    accumulated_jobs: List[Dict] = _ensure_search_job_ids(
        list(state.get("jobs_list") or [])
    )

    search_history: List[dict] = []

    for turn in range(1, MAX_TURNS + 1):
        # ----------------------------------------------------------------
        # Build the LLM decision payload (includes markdown job catalog)
        # ----------------------------------------------------------------
        decision_payload = {
            "candidate_profile": extracted_json,
            "selected_job_anchors": anchors,
            "accumulated_jobs_count": len(accumulated_jobs),
            "accumulated_jobs_markdown": format_jobs_markdown(accumulated_jobs),
            "search_history": search_history,
            "remaining_turns": MAX_TURNS - turn + 1,
            "max_jobs_per_search_turn": RESULTS_PER_TOOL * 3,
        }
        if refine_instructions:
            decision_payload["user_refinement_instructions"] = refine_instructions

        try:
            from jobpilot.core.callbacks import StreamingPubSubCallback
            callbacks = [StreamingPubSubCallback(candidate_id, "SEARCH_PLANNER_NODE")]
            
            decision = await llm.process_message(
                SYSTEM_PROMPTS["AGENTIC_SEARCH_DECISION"],
                json.dumps(decision_payload, default=str),
                response_schema=True,
                callbacks=callbacks,
            )
        except Exception as e:
            logger.error("agentic_decision_failed", turn=turn, error=str(e))
            skills = extracted_json.get("skills", [])
            decision = {
                "action": "search",
                "search_term": skills[0] if skills else "Software Engineer",
                "location": "Remote",
                "country": DEFAULT_JOB_COUNTRY,
                "jobspy": {"site_name": ["linkedin", "indeed", "naukri"]},
                "reasoning": "LLM decision failed — using fallback query",
            }

        action = decision.get("action", "search")
        reasoning = decision.get("reasoning", "")
        logger.info(
            "agentic_decision",
            turn=turn,
            action=action,
            reasoning=reasoning,
            accumulated_jobs=len(accumulated_jobs),
            candidate_id=candidate_id,
        )

        if action == "finalize":
            logger.info("agentic_search_finalized", turn=turn, candidate_id=candidate_id)
            break

        # ----------------------------------------------------------------
        # Execute the search tools
        # ----------------------------------------------------------------
        search_term = decision.get("search_term", "Software Engineer")
        location = decision.get("location", "Remote")
        country = decision.get("country", DEFAULT_JOB_COUNTRY)
        jobspy_kwargs = extract_jobspy_kwargs(decision)

        new_jobs = await _run_tools(
            search_term,
            location,
            country,
            jobspy,
            exa,
            yc,
            jobspy_kwargs=jobspy_kwargs,
        )
        before_count = len(accumulated_jobs)
        accumulated_jobs = _merge_jobs(accumulated_jobs, new_jobs)
        new_unique = len(accumulated_jobs) - before_count

        search_history.append(
            {
                "turn": turn,
                "search_term": search_term,
                "location": location,
                "country": country,
                "jobspy": jobspy_kwargs or None,
                "results_found": len(new_jobs),
                "new_unique_jobs": new_unique,
            }
        )

        logger.info(
            "agentic_turn_complete",
            turn=turn,
            raw_results=len(new_jobs),
            new_unique=new_unique,
            total_accumulated=len(accumulated_jobs),
            candidate_id=candidate_id,
        )

    state["jobs_list"] = accumulated_jobs
    state["status"] = "JOBS_RETRIEVED"
    logger.info(
        "agentic_search_done",
        total_jobs=len(accumulated_jobs),
        candidate_id=candidate_id,
    )
    return state
