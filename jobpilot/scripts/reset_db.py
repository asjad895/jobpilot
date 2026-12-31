"""Drop all app tables in FK-safe order and recreate them with the
normalized schema.

Usage (from repo root, with venv active):
    python -m jobpilot.scripts.reset_db

This replaces Alembic for this project.  SQLModel's create_all() is the
schema mechanism — this script handles the "ALTER TABLE" gap by doing a
clean drop + recreate instead.

WARNING: destroys all data. Run only in dev / demo environments.
"""
import sys

from sqlmodel import SQLModel, text

from jobpilot.core.config import get_settings
from jobpilot.storage.db_neon import NeonDBClient

# Import all models so SQLModel.metadata knows about every table
from jobpilot.schema.models import (  # noqa: F401
    User,
    CandidateProfile,
    AgentCampaign,
    SourcedOpportunity,
    OutreachThread,
)
from jobpilot.schema.candidate import CandidateProfile  # noqa: F401, F811


# FK-safe drop order: children before parents
_DROP_ORDER = [
    "outreachthread",
    "sourcedopportunity",
    "researchsession",
    "candidateprofile",
    "user",
]

# LangGraph checkpointer tables — drop these too so thread state is clean
_LANGGRAPH_TABLES = [
    "checkpoint_blobs",
    "checkpoint_migrations",
    "checkpoint_writes",
    "checkpoints",
]


def reset(*, include_langgraph: bool = False) -> None:
    config = get_settings()
    db = NeonDBClient()
    engine = db.primary_engine

    print("Dropping app tables …")
    with engine.begin() as conn:
        for tbl in _DROP_ORDER:
            conn.execute(text(f'DROP TABLE IF EXISTS "{tbl}" CASCADE'))
            print(f"  dropped {tbl}")

        if include_langgraph:
            print("Dropping LangGraph checkpointer tables …")
            for tbl in _LANGGRAPH_TABLES:
                conn.execute(text(f'DROP TABLE IF EXISTS "{tbl}" CASCADE'))
                print(f"  dropped {tbl}")

    print("Recreating tables via create_all …")
    SQLModel.metadata.create_all(engine)
    print("Done. Schema is clean and normalized.")


if __name__ == "__main__":
    include_lg = "--langgraph" in sys.argv
    if "--confirm" not in sys.argv:
        print(
            "This will DELETE ALL DATA in the dev database.\n"
            "Re-run with --confirm to proceed.\n"
            "Add --langgraph to also wipe LangGraph checkpoint tables."
        )
        sys.exit(1)
    reset(include_langgraph=include_lg)
