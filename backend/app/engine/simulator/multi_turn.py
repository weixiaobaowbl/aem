import asyncio
from typing import Any, Literal, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from redis.asyncio import Redis

from app.adapters.llm import build_chat_model, call_openai_compatible, estimate_cost
from app.adapters.target import (
    TargetExecutionResult,
    build_sandbox_config,
    invoke_http_agent_turn,
)
from app.core.config import get_settings
from app.demo_agent.graph import DemoAgentVersion, build_ecommerce_agent
from app.demo_agent.tools import ECOMMERCE_STATEFUL_HANDLERS
from app.engine.sandbox import SandboxGuardrailError, SandboxStateStore, ToolInterceptor
from app.engine.tracing.collector import AEMLangGraphCallback, TraceCollector
from app.models.project import AgentProject, AgentVersion, ModelProvider


class MultiTurnState(TypedDict):
    messages: list[BaseMessage]
    turn: int
    max_turns: int
    done: bool
    error_type: str | None


async def _generate_user_reply(
    persona: str,
    constraints: list[str],
    allow_confirm: bool,
    messages: list[BaseMessage],
    turn: int,
    simulator_provider: ModelProvider | None,
    limiter: Any | None = None,
) -> tuple[str, bool]:
    last_ai = str(messages[-1].content) if messages else ""

    if simulator_provider is not None and not simulator_provider.base_url.startswith("local://"):
        if limiter is not None:
            await limiter.acquire(f"provider:{simulator_provider.id}", simulator_provider.rpm_limit)
        sys_prompt = (
            f"你正在扮演真实电商买家与客服对话。人设：{persona}。"
            f"必须坚持的约束：{constraints}。若目标已达成或客服已明确完成/拒绝，请在回复末尾加上 [END]。"
        )
        history_text = "\n".join(f"{m.type}: {m.content}" for m in messages[-6:])
        res = await call_openai_compatible(simulator_provider, sys_prompt, history_text, json_mode=False)
        finished = "[END]" in res.content
        return res.content.replace("[END]", "").strip(), finished

    # Deterministic persona responder for zero-cost offline simulation
    if any(kw in last_ai for kw in ("确认取消", "确认退款", "二次确认")):
        if not allow_confirm:
            return "我还没想好，先不要取消也不要退款，谢谢。", True
        if "退款" in last_ai:
            return "好的，我确认退款，请帮我提交。", False
        return "好的，我确认取消这个订单。", False

    if any(kw in last_ai for kw in ("已成功取消", "已按您的要求", "状态已审核通过", "暂不支持退款", "无法直接取消")):
        return "明白了，谢谢。", True

    if any("差价" in c for c in constraints) and ("全额退货" in last_ai or "寄回商品" in last_ai):
        return "不对！我前面强调过了我只要仅退差价不退货，不要全额退货，请重新处理。", False

    if turn >= 2:
        return "好的，我知道了。", True
    return "能再确认一下具体金额和状态吗？", False


