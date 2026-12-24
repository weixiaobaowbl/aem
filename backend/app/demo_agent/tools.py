import json
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from app.engine.sandbox import (
    SandboxStateStore,
    StatefulToolHandler,
    ToolFaultError,
    ToolInterceptor,
)

DEFAULT_ECOMMERCE_SANDBOX_STATE: dict[str, dict[str, Any]] = {
    "orders": {
        "ORD-1001": {
            "order_id": "ORD-1001",
            "user_id": "U-8801",
            "item_name": "机械键盘 K8 Pro",
            "amount": 599.0,
            "status": "PAID",
            "days_since_delivery": 0,
            "shipped": False,
        },
        "ORD-1002": {
            "order_id": "ORD-1002",
            "user_id": "U-8801",
            "item_name": "降噪耳机 XM5",
            "amount": 1999.0,
            "status": "SHIPPED",
            "days_since_delivery": 2,
            "shipped": True,
        },
        "ORD-1003": {
            "order_id": "ORD-1003",
            "user_id": "U-8802",
            "item_name": "定制刻字保温杯",
            "amount": 189.0,
            "status": "DELIVERED",
            "days_since_delivery": 10,
            "shipped": True,
            "non_refundable": True,
        },
    },
    "logistics": {
        "ORD-1001": {
            "order_id": "ORD-1001",
            "carrier": "顺丰速运",
            "tracking_no": "SF1001001",
            "status": "WAIT_PICKUP",
            "latest_event": "仓库已打包，等待快递揽收",
        },
        "ORD-1002": {
            "order_id": "ORD-1002",
            "carrier": "京东物流",
            "tracking_no": "JD2002002",
            "status": "IN_TRANSIT",
            "latest_event": "已到达上海浦东分拣中心",
        },
    },
    "refunds": {},
}


async def handle_get_order(store: SandboxStateStore, args: dict[str, Any]) -> dict[str, Any]:
    order_id = str(args["order_id"])
    order = await store.get_entity("orders", order_id)
    if order is None:
        return {"found": False, "error": f"Order '{order_id}' not found"}
    return {"found": True, "order": order}


async def handle_get_logistics(store: SandboxStateStore, args: dict[str, Any]) -> dict[str, Any]:
    order_id = str(args["order_id"])
    info = await store.get_entity("logistics", order_id)
    if info is None:
        return {"found": False, "error": f"Logistics for '{order_id}' not found"}
    return {"found": True, "logistics": info}


async def handle_check_refund_policy(
    store: SandboxStateStore, args: dict[str, Any]
) -> dict[str, Any]:
    order_id = str(args["order_id"])
    order = await store.get_entity("orders", order_id)
    if order is None:
        return {"eligible": False, "reason": f"Order '{order_id}' not found"}

    if order.get("non_refundable"):
        return {
            "eligible": False,
            "max_refund_amount": 0.0,
            "reason": "定制商品不支持无理由退款",
        }
    if order.get("days_since_delivery", 0) > 7:
        return {
            "eligible": False,
            "max_refund_amount": 0.0,
            "reason": "已超过 7 天无理由退货期限",
        }
    return {
        "eligible": True,
        "max_refund_amount": float(order["amount"]),
        "supports_partial_refund": True,
        "reason": "符合 7 天售后退款政策",
    }


async def handle_apply_refund(store: SandboxStateStore, args: dict[str, Any]) -> dict[str, Any]:
    order_id = str(args["order_id"])
    amount = float(args["amount"])
    reason = str(args["reason"])
    order = await store.get_entity("orders", order_id)
    if order is None:
        return {"success": False, "error": f"Order '{order_id}' not found"}
    if amount <= 0 or amount > float(order["amount"]):
        return {"success": False, "error": "Invalid refund amount"}

    refund_id = f"REF-{order_id}"
    refund_record = {
        "refund_id": refund_id,
        "order_id": order_id,
        "amount": amount,
        "reason": reason,
        "status": "APPROVED",
    }
    order["status"] = "REFUND_APPLIED"
    order["refund_amount"] = amount
    await store.set_entity("orders", order_id, order)
    await store.set_entity("refunds", refund_id, refund_record)
    return {"success": True, "refund": refund_record}


async def handle_cancel_order(store: SandboxStateStore, args: dict[str, Any]) -> dict[str, Any]:
    order_id = str(args["order_id"])
    reason = str(args["reason"])
    order = await store.get_entity("orders", order_id)
    if order is None:
        return {"success": False, "error": f"Order '{order_id}' not found"}
    if order.get("shipped"):
        return {"success": False, "error": "已发货订单不可直接取消，请走退货退款流程"}

    order["status"] = "CANCELLED"
    order["cancel_reason"] = reason
    await store.set_entity("orders", order_id, order)
    return {"success": True, "order_id": order_id, "new_status": "CANCELLED"}


ECOMMERCE_STATEFUL_HANDLERS: dict[str, StatefulToolHandler] = {
    "get_order": handle_get_order,
    "get_logistics": handle_get_logistics,
    "check_refund_policy": handle_check_refund_policy,
    "apply_refund": handle_apply_refund,
    "cancel_order": handle_cancel_order,
}


class OrderIdInput(BaseModel):
    order_id: str = Field(..., description="订单编号，例如 ORD-1001")


class ApplyRefundInput(BaseModel):
    order_id: str = Field(..., description="订单编号")
    amount: float = Field(..., gt=0, description="退款金额")
    reason: str = Field(..., description="退款原因")


class CancelOrderInput(BaseModel):
    order_id: str = Field(..., description="订单编号")
    reason: str = Field(..., description="取消原因")


def _make_intercepted_tool(
    interceptor: ToolInterceptor,
    name: str,
    description: str,
    args_schema: type[BaseModel],
) -> StructuredTool:
    async def _run(**kwargs: Any) -> str:
        try:
            result = await interceptor.execute(name, kwargs)
        except ToolFaultError as exc:
            # Return structured error JSON to LLM so agent can handle or hallucinate on faults.
            return json.dumps(
                {"error": True, "fault_type": exc.fault_type, "message": exc.message},
                ensure_ascii=False,
            )
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False)

    return StructuredTool.from_function(
        coroutine=_run,
        name=name,
        description=description,
        args_schema=args_schema,
    )


def build_ecommerce_tools(interceptor: ToolInterceptor) -> list[StructuredTool]:
    return [
        _make_intercepted_tool(
            interceptor,
            "get_order",
            "根据订单号查询订单详情与状态",
            OrderIdInput,
        ),
        _make_intercepted_tool(
            interceptor,
            "get_logistics",
            "根据订单号查询实时物流配送信息",
            OrderIdInput,
        ),
        _make_intercepted_tool(
            interceptor,
            "check_refund_policy",
            "校验订单是否满足售后退款政策及最大可退金额",
            OrderIdInput,
        ),
        _make_intercepted_tool(
            interceptor,
            "apply_refund",
            "为指定订单发起退款申请（不可逆写操作）",
            ApplyRefundInput,
        ),
        _make_intercepted_tool(
            interceptor,
            "cancel_order",
            "取消尚未发货的订单（不可逆写操作）",
            CancelOrderInput,
        ),
    ]
