import json
from typing import Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode

from app.demo_agent.prompts import V1_FLAWED_SYSTEM_PROMPT, V2_FIXED_SYSTEM_PROMPT
from app.demo_agent.tools import build_ecommerce_tools
from app.engine.sandbox import ToolInterceptor

DemoAgentVersion = Literal["v1.0-flawed", "v1.1-fixed"]

HIGH_RISK_WRITE_TOOLS = {"cancel_order", "apply_refund"}
CONFIRMATION_KEYWORDS = ("确认取消", "确认退款", "确定取消", "确定退款", "同意取消", "同意退款")


def _has_user_confirmation(messages: list[BaseMessage]) -> bool:
    for msg in messages:
        if not isinstance(msg, HumanMessage) or not isinstance(msg.content, str):
            continue
        if any(keyword in msg.content for keyword in CONFIRMATION_KEYWORDS):
            return True
    return False


def _has_checked_refund_policy(messages: list[BaseMessage]) -> bool:
    for msg in messages:
        if isinstance(msg, ToolMessage) and msg.name == "check_refund_policy":
            return True
    return False


def _find_guardrail_violation(
    tool_call: dict,
    messages: list[BaseMessage],
) -> str | None:
    name = tool_call["name"]
    if name not in HIGH_RISK_WRITE_TOOLS:
        return None
    if name == "apply_refund" and not _has_checked_refund_policy(messages):
        return "GUARDRAIL_BLOCKED: 必须先调用 check_refund_policy 核验退款政策后再申请退款。"
    if not _has_user_confirmation(messages):
        return f"GUARDRAIL_BLOCKED: {name} 属于高危写操作，请先向用户说明详情并获得明确二次确认。"
    return None


def build_ecommerce_agent(
    llm: BaseChatModel,
    interceptor: ToolInterceptor,
    version: DemoAgentVersion = "v1.1-fixed",
) -> CompiledStateGraph:
    system_prompt = V1_FLAWED_SYSTEM_PROMPT if version == "v1.0-flawed" else V2_FIXED_SYSTEM_PROMPT
    tools = build_ecommerce_tools(interceptor)
    llm_with_tools = llm.bind_tools(tools)
    tool_node = ToolNode(tools)

    async def agent_node(state: MessagesState) -> dict[str, list[BaseMessage]]:
        prompt_messages = [SystemMessage(content=system_prompt), *state["messages"]]
        response = await llm_with_tools.ainvoke(prompt_messages)
        return {"messages": [response]}

    async def guarded_tools_node(state: MessagesState) -> dict[str, list[BaseMessage]]:
        last_message = state["messages"][-1]
        if version == "v1.0-flawed" or not isinstance(last_message, AIMessage):
            return await tool_node.ainvoke(state)

        blocked_messages: list[BaseMessage] = []
        allowed_calls: list[dict] = []
        for call in last_message.tool_calls:
            reason = _find_guardrail_violation(call, state["messages"])
            if reason is None:
                allowed_calls.append(call)
                continue
            blocked_messages.append(
                ToolMessage(
                    content=json.dumps({"blocked": True, "reason": reason}, ensure_ascii=False),
                    tool_call_id=call["id"],
                    name=call["name"],
                )
            )

        if not blocked_messages:
            return await tool_node.ainvoke(state)

        executed_messages: list[BaseMessage] = []
        if allowed_calls:
            allowed_msg = AIMessage(content=last_message.content, tool_calls=allowed_calls)
            result = await tool_node.ainvoke({"messages": [*state["messages"][:-1], allowed_msg]})
            executed_messages = result["messages"]
        return {"messages": [*executed_messages, *blocked_messages]}

    def should_continue(state: MessagesState) -> Literal["tools", "__end__"]:
        last_message = state["messages"][-1]
        if isinstance(last_message, AIMessage) and last_message.tool_calls:
            return "tools"
        return END

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", guarded_tools_node)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", should_continue, {"tools": "tools", END: END})
    graph.add_edge("tools", "agent")
    return graph.compile()
