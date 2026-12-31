"""LangGraph checkpoint cleanup script.

Prunes stale LangGraph checkpoint rows from Neon Postgres to prevent unbounded
table growth.  Only checkpoints for *completed* campaigns older than
`CHECKPOINT_TTL_DAYS` (config.py) are removed.

Usage
-----
    # Preview -- no deletions
    python -m jobpilot.scripts.cleanup_checkpoints --dry-run

    # Execute with default TTL from config
    python -m jobpilot.scripts.cleanup_checkpoints

    # Override TTL for a one-off run (e.g. 90 days)
    python -m jobpilot.scripts.cleanup_checkpoints --days 90

Exit codes
----------
    0   -- success (or dry-run)
    1   -- error / missing NEON_DATABASE_URL

Notes
-----
LangGraph stores checkpoints across three tables (PostgresSaver schema):
    - checkpoints              -- one row per (thread_id, checkpoint_ns, checkpoint_id)
    - checkpoint_writes        -- pending writes for each checkpoint
    - checkpoint_blobs         -- binary state blobs keyed by channel

Deleting from `checkpoints` cascades to the other two only if foreign-key
CASCADE is configured.  This script issues explicit deletes across all three
tables in dependency order to avoid FK violations on older schemas.

Only threads whose `langgraph_thread_id` maps to a COMPLETED AgentCampaign
older than the TTL cutoff are targeted -- running and paused campaigns are never
touched.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

import structlog

from jobpilot.core.config import get_settings
from jobpilot.storage.db_neon import NeonDBClient

logger = structlog.get_logger(__name__)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prune stale LangGraph checkpoint rows for completed campaigns."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Print what would be deleted without executing any DELETE statements.",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="Override CHECKPOINT_TTL_DAYS from config for this run.",
    )
    return parser.parse_args()


def run_cleanup(dry_run: bool = False, ttl_days: int | None = None) -> dict:
    """Execute (or preview) checkpoint cleanup.

    Returns a summary dict with counts of affected threads and rows.
    Raises `RuntimeError` when NEON_DATABASE_URL is not configured.
    """
    settings = get_settings()

    if not settings.NEON_DATABASE_URL:
        raise RuntimeError(
            "NEON_DATABASE_URL is not configured. "
            "Set it in your .env file and retry."
        )

    ttl = ttl_days if ttl_days is not None else settings.CHECKPOINT_TTL_DAYS
    if ttl <= 0:
        logger.info("checkpoint_cleanup_disabled", ttl_days=ttl)
        return {"skipped": True, "reason": "CHECKPOINT_TTL_DAYS=0"}

    cutoff = datetime.now(timezone.utc) - timedelta(days=ttl)
    logger.info(
        "checkpoint_cleanup_start",
        dry_run=dry_run,
        ttl_days=ttl,
        cutoff=cutoff.isoformat(),
    )

    db = NeonDBClient()
    with db.get_primary_session() as session:
        from sqlmodel import text
        result = session.exec(
            text(
                "SELECT ac.langgraph_thread_id "
                "FROM agentcampaign ac "
                "WHERE ac.status = 'completed' "
                "  AND ac.created_at < :cutoff"
            ),
            params={"cutoff": cutoff},
        )
        thread_ids: list[str] = [row[0] for row in result.all()]

    if not thread_ids:
        logger.info("checkpoint_cleanup_nothing_to_prune", cutoff=cutoff.isoformat())
        return {"pruned_threads": 0, "pruned_rows": 0}

    logger.info("checkpoint_cleanup_candidates", count=len(thread_ids), dry_run=dry_run)

    if dry_run:
        logger.info(
            "checkpoint_cleanup_dry_run",
            thread_ids=thread_ids[:10],
            note="Rerun without --dry-run to execute.",
        )
        return {"dry_run": True, "would_prune_threads": len(thread_ids)}

    total_rows = 0
    with db.get_primary_session() as session:
        from sqlmodel import text
        for table in ("checkpoint_blobs", "checkpoint_writes", "checkpoints"):
            try:
                r = session.exec(
                    text(f"DELETE FROM {table} WHERE thread_id = ANY(:ids)"),
                    params={"ids": thread_ids},
                )
                rows_deleted = r.rowcount if hasattr(r, "rowcount") else 0
                total_rows += rows_deleted
                logger.info(
                    "checkpoint_cleanup_table_done",
                    table=table,
                    rows_deleted=rows_deleted,
                )
            except Exception as exc:
                logger.warning(
                    "checkpoint_cleanup_table_skip",
                    table=table,
                    error=str(exc),
                )
        session.commit()

    summary = {
        "pruned_threads": len(thread_ids),
        "pruned_rows": total_rows,
        "cutoff": cutoff.isoformat(),
        "ttl_days": ttl,
    }
    logger.info("checkpoint_cleanup_complete", **summary)
    return summary


if __name__ == "__main__":
    args = _parse_args()
    try:
        result = run_cleanup(dry_run=args.dry_run, ttl_days=args.days)
        print(result)
        sys.exit(0)
    except Exception as exc:
        logger.error("checkpoint_cleanup_error", error=str(exc))
        sys.exit(1)
