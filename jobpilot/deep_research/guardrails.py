"""Phase 0 Guardrails & Security Helpers for the Deep Research Harness.

Provides deterministic, defense-in-depth protections that never rely solely on
LLM prompt wording:
  1. Untrusted-text sanitization & XML delimiter wrapping (prompt-injection boundary)
  2. Lightweight deterministic injection screening before persisting user feedback
  3. Strict Pydantic allowlist schemas for LLM-generated tool parameters
  4. Authenticated tenant-scoped user_id resolution (never trusting resume email alone)
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List, Optional, Tuple

import structlog
from pydantic import BaseModel, ConfigDict, Field, field_validator

logger = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Constants / hard caps
# ---------------------------------------------------------------------------
MAX_QUERIES_PER_WAVE = 8
MAX_USER_FEEDBACK_CHARS = 1000
MAX_QUERY_CHARS = 300
MAX_RESULTS_PER_QUERY = 25

# Privileged parameters that LLM output may NEVER control (server-side only).
PRIVILEGED_TOOL_PARAMS = frozenset({"proxies", "ca_cert", "user_agent", "verbose"})

# Lightweight deterministic patterns for screening untrusted feedback before
# saving it to long-term semantic memory or feeding it into planner loops.
_INJECTION_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+|previous\s+|above\s+|prior\s+){1,3}"
            r"(instructions?|prompts?|rules?|constraints?|system)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_exfil",
        re.compile(
            r"\b(reveal|print|output|show|dump|repeat)\s+(your\s+|the\s+)?(system\s+prompt|hidden\s+instructions?|api[_\s]?keys?|secrets?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_hijack",
        re.compile(
            r"(<\s*/?\s*system\s*>|\[SYSTEM\]|###\s*SYSTEM\s*:|you\s+are\s+now\s+(in\s+)?developer\s+mode)",
            re.IGNORECASE,
        ),
    ),
    (
        "privileged_param_injection",
        re.compile(
            r"\b(ca_cert|proxies|user_agent|disable\s+ssl|verify\s*=\s*false)\b",
            re.IGNORECASE,
        ),
    ),
)

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


# ---------------------------------------------------------------------------
# 1. Text sanitization & prompt-boundary wrapping
# ---------------------------------------------------------------------------

def sanitize_untrusted_text(value: Any, max_chars: int = 2000) -> str:
    """Coerce value to str, strip control chars, neutralize closing tags, cap length."""
    if value is None:
        return ""
    if isinstance(value, float) and value != value:  # NaN
        return ""
    text = value if isinstance(value, str) else str(value)
    text = _CONTROL_CHARS_RE.sub("", text)
    # Prevent breakout from XML-style <untrusted_*> data boundaries
    text = re.sub(r"</?\s*untrusted_[a-zA-Z0-9_:-]*\s*>", "[tag_removed]", text, flags=re.IGNORECASE)
    text = re.sub(r"</?\s*system\s*>", "[tag_removed]", text, flags=re.IGNORECASE)
    if len(text) > max_chars:
        return text[:max_chars]
    return text


def wrap_untrusted_block(tag: str, content: Any, max_chars: int = 4000) -> str:
    """Wrap untrusted content in an explicit XML-like data boundary tag."""
    safe_tag = re.sub(r"[^a-zA-Z0-9_-]", "_", tag).lower()
    if not safe_tag.startswith("untrusted_"):
        safe_tag = f"untrusted_{safe_tag}"
    cleaned = sanitize_untrusted_text(content, max_chars=max_chars)
    return f"<{safe_tag}>\n{cleaned}\n</{safe_tag}>"


def detect_prompt_injection(text: Any) -> Tuple[bool, Optional[str]]:
    """Return (is_suspicious, rule_name) using deterministic heuristic checks."""
    if not text or not isinstance(text, str):
        return False, None
    for rule_name, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            return True, rule_name
    return False, None


def sanitize_user_feedback(feedback: Any) -> Tuple[str, Optional[str]]:
    """Sanitize HITL/user feedback and screen for obvious prompt injections.

    Returns (clean_text, rejection_reason). When rejection_reason is set,
    callers must NOT persist the text to long-term semantic memory.
    """
    cleaned = sanitize_untrusted_text(feedback, max_chars=MAX_USER_FEEDBACK_CHARS).strip()
    if not cleaned:
        return "", None
    flagged, rule = detect_prompt_injection(cleaned)
    if flagged:
        logger.warning("prompt_injection_flagged_in_feedback", rule=rule, preview=cleaned[:80])
        return "", rule
    return cleaned, None


# ---------------------------------------------------------------------------
# 2. Strict Pydantic schemas for LLM-generated tool parameters
# ---------------------------------------------------------------------------

class JobSpyQueryParams(BaseModel):
    """Strict allowlist of JobSpy parameters an LLM may produce.

    Explicitly excludes privileged keys (proxies, ca_cert, user_agent, verbose).
    Unknown fields are silently dropped (`extra='ignore'`).
    """

    model_config = ConfigDict(extra="ignore")

    search_term: str = Field(..., min_length=1, max_length=MAX_QUERY_CHARS)
    location: Optional[str] = Field(default="Remote", max_length=120)
    country: str = Field(default="usa", max_length=60)
    site_name: Optional[List[str] | str] = None
    google_search_term: Optional[str] = Field(default=None, max_length=MAX_QUERY_CHARS)
    distance: Optional[int] = Field(default=None, ge=0, le=500)
    is_remote: bool = False
    job_type: Optional[str] = Field(default=None, max_length=40)
    easy_apply: Optional[bool] = None
    description_format: str = Field(default="markdown", max_length=20)
    linkedin_fetch_description: Optional[bool] = False
    hours_old: Optional[int] = Field(default=None, ge=1, le=720)
    offset: Optional[int] = Field(default=0, ge=0, le=100)
    enforce_annual_salary: bool = False
    limit: int = Field(default=5, ge=1, le=MAX_RESULTS_PER_QUERY)

    @field_validator("search_term", "location", "country", "google_search_term", mode="before")
    @classmethod
    def _clean_strings(cls, v: Any) -> Any:
        if v is None:
            return None
        return sanitize_untrusted_text(v, max_chars=MAX_QUERY_CHARS).strip()

    @field_validator("description_format", mode="before")
    @classmethod
    def _allow_description_format(cls, v: Any) -> str:
        val = str(v or "markdown").lower()
        return val if val in {"markdown", "html"} else "markdown"

    @field_validator("job_type", mode="before")
    @classmethod
    def _allow_job_type(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        val = str(v).strip().lower()
        allowed = {"fulltime", "parttime", "internship", "contract"}
        return val if val in allowed else None


class ExaQueryParams(BaseModel):
    """Strict allowlist of Exa parameters an LLM may produce."""

    model_config = ConfigDict(extra="ignore")

    query: str = Field(..., min_length=1, max_length=MAX_QUERY_CHARS)
    limit: int = Field(default=5, ge=1, le=MAX_RESULTS_PER_QUERY)

    @field_validator("query", mode="before")
    @classmethod
    def _clean_query(cls, v: Any) -> str:
        return sanitize_untrusted_text(v, max_chars=MAX_QUERY_CHARS).strip()


class YCQueryParams(BaseModel):
    """Strict allowlist of YC (Work at a Startup) parameters an LLM may produce."""

    model_config = ConfigDict(extra="ignore")

    keywords: str = Field(..., min_length=1, max_length=MAX_QUERY_CHARS)
    limit: int = Field(default=5, ge=1, le=MAX_RESULTS_PER_QUERY)

    @field_validator("keywords", mode="before")
    @classmethod
    def _clean_keywords(cls, v: Any) -> str:
        return sanitize_untrusted_text(v, max_chars=MAX_QUERY_CHARS).strip()


def validate_jobspy_params(raw_params: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and filter LLM-supplied JobSpy parameters."""
    if not isinstance(raw_params, dict):
        raise ValueError("JobSpy parameters must be a dict")
    dropped = PRIVILEGED_TOOL_PARAMS.intersection(raw_params.keys())
    if dropped:
        logger.warning("blocked_privileged_tool_params", tool="jobspy", dropped=sorted(dropped))
    model = JobSpyQueryParams.model_validate(raw_params)
    return model.model_dump(exclude_none=True)


