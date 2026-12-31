import asyncio
import json
from datetime import datetime, timezone
import structlog
from langchain_core.runnables import RunnableConfig

from jobpilot.core.callbacks import emit_node_status
from jobpilot.core.state import CandidateState
from jobpilot.deep_research.guardrails import (
    resolve_scoped_user_id,
    sanitize_untrusted_text,
    wrap_untrusted_block,
)
from jobpilot.deep_research.harness.evidence.ledger import (
    EvidenceLedger,
    compute_market_stats,
    verify_citations,
)
from jobpilot.deep_research.prompts import REPORTER_SYSTEM_PROMPT
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider

logger = structlog.get_logger(__name__)


def _preview(value, limit: int) -> str:
    """Slice sanitized text fields; JobSpy may leave description as float NaN."""
    return sanitize_untrusted_text(value, max_chars=limit)


async def reporting_node(state: CandidateState, config: RunnableConfig) -> CandidateState:
    """Reporting node with EvidenceLedger, Python-computed stats & citation checks."""
    candidate_id = state.get("candidate_id", "?")
    logger.info("reporting_node_started", candidate_id=candidate_id)

    jobs = state.get("jobs_list") or []
    resume_json = state.get("extracted_json") or {}

    if not jobs:
        report_markdown = (
            "## Market Analysis Report\n\n"
            "No new matching roles were retrieved in this search run. "
            "Try broadening your target roles, skills, or location preferences and re-running.\n\n"
            "## Executive Summary\n\n"
            "This campaign returned no unseen matching job listings, so market insights could not be compiled. "
            "Broadening search criteria is recommended for the next run."
        )
        state["market_stats"] = compute_market_stats([], resume_json.get("skills"))
        state["citations"] = []
    else:
        # 1. Build / reuse EvidenceLedger so every listing has an immutable src-NNN ID
        ledger = EvidenceLedger(state.get("evidence_ledger"))
        cited_sources = []
        for job in jobs[:20]:
            ev = ledger.add_job(job)
            cited_sources.append(
                {
                    "source_id": ev.source_id,
                    "title": ev.title,
                    "company": ev.company,
                    "source_tool": ev.source_tool,
                    "location": ev.location,
                    "salary_range": ev.salary_range,
                    "url": ev.canonical_url or ev.url,
                    "snippet": _preview(ev.snippet, 300),
                }
            )

        # 2. Compute deterministic market stats in Python (prevents LLM math hallucination)
        stats = compute_market_stats(jobs, candidate_skills=resume_json.get("skills") or [])
        state["evidence_ledger"] = ledger.to_dicts()
        state["market_stats"] = stats

        llm = LLMFactory.get_client(provider=resolve_llm_provider())

        from jobpilot.intelligence.memory import semantic_manager, JobPilotMemoryModule

        user_id = await resolve_scoped_user_id(state)
        past_sessions = await semantic_manager.retrieve_relevant_memories(
            str(user_id), "past campaign summaries", JobPilotMemoryModule.CAMPAIGN_SUMMARY, limit=3
        )

        user_prompt = "\n\n".join(
            [
                f"VERIFIED_MARKET_STATS (computed deterministically — use these exact numbers):\n{json.dumps(stats, indent=2)}",
                wrap_untrusted_block("untrusted_resume", json.dumps(resume_json), max_chars=4000),
                wrap_untrusted_block("untrusted_scraped_jobs", json.dumps(cited_sources), max_chars=10000),
                wrap_untrusted_block(
                    "untrusted_past_sessions",
                    json.dumps(past_sessions) if past_sessions else "(none)",
                    max_chars=2000,
                ),
            ]
        )

        try:
            from jobpilot.core.callbacks import StreamingPubSubCallback

            callbacks = [
                StreamingPubSubCallback(
                    candidate_id, "DEEP_RESEARCH_REPORTER", flush_interval=20, stream_tokens=True
                )
            ]
            raw_report = await llm.process_message(
                REPORTER_SYSTEM_PROMPT,
                user_prompt,
                response_schema=False,
                callbacks=callbacks,
            )
            # 3. Deterministic post-synthesis citation verification
            verification = verify_citations(raw_report, ledger)
            report_markdown = verification["cleaned_markdown"]
            state["citations"] = verification["valid_citations"]

            await emit_node_status(
                candidate_id,
                "DEEP_RESEARCH_REPORTER",
                f"Verified {verification['citation_count']} citations"
                + (
                    f" (stripped {len(verification['dropped_citations'])} invalid)"
                    if verification["dropped_citations"]
                    else ""
                ),
                status="verified",
                data={
                    "citation_count": verification["citation_count"],
                    "dropped_count": len(verification["dropped_citations"]),
                },
            )
        except Exception as e:
            logger.error("reporting_failed", candidate_id=candidate_id, error=str(e))
            report_markdown = "## Market Analysis Report\n\n_Failed to generate report due to an error._"
            state["citations"] = []

    updated_at_dt = datetime.now(timezone.utc)
    updated_at_iso = updated_at_dt.isoformat()
    updated_label = updated_at_dt.strftime("%Y-%m-%d %H:%M UTC")
    provenance_line = (
        f"\n\n---\n_Updated: {updated_label} · Session: `{candidate_id}` · "
        f"[View Agent Radar Chat](/radar) · Sources verified: {len(state.get('citations') or [])}_"
    )
    report_markdown = f"{report_markdown.rstrip()}{provenance_line}"

    state["market_analysis_report"] = report_markdown
    state["report_updated_at"] = updated_at_iso
    state["status"] = "REPORT_GENERATED"

    # Durable campaign-level copy (survives checkpoint TTL / multi-device restore)
    try:
        from jobpilot.storage.identity import save_campaign_market_report

        await asyncio.to_thread(
            save_campaign_market_report,
            candidate_id,
            report_markdown,
        )
    except Exception as e:
        logger.error("campaign_report_persist_failed", candidate_id=candidate_id, error=str(e))

    logger.info("reporting_node_completed", candidate_id=candidate_id)
    return state
