"""Phase v2.4 unit tests — 20-query benchmark, deterministic metrics & LLM-as-judge."""
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.unit
def test_golden_eval_queries_has_20_diverse_entries():
    from jobpilot.deep_research.evals import GOLDEN_EVAL_QUERIES

    assert len(GOLDEN_EVAL_QUERIES) == 20
    ids = {q["id"] for q in GOLDEN_EVAL_QUERIES}
    assert len(ids) == 20
    types = {q["type"] for q in GOLDEN_EVAL_QUERIES}
    assert types == {"straightforward", "breadth_first", "depth_first"}


@pytest.mark.unit
def test_compute_deterministic_eval_metrics():
    from jobpilot.deep_research.evals import compute_deterministic_eval_metrics
    from jobpilot.deep_research.harness.evidence.ledger import EvidenceLedger

    ledger = EvidenceLedger.from_jobs(
        [{"title": "AI Eng", "company": "Acme", "job_url": "https://acme.example/1"}]
    )
    metrics = compute_deterministic_eval_metrics(
        {
            "jobs_list": [{"title": "AI Eng", "job_url": "https://acme.example/1"}],
            "evidence_ledger": ledger.to_dicts(),
            "market_analysis_report": "Acme is hiring [src-001] and FakeCo [src-999].",
            "run_usage": {"tool_calls": 4, "cost_usd": 0.012},
        }
    )
    assert metrics["unique_jobs"] == 1
    assert metrics["citation_count"] == 1
    assert metrics["dropped_citations"] == 1
    assert metrics["citation_validity_rate"] == 0.5
    assert metrics["tool_calls"] == 4
    assert metrics["cost_usd"] == 0.012


@pytest.mark.unit
@pytest.mark.asyncio
async def test_evaluate_with_llm_judge_returns_validated_score():
    from jobpilot.deep_research.evals import evaluate_with_llm_judge

    fake_llm = MagicMock()
    fake_llm.process_message = AsyncMock(
        return_value={
            "score": 0.86,
            "passed": True,
            "factual_accuracy": 0.9,
            "citation_accuracy": 0.9,
            "completeness": 0.8,
            "source_quality": 0.85,
            "tool_efficiency": 0.85,
            "notes": "Well-grounded report with clear citations.",
        }
    )

    score = await evaluate_with_llm_judge(
        "Remote Senior Python AI Engineer roles",
        {"market_analysis_report": "Acme is hiring [src-001].", "jobs_list": []},
        llm_client=fake_llm,
    )
    assert score.passed is True
    assert score.score == 0.86
    assert score.citation_accuracy == 0.9
