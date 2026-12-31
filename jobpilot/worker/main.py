"""arq worker — owns the LangGraph pipeline execution.

The API never runs the graph in-process. It enqueues jobs here via Redis.
This worker:
  - Builds the workflow and a pooled AsyncPostgresSaver *once* at startup.
  - Re-uses the same pool across all jobs (no per-job DDL setup).
  - Provides four jobs:
      process_candidate  — initial run, runs until COMPLETED or validation interrupt.
      resume_candidate   — injects corrected email, resumes from human_input_node.
      draft_outreach_email — standalone email draft for an approved opportunity.
      refine_search      — re-run search + score from checkpoint (Agent Radar chat).

Run with:
    arq jobpilot.worker.main.WorkerSettings
"""
from jobpilot.core.compat import apply_windows_selector_loop

apply_windows_selector_loop()

import structlog
import asyncio
from arq import Worker
from arq.connections import RedisSettings

from jobpilot.storage.upstash import normalize_arq_redis_dsn

from jobpilot.core.config import get_settings
from jobpilot.core.graph import build_workflow
from jobpilot.outreach.graph import build_outreach_graph
from jobpilot.core.observability.logging import configure_logging
from jobpilot.core.observability.tracing import reset_candidate_id, set_candidate_id

configure_logging(environment="development")
logger = structlog.get_logger(__name__)


async def startup(ctx: dict) -> None:
    """Build the shared checkpointer pool and compiled workflows once."""
    logger.info("worker_startup", message="Initialising arq worker…")
    config = get_settings()

    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from langgraph.store.postgres import AsyncPostgresStore

        from jobpilot.storage.checkpoint_pool import open_checkpoint_pool

        pool = await open_checkpoint_pool(
            config.NEON_DATABASE_URL,
            min_size=2,
            max_size=10,
        )
        checkpointer = AsyncPostgresSaver(pool)
        await checkpointer.setup()  # idempotent DDL — runs once at startup
        
        store = AsyncPostgresStore(pool)
        await store.setup()

        ctx["pool"] = pool
        ctx["checkpointer"] = checkpointer
        ctx["store"] = store
        ctx["workflow"] = build_workflow(checkpointer=checkpointer, store=store)
        ctx["outreach_graph"] = build_outreach_graph(checkpointer=checkpointer, store=store)
        logger.info("worker_startup_complete", message="Checkpointers, Store, and workflows ready.")
    except ImportError:
        logger.warning(
            "persistence_disabled",
            message="langgraph-checkpoint-postgres or psycopg_pool not installed. Running without persistence.",
        )
        ctx["pool"] = None
        ctx["checkpointer"] = None
        ctx["store"] = None
        ctx["workflow"] = build_workflow()
        ctx["outreach_graph"] = build_outreach_graph()


async def shutdown(ctx: dict) -> None:
    """Close the DB connection pool gracefully."""
    logger.info("worker_shutdown", message="Shutting down arq worker…")
    pool = ctx.get("pool")
    if pool is not None:
        await pool.close()


from functools import wraps
import random
import json
from arq import Retry

def resilient_job(func):
    """Decorator to inject Smart Retries (Jitter), Idempotency, and DLQ routing."""
    @wraps(func)
    async def wrapper(ctx: dict, candidate_id: str, *args, **kwargs):
        redis = ctx.get("redis")
        lock_key = f"lock:{func.__name__}:{candidate_id}"
        
        if redis:
            # Enforce 10-minute idempotency lock per job/candidate
            acquired = await redis.set(lock_key, "1", nx=True, ex=600)
            if not acquired:
                logger.warning("job_already_running_locked", func=func.__name__, candidate_id=candidate_id)
                return "LOCKED"
                
        try:
            return await func(ctx, candidate_id, *args, **kwargs)
        except Retry:
            raise
        except Exception as e:
            job_try = ctx.get("job_try", 1)
            if job_try < 5:
                # Exponential backoff with jitter
                delay = (2 ** job_try) + random.uniform(0.5, 2.5)
                logger.warning("job_retry_jitter", func=func.__name__, try_num=job_try, delay=delay)
                raise Retry(defer=delay) from e
            else:
                # Max retries exhausted -> push to DLQ
                logger.error("job_dlq_push", func=func.__name__, candidate_id=candidate_id, error=str(e))
                if redis:
                    payload = {"func": func.__name__, "candidate_id": candidate_id, "error": str(e)}
                    await redis.lpush("dlq:agent_jobs", json.dumps(payload))
                raise
        finally:
            if redis:
                await redis.delete(lock_key)
    return wrapper


