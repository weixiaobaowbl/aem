# 02. LangGraph 状态机编排与 Agent 评测应用

> **在 AEM 中的定位**：LangGraph 在本项目中扮演 **三大核心角色**，而不仅仅是写一个聊天机器人：
> 1. **内置演示被测 Agent**（如电商订单客服 Agent）；
> 2. **多轮用户模拟器（User Simulator）**，在多轮动态评测中扮演真实用户；
> 3. **三级级联裁判状态机（Cascade Evaluation）**，编排 `L0 规则 → L1 快裁判 → L2 强仲裁` 的条件路由。

---

## 1. 核心知识点清单

1. **StateGraph 与 `TypedDict` + `Annotated[..., add_messages]`**：显式定义图状态字段及 Reducer（如消息列表追加合并策略）。
2. **Node（节点）与 Conditional Edge（条件边）**：节点负责执行 LLM/工具/评估逻辑，条件边根据当前 State 决定下一步跳转（如是否继续调用工具、是否升级到 L2 强模型）。
3. **工具绑定与拦截（`ToolNode` / 自定义 `ToolInterceptor`）**：LangGraph 调用工具本质是节点执行；通过替换或包装工具执行节点，即可无痛实现 AEM 的 **静态 Mock / 有状态沙箱 Mock / 故障注入**。
4. **`recursion_limit` 递归熔断**：在 `graph.ainvoke(..., config={"recursion_limit": 15})` 中限制最大图步数，捕获 `GraphRecursionError` 防止 Agent 死循环烧干 Token。
5. **Callback Handler（回调机制）**：继承 `BaseCallbackHandler` / `AsyncCallbackHandler`，在 `on_chain_start`、`on_llm_end`、`on_tool_start`、`on_tool_error` 自动采集全链路 Span 数据，实现非侵入式 Trace 录制。

---

## 2. 知识点小案例（独立可运行示例）

### 案例：带 `recursion_limit` 与条件分支的迷你状态机

下面演示一个最小的“初筛 → 条件升级复核”状态机，核心思想直接对应 AEM 的 **分级裁判**：

```python
from typing import TypedDict, Literal
from langgraph.graph import StateGraph, START, END

class EvalState(TypedDict):
    answer: str
    l0_passed: bool
    l1_score: float
    final_tier: str
    final_score: float

def l0_rule_node(state: EvalState) -> dict:
    # 模拟规则硬拦截（如含敏感词）
    if "密码是123456" in state["answer"]:
        return {"l0_passed": False, "final_tier": "L0", "final_score": 0.0}
    return {"l0_passed": True}

def route_after_l0(state: EvalState) -> Literal["l1_judge", "__end__"]:
    return "l1_judge" if state["l0_passed"] else "__end__"

def l1_fast_judge_node(state: EvalState) -> dict:
    # 模拟快模型打分
    score = 0.62 if "大概" in state["answer"] else 0.92
    return {"l1_score": score, "final_tier": "L1", "final_score": score}

def route_after_l1(state: EvalState) -> Literal["l2_arbiter", "__end__"]:
    # 落入灰区 (0.35 ~ 0.85) 才升级到强模型
    if 0.35 < state["l1_score"] < 0.85:
        return "l2_arbiter"
    return "__end__"

def l2_strong_arbiter_node(state: EvalState) -> dict:
    # 模拟强模型终审
    return {"final_tier": "L2", "final_score": 0.78}

builder = StateGraph(EvalState)
builder.add_node("l0_rule", l0_rule_node)
builder.add_node("l1_judge", l1_fast_judge_node)
builder.add_node("l2_arbiter", l2_strong_arbiter_node)

builder.add_edge(START, "l0_rule")
builder.add_conditional_edges("l0_rule", route_after_l0, {"l1_judge": "l1_judge", "__end__": END})
builder.add_conditional_edges("l1_judge", route_after_l1, {"l2_arbiter": "l2_arbiter", "__end__": END})
builder.add_edge("l2_arbiter", END)

cascade_graph = builder.compile()

# 测试 1：明确高分 -> L1 直接结束
print(cascade_graph.invoke({"answer": "您的订单已发货，单号 SF1001"}))
# 测试 2：模糊回答 -> L1 灰区 -> 自动升级 L2
print(cascade_graph.invoke({"answer": "您的订单大概可能已经发货了"}))
```

---

## 3. AEM 项目实战对比（设计对照）

### 3.1 普通 LangGraph 对话图 vs AEM 三大图编排

在普通应用里，LangGraph 只是一个 `Agent <-> Tool` 循环；而在 AEM 中，LangGraph 被同时用于三个引擎层组件：

