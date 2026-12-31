from pydantic import BaseModel
from typing import Optional


class UploadRequest(BaseModel):
    file_name: str
    content_type: str = "application/pdf"


class FeedbackRequest(BaseModel):
    """Payload for the /api/agentic_workflow/feedback endpoint.

    Used to resume the graph when paused at ``human_input_node`` (email
    correction).  Job review and outreach approval are handled via the DB
    thread endpoints (``POST /threads``, ``POST /threads/{{id}}/feedback``).
    """
    candidate_id: str

    # human_input_node — corrected resume email
    feedback: str = ""
    corrected_email: Optional[str] = None

    # Legacy — no longer used by the graph after scoring was made terminal
    outreach_approved: Optional[bool] = None
