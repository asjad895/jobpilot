import contextvars
import structlog
from typing import Optional

# Context variable to store the current candidate ID being processed
candidate_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "candidate_id", default=None
)

def get_candidate_id() -> Optional[str]:
    """Retrieve the current candidate ID from context."""
    return candidate_id_var.get()

def set_candidate_id(candidate_id: str) -> contextvars.Token:
    """Set the candidate ID in context and bind it to structlog."""
    structlog.contextvars.bind_contextvars(candidate_id=candidate_id)
    return candidate_id_var.set(candidate_id)

def reset_candidate_id(token: contextvars.Token) -> None:
    """Reset the candidate ID in context."""
    structlog.contextvars.unbind_contextvars("candidate_id")
    candidate_id_var.reset(token)
