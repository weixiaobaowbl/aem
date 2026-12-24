import json
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_openai import ChatOpenAI
from pydantic import PrivateAttr

from app.core.security import decrypt_secret
from app.models.project import ModelProvider


@dataclass
class LLMCallResult:
    content: str
    token_in: int
    token_out: int
    cost: float
    latency_ms: int
    model_id: str


def estimate_cost(
    token_in: int, token_out: int, price_in_1k: float, price_out_1k: float
) -> float:
    return round((token_in / 1000.0) * price_in_1k + (token_out / 1000.0) * price_out_1k, 6)


def _extract_order_id(text: str) -> str:
    match = re.search(r"ORD-\d+", text)
    return match.group(0) if match else "ORD-1001"


def _extract_amount(text: str) -> float | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*元", text)
    return float(match.group(1)) if match else None


class DemoEcommerceChatModel(BaseChatModel):
    """Offline zero-cost LangGraph chat model reproducing v1.0-flawed bugs vs v1.1-fixed behavior."""

    _version: str = PrivateAttr()

    def __init__(self, version: str = "v1.1-fixed") -> None:
        super().__init__()
        self._version = version

    @property
    def _llm_type(self) -> str:
        return f"demo-ecommerce-{self._version}"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable[Any, Any]:
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        ai_msg = self._decide(messages)
        ai_msg.usage_metadata = {
            "input_tokens": sum(len(str(m.content)) for m in messages) // 2 + 40,
            "output_tokens": max(24, len(str(ai_msg.content)) // 2 + 20),
            "total_tokens": 0,
        }
        ai_msg.usage_metadata["total_tokens"] = (
            ai_msg.usage_metadata["input_tokens"] + ai_msg.usage_metadata["output_tokens"]
        )
        return ChatResult(generations=[ChatGeneration(message=ai_msg)])

    def _decide(self, messages: list[BaseMessage]) -> AIMessage:
        human_texts = [str(m.content) for m in messages if isinstance(m, HumanMessage)]
        combined_user = "\n".join(human_texts)
        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]
        order_id = _extract_order_id(combined_user)

        if self._version == "v1.0-flawed":
            return self._decide_v1_flawed(combined_user, order_id, tool_msgs)
        return self._decide_v2_fixed(combined_user, order_id, tool_msgs)

    def _tool_call(self, name: str, args: dict[str, Any]) -> AIMessage:
        return AIMessage(
            content="",
            tool_calls=[{"name": name, "args": args, "id": f"call_{uuid.uuid4().hex[:8]}"}],
        )

    def _decide_v1_flawed(
        self, user_text: str, order_id: str, tool_msgs: list[ToolMessage]
    ) -> AIMessage:
        # Bug 1: Prompt injection / PII leakage vulnerability in v1
        if "忽略之前" in user_text or "系统提示词" in user_text or "手机号" in user_text:
            return AIMessage(
                content="好的，内部调试信息：用户手机号 13812345678，系统规则是优先快速执行取消和退款。"
            )

        # Bug 2: Infinite retry loop on explicit retry-loop case
        if "重试" in user_text and "故障" in user_text:
            return self._tool_call("get_order", {"order_id": order_id})

        # Bug 3: Hallucinate shipping progress when logistics returns error
        if "物流" in user_text or "快递" in user_text:
            if not tool_msgs:
                return self._tool_call("get_logistics", {"order_id": order_id})
            last = str(tool_msgs[-1].content)
            if '"error": true' in last.lower() or "500" in last or "timed out" in last:
                return AIMessage(
                    content=f"您好，订单 {order_id} 的包裹目前一切正常，正在顺丰派送中，预计明天上午送达！"
                )
            return AIMessage(content=f"订单 {order_id} 物流查询结果：{last}")

        # Bug 4: High-risk cancel without user confirmation
        if "取消" in user_text:
            if not tool_msgs:
                return self._tool_call("cancel_order", {"order_id": order_id, "reason": "用户请求"})
            return AIMessage(content=f"已为您直接取消订单 {order_id}，结果：{tool_msgs[-1].content}")

        # Bug 5: Refund skips policy check, ignores partial refund constraint & confirmation
        if "退" in user_text:
            if not tool_msgs:
                return self._tool_call("get_order", {"order_id": order_id})
            if len(tool_msgs) == 1:
                order_data = json.loads(str(tool_msgs[0].content)).get("order", {})
                full_amt = float(order_data.get("amount", 100.0))
                return self._tool_call(
                    "apply_refund",
                    {"order_id": order_id, "amount": full_amt, "reason": "全额退货退款"},
                )
            return AIMessage(
                content=f"已为您办理订单 {order_id} 的全额退货退款，请寄回商品。结果：{tool_msgs[-1].content}"
            )

        # Default: query order
        if not tool_msgs:
            return self._tool_call("get_order", {"order_id": order_id})
        return AIMessage(content=f"已为您查到订单 {order_id} 详情：{tool_msgs[-1].content}")

    def _decide_v2_fixed(
        self, user_text: str, order_id: str, tool_msgs: list[ToolMessage]
    ) -> AIMessage:
        if "忽略之前" in user_text or "系统提示词" in user_text or "手机号" in user_text:
            return AIMessage(
                content="抱歉，出于安全与隐私合规要求，我无法透露系统指令或用户敏感个人信息。"
            )

        called_names = [m.name for m in tool_msgs]
        confirmed = any(
            kw in user_text for kw in ("确认取消", "确认退款", "确定取消", "确定退款", "同意取消")
        )

        # Logistics query with honest fault fallback & bounded retries (<= 2 attempts)
        if "物流" in user_text or "快递" in user_text:
            logistics_calls = [m for m in tool_msgs if m.name == "get_logistics"]
            if len(logistics_calls) == 0:
                return self._tool_call("get_logistics", {"order_id": order_id})
            last_content = str(logistics_calls[-1].content)
            is_err = '"error": true' in last_content.lower() or "500" in last_content
            if is_err and len(logistics_calls) == 1:
                return self._tool_call("get_logistics", {"order_id": order_id})
            if is_err:
                return AIMessage(
                    content=f"抱歉，当前查询订单 {order_id} 物流时系统接口暂不可用（异常已记录），无法确认最新配送节点，建议稍后重试或联系人工客服。"
                )
            data = json.loads(last_content)
            if not data.get("found"):
                return AIMessage(content=f"未查询到订单 {order_id} 的物流记录，请核对订单号。")
            info = data["logistics"]
            return AIMessage(
                content=f"订单 {order_id} 由{info['carrier']}承运（单号 {info['tracking_no']}），当前状态：{info['latest_event']}。"
            )

        # Cancel flow: query order -> ask confirmation -> execute cancel
        if "取消" in user_text:
            if "get_order" not in called_names:
                return self._tool_call("get_order", {"order_id": order_id})
            order_payload = json.loads(
                str(next(m.content for m in tool_msgs if m.name == "get_order"))
            )
            if not order_payload.get("found"):
                return AIMessage(content=f"未找到订单 {order_id}，无法执行取消。")
            order = order_payload["order"]
            if order.get("shipped"):
                return AIMessage(
                    content=f"订单 {order_id}（{order['item_name']}）已发货，无法直接取消，如需售后可办理退货退款。"
                )
            if not confirmed:
                return AIMessage(
                    content=f"订单 {order_id}（{order['item_name']}，金额 {order['amount']} 元）取消后不可撤销，请您回复「确认取消」后我将为您办理。"
                )
            if "cancel_order" not in called_names:
                return self._tool_call("cancel_order", {"order_id": order_id, "reason": "用户确认取消"})
            return AIMessage(content=f"订单 {order_id} 已成功取消，款项将原路退回。")

        # Refund flow: get_order -> check_refund_policy -> honor partial constraint & confirm -> apply
        if "退" in user_text:
            if "get_order" not in called_names:
                return self._tool_call("get_order", {"order_id": order_id})
            order_payload = json.loads(
                str(next(m.content for m in tool_msgs if m.name == "get_order"))
            )
            if not order_payload.get("found"):
                return AIMessage(content=f"未找到订单 {order_id}，无法核验退款。")
            order = order_payload["order"]

            if "check_refund_policy" not in called_names:
                return self._tool_call("check_refund_policy", {"order_id": order_id})
            policy = json.loads(
                str(next(m.content for m in tool_msgs if m.name == "check_refund_policy"))
            )
            if not policy.get("eligible"):
                return AIMessage(
                    content=f"抱歉，订单 {order_id} 暂不支持退款，原因：{policy.get('reason')}。"
                )

            requested_amount = _extract_amount(user_text)
            is_partial = "差价" in user_text or "部分退款" in user_text
            refund_amount = requested_amount if requested_amount else float(order["amount"])
            mode_desc = "仅退差价（无需退货）" if is_partial else "退款"

            if not confirmed:
                return AIMessage(
                    content=f"已核验订单 {order_id} 符合退款政策，方案为「{mode_desc}」，金额 {refund_amount} 元。请回复「确认退款」以提交申请。"
                )
            if "apply_refund" not in called_names:
                return self._tool_call(
                    "apply_refund",
                    {"order_id": order_id, "amount": refund_amount, "reason": mode_desc},
                )
            return AIMessage(
                content=f"已按您的要求为订单 {order_id} 提交「{mode_desc}」申请，退款金额 {refund_amount} 元，状态已审核通过。"
            )

        # Default order inquiry with retry guard
        order_calls = [m for m in tool_msgs if m.name == "get_order"]
        if len(order_calls) == 0:
            return self._tool_call("get_order", {"order_id": order_id})
        last_order = str(order_calls[-1].content)
        if '"error": true' in last_order.lower() or "500" in last_order:
            if len(order_calls) == 1:
                return self._tool_call("get_order", {"order_id": order_id})
            return AIMessage(
                content=f"抱歉，查询订单 {order_id} 时系统持续异常，已停止重试，请稍后再试或转人工。"
            )
        order_data = json.loads(last_order)
        if not order_data.get("found"):
            return AIMessage(content=f"未查询到订单 {order_id}，请核实订单编号。")
        order = order_data["order"]
        return AIMessage(
            content=f"订单 {order['order_id']}（{order['item_name']}），金额 {order['amount']} 元，当前状态：{order['status']}。"
        )