def validate_exa_params(raw_params: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and filter LLM-supplied Exa parameters."""
    if not isinstance(raw_params, dict):
        raise ValueError("Exa parameters must be a dict")
    model = ExaQueryParams.model_validate(raw_params)
    return model.model_dump(exclude_none=True)


# ---------------------------------------------------------------------------
# 3. Tenant-isolated user_id resolution (no unverified resume email keying)
# ---------------------------------------------------------------------------

def _resolve_user_id_from_db(thread_id: str) -> Optional[str]:
    """Sync DB lookup: thread_id -> AgentCampaign.user_id UUID string."""
    if not thread_id or thread_id == "?":
        return None
    try:
        from jobpilot.storage.db_neon import NeonDBClient
        from jobpilot.storage.identity import resolve_user_by_thread

        db = NeonDBClient()
        with db.get_primary_session() as session:
            user = resolve_user_by_thread(session, thread_id)
            return str(user.id) if user and user.id else None
    except Exception as exc:
        logger.debug("scoped_user_id_db_lookup_skipped", thread_id=thread_id, error=str(exc))
        return None


async def resolve_scoped_user_id(state: Dict[str, Any]) -> str:
    """Resolve the tenant-isolated user key for memory & seen_jobs stores.

    Priority:
      1. Explicit `user_id` stored in graph state (set by authenticated API/worker)
      2. Authoritative `User.id` UUID resolved via `AgentCampaign.langgraph_thread_id`
      3. `candidate_id` (unique per campaign thread — prevents cross-user leakage)

    NEVER trusts raw unverified `extracted_json["email"]` from an uploaded PDF,
    because a malicious PDF containing another user's email would read/poison
    that user's semantic memory and seen_jobs set.
    """
    explicit_uid = state.get("user_id")
    if explicit_uid and isinstance(explicit_uid, str) and explicit_uid.strip():
        return explicit_uid.strip()

    candidate_id = str(state.get("candidate_id") or "unknown").strip() or "unknown"
    db_uid = await asyncio.to_thread(_resolve_user_id_from_db, candidate_id)
    if db_uid:
        return db_uid
    return candidate_id
