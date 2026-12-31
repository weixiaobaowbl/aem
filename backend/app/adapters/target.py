import asyncio
from dataclasses import dataclass
from typing import Any

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.errors import GraphRecursionError
from redis.asyncio import Redis

from app.adapters.llm import build_chat_model, estimate_cost
from app.core.config import get_settings
from app.demo_agent.graph import DemoAgentVersion, build_ecommerce_agent
from app.demo_agent.tools import DEFAULT_ECOMMERCE_SANDBOX_STATE, ECOMMERCE_STATEFUL_HANDLERS
from app.engine.sandbox import (
    FaultRule,
    SandboxConfig,
    SandboxGuardrailError,
    SandboxStateStore,
    StaticMockRule,
    ToolCallRecord,
    ToolInterceptor,
)
from app.engine.tracing.collector import AEMLangGraphCallback, TraceCollector
from app.models.project import AgentProject, AgentVersion, ModelProvider


@dataclass
class TargetExecutionResult:
    collector: TraceCollector
    final_output: str
    status: str
    sandbox_final_state: dict[str, dict[str, Any]]
    tool_records: list[ToolCallRecord]
    messages: list[dict[str, str]]
    error_type: str | None = None


def build_sandbox_config(
    sandbox_id: str,
    mock_fixtures: dict[str, Any] | None,
    fault_injection: dict[str, Any] | None,
) -> SandboxConfig:
    fixtures = mock_fixtures or {}
    mode = fixtures.get("mode", "STATEFUL_MOCK")
    initial_state = fixtures.get("initial_state") or DEFAULT_ECOMMERCE_SANDBOX_STATE
    static_mocks = [StaticMockRule.model_validate(r) for r in fixtures.get("static_mocks", [])]

    fault_rules: list[FaultRule] = []
    if fault_injection:
        raw_rules = fault_injection.get("rules") or ([fault_injection] if "tool_name" in fault_injection else [])
        fault_rules = [FaultRule.model_validate(r) for r in raw_rules]

    return SandboxConfig(
        sandbox_id=sandbox_id,
        mode=mode,
        initial_state=initial_state,
        static_mocks=static_mocks,
        fault_rules=fault_rules,
    )


async def execute_target_single_turn(
    project: AgentProject,
    version: AgentVersion,
    user_input: str,
    sandbox_id: str,
    redis: Redis,
    target_provider: ModelProvider | None = None,
    mock_fixtures: dict[str, Any] | None = None,
    fault_injection: dict[str, Any] | None = None,
    history: list[BaseMessage] | None = None,
    recursion_limit: int = 10,
    timeout_seconds: int = 45,
) -> TargetExecutionResult:
    if project.adapter_type == "http":
        return await _execute_http_contract(project, user_input, history)

    collector = TraceCollector()
    turn_span = collector.start_span(
        span_type="turn",
        name="turn_1",
        input_payload={"user_input": user_input},
    )

    sandbox_cfg = build_sandbox_config(sandbox_id, mock_fixtures, fault_injection)
    store = SandboxStateStore(redis, sandbox_id, ttl_seconds=get_settings().sandbox_ttl_seconds)
    await store.initialize(sandbox_cfg.initial_state)

    interceptor = ToolInterceptor(
        config=sandbox_cfg,
        store=store,
        stateful_handlers=ECOMMERCE_STATEFUL_HANDLERS,
    )
    demo_ver: DemoAgentVersion = (
        "v1.0-flawed" if "v1.0" in version.version_tag or "flawed" in version.version_tag else "v1.1-fixed"
    )
    llm = build_chat_model(target_provider, version=demo_ver)
    agent = build_ecommerce_agent(llm, interceptor, version=demo_ver)

    callback = AEMLangGraphCallback(collector, root_span_id=turn_span.span_id)
    input_messages: list[BaseMessage] = [*(history or []), HumanMessage(content=user_input)]

    final_output = ""
    exec_status = "OK"
    error_type: str | None = None
    out_messages: list[BaseMessage] = input_messages

    try:
        result = await asyncio.wait_for(
            agent.ainvoke(
                {"messages": input_messages},
                config={"callbacks": [callback], "recursion_limit": recursion_limit},
            ),
            timeout=timeout_seconds,
        )
        out_messages = result["messages"]
        ai_messages = [m for m in out_messages if isinstance(m, AIMessage) and m.content]
        final_output = str(ai_messages[-1].content) if ai_messages else ""
    except GraphRecursionError:
        exec_status = "ERROR"
        error_type = "RECURSION_LIMIT_EXCEEDED"
        final_output = "[ERROR: Agent exceeded recursion_limit]"
    except SandboxGuardrailError as exc:
        exec_status = "ERROR"
        error_type = "TOOL_CALL_LIMIT_EXCEEDED"
        final_output = f"[ERROR: {exc}]"
    except TimeoutError:
        exec_status = "ERROR"
        error_type = "TIMEOUT"
        final_output = "[ERROR: Execution timed out]"

    sandbox_final_state = await store.dump_state()
    sbx_span = collector.start_span(
        span_type="sandbox",
        name="sandbox_final_state",
        parent_span_id=turn_span.span_id,
    )
    collector.finish_span(sbx_span, output_payload={"state": sandbox_final_state})
    collector.finish_span(turn_span, output_payload={"final_output": final_output}, status=exec_status)

    price_in = target_provider.price_in_1k if target_provider else 0.001
    price_out = target_provider.price_out_1k if target_provider else 0.002
    total_in = sum(s.token_in for s in collector.spans)
    total_out = sum(s.token_out for s in collector.spans)
    collector.total_cost = estimate_cost(total_in, total_out, price_in, price_out)

    await store.cleanup()
    serialized_msgs = [{"role": m.type, "content": str(m.content)} for m in out_messages]
    return TargetExecutionResult(
        collector=collector,
        final_output=final_output,
        status=exec_status,
        sandbox_final_state=sandbox_final_state,
        tool_records=interceptor.records,
        messages=serialized_msgs,
        error_type=error_type,
    )


