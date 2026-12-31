from typing import TypedDict, List, Optional


class CandidateState(TypedDict):
    """
    Global state of the resume pipeline, passed between all LangGraph nodes.

    Fields injected by HITL resume:
      corrected_email     — operator-supplied email when critic finds it missing
      user_feedback       — free-text feedback from the human_feedback interrupt
      outreach_approved   — True when the candidate approves email outreach
    """
    candidate_id: str
    user_id: Optional[str]              # Authenticated User.id UUID (never inferred from PDF)
    pdf_path: str
    raw_markdown: str
    extracted_json: dict

    jobs_list: List[dict]               # Accumulated pool of matching jobs
    selected_job_anchors: List[dict]    # Jobs marked as relevant by the candidate

    # HITL-injected values (populated by resume_candidate in the worker)
    corrected_email: Optional[str]      # Supplied when critic flags missing email
    user_feedback: str                  # Legacy; refine uses refine_search_message
    outreach_approved: Optional[bool]   # Legacy outreach consent
    approved_opportunity_id: Optional[str]  # DB opportunity UUID for swipe approvals
    refine_search_message: str          # Campaign-level steer for a refine_search run
    refine_search_count: int            # Completed refine_search runs (max 3 per campaign)

    job_recommendation_report: str
    drafted_email: str
    status: str
    error_log: str

    # Deep Research fields
    search_plan: dict
    market_analysis_report: str
    search_depth: int
    market_signals: list
    retry_count: int

    # Phase 1 Harness fields (citations, stats, usage, policy audit)
    evidence_ledger: list
    citations: list
    market_stats: dict
    run_usage: dict
    policy_audit: list
    report_updated_at: str
