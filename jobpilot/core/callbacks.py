"""LangChain callbacks & helpers for buffered real-time telemetry streaming."""
from typing import Any, Dict, List, Optional

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.outputs import LLMResult

from jobpilot.schema.telemetry import AgentTelemetryPayload, EventType
from jobpilot.storage.events import EventPublisher


async def emit_tool_event(
    candidate_id: str,
    node_name: str,
    message: str,
    data: Optional[Dict[str, Any]] = None,
) -> None:
    """Publish a structured TOOL_CALL telemetry event (reuses shared Redis pool)."""
    publisher = EventPublisher(candidate_id)
    payload = AgentTelemetryPayload(
        event_type=EventType.TOOL_CALL,
        node_name=node_name,
        payload={"message": message, "data": data or {}},
    )
    await publisher.publish(payload)


async def emit_node_status(
    candidate_id: str,
    node_name: str,
    message: str,
    status: str,
    data: Optional[Dict[str, Any]] = None,
) -> None:
    """Publish a structured NODE_STATUS telemetry event."""
    publisher = EventPublisher(candidate_id)
    meta = dict(data or {})
    meta["status"] = status
    payload = AgentTelemetryPayload(
        event_type=EventType.NODE_STATUS,
        node_name=node_name,
        payload={"message": message, "data": meta},
    )
    await publisher.publish(payload)


class StreamingPubSubCallback(AsyncCallbackHandler):
    """Buffers tokens and publishes structured telemetry via shared Redis pool.

    Set `stream_tokens=False` on internal JSON-only nodes (planner, evaluator,
    context engine) so raw JSON never clutters user-facing chat streams.
    """

    def __init__(
        self,
        candidate_id: str,
        node_name: str,
        flush_interval: int = 10,
        stream_tokens: bool = True,
    ):
        self.candidate_id = candidate_id
        self.node_name = node_name
        self.flush_interval = flush_interval
        self.stream_tokens = stream_tokens
        self.publisher = EventPublisher(candidate_id)

        self._token_buffer: List[str] = []
        self._buffer_size = 0

    async def on_llm_start(
        self, serialized: Dict[str, Any], prompts: List[str], **kwargs: Any
    ) -> None:
        payload = AgentTelemetryPayload(
            event_type=EventType.NODE_STATUS,
            node_name=self.node_name,
            payload={"message": "LLM Generation Started", "data": {"status": "started"}},
        )
        await self.publisher.publish(payload)

    async def on_llm_new_token(self, token: str, **kwargs: Any) -> None:
        if not self.stream_tokens:
            return
        self._token_buffer.append(token)
        self._buffer_size += 1
        if self._buffer_size >= self.flush_interval:
            await self._flush_buffer()

    async def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        if self.stream_tokens:
            await self._flush_buffer()
        payload = AgentTelemetryPayload(
            event_type=EventType.NODE_STATUS,
            node_name=self.node_name,
            payload={"message": "LLM Generation Finished", "data": {"status": "ended"}},
        )
        await self.publisher.publish(payload)
        await self.publisher.close()

    async def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        if self.stream_tokens:
            await self._flush_buffer()
        payload = AgentTelemetryPayload(
            event_type=EventType.NODE_STATUS,
            node_name=self.node_name,
            payload={
                "message": "LLM Generation Failed",
                "data": {"status": "error", "error": str(error)[:240]},
            },
        )
        await self.publisher.publish(payload)
        await self.publisher.close()

    async def _flush_buffer(self) -> None:
        if not self._token_buffer:
            return
        chunk = "".join(self._token_buffer)
        self._token_buffer.clear()
        self._buffer_size = 0

        payload = AgentTelemetryPayload(
            event_type=EventType.TOKEN_DELTA,
            node_name=self.node_name,
            payload={"message": "", "data": {"chunk": chunk}},
        )
        await self.publisher.publish(payload)
