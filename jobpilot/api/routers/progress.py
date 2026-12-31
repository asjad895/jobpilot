"""Progress router — /ws/agentic_workflow/{candidate_id}/progress

Real-time pipeline state broadcast via WebSocket.

Polls the LangGraph Postgres checkpointer every 1.5 s, diffs the
``status`` field, and pushes a JSON event to the client on every change.
Closes automatically when the graph reaches a terminal state (no ``next``
nodes) or when the client disconnects.
"""
import asyncio

import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from jobpilot.core.config import get_settings

router = APIRouter(tags=["progress"])
logger = structlog.get_logger(__name__)

# HITL interrupt statuses — graph is paused waiting for human input,
# not yet terminal, so we must NOT close the socket.
_HITL_STATUSES = {
    "FAILED_VALIDATION",   # waiting at human_input_node
    "AWAITING_PLAN_APPROVAL", # waiting at plan_approval_node
}


@router.websocket("/ws/agentic_workflow/{candidate_id}/progress")
async def workflow_progress(websocket: WebSocket, candidate_id: str):
    """Stream agentic workflow state changes to the connected client.

    Message schema (JSON):
        {
          "type":         "workflow_progress",
          "candidate_id": "<id>",
          "status":       "<graph status string>",
          "next":         ["<next_node>", ...],  # empty list when graph ended/paused
          "error":        "<error_log string or empty>"
        }
    """
    from fastapi import HTTPException
    from jobpilot.api.auth import authenticate_websocket, verify_campaign_ownership

    try:
        current_user = authenticate_websocket(websocket)
    except HTTPException:
        await websocket.close(code=1008, reason="Unauthorized")
        return

    if current_user is not None:
        from jobpilot.storage.db_neon import NeonDBClient

        def _check_ws_owner() -> None:
            db = NeonDBClient()
            with db.get_primary_session() as session:
                verify_campaign_ownership(session, candidate_id, current_user)

        try:
            await asyncio.to_thread(_check_ws_owner)
        except HTTPException:
            await websocket.close(code=1008, reason="Forbidden")
            return

    await websocket.accept()
    logger.info("ws_connected", candidate_id=candidate_id, path=f"/ws/agentic_workflow/{candidate_id}/progress")
    config = get_settings()
    last_status = None
    last_plan_fp = None

    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from jobpilot.core.graph import build_workflow
        from jobpilot.storage.checkpoint_pool import create_checkpoint_pool
        from jobpilot.storage.checkpoint_retry import with_checkpoint_retry
        import json

        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from jobpilot.core.graph import build_workflow
        from jobpilot.storage.checkpoint_pool import create_checkpoint_pool
        from jobpilot.storage.checkpoint_retry import with_checkpoint_retry
        from jobpilot.storage.events import EventSubscriber
        import json

        # 1. Reconciliation: Fetch current state from DB
        pool = create_checkpoint_pool(
            config.NEON_DATABASE_URL,
            min_size=1,
            max_size=4,
        )
        async with pool:
            checkpointer = AsyncPostgresSaver(pool)
            workflow = build_workflow(checkpointer=checkpointer)
            graph_config = {"configurable": {"thread_id": candidate_id}}
            
            try:
                snapshot = await with_checkpoint_retry(
                    lambda: workflow.aget_state(graph_config),
                    pool,
                )
            except Exception:
                snapshot = None
                
            if snapshot and snapshot.values:
                # Send the initial reconciled state to the UI
                current_status = snapshot.values.get("status", "UNKNOWN")
                next_nodes = list(snapshot.next) if snapshot.next else []
                payload = {
                    "type": "workflow_progress",
                    "candidate_id": candidate_id,
                    "status": current_status,
                    "next": next_nodes,
                    "error": snapshot.values.get("error_log", ""),
                    "reconciliation": True
                }
                
                drafted = snapshot.values.get("drafted_email")
                if drafted:
                    payload["drafted_email"] = drafted

                # Forward extracted profile if it exists
                if current_status in ("EXTRACTED", "VALIDATED", "HUMAN_CORRECTED"):
                    extracted = snapshot.values.get("extracted_json")
                    if extracted:
                        payload["extracted_profile"] = extracted
                
                # Forward plan if awaiting approval
                if current_status == "AWAITING_PLAN_APPROVAL":
                    search_plan = snapshot.values.get("search_plan")
                    if search_plan:
                        payload["search_plan"] = search_plan
                        
                await websocket.send_json(payload)
                
                # If the graph has already terminated, we can safely close early
                if not next_nodes and current_status not in ("INITIALIZED", "UNKNOWN", *_HITL_STATUSES):
                    logger.info("ws_closed_already_terminal", candidate_id=candidate_id)
                    await websocket.close()
                    return

        # 2. Replay missed telemetry from Redis Streams (closes snapshot->subscribe gap)
        from jobpilot.storage.events import replay_stream_events

        last_event_id = websocket.query_params.get("last_event_id")
        if last_event_id:
            missed_events = await replay_stream_events(candidate_id, last_event_id=last_event_id)
            for stream_id, event in missed_events:
                msg = event.model_dump(mode="json")
                msg["stream_id"] = stream_id
                await websocket.send_json(msg)

        # 3. Real-time Pub/Sub Streaming
        subscriber = EventSubscriber(candidate_id)
        try:
            async for event in subscriber.listen():
                # Forward the strict AgentTelemetryPayload JSON directly to the frontend
                # Using mode='json' converts datetime objects properly
                await websocket.send_json(event.model_dump(mode='json'))
        except WebSocketDisconnect:
            raise
        except Exception as e:
            logger.error("redis_subscription_error", candidate_id=candidate_id, error=str(e))
            raise

    except WebSocketDisconnect:
        logger.info("ws_disconnected", candidate_id=candidate_id)
    except ImportError:
        logger.error("ws_checkpointer_missing", candidate_id=candidate_id)
        await websocket.send_json({"error": "Postgres checkpointer not installed."})
        await websocket.close()
    except Exception as e:
        logger.error("ws_error", candidate_id=candidate_id, error=str(e))
        import traceback
        traceback.print_exc()
        await websocket.send_json({"error": f"Progress polling error: {e}"})
        await websocket.close()