@resilient_job
async def process_candidate(
    ctx: dict,
    candidate_id: str,
    file_path: str,
    user_id: str | None = None,
) -> str:
    """Initial pipeline run for a new candidate.

    Runs until the first HITL interrupt (human_input_node on validation
    failure) or until scoring completes (COMPLETED).  The frontend polls
    the WS endpoint for status and loads opportunities from the DB API.
    """
    token = set_candidate_id(candidate_id)
    try:
        logger.info("process_candidate_started", candidate_id=candidate_id)

        try:
            from jobpilot.deep_research.harness.governance.budget import clear_run_cancellation

            await clear_run_cancellation(candidate_id)
        except Exception:
            pass

        initial_state = {
            "candidate_id": candidate_id,
            "user_id": user_id,
            "pdf_path": file_path,
            "status": "INITIALIZED",
            "error_log": "",
            "search_depth": 0,
            "retry_count": 0,
            "jobs_list": [],
            "selected_job_anchors": [],
            "search_plan": {},
            "market_signals": [],
            "market_analysis_report": "",
            "user_feedback": "",
            "extracted_json": None,
            "raw_markdown": None,
        }
        graph_config = {"configurable": {"thread_id": candidate_id}}
        workflow = ctx["workflow"]
        pool = ctx.get("pool")
        store = ctx.get("store")
        
        if store:
            try:
                from jobpilot.intelligence.extractor import extract_swipe_preferences
                await extract_swipe_preferences(candidate_id, store)
            except Exception as store_err:
                logger.warning("extract_swipe_preferences_failed", candidate_id=candidate_id, error=str(store_err))

        from jobpilot.storage.checkpoint_retry import with_checkpoint_retry

        final_state = await with_checkpoint_retry(
            lambda: workflow.ainvoke(initial_state, config=graph_config),
            pool,
        )
        logger.info(
            "process_candidate_done",
            candidate_id=candidate_id,
            status=final_state.get("status"),
        )
        return final_state.get("status", "UNKNOWN")
    except Exception as e:
        logger.error("process_candidate_error", candidate_id=candidate_id, error=str(e))
        raise
    finally:
        reset_candidate_id(token)


@resilient_job
async def draft_outreach_email(
    ctx: dict, candidate_id: str, opportunity_id: str
) -> str:
    """Draft outreach email using the new outreach_graph (with inline interrupt)."""
    token = set_candidate_id(candidate_id)
    try:
        logger.info(
            "draft_outreach_email_started",
            candidate_id=candidate_id,
            opportunity_id=opportunity_id,
        )
        
        graph_config = {"configurable": {"thread_id": f"outreach-{opportunity_id}"}}
        initial_state = {
            "thread_id": candidate_id,
            "opportunity_id": opportunity_id,
            "email_draft": "",
            "user_feedback": "",
            "revision_count": 0,
            "decision": "",
            "status": "INITIALIZED",
        }
        
        outreach_graph = ctx["outreach_graph"]
        pool = ctx.get("pool")
        
        from jobpilot.storage.checkpoint_retry import with_checkpoint_retry
        
        final_state = await with_checkpoint_retry(
            lambda: outreach_graph.ainvoke(initial_state, config=graph_config),
            pool,
        )
        
        result_status = (final_state or {}).get("status", "INTERRUPTED")
        logger.info(
            "draft_outreach_email_done",
            candidate_id=candidate_id,
            opportunity_id=opportunity_id,
            status=result_status,
        )
        return result_status
    except Exception as e:
        logger.error(
            "draft_outreach_email_error",
            candidate_id=candidate_id,
            opportunity_id=opportunity_id,
            error=str(e),
        )
        raise
    finally:
        reset_candidate_id(token)