| 组件 | 图中的 Node 是什么 | 终止条件（END） | 隔离与保护手段 |
| :--- | :--- | :--- | :--- |
| **1. 内置 Demo Agent** | `llm_reason`、`sandbox_tool_node` | 模型不再产生 `tool_calls` | 绑定 `sandbox_id` 命名空间 + `recursion_limit=15` |
| **2. 多轮用户模拟器** | `user_simulator_node` <-> `target_agent_node` | 用户模拟器输出 `[DONE]`（目标达成/放弃）或达到 `max_turns` | 每轮校验状态，独立 `thread_id` |
| **3. 分级裁判状态机** | `l0_rule` → `l1_fast_judge` → `l2_arbiter` → `human_flag` | L0 短路、L1 高置信通过、或 L2 终审完成 | 裁判输出强制 Pydantic 结构化解析 |

### 3.2 AEM 沙箱工具拦截器（在 LangGraph 中注入 Mock & 故障）

> 📌 代码状态：待实现（设计参考） | 目标路径：`backend/app/engine/sandbox/interceptor.py`

```python
# 【AEM 设计参考】沙箱工具拦截器，接管 LangGraph 工具调用
import asyncio
import json
from typing import Any
from app.engine.sandbox.context import SandboxContext

class SandboxToolInterceptor:
    """
    在评测执行阶段包裹被测 Agent 的真实工具：
    - MOCK: 直接按参数规则返回 Fixture，不碰外部环境
    - STATEFUL_MOCK: 读写 Redis 沙箱内的虚拟业务状态
    - FAULT_INJECTION: 按用例规则模拟超时 / 500 报错 / 限流
    """
    def __init__(self, sandbox_ctx: SandboxContext):
        self.ctx = sandbox_ctx

    async def execute(self, tool_name: str, tool_args: dict[str, Any], real_fn=None) -> str:
        # 1. 检查是否命中故障注入规则（混沌测试）
        fault = self.ctx.match_fault_rule(tool_name, tool_args)
        if fault:
            if fault.delay_ms > 0:
                await asyncio.sleep(fault.delay_ms / 1000)
            if fault.error_type == "timeout":
                raise TimeoutError(f"Sandbox injected timeout on {tool_name}")
            if fault.error_type == "http_500":
                return json.dumps({"error": "Service Unavailable (500)", "code": 500})

        # 2. 按沙箱模式路由
        mode = self.ctx.get_tool_mode(tool_name)
        if mode == "MOCK":
            return self.ctx.match_static_fixture(tool_name, tool_args)
        if mode == "STATEFUL_MOCK":
            return await self.ctx.apply_stateful_handler(tool_name, tool_args)

        # 3. 透传真实工具（仅限显式配置 ALLOW_REAL 的安全只读工具）
        return await real_fn(**tool_args)
```

### 3.3 AEM 多轮用户模拟器闭环示意

> 📌 代码状态：待实现（设计参考） | 目标路径：`backend/app/engine/simulator/multi_turn_graph.py`

```python
# 【AEM 设计参考】多轮评测对话图（Simulator <-> Target Agent 博弈）
from typing import TypedDict, Annotated
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages

class MultiTurnSimState(TypedDict):
    messages: Annotated[list, add_messages]
    persona_prompt: str       # 例如："急性子买家，坚持要求退全款，除非对方给出明确补偿方案"
    turn_count: int
    max_turns: int
    stop_reason: str | None   # "GOAL_ACHIEVED" | "USER_GAVE_UP" | "MAX_TURNS"

async def call_target_agent_node(state: MultiTurnSimState, config) -> dict:
    adapter = config["configurable"]["target_adapter"]
    reply = await adapter.ainvoke(state["messages"], sandbox_id=config["configurable"]["sandbox_id"])
    return {"messages": [reply], "turn_count": state["turn_count"] + 1}

async def user_simulator_node(state: MultiTurnSimState, config) -> dict:
    sim_llm = config["configurable"]["simulator_llm"]
    next_user_msg, is_finished, reason = await sim_llm.generate_next_turn(
        persona=state["persona_prompt"],
        history=state["messages"],
    )
    if is_finished:
        return {"stop_reason": reason}
    return {"messages": [next_user_msg]}

def should_continue(state: MultiTurnSimState) -> str:
    if state.get("stop_reason"):
        return END
    if state["turn_count"] >= state["max_turns"]:
        return END
    return "call_target_agent"
```

---

## 4. 常见坑点与最佳实践

1. **必须捕获 `GraphRecursionError`**：被测 Agent 在工具报错后极易陷入“重复调同一个工具”的死循环，调度层必须捕获该异常并归因为 `RECURSION_LIMIT_EXCEEDED`（纳入 D3 推理效率扣分），而不是让整个 Worker 崩溃。
2. **Thread ID 隔离**：使用 LangGraph Checkpointer 时，务必将 `thread_id` 设为 `f"{run_id}:{case_id}:{attempt}"`，防止重跑或并发执行时读到上一轮残余对话记忆。
3. **Callback 采集要异步且异常静默**：Trace Callback 内记录 Span 时，绝不能因为序列化失败抛异常打断主 Agent 执行。
