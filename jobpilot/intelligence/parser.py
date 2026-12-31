import asyncio
import json

import structlog

from jobpilot.core.state import CandidateState
from jobpilot.intelligence.fallback_parser import PyMuPDFParser
from jobpilot.intelligence.llm_factory import LLMFactory, resolve_llm_provider
from jobpilot.intelligence.prompts import SYSTEM_PROMPTS
from jobpilot.intelligence.vlm_factory import VLMFactory

logger = structlog.get_logger(__name__)


async def ocr_parser_node(state: CandidateState, llm_provider: str = "gemini") -> CandidateState:
    """Converts PDF page to an image and extracts raw text layout."""
    if state.get("raw_markdown"):
        state["status"] = "PARSED"
        return state

    pdf_path = state.get("pdf_path", "")
    if not pdf_path:
        state["error_log"] = "No resume PDF path in state. Upload a resume before starting the pipeline."
        state["status"] = "OCR_FAILED"
        logger.error("ocr_no_pdf_path", candidate_id=state.get("candidate_id"))
        return state

    try:
        from jobpilot.core.config import get_settings
        settings = get_settings()

        if settings.VLM_OFF:
            raise Exception("VLM calls are disabled by config.")

        vlm = VLMFactory.get_client(provider=llm_provider)
        state["raw_markdown"] = await vlm.process_multimodal(state["pdf_path"], SYSTEM_PROMPTS["VLM_OCR"])
        state["status"] = "PARSED"
    except Exception as e:
        if "VLM calls are disabled by config" not in str(e):
            logger.warning("vlm_ocr_failed", error=str(e), file_path=state.get("pdf_path"))
        try:
            fallback = PyMuPDFParser()
            state["raw_markdown"] = fallback.parse_to_markdown(state["pdf_path"])
            state["status"] = "PARSED"
            logger.info("pymupdf_fallback_success", file_path=state.get("pdf_path"))
        except Exception as fallback_e:
            state["error_log"] = f"OCR completely failed (VLM and PyMuPDF): {str(fallback_e)}"
            state["status"] = "OCR_FAILED"
            logger.error("ocr_completely_failed", error=str(fallback_e))
    return state


async def json_extractor_node(state: CandidateState, llm_provider: str | None = None) -> CandidateState:
    """Extracts key resume metrics into structured format using the enriched ResumeSchema."""
    try:
        llm = LLMFactory.get_client(provider=resolve_llm_provider(llm_provider))
        user_content = f"Extract the following resume data carefully:\n\n{state['raw_markdown']}"
        structured_data = await llm.process_message(
            SYSTEM_PROMPTS["ATS_EXTRACTOR"], user_content, response_schema=True
        )
        state["extracted_json"] = structured_data
        state["status"] = "EXTRACTED"
    except Exception as e:
        state["error_log"] = f"LLM Generation Error: {str(e)}"
        state["status"] = "EXTRACTION_FAILED"
    return state


async def critic_node(state: CandidateState) -> CandidateState:
    """Audits extracted JSON for quality and persists identity to the DB on success.

    On VALIDATED: calls upsert_user_campaign_profile() via asyncio.to_thread
    so that User + AgentCampaign + CandidateProfile are all persisted before
    the expensive search/scoring phase.
    """
    from langgraph.types import interrupt
    from jobpilot.storage.email_validation import is_valid_email, normalize_email

    auth_user_id = state.get("user_id")
    email_resolved = False
    while not email_resolved:
        data = state.get("extracted_json") or {}
        email = data.get("email") or data.get("Email")

        if not email or not is_valid_email(normalize_email(str(email))):
            # Authenticated users already have a verified login email — default
            # contact email instead of stalling the entire pipeline.
            if auth_user_id:
                def _lookup_account_email() -> str | None:
                    import uuid as _uuid
                    from jobpilot.storage.db_neon import NeonDBClient
                    from jobpilot.schema.models import User

                    db = NeonDBClient()
                    with db.get_primary_session() as session:
                        acct = session.get(User, _uuid.UUID(str(auth_user_id)))
                        return acct.email if acct else None

                try:
                    acct_email = await asyncio.to_thread(_lookup_account_email)
                    if acct_email and is_valid_email(normalize_email(acct_email)):
                        updated_data = dict(data)
                        updated_data["email"] = normalize_email(acct_email)
                        state["extracted_json"] = updated_data
                        logger.info(
                            "critic_defaulted_contact_email_from_auth",
                            candidate_id=state.get("candidate_id"),
                            user_id=auth_user_id,
                        )
                        email_resolved = True
                        break
                except Exception as exc:
                    logger.debug("critic_auth_email_lookup_failed", error=str(exc))

            state["error_log"] = (
                "CRITICAL ERROR: Email on resume is not a valid address. "
                "Supply a corrected email (e.g. you@company.com)."
            )
            state["status"] = "FAILED_VALIDATION"
            logger.info("critic_validation_failed_awaiting_input", candidate_id=state.get("candidate_id"))

            response = interrupt(
                {
                    "type": "email_validation",
                    "error": state["error_log"],
                    "message": "Your resume is missing a valid email address. Please supply it here to continue."
                }
            )

            # Accept both string or dict responses
            corrected_email = None
            if isinstance(response, str):
                corrected_email = response
            elif isinstance(response, dict):
                corrected_email = response.get("corrected_email")

            if corrected_email:
                normalized = normalize_email(str(corrected_email))
                if is_valid_email(normalized):
                    updated_data = dict(data)
                    updated_data["email"] = normalized
                    state["extracted_json"] = updated_data
                    state["status"] = "HUMAN_CORRECTED"
                    email_resolved = True
                else:
                    logger.warning("critic_invalid_email_input", candidate_id=state.get("candidate_id"), email=corrected_email)
                    continue
            else:
                logger.warning("critic_resumed_no_email", candidate_id=state.get("candidate_id"))
                break
        else:
            email_resolved = True

    if state["status"] == "FAILED_VALIDATION":
        return state

    state["error_log"] = ""
    # Only update status to VALIDATED if not already HUMAN_CORRECTED
    if state["status"] != "HUMAN_CORRECTED":
        state["status"] = "VALIDATED"

    # Persist identity + profile to the normalized DB
    try:
        from jobpilot.storage.identity import upsert_user_campaign_profile

        user_id = await asyncio.to_thread(
            upsert_user_campaign_profile,
            state.get("candidate_id", ""),
            state.get("pdf_path", ""),
            state.get("extracted_json") or {},
            state.get("user_id"),
        )
        logger.info(
            "identity_persisted",
            candidate_id=state.get("candidate_id"),
            user_id=user_id,
        )
    except Exception as e:
        # Non-fatal: pipeline continues even if DB write fails
        logger.error(
            "identity_persist_failed",
            candidate_id=state.get("candidate_id"),
            error=str(e),
        )

    return state