@resilient_job
async def redraft_outreach_email(
    ctx: dict, candidate_id: str, opportunity_id: str
) -> str:
    """Re-draft outreach email by resuming the outreach_graph with a reject command."""
    token = set_candidate_id(candidate_id)
    try:
        logger.info(
            "redraft_outreach_email_started",
            candidate_id=candidate_id,
            opportunity_id=opportunity_id,
        )
        
        # Load feedback from DB
        from jobpilot.outreach.composer import _load_thread_draft_context
        draft_context = await asyncio.to_thread(_load_thread_draft_context, candidate_id, opportunity_id)
        if not draft_context:
            raise ValueError(f"No thread draft context for opportunity {opportunity_id}")
        
        _, user_feedback = draft_context
        
        outreach_graph = ctx["outreach_graph"]
        graph_config = {"configurable": {"thread_id": f"outreach-{opportunity_id}"}}
        pool = ctx.get("pool")
        
        from langgraph.types import Command
        from jobpilot.storage.checkpoint_retry import with_checkpoint_retry
        
        resume_payload = {
            "action": "reject",
            "feedback": user_feedback,
        }
        
        final_state = await with_checkpoint_retry(
            lambda: outreach_graph.ainvoke(Command(resume=resume_payload), config=graph_config),
            pool,
        )
        
        result_status = (final_state or {}).get("status", "DRAFTED")
        logger.info(
            "redraft_outreach_email_done",
            candidate_id=candidate_id,
            opportunity_id=opportunity_id,
            status=result_status,
        )
        return result_status
    except Exception as e:
        logger.error(
            "redraft_outreach_email_error",
            candidate_id=candidate_id,
            opportunity_id=opportunity_id,
            error=str(e),
        )
        raise
    finally:
        reset_candidate_id(token)


