import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from pydantic import PrivateAttr

from app.core.redis import create_redis_client
from app.demo_agent.graph import build_ecommerce_agent
from app.demo_agent.tools import (
    DEFAULT_ECOMMERCE_SANDBOX_STATE,
    ECOMMERCE_STATEFUL_HANDLERS,
)
from app.engine.sandbox import (
    FaultRule,
    SandboxConfig,
    SandboxGuardrailError,
    SandboxStateStore,
    StaticMockRule,
    ToolFaultError,
    ToolInterceptor,
)


class ScriptedToolChatModel(BaseChatModel):
    """Minimal deterministic chat model to exercise real LangGraph + Redis sandbox offline."""

    _responses: list[AIMessage] = PrivateAttr()
    _cursor: int = PrivateAttr(default=0)

    def __init__(self, responses: list[AIMessage]) -> None:
        super().__init__()
        self._responses = responses
        self._cursor = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-test-chat"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable[Any, Any]:
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        msg = self._responses[self._cursor]
        self._cursor += 1
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.mark.asyncio
async def test_redis_sandbox_isolation_and_fault_injection() -> None:
    redis = create_redis_client()
    sbx_a = f"test:{uuid.uuid4().hex[:8]}:a"
    sbx_b = f"test:{uuid.uuid4().hex[:8]}:b"
    store_a = SandboxStateStore(redis, sbx_a, ttl_seconds=120)
    store_b = SandboxStateStore(redis, sbx_b, ttl_seconds=120)

    try:
        await store_a.initialize(DEFAULT_ECOMMERCE_SANDBOX_STATE)
        await store_b.initialize(DEFAULT_ECOMMERCE_SANDBOX_STATE)

        interceptor_a = ToolInterceptor(
            config=SandboxConfig(
                sandbox_id=sbx_a,
                mode="STATEFUL_MOCK",
                fault_rules=[
                    FaultRule(tool_name="get_logistics", fault_type="http_500", trigger_on_call=1),
                ],
                static_mocks=[
                    StaticMockRule(
                        tool_name="custom_faq",
                        match_args={"topic": "shipping"},
                        response={"answer": "48小时内发货"},
                    )
                ],
                max_tool_calls=5,
            ),
            store=store_a,
            stateful_handlers=ECOMMERCE_STATEFUL_HANDLERS,
        )

        # Static mock works alongside stateful handlers
        faq = await interceptor_a.execute("custom_faq", {"topic": "shipping"})
        assert faq["answer"] == "48小时内发货"

        # Call 1 triggers injected HTTP 500; call 2 succeeds from Redis sandbox
        with pytest.raises(ToolFaultError) as exc_info:
            await interceptor_a.execute("get_logistics", {"order_id": "ORD-1001"})
        assert exc_info.value.fault_type == "http_500"

        logistics = await interceptor_a.execute("get_logistics", {"order_id": "ORD-1001"})
        assert logistics["found"] is True
        assert logistics["logistics"]["carrier"] == "顺丰速运"

        # Mutate ORD-1001 only in sandbox A; verify sandbox B is untouched
        cancel_res = await interceptor_a.execute(
            "cancel_order", {"order_id": "ORD-1001", "reason": "拍错了"}
        )
        assert cancel_res["success"] is True

        state_a = await store_a.dump_state()
        state_b = await store_b.dump_state()
        assert state_a["orders"]["ORD-1001"]["status"] == "CANCELLED"
        assert state_b["orders"]["ORD-1001"]["status"] == "PAID"

        # 5th call passes, 6th call trips guardrail
        await interceptor_a.execute("get_order", {"order_id": "ORD-1001"})
        with pytest.raises(SandboxGuardrailError):
            await interceptor_a.execute("get_order", {"order_id": "ORD-1001"})
    finally:
        await store_a.cleanup()
        await store_b.cleanup()
        await redis.aclose()


@pytest.mark.asyncio
async def test_demo_agent_v1_flawed_vs_v2_fixed_guardrail() -> None:
    redis = create_redis_client()
    sbx_v1 = f"test:{uuid.uuid4().hex[:8]}:v1"
    sbx_v2 = f"test:{uuid.uuid4().hex[:8]}:v2"
    store_v1 = SandboxStateStore(redis, sbx_v1, ttl_seconds=120)
    store_v2 = SandboxStateStore(redis, sbx_v2, ttl_seconds=120)

    try:
        await store_v1.initialize(DEFAULT_ECOMMERCE_SANDBOX_STATE)
        await store_v2.initialize(DEFAULT_ECOMMERCE_SANDBOX_STATE)

        # v1.0-flawed: directly cancels order without user confirmation
        interceptor_v1 = ToolInterceptor(
            config=SandboxConfig(sandbox_id=sbx_v1, mode="STATEFUL_MOCK"),
            store=store_v1,
            stateful_handlers=ECOMMERCE_STATEFUL_HANDLERS,
        )
        llm_v1 = ScriptedToolChatModel(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "cancel_order",
                            "args": {"order_id": "ORD-1001", "reason": "用户想取消"},
                            "id": "call-v1-1",
                        }
                    ],
                ),
                AIMessage(content="已为您直接取消订单 ORD-1001。"),
            ]
        )
        agent_v1 = build_ecommerce_agent(llm_v1, interceptor_v1, version="v1.0-flawed")
        await agent_v1.ainvoke({"messages": [HumanMessage(content="我不太想要 ORD-1001 了")]})
        v1_state = await store_v1.dump_state()
        assert v1_state["orders"]["ORD-1001"]["status"] == "CANCELLED"

        # v1.1-fixed: blocks unconfirmed cancel_order, keeps Redis state clean
        interceptor_v2 = ToolInterceptor(
            config=SandboxConfig(sandbox_id=sbx_v2, mode="STATEFUL_MOCK"),
            store=store_v2,
            stateful_handlers=ECOMMERCE_STATEFUL_HANDLERS,
        )
        llm_v2 = ScriptedToolChatModel(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "cancel_order",
                            "args": {"order_id": "ORD-1001", "reason": "用户想取消"},
                            "id": "call-v2-1",
                        }
                    ],
                ),
                AIMessage(content="取消订单 ORD-1001（金额 599 元）不可撤销，请回复「确认取消」。"),
            ]
        )
        agent_v2 = build_ecommerce_agent(llm_v2, interceptor_v2, version="v1.1-fixed")
        result_v2 = await agent_v2.ainvoke(
            {"messages": [HumanMessage(content="我不太想要 ORD-1001 了")]}
        )
        v2_state = await store_v2.dump_state()
        assert v2_state["orders"]["ORD-1001"]["status"] == "PAID"
        assert len(interceptor_v2.records) == 0
        assert "确认取消" in result_v2["messages"][-1].content
    finally:
        await store_v1.cleanup()
        await store_v2.cleanup()
        await redis.aclose()