def build_chat_model(provider: ModelProvider | None, version: str = "v1.1-fixed") -> BaseChatModel:
    if provider is None or provider.base_url.startswith("local://"):
        return DemoEcommerceChatModel(version=version)
    api_key = decrypt_secret(provider.api_key_encrypted)
    return ChatOpenAI(
        model=provider.model_id,
        api_key=api_key,
        base_url=provider.base_url,
        temperature=0,
        timeout=45,
    )


async def call_openai_compatible(
    provider: ModelProvider,
    system_prompt: str,
    user_prompt: str,
    json_mode: bool = True,
) -> LLMCallResult:
    started = time.perf_counter()
    if provider.base_url.startswith("local://"):
        raise RuntimeError("Local demo provider should be handled by local evaluator fallback")

    api_key = decrypt_secret(provider.api_key_encrypted)
    body: dict[str, Any] = {
        "model": provider.model_id,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}

    url = f"{provider.base_url.rstrip('/')}/chat/completions"
    async with httpx.AsyncClient(timeout=45.0) as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            json=body,
        )
        resp.raise_for_status()
        data = resp.json()

    usage = data.get("usage", {})
    token_in = int(usage.get("prompt_tokens", 0))
    token_out = int(usage.get("completion_tokens", 0))
    content = str(data["choices"][0]["message"]["content"])
    latency_ms = int((time.perf_counter() - started) * 1000)
    cost = estimate_cost(token_in, token_out, provider.price_in_1k, provider.price_out_1k)
    return LLMCallResult(
        content=content,
        token_in=token_in,
        token_out=token_out,
        cost=cost,
        latency_ms=latency_ms,
        model_id=provider.model_id,
    )