@resilient_job
async def refine_search(
    ctx: dict,
    candidate_id: str,
    message: str,
    opportunity_id: str | None = None,
) -> str:
    """Re-run agentic search + scoring from checkpoint state (campaign-level steer).

    Triggered by Agent Radar chat after the initial COMPLETED run. Does not
    re-OCR or re-extract — loads checkpoint, applies user instructions, runs
    search and score nodes, persists updated checkpoint.
    """
    token = set_candidate_id(candidate_id)
    try:
        logger.info(
            "refine_search_started",
            candidate_id=candidate_id,
            has_opportunity_anchor=bool(opportunity_id),
        )

        workflow = ctx["workflow"]
        graph_config = {"configurable": {"thread_id": candidate_id}}
        pool = ctx.get("pool")

        from jobpilot.storage.checkpoint_retry import with_checkpoint_retry

        snapshot = await with_checkpoint_retry(
            lambda: workflow.aget_state(graph_config),
            pool,
        )
        if snapshot is None or not snapshot.values:
            logger.info("refine_search_fresh_chat_session", candidate_id=candidate_id)
            state = {
                "candidate_id": candidate_id,
                "extracted_json": {"target_roles": [message], "skills": [], "summary": message},
                "jobs_list": [],
            }
        else:
            state = dict(snapshot.values)
            if not state.get("extracted_json"):
                state["extracted_json"] = {"target_roles": [message], "skills": [], "summary": message}

        from jobpilot.tools.refine_search import (
            MAX_REFINE_SEARCHES,
            invalidate_opportunities_cache,
            refine_search_count_from_state,
        )

        current_count = refine_search_count_from_state(state)
        if current_count >= MAX_REFINE_SEARCHES:
            logger.warning(
                "refine_search_limit_exceeded",
                candidate_id=candidate_id,
                count=current_count,
            )
            return "REFINE_LIMIT_EXCEEDED"

        anchors = list(state.get("selected_job_anchors") or [])
        if opportunity_id:
            from jobpilot.tools.refine_search import opportunity_to_anchor

            anchor = await asyncio.to_thread(
                opportunity_to_anchor, candidate_id, opportunity_id
            )
            if anchor:
                existing_urls = {
                    a.get("job_url") or a.get("url") for a in anchors if a.get("job_url") or a.get("url")
                }
                url = anchor.get("job_url") or anchor.get("url")
                if not url or url not in existing_urls:
                    anchors.append(anchor)

        state["refine_search_message"] = message.strip()
        state["selected_job_anchors"] = anchors
        state["status"] = "REFINE_REQUESTED"

        from jobpilot.tools.agentic_search import agentic_job_search_node
        from jobpilot.deep_research.nodes.reporter import reporting_node
        from jobpilot.intelligence.scorer import rank_and_score_jobs

        state = await agentic_job_search_node(state)
        state = await reporting_node(state, config=graph_config)
        state = await rank_and_score_jobs(state, config=graph_config)

        new_count = current_count + 1
        await with_checkpoint_retry(
            lambda: workflow.aupdate_state(
                graph_config,
                {
                    "jobs_list": state.get("jobs_list") or [],
                    "selected_job_anchors": state.get("selected_job_anchors") or anchors,
                    "job_recommendation_report": state.get("job_recommendation_report") or "",
                    "market_analysis_report": state.get("market_analysis_report") or "",
                    "evidence_ledger": state.get("evidence_ledger") or [],
                    "citations": state.get("citations") or [],
                    "market_stats": state.get("market_stats") or {},
                    "report_updated_at": state.get("report_updated_at") or "",
                    "status": state.get("status", "COMPLETED"),
                    "error_log": state.get("error_log") or "",
                    "refine_search_message": "",
                    "refine_search_count": new_count,
                },
            ),
            pool,
        )

        await invalidate_opportunities_cache(candidate_id)

        # Single Append-Only Log: persist final cited report into chatmessage
        report_md = (state.get("market_analysis_report") or "").strip()
        if report_md:
            try:
                from jobpilot.schema.models import ChatMessage
                from jobpilot.storage.db_neon import NeonDBClient
                from jobpilot.storage.identity import resolve_campaign_by_thread

                def _append_report_msg() -> None:
                    db = NeonDBClient()
                    with db.get_primary_session() as db_sess:
                        rs = resolve_campaign_by_thread(db_sess, candidate_id)
                        if rs:
                            db_sess.add(
                                ChatMessage(
                                    session_id=rs.id,
                                    role="agent",
                                    content=report_md,
                                    kind="text",
                                )
                            )
                            db_sess.commit()

                await asyncio.to_thread(_append_report_msg)
            except Exception as exc:
                logger.warning("chatmessage_report_persist_failed", candidate_id=candidate_id, error=str(exc))

        result_status = state.get("status", "UNKNOWN")
        logger.info(
            "refine_search_done",
            candidate_id=candidate_id,
            status=result_status,
        )
        return result_status
    except Exception as e:
        logger.error("refine_search_error", candidate_id=candidate_id, error=str(e))
        raise
    finally:
        reset_candidate_id(token)