async def invoke_http_agent_turn(
    project: AgentProject,
    user_input: str,
    history: list[BaseMessage] | None,
    collector: TraceCollector,
    turn_name: str = "http_agent_call",
) -> tuple[str, str, str | None]:
    """Invoke an external HTTP Agent for one turn and record passthrough spans.

    Returns (final_output, status, error_type).
    """
    root_span = collector.start_span(
        span_type="turn",
        name=turn_name,
        input_payload={"user_input": user_input},
    )
    cfg = project.endpoint_config or {}
    url = cfg.get("url")
    if not url:
        collector.finish_span(root_span, output_payload={"error": "Missing endpoint url"}, status="ERROR")
        return "[ERROR: Missing HTTP endpoint url]", "ERROR", "CONFIG_ERROR"

    headers = cfg.get("headers") or {}
    timeout_sec = float(cfg.get("timeout_seconds", 45.0))
    payload = {
        "user_input": user_input,
        "history": [{"role": m.type, "content": str(m.content)} for m in (history or [])],
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
    except httpx.TimeoutException:
        collector.finish_span(root_span, output_payload={"error": "HTTP timeout"}, status="ERROR")
        return "[ERROR: HTTP agent timed out]", "ERROR", "TIMEOUT"
    except httpx.HTTPError as exc:
        collector.finish_span(root_span, output_payload={"error": str(exc)}, status="ERROR")
        return f"[ERROR: HTTP agent error: {exc}]", "ERROR", "HTTP_ERROR"

    passthrough_spans = data.get("spans") or (data.get("trace") or {}).get("spans") or []
    for raw_span in passthrough_spans:
        sp = collector.start_span(
            span_type=str(raw_span.get("span_type", "tool")),
            name=str(raw_span.get("name", "external_span")),
            parent_span_id=raw_span.get("parent_span_id") or root_span.span_id,
            input_payload=raw_span.get("input_payload"),
            metadata_json=raw_span.get("metadata_json"),
        )
        collector.finish_span(
            sp,
            output_payload=raw_span.get("output_payload"),
            status=str(raw_span.get("status", "OK")),
            token_in=int(raw_span.get("token_in", 0)),
            token_out=int(raw_span.get("token_out", 0)),
        )
        if "duration_ms" in raw_span:
            sp.duration_ms = max(1, int(raw_span["duration_ms"]))

    if "total_cost" in data:
        collector.total_cost += float(data["total_cost"])

    final_output = str(data.get("final_output", ""))
    collector.finish_span(root_span, output_payload=data, status="OK")
    return final_output, "OK", None


async def _execute_http_contract(
    project: AgentProject,
    user_input: str,
    history: list[BaseMessage] | None,
) -> TargetExecutionResult:
    collector = TraceCollector()
    final_output, status, error_type = await invoke_http_agent_turn(
        project=project,
        user_input=user_input,
        history=history,
        collector=collector,
    )
    messages = [{"role": "human", "content": user_input}]
    if status == "OK":
        messages.append({"role": "ai", "content": final_output})
    return TargetExecutionResult(
        collector=collector,
        final_output=final_output,
        status=status,
        sandbox_final_state={},
        tool_records=[],
        messages=messages,
        error_type=error_type,
    )