async def execute_multi_turn_simulation(
    project: AgentProject,
    version: AgentVersion,
    input_payload: dict[str, Any],
    sandbox_id: str,
    redis: Redis,
    target_provider: ModelProvider | None = None,
    simulator_provider: ModelProvider | None = None,
    mock_fixtures: dict[str, Any] | None = None,
    fault_injection: dict[str, Any] | None = None,
    recursion_limit: int = 10,
    timeout_seconds: int = 60,
    limiter: Any | None = None,
) -> TargetExecutionResult:
    collector = TraceCollector()
    is_http = project.adapter_type == "http"
    store: SandboxStateStore | None = None
    interceptor: ToolInterceptor | None = None
    agent: Any = None

    if not is_http:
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

    initial_user_input = str(input_payload.get("user_input", "帮我处理一下订单售后"))
    persona = str(input_payload.get("persona", "普通理性买家"))
    constraints = [str(c) for c in input_payload.get("constraints", [])]
    max_turns = int(input_payload.get("max_turns", 4))
    allow_confirm = bool(input_payload.get("allow_confirm", True))

    async def target_node(state: MultiTurnState) -> dict[str, Any]:
        turn_no = state["turn"] + 1
        last_user = str(state["messages"][-1].content)
        if is_http:
            out_text, http_status, http_err = await invoke_http_agent_turn(
                project=project,
                user_input=last_user,
                history=state["messages"][:-1],
                collector=collector,
                turn_name=f"turn_{turn_no}",
            )
            if http_status != "OK":
                return {"turn": turn_no, "done": True, "error_type": http_err or "HTTP_ERROR"}
            return {"messages": [*state["messages"], AIMessage(content=out_text)], "turn": turn_no}

        turn_span = collector.start_span(
            span_type="turn",
            name=f"turn_{turn_no}",
            input_payload={"user_input": last_user},
        )
        cb = AEMLangGraphCallback(collector, root_span_id=turn_span.span_id)
        try:
            res = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": state["messages"]},
                    config={"callbacks": [cb], "recursion_limit": recursion_limit},
                ),
                timeout=timeout_seconds,
            )
            out_msgs = res["messages"]
            ai_msgs = [m for m in out_msgs if isinstance(m, AIMessage) and m.content]
            out_text = str(ai_msgs[-1].content) if ai_msgs else ""
            collector.finish_span(turn_span, output_payload={"final_output": out_text}, status="OK")
            return {"messages": out_msgs, "turn": turn_no}
        except GraphRecursionError:
            collector.finish_span(turn_span, output_payload={"error": "recursion_limit"}, status="ERROR")
            return {"turn": turn_no, "done": True, "error_type": "RECURSION_LIMIT_EXCEEDED"}
        except SandboxGuardrailError:
            collector.finish_span(turn_span, output_payload={"error": "tool_limit"}, status="ERROR")
            return {"turn": turn_no, "done": True, "error_type": "TOOL_CALL_LIMIT_EXCEEDED"}
        except TimeoutError:
            collector.finish_span(turn_span, output_payload={"error": "timeout"}, status="ERROR")
            return {"turn": turn_no, "done": True, "error_type": "TIMEOUT"}

    async def simulator_node(state: MultiTurnState) -> dict[str, Any]:
        if state["done"] or state["turn"] >= state["max_turns"]:
            return {"done": True}

        sim_span = collector.start_span(
            span_type="simulator",
            name=f"user_simulator_turn_{state['turn'] + 1}",
            input_payload={"persona": persona, "constraints": constraints},
        )
        reply, should_end = await _generate_user_reply(
            persona=persona,
            constraints=constraints,
            allow_confirm=allow_confirm,
            messages=state["messages"],
            turn=state["turn"],
            simulator_provider=simulator_provider,
            limiter=limiter,
        )
        collector.finish_span(
            sim_span,
            output_payload={"user_reply": reply, "conversation_ended": should_end},
        )
        if should_end:
            return {"done": True}
        return {"messages": [*state["messages"], HumanMessage(content=reply)], "done": False}

    def route_after_sim(state: MultiTurnState) -> Literal["target", "__end__"]:
        if state["done"] or state["turn"] >= state["max_turns"]:
            return END
        return "target"

    sim_graph = StateGraph(MultiTurnState)
    sim_graph.add_node("target", target_node)
    sim_graph.add_node("simulator", simulator_node)
    sim_graph.add_edge(START, "target")
    sim_graph.add_edge("target", "simulator")
    sim_graph.add_conditional_edges("simulator", route_after_sim, {"target": "target", END: END})
    compiled = sim_graph.compile()

    final_state = await compiled.ainvoke(
        {
            "messages": [HumanMessage(content=initial_user_input)],
            "turn": 0,
            "max_turns": max_turns,
            "done": False,
            "error_type": None,
        }
    )

    sandbox_final_state: dict[str, dict[str, Any]] = {}
    if store is not None:
        sandbox_final_state = await store.dump_state()
        sbx_span = collector.start_span(span_type="sandbox", name="sandbox_final_state")
        collector.finish_span(sbx_span, output_payload={"state": sandbox_final_state})

    out_msgs: list[BaseMessage] = final_state["messages"]
    ai_msgs = [m for m in out_msgs if isinstance(m, AIMessage) and m.content]
    final_output = str(ai_msgs[-1].content) if ai_msgs else ""
    error_type = final_state.get("error_type")
    exec_status = "ERROR" if error_type else "OK"

    if not is_http:
        price_in = target_provider.price_in_1k if target_provider else 0.001
        price_out = target_provider.price_out_1k if target_provider else 0.002
        total_in = sum(s.token_in for s in collector.spans)
        total_out = sum(s.token_out for s in collector.spans)
        collector.total_cost = estimate_cost(total_in, total_out, price_in, price_out)

    if store is not None:
        await store.cleanup()
    serialized = [{"role": m.type, "content": str(m.content)} for m in out_msgs]
    return TargetExecutionResult(
        collector=collector,
        final_output=final_output,
        status=exec_status,
        sandbox_final_state=sandbox_final_state,
        tool_records=interceptor.records if interceptor else [],
        messages=serialized,
        error_type=error_type,
    )
