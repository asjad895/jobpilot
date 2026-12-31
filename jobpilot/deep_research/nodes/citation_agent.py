"""Dedicated CitationAgent node (v2.3) adapted from `system_design/prompts/citations_agent.md`.

Separates report synthesis from claim-level citation attribution, then runs
the deterministic `verify_citations()` harness check to guarantee zero
hallucinated `[src-NNN]` references ever reach the user.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional

import structlog

from jobpilot.deep_research.guardrails import wrap_untrusted_block
from jobpilot.deep_research.harness.evidence.ledger import EvidenceLedger, verify_citations
from jobpilot.intelligence.llm_factory import BaseLLMClient, ModelTierRouter

logger = structlog.get_logger(__name__)

_CITATION_AGENT_SYSTEM_PROMPT = """You are an agent for adding correct citations to a research report.
You are given a report within <untrusted_synthesized_text> tags and verified sources within <untrusted_sources> tags.

Rules:
- Keep ALL prose content identical — ONLY insert inline citation tags like `[src-001]` where the sources directly support the claim.
- Cite meaningful semantic units (prefer the end of sentences after key facts).
- Avoid redundant citations to the same source within the same sentence.
- ONLY use `source_id` values present in <untrusted_sources>. Never invent IDs or URLs.

Output the report wrapped inside <exact_text_with_citation> and </exact_text_with_citation> tags.
"""

_EXTRACT_RE = re.compile(
    r"<exact_text_with_citation>\s*([\s\S]*?)\s*</exact_text_with_citation>",
    re.IGNORECASE,
)


async def add_citations(
    report_markdown: str,
    ledger: EvidenceLedger,
    *,
    llm_client: Optional[BaseLLMClient] = None,
) -> Dict[str, Any]:
    """Run LLM citation attribution followed by deterministic verification."""
    items = ledger.all_items()
    if not report_markdown.strip() or not items:
        return verify_citations(report_markdown, ledger)

    compact_sources = [
        {
            "source_id": item.source_id,
            "title": item.title,
            "company": item.company,
            "url": item.canonical_url or item.url,
            "snippet": item.snippet[:260],
        }
        for item in items[:25]
    ]

    user_prompt = "\n\n".join(
        [
            wrap_untrusted_block("untrusted_synthesized_text", report_markdown, max_chars=9000),
            wrap_untrusted_block("untrusted_sources", json.dumps(compact_sources), max_chars=8000),
        ]
    )

    llm = llm_client or ModelTierRouter.get_client("fast")
    try:
        raw_out = await llm.process_message(
            _CITATION_AGENT_SYSTEM_PROMPT,
            user_prompt,
            response_schema=False,
        )
        text_out = str(raw_out or "")
        match = _EXTRACT_RE.search(text_out)
        cited_markdown = match.group(1).strip() if match else text_out.strip()
        if not cited_markdown:
            cited_markdown = report_markdown
    except Exception as exc:
        logger.warning("citation_agent_failed_falling_back", error=str(exc))
        cited_markdown = report_markdown

    # Deterministic safety net: strip any unknown/hallucinated [src-NNN]
    return verify_citations(cited_markdown, ledger)
