"""aem-sdk: Non-intrusive async telemetry reporter & LangGraph callback for production AI Agents."""

import queue
import threading
import time
import uuid
from typing import Any

import httpx

try:
    from langchain_core.callbacks import BaseCallbackHandler as _LCBaseCallbackHandler
except ImportError:
    class _LCBaseCallbackHandler:  # type: ignore[no-redef]
        pass


class AEMTelemetryClient:
    """Batches production traces in a background daemon thread; never blocks or raises to caller."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        batch_size: int = 10,
        flush_interval_sec: float = 1.0,
        timeout_sec: float = 2.0,
    ) -> None:
        self._endpoint = f"{base_url.rstrip('/')}/api/v1/telemetry/traces/batch"
        self._feedback_endpoint = f"{base_url.rstrip('/')}/api/v1/telemetry/feedback"
        self._headers = {"X-AEM-API-Key": api_key}
        self._batch_size = batch_size
        self._flush_interval = flush_interval_sec
        self._timeout = timeout_sec
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1000)
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def record_trace(self, trace_payload: dict[str, Any]) -> None:
        try:
            self._queue.put_nowait(trace_payload)
        except queue.Full:
            return

    def send_feedback(self, trace_id: str, feedback: str, comment: str | None = None) -> None:
        try:
            httpx.post(
                self._feedback_endpoint,
                headers=self._headers,
                json={"trace_id": trace_id, "feedback": feedback, "comment": comment},
                timeout=self._timeout,
            )
        except httpx.HTTPError:
            return

    def flush(self, timeout: float = 3.0) -> None:
        deadline = time.time() + timeout
        while not self._queue.empty() and time.time() < deadline:
            time.sleep(0.05)

    def close(self) -> None:
        self.flush()
        self._stop_event.set()
        self._thread.join(timeout=2.0)

    def _worker(self) -> None:
        buffer: list[dict[str, Any]] = []
        last_flush = time.time()
        while not self._stop_event.is_set() or not self._queue.empty():
            try:
                item = self._queue.get(timeout=0.2)
                buffer.append(item)
            except queue.Empty:
                pass

            due = (time.time() - last_flush) >= self._flush_interval
            if buffer and (len(buffer) >= self._batch_size or due or self._stop_event.is_set()):
                self._post_batch(buffer)
                buffer = []
                last_flush = time.time()

    def _post_batch(self, traces: list[dict[str, Any]]) -> None:
        try:
            httpx.post(
                self._endpoint,
                headers=self._headers,
                json={"traces": traces},
                timeout=self._timeout,
            )
        except httpx.HTTPError:
            return


class AEMCallbackHandler(_LCBaseCallbackHandler):
    """Non-intrusive LangGraph/LangChain callback that captures spans and reports via AEMTelemetryClient."""

    def __init__(
        self,
        client: AEMTelemetryClient,
        project_id: int,
        agent_version: str = "prod",
        session_id: str | None = None,
        user_input: str = "",
    ) -> None:
        super().__init__()
        self._client = client
        self._project_id = project_id
        self._agent_version = agent_version
        self._session_id = session_id
        self._user_input = user_input
        self.trace_id = f"prod_{uuid.uuid4().hex[:16]}"
        self._started_ms = int(time.time() * 1000)
        self._active: dict[str, dict[str, Any]] = {}
        self._spans: list[dict[str, Any]] = []
        self._total_tokens = 0
        self._final_output = ""
        self._status = "OK"

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[Any]],
        *,
        run_id: Any,
        **kwargs: Any,
    ) -> None:
        name = serialized.get("name") or serialized.get("id", ["llm"])[-1]
        flat = [
            {"role": getattr(m, "type", "msg"), "content": str(getattr(m, "content", m))[:1500]}
            for group in messages
            for m in group
        ]
        if not self._user_input:
            for item in flat:
                if item["role"] in ("human", "user"):
                    self._user_input = item["content"]
                    break
        self._active[str(run_id)] = {
            "span_id": f"psp_{uuid.uuid4().hex[:12]}",
            "span_type": "llm",
            "name": str(name),
            "start_time_ms": int(time.time() * 1000),
            "input_payload": {"messages": flat},
        }

    def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        span = self._active.pop(str(run_id), None)
        if span is None:
            return
        gen = response.generations[0][0] if getattr(response, "generations", None) else None
        token_in = 0
        token_out = 0
        out_payload: dict[str, Any] = {}
        if gen is not None:
            msg = getattr(gen, "message", None)
            content = str(getattr(msg, "content", getattr(gen, "text", "")))
            out_payload["content"] = content
            if content:
                self._final_output = content
            usage = getattr(msg, "usage_metadata", None) or {}
            token_in = int(usage.get("input_tokens", 0))
            token_out = int(usage.get("output_tokens", 0))
        self._finish_span(span, out_payload, "OK", token_in, token_out)

    def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        self._status = "ERROR"
        span = self._active.pop(str(run_id), None)
        if span is not None:
            self._finish_span(span, {"error": str(error)}, "ERROR", 0, 0)

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: Any,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._active[str(run_id)] = {
            "span_id": f"psp_{uuid.uuid4().hex[:12]}",
            "span_type": "tool",
            "name": str(serialized.get("name", "tool")),
            "start_time_ms": int(time.time() * 1000),
            "input_payload": inputs if inputs is not None else {"raw": input_str},
        }

    def on_tool_end(self, output: Any, *, run_id: Any, **kwargs: Any) -> None:
        span = self._active.pop(str(run_id), None)
        if span is None:
            return
        content = getattr(output, "content", output)
        self._finish_span(span, {"result": content}, "OK", 0, 0)

    def on_tool_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        self._status = "ERROR"
        span = self._active.pop(str(run_id), None)
        if span is not None:
            self._finish_span(span, {"error": str(error)}, "ERROR", 0, 0)

    def emit(self, user_feedback: str = "none", final_output: str | None = None) -> str:
        """Enqueue the captured trace asynchronously to AEM."""
        now_ms = int(time.time() * 1000)
        self._client.record_trace(
            {
                "trace_id": self.trace_id,
                "project_id": self._project_id,
                "agent_version": self._agent_version,
                "session_id": self._session_id,
                "user_input": self._user_input,
                "final_output": final_output if final_output is not None else self._final_output,
                "status": self._status,
                "total_latency_ms": max(1, now_ms - self._started_ms),
                "total_tokens": self._total_tokens,
                "total_cost": 0.0,
                "user_feedback": user_feedback,
                "spans": list(self._spans),
            }
        )
        return self.trace_id

    def _finish_span(
        self,
        span: dict[str, Any],
        output_payload: dict[str, Any],
        status: str,
        token_in: int,
        token_out: int,
    ) -> None:
        span["duration_ms"] = max(1, int(time.time() * 1000) - span["start_time_ms"])
        span["output_payload"] = output_payload
        span["status"] = status
        span["token_in"] = token_in
        span["token_out"] = token_out
        self._total_tokens += token_in + token_out
        self._spans.append(span)
