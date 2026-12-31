"""Evidence Ledger, Deterministic Market Stats & Citation Verifier.

Brings Perplexity / Google Deep Research-style provenance to JobPilot:
  1. Canonicalizes URLs (strips tracking params like utm_*, fbclid, gclid)
  2. Assigns immutable source IDs (`src-001`, `src-002`, ...) with content hashes
  3. Computes real quantitative stats in Python (companies, skill shares, salary)
     so the reporter LLM narrates verified math instead of guessing percentages
  4. Verifies every `[src-NNN]` citation in generated Markdown against the ledger
     and strips hallucinated/unknown source IDs
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import BaseModel, Field

from jobpilot.deep_research.guardrails import sanitize_untrusted_text

_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ref",
        "trk",
        "trackingid",
    }
)

_CITATION_RE = re.compile(r"\[(src-\d{3,})\]")
_SALARY_RE = re.compile(
    r"\$\s?(\d{2,3}(?:,\d{3})*|\d{2,3})\s?([kK])?(?:\s*[-–to]+\s*\$?\s?(\d{2,3}(?:,\d{3})*|\d{2,3})\s?([kK])?)?"
)

_CURATED_SKILLS = (
    "python",
    "typescript",
    "javascript",
    "react",
    "next.js",
    "node.js",
    "fastapi",
    "django",
    "flask",
    "aws",
    "gcp",
    "azure",
    "docker",
    "kubernetes",
    "terraform",
    "postgres",
    "postgresql",
    "pgvector",
    "redis",
    "kafka",
    "graphql",
    "sql",
    "pytorch",
    "tensorflow",
    "langchain",
    "langgraph",
    "llm",
    "rag",
    "go",
    "rust",
    "java",
)


def canonicalize_url(raw_url: str) -> str:
    """Normalize a job URL for reliable deduplication and provenance."""
    if not raw_url or not isinstance(raw_url, str):
        return ""
    url = raw_url.strip()
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return url
        clean_query = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if k.lower() not in _TRACKING_PARAMS
        ]
        clean_path = parsed.path.rstrip("/") or "/"
        return urlunparse(
            (
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                clean_path,
                "",
                urlencode(sorted(clean_query)),
                "",
            )
        )
    except Exception:
        return url


class EvidenceItem(BaseModel):
    """Immutable provenance record for a single retrieved job/source."""

    source_id: str
    url: str
    canonical_url: str
    title: str
    company: str
    source_tool: str
    location: str = ""
    salary_range: Optional[str] = None
    snippet: str = ""
    content_hash: str = ""
    fetched_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class EvidenceLedger:
    """Deduplicated ledger mapping canonical URLs -> `src-NNN` EvidenceItems."""

    def __init__(self, items: Optional[List[Dict[str, Any]]] = None) -> None:
        self._items: Dict[str, EvidenceItem] = {}
        self._url_index: Dict[str, str] = {}
        self._counter = 1
        if items:
            for raw in items:
                try:
                    ev = EvidenceItem.model_validate(raw)
                    self._items[ev.source_id] = ev
                    if ev.canonical_url:
                        self._url_index[ev.canonical_url] = ev.source_id
                    if ev.source_id.startswith("src-"):
                        num = int(ev.source_id.split("-")[1])
                        self._counter = max(self._counter, num + 1)
                except Exception:
                    continue

    def add_job(self, job: Dict[str, Any]) -> EvidenceItem:
        raw_url = str(job.get("job_url") or job.get("url") or "").strip()
        canon = canonicalize_url(raw_url)
        if canon and canon in self._url_index:
            return self._items[self._url_index[canon]]

        source_id = f"src-{self._counter:03d}"
        self._counter += 1
        desc = sanitize_untrusted_text(job.get("description"), max_chars=400)
        title = sanitize_untrusted_text(job.get("title") or "Unknown Role", max_chars=160)
        company = sanitize_untrusted_text(job.get("company") or "Unknown Company", max_chars=120)
        digest = hashlib.sha256(f"{canon}|{title}|{desc}".encode("utf-8")).hexdigest()[:16]

        item = EvidenceItem(
            source_id=source_id,
            url=raw_url,
            canonical_url=canon,
            title=title,
            company=company,
            source_tool=str(job.get("source") or "unknown"),
            location=sanitize_untrusted_text(job.get("location") or "", max_chars=120),
            salary_range=sanitize_untrusted_text(job.get("salary_range"), max_chars=80) or None,
            snippet=desc,
            content_hash=digest,
        )
        self._items[source_id] = item
        if canon:
            self._url_index[canon] = source_id
        return item

    def get(self, source_id: str) -> Optional[EvidenceItem]:
        return self._items.get(source_id)

    def all_items(self) -> List[EvidenceItem]:
        return list(self._items.values())

    def to_dicts(self) -> List[Dict[str, Any]]:
        return [item.model_dump() for item in self._items.values()]

    @classmethod
    def from_jobs(cls, jobs: List[Dict[str, Any]]) -> "EvidenceLedger":
        ledger = cls()
        for job in jobs:
            ledger.add_job(job)
        return ledger


def _parse_annual_dollars(num_str: str, k_suffix: Optional[str]) -> Optional[int]:
    try:
        val = int(num_str.replace(",", ""))
        if k_suffix:
            val *= 1000
        elif val < 1000:
            # Bare 2-3 digit numbers without 'k' are ambiguous (e.g. hourly rate)
            return None
        if 20_000 <= val <= 1_000_000:
            return val
        return None
    except ValueError:
        return None


def compute_market_stats(
    jobs: List[Dict[str, Any]],
    candidate_skills: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Deterministically compute market stats from retrieved job descriptions.

    Prevents the reporter LLM from inventing skill percentages or salary bands.
    """
    total = len(jobs)
    if total == 0:
        return {
            "total_jobs": 0,
            "top_companies": [],
            "skill_demand": [],
            "missing_high_demand_skills": [],
            "sources_breakdown": {},
            "salary_summary": None,
        }

    company_counts: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()
    skill_counts: Counter[str] = Counter()
    salaries: List[int] = []

    cand_skill_set = {str(s).strip().lower() for s in (candidate_skills or []) if s}
    skill_vocab = sorted(set(_CURATED_SKILLS) | cand_skill_set)

    for job in jobs:
        company = sanitize_untrusted_text(job.get("company") or "", 100).strip()
        if company and company.lower() not in {"unknown", "unknown company", "see url"}:
            company_counts[company] += 1

        src = str(job.get("source") or "unknown")
        source_counts[src] += 1

        text_blob = " ".join(
            [
                sanitize_untrusted_text(job.get("title") or "", 200),
                sanitize_untrusted_text(job.get("description") or "", 2000),
            ]
        ).lower()

        for skill in skill_vocab:
            pattern = r"\b" + re.escape(skill) + r"\b"
            if re.search(pattern, text_blob):
                skill_counts[skill] += 1

        sal_text = " ".join(
            [
                sanitize_untrusted_text(job.get("salary_range") or "", 100),
                sanitize_untrusted_text(job.get("description") or "", 1000),
            ]
        )
        for m in _SALARY_RE.finditer(sal_text):
            low = _parse_annual_dollars(m.group(1), m.group(2))
            if low is not None:
                salaries.append(low)
            if m.group(3):
                high = _parse_annual_dollars(m.group(3), m.group(4))
                if high is not None:
                    salaries.append(high)

    top_companies = [
        {"company": name, "count": count}
        for name, count in company_counts.most_common(10)
    ]

    skill_demand = [
        {
            "skill": skill,
            "count": count,
            "share_pct": round((count / total) * 100),
            "in_resume": skill in cand_skill_set,
        }
        for skill, count in skill_counts.most_common(12)
    ]

    missing_skills = [
        item for item in skill_demand if not item["in_resume"] and item["share_pct"] >= 20
    ][:6]

    salary_summary = None
    if salaries:
        salaries_sorted = sorted(salaries)
        mid = len(salaries_sorted) // 2
        median = (
            salaries_sorted[mid]
            if len(salaries_sorted) % 2 == 1
            else round((salaries_sorted[mid - 1] + salaries_sorted[mid]) / 2)
        )
        salary_summary = {
            "sample_count": len(salaries_sorted),
            "min_usd": salaries_sorted[0],
            "median_usd": median,
            "max_usd": salaries_sorted[-1],
        }

    return {
        "total_jobs": total,
        "top_companies": top_companies,
        "skill_demand": skill_demand,
        "missing_high_demand_skills": missing_skills,
        "sources_breakdown": dict(source_counts),
        "salary_summary": salary_summary,
    }