@resilient_job
async def resume_candidate(
    ctx: dict,
    candidate_id: str,
    feedback: str = "",
    corrected_email: str | None = None,
    outreach_approved: bool | None = None,
) -> str:
    """Resume a paused pipeline with HITL-supplied values.

    Injects whichever fields the human provided (feedback text, a corrected
    email address, or outreach consent) into the LangGraph persisted state,
    then resumes from the current interrupt point with ainvoke(None).
    """
    token = set_candidate_id(candidate_id)
    try:
        logger.info("resume_candidate_started", candidate_id=candidate_id)

        workflow = ctx["workflow"]
        graph_config = {"configurable": {"thread_id": candidate_id}}
        pool = ctx.get("pool")

        from jobpilot.storage.checkpoint_retry import with_checkpoint_retry

        # Guard: ensure a checkpoint exists before resuming.
        snapshot = await with_checkpoint_retry(
            lambda: workflow.aget_state(graph_config),
            pool,
        )
        if snapshot is None or not snapshot.values:
            logger.warning(
                "resume_candidate_no_checkpoint",
                candidate_id=candidate_id,
                message="No checkpoint found — ignoring resume request.",
            )
            return "NO_CHECKPOINT"

        # Terminator signal: outreach_approved=False with no feedback means the
        # user finished reviewing all jobs. Inject and let the graph exit cleanly.
        is_terminator = (outreach_approved is False and not feedback and corrected_email is None)
        if is_terminator:
            logger.info("resume_candidate_terminator", candidate_id=candidate_id)

        # Inject HITL fields. Empty-string feedback = plan approve / clear (GPTR "no").
        state_update: dict = {}
        if corrected_email is not None:
            state_update["corrected_email"] = corrected_email
        if outreach_approved is not None:
            state_update["outreach_approved"] = outreach_approved
        if feedback:
            state_update["user_feedback"] = feedback

        # Determine what to resume with. We bundle all possible human inputs
        # into a single dictionary payload that the inline interrupts will parse.
        from langgraph.types import Command

        resume_payload = {
            "corrected_email": corrected_email,
            "outreach_approved": outreach_approved,
            "feedback": feedback,
            "user_feedback": feedback,
        }

        logger.info(
            "resume_candidate_command_sent",
            candidate_id=candidate_id,
            keys=list(resume_payload.keys()),
            outreach_approved=outreach_approved,
            feedback_len=len(feedback or ""),
        )

        final_state = await with_checkpoint_retry(
            lambda: workflow.ainvoke(Command(resume=resume_payload), config=graph_config),
            pool,
        )
        result_status = (final_state or {}).get("status", "INTERRUPTED")
        logger.info(
            "resume_candidate_done",
            candidate_id=candidate_id,
            status=result_status,
        )
        return result_status
    except Exception as e:
        logger.error("resume_candidate_error", candidate_id=candidate_id, error=str(e))
        raise
    finally:
        reset_candidate_id(token)


# ---------------------------------------------------------------------------
# arq worker settings
# ---------------------------------------------------------------------------

config = get_settings()

try:
    dsn = normalize_arq_redis_dsn(config.UPSTASH_REDIS_URL)
    if dsn:
        import redis.exceptions as redis_exceptions
        from redis.asyncio.retry import Retry as RedisRetry
        from redis.backoff import ExponentialBackoff
        
        _redis_settings = RedisSettings.from_dsn(dsn)
        _redis_settings.retry_on_timeout = True
        _redis_settings.conn_retries = 10
        _redis_settings.retry = RedisRetry(ExponentialBackoff(), 10)
        _redis_settings.retry_on_error = [
            redis_exceptions.ConnectionError,
            redis_exceptions.TimeoutError,
            ConnectionResetError,
        ]
    else:
        _redis_settings = RedisSettings()
except Exception:
    logger.warning("invalid_redis_url", message="Invalid UPSTASH_REDIS_URL. Using localhost defaults.")
    _redis_settings = RedisSettings()





class WorkerSettings:
    """Settings read by the arq CLI when starting the worker."""

    functions = [
        process_candidate,
        resume_candidate,
        draft_outreach_email,
        redraft_outreach_email,
        refine_search,
    ]
    redis_settings = _redis_settings
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = 10
    job_timeout = 600  # 10 minutes per job
