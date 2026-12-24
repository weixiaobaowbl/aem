# AEM 项目技术栈知识点全景图

> 本目录存放 **AEM（Agent 自动化评测与监控中台）** 涉及的核心技术栈与专项工程知识点。
> 每篇文档均采用 **“核心概念 → 独立小案例 → AEM 项目落地对比（含目标文件路径占位）”** 的结构编写。当前项目代码尚未编写，文中“项目对照代码”为基于 [PRD.md](../PRD.md) 的架构设计示例；后续代码落地后，可直接替换对应区块并更新状态标记。

---

## 1. 技术栈与项目模块映射总表

| 文档 | 核心技术栈 | 在 AEM 中承担的职责 | 对应 PRD 模块 |
| :--- | :--- | :--- | :--- |
| [01-fastapi-pydantic-sse.md](./01-fastapi-pydantic-sse.md) | **FastAPI + Pydantic v2 + SSE** | REST API 网关、入口单次强校验、Webhook 接收、SSE 评测进度实时推流、Lifespan 资源托管 | 接入层 & 调度进度推送 |
| [02-langgraph-agent-eval.md](./02-langgraph-agent-eval.md) | **LangGraph + Tool 拦截** | 内置 Demo 被测 Agent、多轮 User Simulator 状态机、`L0→L1→L2` 分级裁判条件路由图、步数熔断 | 模块一、二、四 |
| [03-sqlalchemy2-mysql8.md](./03-sqlalchemy2-mysql8.md) | **SQLAlchemy 2.0 (Async) + MySQL 8.0 + Alembic** | 异步 ORM 建模、Trace/Span 大载荷拆表、快照防篡改、聚合报告读写与联合索引设计 | 第 5 章数据存储 |
| [04-redis7-streams-ratelimit.md](./04-redis7-streams-ratelimit.md) | **Redis 7 (Streams / PubSub / Lua)** | 百级用例异步消费队列与 ACK 容错、SSE 跨进程进度广播、Provider 级 Lua 令牌桶限流、沙箱状态隔离 | 模块二、五、七 |
| [05-vue3-elementplus-echarts.md](./05-vue3-elementplus-echarts.md) | **Vue 3 + TS + Element Plus + Pinia + ECharts** | 6 大控制台页面、前端 SSE 消费、7 维基线对比雷达图、微观 Span 瀑布流与证据联动高亮 | 第 7 章前端控制台 |
| [06-agent-eval-algorithms.md](./06-agent-eval-algorithms.md) | **Agent 评测专项算法与治理** | 7 维评价指标、LCS 轨迹比对、LLM-as-a-Judge 偏置治理（防同源/位置偏置）、Cohen's Kappa 校准 | 模块一、三、四 |
| [07-observability-sdk-cicd.md](./07-observability-sdk-cicd.md) | **可观测 Trace + SDK + CI/CD** | OpenTelemetry 风格 Span 模型、异步批量非侵入 Callback SDK、PII 脱敏、`aem-cli` 门禁退出码集成 | 模块六、七 |

---

## 2. 推荐学习与阅读路线

如果你准备从零动手搭建本项目，建议按以下顺序阅读并配合编码推进：

1. **先搭骨架与数据底座**：阅读 `01 FastAPI` + `03 SQLAlchemy 2.0 & MySQL 8.0`，理清异步 Web 服务生命周期与表结构。
2. **打通异步调度与隔离**：阅读 `04 Redis 7`，掌握如何用 Redis Streams + 命名空间代替沉重的 Celery/Kafka 实现百级任务队列和沙箱隔离。
3. **构建 AI 核心引擎**：阅读 `02 LangGraph` + `06 Agent 评测算法`，实现 Demo 被测 Agent、多轮用户模拟器与分级裁判图。
4. **完善前端与闭环能力**：阅读 `05 Vue 3 + Element Plus` + `07 可观测与 CI/CD`，完成双层报告可视化、生产 SDK 采集与 Badcase 回流。

---

## 3. 后续代码同步维护约定

每篇文档中的“AEM 项目实战对照”小节均包含如下状态标记：

```markdown
> 📌 代码状态：待实现（设计参考） | 目标路径：`backend/app/...`
```

当对应模块代码在仓库中实际编写完成后，建议将标记更新为 `已实现`，并把对应文件里的真实核心片段同步贴回文档，便于复盘与面试/架构梳理。