def verify_citations(markdown: str, ledger: EvidenceLedger) -> Dict[str, Any]:
    """Validate all `[src-NNN]` citations against the run's EvidenceLedger.

    Strips unknown/hallucinated citation tokens so unverified references never
    reach the user, and returns structured citation metadata for the UI.
    """
    if not markdown:
        return {
            "cleaned_markdown": "",
            "valid_citations": [],
            "dropped_citations": [],
            "citation_count": 0,
        }

    found_ids = _CITATION_RE.findall(markdown)
    valid_ids_ordered: List[str] = []
    dropped_ids: List[str] = []
    seen_valid = set()

    for sid in found_ids:
        if ledger.get(sid) is not None:
            if sid not in seen_valid:
                seen_valid.add(sid)
                valid_ids_ordered.append(sid)
        else:
            dropped_ids.append(sid)

    def _replace(match: re.Match[str]) -> str:
        sid = match.group(1)
        return match.group(0) if ledger.get(sid) is not None else ""

    cleaned = _CITATION_RE.sub(_replace, markdown)
    # Clean stray double spaces left by stripped tokens
    cleaned = re.sub(r" {2,}", " ", cleaned).strip()

    valid_citations = [
        ledger.get(sid).model_dump() for sid in valid_ids_ordered if ledger.get(sid) is not None
    ]

    return {
        "cleaned_markdown": cleaned,
        "valid_citations": valid_citations,
        "dropped_citations": sorted(set(dropped_ids)),
        "citation_count": len(valid_citations),
    }
