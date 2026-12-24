import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.outputs import LLMResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.trace import TraceRecord, TraceSpan, TraceSpanPayload


def _now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class SpanEntry:
    span_id: str
    parent_span_id: str | None
    span_type: str
    name: str
    start_time_ms: int
    duration_ms: int = 0
    status: str = "OK"
    token_in: int = 0
    token_out: int = 0
    input_payload: dict[str, Any] | None = None
    output_payload: dict[str, Any] | None = None
    metadata_json: dict[str, Any] | None = None


@dataclass
class TraceCollector:
    trace_id: str = field(default_factory=lambda: f"tr_{uuid.uuid4().hex[:16]}")
    spans: list[SpanEntry] = field(default_factory=list)
    total_tokens: int = 0
    total_cost: float = 0.0
    started_at_ms: int = field(default_factory=_now_ms)

    def start_span(
        self,
        span_type: str,
        name: str,
        parent_span_id: str | None = None,
        input_payload: dict[str, Any] | None = None,
        metadata_json: dict[str, Any] | None = None,
    ) -> SpanEntry:
        entry = SpanEntry(
            span_id=f"sp_{uuid.uuid4().hex[:12]}",
            parent_span_id=parent_span_id,
            span_type=span_type,
            name=name,
            start_time_ms=_now_ms(),
            input_payload=input_payload,
            metadata_json=metadata_json,
        )
        self.spans.append(entry)
        return entry

    def finish_span(
        self,
        span: SpanEntry,
        output_payload: dict[str, Any] | None = None,
        status: str = "OK",
        token_in: int = 0,
        token_out: int = 0,
    ) -> None:
        span.duration_ms = max(1, _now_ms() - span.start_time_ms)
        span.status = status
        span.output_payload = output_payload
        span.token_in = token_in
        span.token_out = token_out
        self.total_tokens += token_in + token_out

    def total_latency_ms(self) -> int:
        return max(1, _now_ms() - self.started_at_ms)


class AEMLangGraphCallback(AsyncCallbackHandler):
    """Captures LLM and Tool execution spans from LangGraph into TraceCollector."""

    def __init__(self, collector: TraceCollector, root_span_id: str | None = None) -> None:
        super().__init__()
        self._collector = collector
        self._root_span_id = root_span_id
        self._active: dict[str, SpanEntry] = {}

    async def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[Any]],
        *,
        run_id: uuid.UUID,
        **kwargs: Any,
    ) -> None:
        name = serialized.get("name") or serialized.get("id", ["llm"])[-1]
        flat_msgs = [
            {"role": m.type, "content": str(m.content)[:2000]}
            for group in messages
            for m in group
        ]
        self._active[str(run_id)] = self._collector.start_span(
            span_type="llm",
            name=str(name),
            parent_span_id=self._root_span_id,
            input_payload={"messages": flat_msgs},
        )

    async def on_llm_end(self, response: LLMResult, *, run_id: uuid.UUID, **kwargs: Any) -> None:
        span = self._active.pop(str(run_id), None)
        if span is None:
            return

        gen = response.generations[0][0] if response.generations and response.generations[0] else None
        token_in = 0
        token_out = 0
        output: dict[str, Any] = {}
        if gen is not None:
            msg = getattr(gen, "message", None)
            output["content"] = getattr(msg, "content", gen.text)
            tool_calls = getattr(msg, "tool_calls", None)
            if tool_calls:
                output["tool_calls"] = tool_calls
            usage = getattr(msg, "usage_metadata", None) or {}
            token_in = int(usage.get("input_tokens", 0))
            token_out = int(usage.get("output_tokens", 0))

        self._collector.finish_span(
            span, output_payload=output, token_in=token_in, token_out=token_out
        )

    async def on_llm_error(self, error: BaseException, *, run_id: uuid.UUID, **kwargs: Any) -> None:
        span = self._active.pop(str(run_id), None)
        if span is not None:
            self._collector.finish_span(
                span, output_payload={"error": str(error)}, status="ERROR"
            )

    async def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: uuid.UUID,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        name = serialized.get("name", "tool")
        self._active[str(run_id)] = self._collector.start_span(
            span_type="tool",
            name=str(name),
            parent_span_id=self._root_span_id,
            input_payload=inputs if inputs is not None else {"raw": input_str},
        )

    async def on_tool_end(self, output: Any, *, run_id: uuid.UUID, **kwargs: Any) -> None:
        span = self._active.pop(str(run_id), None)
        if span is None:
            return
        content = getattr(output, "content", output)
        status = "OK"
        if isinstance(content, str) and ('"error": true' in content.lower() or "GUARDRAIL_BLOCKED" in content):
            status = "WARN"
        self._collector.finish_span(span, output_payload={"result": content}, status=status)

    async def on_tool_error(self, error: BaseException, *, run_id: uuid.UUID, **kwargs: Any) -> None:
        span = self._active.pop(str(run_id), None)
        if span is not None:
            self._collector.finish_span(
                span, output_payload={"error": str(error)}, status="ERROR"
            )


async def persist_trace(
    db: AsyncSession,
    collector: TraceCollector,
    project_id: int,
    agent_version: str,
    user_input: str,
    final_output: str,
    status: str = "OK",
    source: str = "offline_eval",
    session_id: str | None = None,
    user_feedback: str = "none",
) -> TraceRecord:
    record = TraceRecord(
        trace_id=collector.trace_id,
        project_id=project_id,
        source=source,
        agent_version=agent_version,
        session_id=session_id,
        user_input=user_input,
        final_output=final_output,
        status=status,
        total_latency_ms=collector.total_latency_ms(),
        total_tokens=collector.total_tokens,
        total_cost=collector.total_cost,
        user_feedback=user_feedback,
    )
    db.add(record)

    for entry in collector.spans:
        db.add(
            TraceSpan(
                span_id=entry.span_id,
                trace_id=collector.trace_id,
                parent_span_id=entry.parent_span_id,
                span_type=entry.span_type,
                name=entry.name,
                start_time_ms=entry.start_time_ms,
                duration_ms=entry.duration_ms,
                status=entry.status,
                token_in=entry.token_in,
                token_out=entry.token_out,
            )
        )
        db.add(
            TraceSpanPayload(
                span_id=entry.span_id,
                input_payload=entry.input_payload,
                output_payload=entry.output_payload,
                metadata_json=entry.metadata_json,
            )
        )

    await db.flush()
    return record
