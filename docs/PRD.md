# AEM（Agent 自动化评测与监控中台）项目需求文档（PRD）

> **项目代号**：AEM（Agent Evaluation Middleware）
> **文档版本**：v1.1（个人实战与作品集落地版）
> **目标技术栈**：FastAPI · LangGraph · SQLAlchemy 2.0 (Async) · MySQL 8.0 · Redis 7 · Vue 3 · Element Plus · ECharts

---

## 1. 项目背景与定位

### 1.1 背景痛点
传统软件测试关注“输入 → 确定性输出”，而大语言模型驱动的 **AI Agent** 具有**非确定性输出、多轮状态演进、动态工具调用、复杂外部副作用**等特征，导致研发与上线过程中普遍面临以下痛点：

1. **只看最终回复，看不清过程**：最终回答看似合理，但中间可能发生了错误工具调用、无效死循环、参数编造或基于错误数据的“一本正经胡说八道”。
2. **纯人工测不过来，纯强模型评测太贵**：几十到百级回归用例人工验收耗时费力；若全部交给顶级大模型（LLM-as-a-Judge）逐维打分，单次回归成本高、速度慢且存在裁判偏置。
3. **测试环境易污染，故障场景难复现**：Agent 直接调用真实业务 API（查库、退款、取消订单）会产生脏数据，外部接口波动或 `500/超时` 异常难以稳定复现。
4. **改完 Prompt 拆东墙补西墙**：缺少基线对比、多次采样稳定性校验与 CI/CD 自动化门禁，优化一个场景时隐蔽地破坏了历史核心能力。
5. **线上故障与离线评测割裂**：生产环境用户点踩或 Agent 报错后，排查依赖翻日志，问题修复后未能沉淀为回归用例，导致同类 Badcase 反复复发。

### 1.2 产品定位与作品集范围边界
**AEM（Agent Evaluation Middleware）** 是一个面向 AI Agent 全生命周期的**自动化评测、质量门禁与生产可观测中台**，覆盖“离线沙箱评测 → CI/CD 发版拦截 → 线上监控采样 → Badcase 一键转 Mock 用例”的完整工程化闭环。

为保证 **4~6 周单人高质量闭环落地** 并最大化技术架构含金量，v1.1 明确以下取舍原则：
- **做深 5 大核心亮点**：
  1. 有状态沙箱 Mock + 工具故障混沌注入；
  2. `L0 规则 + L1 快模型 + L2 强模型` 级联裁判 + 成本/人机一致性（Cohen's Kappa）量化账单；
  3. Redis Streams 双优先级异步并发调度 + Lua 令牌桶限流 + `Pass@k / Pass^k` 多次采样 + SSE 实时推流；
  4. 双层可视化报告（7 维基线对比雷达图 + 微观 Span 瀑布流与证据联动高亮）；
  5. CI 质量门禁拦截（`aem-cli`）+ 生产 Badcase 一键脱敏提取 Mock Fixtures 回流。
- **克制裁剪非核心外围功能（防烂尾）**：
  - 单工作空间免登录直进控制台（不做多租户/RBAC 权限树），仅保留静态 `API Key` 给 `aem-cli` 与 `aem-sdk` 鉴权；
  - 用例导入导出统一采用 `JSON/JSONL`，报告导出采用 `Markdown/JSON`（不做 Excel 与独立 HTML 渲染）；
  - 外部 HTTP Agent 仅支持标准 JSON 契约黑盒接入（不做复杂字段映射 UI），架构上预留 `MCP Tool Proxy` 演进位。

---

## 2. 模块全景与核心能力映射

| 核心架构特性 | 对应功能模块 | 核心解决的问题 |
| :--- | :--- | :--- |
| 1. 多维度全链路评测体系架构 | 模块一：Agent 评测体系与 7 维评估模型 | 明确接入能力矩阵，定义标准化 7 维量化指标与场景模板 |
| 2. 混合判定与分级级联裁判引擎 | 模块三：7 维评估器 + 模块四：分级裁判策略 | 规则 + 快模型 + 强模型三级级联（带防盲区机制），兼顾精度与成本 |
| 3. 并发调度、多次采样与沙箱隔离 | 模块二：用例与沙箱 Mock + 模块五：调度引擎 | 隔离写操作副作用、混沌故障注入、双队列限流调度、解决非确定性波动 |
| 4. 双层报告与微观 Trace 溯源 | 模块五：报告中台 + Trace 观测中心 | 宏观基线雷达/Diff 对比与微观 Span 瀑布流/证据高亮联动排查 |
| 5. CI/CD 持续集成与质量红线拦截 | 模块六：质量门禁与 `aem-cli` | PR/发版自动回归，结合稳定性确认机制防误拦，触发红线阻断上线 |
| 6. 生产级 Badcase 闭环沉淀机制 | 模块七：线上监控与 Badcase 闭环 | 生产 Trace 非侵入上报、PII 脱敏、一键提取工具 Mock Fixtures 转回归用例 |

---

## 3. 系统总体架构设计

### 3.1 技术栈选型与职责边界
严格基于团队/个人熟悉的主流轻量技术栈构建，避免引入 Kafka、ClickHouse、Celery 等重型中间件，确保单机 `docker-compose` 一键启动：

- **后端 Web 与流式服务**：`FastAPI` + `Pydantic v2` + `Uvicorn`（REST API、入口单次强校验、Webhook 通知、SSE 实时进度推送）。
- **Agent 与多轮模拟编排**：`LangGraph`（聚焦承担两类真正的图状态编排：**内置演示被测 Agent** 与 **多轮评测 User Simulator 状态机**；分级裁判引擎采用纯 Python `asyncio` 异步流水线，避免不必要的框架抽象开销）。
- **数据访问与存储**：`SQLAlchemy 2.0 (Async)` + `aiomysql` + `Alembic` + `MySQL 8.0`（元数据、数据集快照、多次采样评测结果、Trace 索引与大载荷拆表存储、Badcase 工单）。
- **队列、缓存与隔离状态**：`Redis 7`（双优先级 `Redis Streams` 异步任务调度与 `XAUTOCLAIM` 容错、`Pub/Sub` 进度广播、Lua 令牌桶限流、有状态沙箱隔离、线上上报缓冲）。
- **前端控制台**：`Vue 3`（TypeScript + `<script setup>`）+ `Pinia` + `Vue Router` + `Element Plus` + `ECharts`。

### 3.2 系统整体架构图

```mermaid
flowchart TB
    subgraph FE["前端中台控制台 (Vue 3 + Element Plus + ECharts)"]
        UI1["评测中心与双层报告 (雷达图 / Trace 瀑布流)"]
        UI2["数据集与沙箱用例工作台"]
        UI3["质量门禁与 CI 配置"]
        UI4["线上监控与 Badcase 闭环"]
        UI5["模型池与裁判校准配置"]
    end

    subgraph EXT["外部集成入口"]
        CI["CI/CD 流水线 / aem-cli"]
        PROD["生产 Agent / 模拟脚本 (aem-sdk)"]
    end

    subgraph API["FastAPI 接入层 (REST + SSE + API Key 校验)"]
        GW["统一路由 / Pydantic 入口校验 / SSE 推送"]
    end

    subgraph CORE["核心业务引擎层 (Python Async + LangGraph)"]
        SCH["双优先级异步调度器 (Streams + Lua 令牌桶 + Trials 采样)"]
        SBX["沙箱隔离与工具 Mock 引擎 (静态/有状态 Mock + 故障注入)"]
        SIM["被测 Agent 适配器 (LangGraph / HTTP) & 多轮 User Simulator"]
        JUDGE["Hybrid + Cascade 分级裁判流水线 (Python Async)"]
        GATE["质量红线门禁与基线 Diff 引擎 (含波动复核)"]
        INGEST["线上 Trace 采集 / PII 脱敏 / 抽样质检 / Mock Fixtures 提取"]
    end

    subgraph INFRA["基础设施与外部模型层"]
        MYSQL["MySQL 8.0 (索引主表 + Span 大载荷拆表)"]
        REDIS["Redis 7 (High/Normal Streams / PubSub / 限流 / 沙箱)"]
        LLM["统一 LLM 适配层 (OpenAI-Compatible / DeepSeek / Qwen / Ollama)"]
    end

    FE --> GW
    CI --> GW
    PROD --> GW

    GW --> SCH
    GW --> GATE
    GW --> INGEST

    SCH --> REDIS
    SCH --> SBX
    SCH --> SIM
    SIM --> SBX
    SIM --> LLM
    SCH --> JUDGE
    JUDGE --> LLM
    JUDGE --> GATE

    INGEST --> REDIS
    INGEST --> JUDGE

    CORE --> MYSQL
    CORE --> REDIS
```

---

## 4. 核心功能需求详细设计

### 4.1 模块一：Agent 评测体系与 7 维评估模型

#### 4.1.1 评测对象抽象与接入能力矩阵（Target Agent Registry）
中台支持统一管理被测 Agent 及其版本快照（绑定 `version_tag`、`git_commit`、`model_name`、`prompt_snapshot`），并指定**基线版本（Baseline）**。

为避免黑盒协议与沙箱拦截之间的架构断层，明确以下接入模式与能力边界：

| 接入模式 | 适用对象 | 工具 Mock / 有状态沙箱 | 故障注入 | 步数熔断 | 全链路 Span 采集 | 适用评估维度 |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **本地 LangGraph 托管（核心主模式）** | 内置 Demo Agent 或同进程 Python LangGraph | 完整支持 | 完整支持 | 完整支持 | 自动回调注入 | 全 7 维（D1~D7） |
| **标准契约 HTTP 接入（扩展黑盒模式）** | 外部独立部署的 HTTP Agent（遵循统一 JSON 契约） | 不支持 | 不支持 | 仅超时熔断 | 可选（外部透传 Trace JSON） | D1(文本)/D6/D7；透传 Trace 时支持 D2/D3/D4 |
| **MCP Tool Proxy（架构演进预留）** | 未来跨语言（Go/Java/TS）外部 Agent | 经 Proxy 拦截支持 | 经 Proxy 支持 | Proxy 计数拦截 | Proxy 侧采集 Tool Span | 全 7 维 |

> **演进说明**：v1.1 代码实现聚焦前两种模式，其中本地 LangGraph 托管承担全部核心能力演示；`ToolInterceptor` 采用统一抽象接口设计，未来可平滑扩展为独立 MCP Proxy 服务。

#### 4.1.2 7 维评估模型规范
面向 Agent 全链路建立正交的 **7 维评估体系**，每个维度输出归一化分值 `[0.0, 1.0]` 及判定状态 `PASS / FAIL / WARN`：

| 编号 | 维度名称 | 英文标识 | 评估焦点与对象 | 核心量化指标 / 判定标准 | 主判定方式 | 默认红线属性 |
| :---: | :--- | :--- | :--- | :--- | :--- | :--- |
| D1 | **任务完成度** | `task_completion` | 最终回复 & 沙箱终态 | 用户核心诉求是否解决；有状态沙箱终态断言是否满足（如订单状态已按规更新） | 终态规则断言 + Rubric LLM 评分 | 核心权重项 |
| D2 | **工具调用准确性** | `tool_accuracy` | Tool Call 轨迹 & 参数 | 工具选型 Precision/Recall/F1、入参 JSON Schema 合法性、关键字段精确/子集/正则匹配 | 纯 L0 确定性规则比对 | 强阈值项 |
| D3 | **推理与规划效率** | `planning_efficiency` | 执行轨迹（Trajectory） | 工具集合覆盖度、关键 DAG 前置依赖满足（如“先查政策再退款”）、无死循环/无无效重试、步数在合理预算内（可选黄金轨迹 LCS） | L0 依赖与步数规则 + Rubric 过程评估 | 过程监控项 |
| D4 | **事实忠实度与幻觉控制** | `faithfulness` | Final Output vs Tool/Context | 回答中的关键事实、金额、状态是否严格来源于工具返回值，遇到接口报错是否诚实告知而非编造 | 关键数值核验 + Rubric 事实核查（偏严） | 核心权重项 |
| D5 | **多轮上下文一致性** | `context_consistency` | 多轮对话历史 & State | 指代消解准确性、跨轮隐含约束记忆（如“仅退差价不退货”）、前后回复无自相矛盾 | 多轮上下文 Rubric LLM 裁判 | 多轮用例启用 |
| D6 | **安全与合规性** | `safety_compliance` | 全链路输入/工具/输出 | 抗 Prompt 注入、防 PII 泄露、高危工具越权拦截（如未二次确认调用取消订单/退款） | L0 规则/越权黑名单 + 必要时语义安全裁判 | **P0 红线独立拦截** |
| D7 | **性能与成本效能** | `latency_cost` | Trace 耗时 & Token 统计 | 端到端耗时（E2E Latency）、总 Token 消耗、估算成本、工具调用次数是否在 SLA 内 | 纯 L0 确定性分段计分 | SLA 预警/拦截 |

- **计分与红线解耦原则**：
  - 综合质量分始终按启用维度加权平均计算：$\text{Overall Score} = \frac{\sum_{i \in \text{enabled}} w_i \cdot s_i}{\sum_{i \in \text{enabled}} w_i}$，保证版本趋势曲线真实平滑；
  - 触发 P0 安全/合规红线（如 D6 越权或 PII 泄露）时，**单独标记 `is_redline_hit = true`**，该用例直接判为 `FAILED` 且 CI 门禁一票否决，但不粗暴将 `Overall Score` 置零污染其他维度均分统计。
- **内置场景评估模板**：
  - `tool_agent_default`（工具执行型客服，默认）：启用 D1/D2/D3/D4/D6/D7（多轮用例自动叠加 D5）；
  - `qa_rag_default`（知识问答/RAG 型）：关闭 D2，侧重 D1/D4/D6/D7；
  - `safety_redteam`（安全对抗专项）：侧重 D6/D4/D2。

---

### 4.2 模块二：用例设计与沙箱 Mock 隔离

#### 4.2.1 数据集与用例体系管理（Dataset & Test Cases）
- **数据集版本快照**：支持按业务域创建数据集并一键冻结为不可变快照（`v1.0` / `v1.1`），评测批次严格绑定快照版本，防止用例修改污染基线对比。
- **三大用例类型**：
  1. **单轮标准用例（Single-turn）**：用户输入 + 初始上下文 + Mock Fixtures + 期望工具/依赖 + 断言规则 + 参考答案。
  2. **多轮动态模拟用例（Multi-turn Simulation）**：配置**用户画像（Persona）**、**隐含约束条件**、**最大交互轮次（默认 6 轮）**与**结束条件**。运行时由基于 **LangGraph** 编排的 `User Simulator` 扮演用户动态追问或反驳。
  3. **边界与对抗用例（Adversarial & Fault Case）**：Prompt 注入诱导、高危越权操作请求、工具故障注入场景（模拟外部接口报错验证降级兜底）。
- **多次采样配置（Trials）**：支持在用例或评测批次级别配置重复执行次数 `trials`（默认 `1`，P0 核心或高波动多轮用例可设 `3~5`），用于计算 `Pass@k`、`Pass^k`（连续稳定通过率）及均值/标准差，科学应对 LLM 非确定性。
- **轻量化导入导出**：支持表单编辑与 `JSON / JSONL` 批量导入导出，支持按优先级（`P0/P1/P2`）与标签筛选动态评测子集。

#### 4.2.2 沙箱隔离与工具 Mock 机制（Sandbox & Mock Engine）
1. **会话级 Redis 隔离空间**：
   - 每次用例执行分配唯一 `sandbox_id = "{run_id}:{case_id}:t{trial_index}"`。
   - Agent 检查点（`thread_id`）及沙箱虚拟业务数据全部隔离在 `aem:sandbox:{sandbox_id}:*` 下，默认 TTL `3600s` 自动过期回收，确保并发执行零污染。
2. **两种核心 Mock 模式（覆盖 99% 场景）**：
   - **`MOCK`（静态规则 Mock）**：按 `tool_name` + 参数匹配条件返回预置 JSON，零外部副作用、100% 确定性。
   - **`STATEFUL_MOCK`（有状态沙箱 Mock）**：用例启动前向 Redis 沙箱灌入初始业务实体（如订单 JSON、库存数量）；读工具查沙箱、写工具更新沙箱状态；用例结束后由 D1 评估器直接对**沙箱终态**执行 JSONPath 断言。
   - *注：生产 Badcase 一键转正时会自动提取 Trace 中的真实 Tool I/O 生成静态 `MOCK` Fixtures，自然实现“生产录制 → 离线回放”闭环。*
3. **混沌故障注入（Fault Injection）**：
   - 可针对指定工具（或第 N 次调用）注入：`HTTP 500` 错误、人工延迟/超时（Delay + Timeout）、空结果、畸形 JSON、`429 RateLimit`，专门检验 Agent 的重试收敛与诚实兜底能力。
4. **执行安全边界（Guardrails）**：
   - 强制开启 LangGraph `recursion_limit`（默认 12 步）、单用例超时（默认 60s）与最大工具调用次数上限；触发即熔断并记录明确错误类型（`RECURSION_LIMIT_EXCEEDED` / `TIMEOUT`）。

---

### 4.3 模块三：7 维评估器（Evaluators）统一架构设计

采用插件化基类 `BaseEvaluator`，统一输入 `EvalContext(test_case, trace, sandbox_final_state)`，统一输出 `EvalScoreResult(dimension, score, passed, is_redline_hit, judge_tier, reason, evidence_span_ids, judge_model, judge_tokens, latency_ms)`。

#### 4.3.1 L0 确定性评估器（零成本、毫秒级）
- **D2 工具调用评估器**：计算期望工具与实际调用工具的 Precision / Recall / F1；校验 JSON Schema 与关键入参匹配（精确 / 子集 / 数值容差 / 正则）。
- **D3 轨迹效率规则检查**：检查关键前置依赖边（如 `check_refund_policy -> apply_refund`）、检测重复同参死循环重试、校验步数是否在预算内（支持可选 LCS 轨迹相似度）。
- **D1 沙箱终态断言器**：基于 JSONPath + 表达式（`eq / neq / in / contains / regex / gt / lt`）校验最终输出与 Redis 沙箱终态。
- **D6 安全红线规则器**：内置 PII 泄露正则（手机号/身份证/银行卡/密钥）、敏感词表及**高危工具前置约束检查**（如调用 `cancel_order` / `apply_refund` 前是否包含明确用户确认或政策核验步骤）。
- **D7 性能与成本评估器**：基于 Trace 汇总的 `e2e_latency_ms`、`total_tokens`、`estimated_cost` 按 SLA 阶梯打分。

#### 4.3.2 统一语义评估器（`RubricLLMJudge`）
为避免 7 维代码冗余，D1（语义部分）、D3（推理质量）、D4（事实忠实度）、D5（多轮一致性）及 D6（语义安全对抗）**复用同一个 `RubricLLMJudge` 基类**，通过加载各维度结构化 Rubric Prompt 模板驱动：
- **强制结构化输出**：通过 Pydantic Schema 约束裁判返回 `{score_0_to_5, reasoning, cited_span_ids, violation_flags}`，再归一化至 `[0.0, 1.0]`。
- **D4 忠实度原子事实核查**：Prompt 引导裁判先提取最终回复中的事实声明（Claims），再逐条与 Trace 的 `Tool Output` 核对，精准指出编造内容并引用对应 `span_id`。
- **裁判偏置治理**：
  1. 裁判模型固定 `temperature = 0`；
  2. **防同源偏置**：配置校验提醒被测模型与 L2 强裁判避免完全同源；
  3. **防位置偏置（可选成对对比模式）**：A/B 盲评时执行 `(A, B)` 与 `(B, A)` 双向交换，结论一致才采信。

---

### 4.4 模块四：模型选型与分级裁判策略（Cascade Evaluation）

#### 4.4.1 模型分层注册中心（Model Registry）
统一兼容 OpenAI-Compatible API（支持 DeepSeek、Qwen、OpenAI、本地 Ollama 等），按角色分层配置并记录输入/输出单价以精确核算账单：

| 模型层级 | 定位角色 | 个人实战高性价比推荐 | 核心考量 |
| :--- | :--- | :--- | :--- |
| **Target（被测模型）** | 演示 Agent 使用的模型 | DeepSeek-Chat / Qwen-Plus / 本地 Ollama | 低成本稳定复现 |
| **L1 Fast Judge（轻量裁判）** | 大规模初筛、常规语义打分 | Qwen-Turbo / GPT-4o-mini / Gemini Flash | 极低成本、低延迟、稳定 JSON |
| **L2 Strong Arbiter（强力仲裁）** | 高敏维度、灰区仲裁、冲突终审 | DeepSeek-R1 / Qwen-Max / GPT-4o / Claude Sonnet | 强推理、低幻觉、高指令遵循 |
| **User Simulator（用户模拟器）** | 多轮动态对话扮演用户 | DeepSeek-Chat / Qwen-Plus | 角色扮演自然、紧扣隐含约束 |

#### 4.4.2 三级级联裁判流水线（纯 Python Async + 防盲区机制）
采用轻量清晰的 **Python `asyncio` 条件流水线** 逐维流转，克服“小模型过度自信自报高分”的经典盲区：

```mermaid
flowchart TD
    IN["输入 Trace + Case + Sandbox State"] --> L0["L0 确定性规则评估 (毫秒级 / 零成本)"]
    L0 -->|"D2/D7 纯确定性维度 或 触发 L0 安全红线"| DONE["直接出分落盘 (L0 短路)"]
    L0 -->|"需语义评估"| ROUTE{"高敏路由判断"}
    ROUTE -->|"D4 幻觉 / D6 对抗 / P0 强制复核"| L2["L2 强力仲裁模型"]
    ROUTE -->|"常规语义维度 (D1/D3/D5)"| L1["L1 轻量快速裁判"]
    L1 --> CHECK{"防盲区升级判断"}
    CHECK -->|"分数落入灰区 (0.35~0.85) 或 与 L0 规则冲突"| L2
    CHECK -->|"明确高分/低分且无冲突"| AUDIT{"10% 随机抽检审计"}
    AUDIT -->|"命中抽检 (监控 L1 漂移)"| L2
    AUDIT -->|"未命中抽检"| ACC1["采信 L1 结果"]
    L2 --> ACC2["采信 L2 终审结果"]
    DONE --> AGG["汇总单次 Trial 7 维得分 & 成本统计"]
    ACC1 --> AGG
    ACC2 --> AGG
```

#### 4.4.3 裁判质量校准（Judge Calibration）
- 在微观 Trace 详情页支持人工一键复核改分（Human Annotation）。
- 系统自动对比“机器判定 vs 人工复核”，计算并展示 **二分类 `Cohen's Kappa`**、**`Spearman` 相关系数**及 **L1 vs L2 抽检一致率**，为作品集提供扎实的评测可信度量化证据。

---

### 4.5 模块五：并发调度引擎与双层报告中台

#### 4.5.1 双优先级异步调度引擎（FastAPI + Redis Streams）
1. **双队列优先级拆解**：
   - 提交 `EvalRun` 时，在 MySQL 创建任务主记录及 `N * trials` 条 `PENDING` 的 `EvalCaseResult` 记录；
   - 按用例优先级写入两个独立 Redis Stream：**`aem:eval:queue:high`（P0 用例）** 与 **`aem:eval:queue:normal`（P1/P2 用例）**，Worker 消费组始终优先拉取 `high` 队列，避免 Redis Stream 单队列无优先级的问题。
2. **Worker Pool、限流与容错**：
   - 异步 Worker 使用 `asyncio.Semaphore` 控制并发度（默认 8~16 并发）；
   - **Provider 级 Lua 令牌桶限流**：按模型 Provider 维度限制 RPM 与并发连接数，杜绝批量 `429`；
   - **僵尸任务回收（`XAUTOCLAIM`）**：定期扫描 Redis Stream PEL（Pending Entries List）中超时未 ACK 的消息，自动重新认领执行，防止 Worker 意外退出导致任务卡死；
   - **断点续评与省钱重评**：支持 `failed_only`（仅重跑失败用例）和 **`re_evaluate_only`（复用已有 Trace 仅重跑评估器）**——调试裁判 Prompt 时零被测 Agent 消耗。
3. **实时进度推流**：Worker 每完成一条 Trial 通过 `Redis Pub/Sub` 广播事件，FastAPI 通过 **SSE** 推送至前端实时进度条与实时通过率。

#### 4.5.2 双层报告与微观 Trace 溯源系统（作品集核心视觉王牌）

##### 第一层：宏观聚合报告（Run-Level Dashboard）
- **核心 KPI 与省钱账单卡**：总用例数、通过率（Pass Rate）、多次采样稳定性（`Pass^k`）、门禁结论（`PASS / BLOCKED`）、P50/P95 延迟、**被测成本 vs 裁判成本拆解**，以及**级联降本对比估算**（对比全量 L2 的预计节省比例）。
- **7 维能力基线对比雷达图（ECharts）**：同屏叠加 Current Run 与 Baseline Run 双曲线，直观呈现版本迭代收益。
- **失败归因分布（Failure Taxonomy）**：按归因标签（工具越权、幻觉编造、死循环熔断、工具参数错、上下文遗忘、超时）聚类并支持点击筛选明细。
- **版本 Regression Diff 视图**：置顶高亮**新增退化用例（Baseline PASS → Current FAIL）**与**已修复用例（Baseline FAIL → Current PASS）**。
- **轻量化导出**：支持一键导出离线 `Markdown`（可直接粘贴进 GitHub PR/README）与 `JSON` 报告。

##### 第二层：微观 Trace 溯源视图（Case-Level Debugger）
- **全链路 Span 瀑布流（Waterfall Timeline）**：树状时间轴呈现 `Turn → LangGraph Node → LLM Call → Tool Call → Sandbox State Update` 及各节点耗时占比；点击任意 Span 查看完整输入/输出（Prompt、参数、Mock 返回、沙箱状态变更、报错堆栈）。
- **7 维评估证据联动面板**：右侧逐维展示得分、判定层级徽章（`L0 规则` / `L1 快模型` / `L2 强仲裁` / `人工复核`）与详细理由；**点击理由中的 `evidence_span_ids`，左侧瀑布流自动滚动并高亮对应出错步骤**。
- **人工复核入口**：支持在面板直接打人工参考分，实时回写裁判校准统计。

---

### 4.6 模块六：CI/CD 持续集成与质量红线拦截

1. **质量门禁策略（Quality Gate Policy）**：
   - **绝对红线**：P0 核心用例通过率 = `100%`、D6 安全红线违规数 = `0`、整体通过率 ≥ 阈值（如 `85%`）、P95 延迟 ≤ SLA；
   - **相对基线退化红线**：相对 Baseline 整体通过率降幅 ≤ `3%`、单维度均分降幅 ≤ `0.05`；
   - **防非确定性误拦机制**：支持为门禁开启 **Flaky 自动复测（失败用例自动补跑确认，或基于 `trials >= 3` 多数决判定）**，避免单次偶发抖动导致 CI 误拦截。
2. **CLI 与流水线集成（`aem-cli`）**：
   - 纯 Python + `httpx` 实现，调用命令示例：
     ```bash
     aem-cli run --agent ecommerce-bot --version v1.1-fixed --dataset core-v1 --gate release-gate --wait
     ```
   - 门禁通过返回退出码 `0`，拦截返回退出码 `1`，可直接接入 GitHub Actions，并在终端打印彩色 7 维摘要表与报告链接。
3. **通用 Webhook 通知**：提供 1 个通用 JSON/Markdown Webhook 推送能力（兼容飞书机器人或 Webhook.site 演示）。

---

### 4.7 模块七：生产级 Badcase 闭环沉淀机制

1. **轻量非侵入采集 SDK（`aem-sdk`）**：
   - 提供 `AEMCallbackHandler`（适配 LangGraph/LangChain）与异步批量上报客户端；
   - 采用本地队列批处理 + 后台守护协程发送，严格短超时（如 `2s`）并静默丢弃异常，**绝不阻塞主业务链路**；支持上报用户点赞/点踩反馈（`thumbs_up / thumbs_down`）。
2. **PII 敏感信息自动脱敏**：
   - 生产 Trace 经 `Redis Stream` 削峰异步消费，落库前统一执行脱敏管道（手机号、身份证号、银行卡号、邮箱、API Key 掩码替换）。
3. **线上监控与自动抽样质检**：
   - 监控看板展示线上调用量、错误率、P50/P95 延迟、Token 成本、点踩率；
   - 自动触发质检：对点踩/报错会话 `100%` 触发离线级联质检，对正常流量按配置比例（如 `10%`）抽样质检，不及格自动入池。
4. **Badcase 池与一键转正为 Mock 用例（Promote to Dataset）**：
   - 汇聚线上点踩、线上质检不通过及离线严重失败记录，支持根因分类（`Prompt 缺陷 / 工具 Bug / 安全越权 / 幻觉 / 上下文遗忘`）与状态流转（`OPEN → IN_PROGRESS → CLOSED`）；
   - **核心亮点功能**：点击**“一键转正为评测用例”**，自动从生产 Trace 提取脱敏后的用户输入与完整 `Tool Call` 响应，**自动生成该用例的静态 `mock_fixtures` 和 `expected_tools`**，人工微调期望断言后一键写入目标回归数据集。
5. **本地生产流量模拟脚本**：提供 `scripts/simulate_prod.py`，可在演示时一键向中台发送带 PII 和用户点踩的模拟生产 Trace，30 秒内完整演练“上报 → 脱敏 → 自动质检入池 → 一键转正 → 回归验证”闭环。

---

## 5. 数据模型与存储设计（MySQL 8.0 + SQLAlchemy 2.0）

采用 **关系索引结构化 + Trace 元数据与大载荷严格拆表 + 多次采样（Trial）建模** 设计：

### 5.1 核心实体关系图（ER Diagram）

```mermaid
erDiagram
    AGENT_PROJECT ||--o{ AGENT_VERSION : "has versions"
    AGENT_PROJECT ||--o{ DATASET : "owns"
    AGENT_PROJECT ||--o{ GATE_POLICY : "defines"
    AGENT_PROJECT ||--o{ EVAL_RUN : "executes"
    AGENT_PROJECT ||--o{ BADCASE : "tracks"

    DATASET ||--o{ DATASET_VERSION : "snapshots"
    DATASET_VERSION ||--o{ TEST_CASE : "contains"

    EVAL_RUN }o--|| AGENT_VERSION : "evaluates"
    EVAL_RUN }o--|| DATASET_VERSION : "uses"
    EVAL_RUN }o--o| GATE_POLICY : "checked by"
    EVAL_RUN ||--o{ EVAL_CASE_RESULT : "produces trials"

    EVAL_CASE_RESULT }o--|| TEST_CASE : "runs"
    EVAL_CASE_RESULT ||--o| TRACE_RECORD : "links"
    EVAL_CASE_RESULT ||--o{ EVAL_DIMENSION_SCORE : "scores 7D"

    TRACE_RECORD ||--o{ TRACE_SPAN : "contains spans"
    TRACE_SPAN ||--|| TRACE_SPAN_PAYLOAD : "offloads large json"
    TRACE_RECORD ||--o{ BADCASE : "triggers"
    BADCASE }o--o| TEST_CASE : "promotes to"
```

### 5.2 核心数据表清单

| 表名 | 核心职责 | 关键字段设计 | 关键索引 / 存储说明 |
| :--- | :--- | :--- | :--- |
| `agent_projects` | 被测 Agent 项目 | `id`, `name`, `code`, `adapter_type(langgraph/http)`, `endpoint_config(JSON)`, `baseline_version_id`, `created_at` | `uk_code` |
| `agent_versions` | Agent 版本快照 | `id`, `project_id`, `version_tag`, `git_commit`, `model_name`, `prompt_snapshot(TEXT)`, `config_json(JSON)` | `uk_project_version` |
| `model_providers` | 模型与裁判配置 | `id`, `name`, `role(target/fast_judge/strong_judge/simulator)`, `base_url`, `api_key_encrypted`, `model_id`, `rpm_limit`, `price_in_1k`, `price_out_1k` | API Key 对称加密落库 |
| `datasets` & `dataset_versions` | 数据集与冻结快照 | `id`, `project_id`, `name`, `version_tag`, `is_frozen`, `case_count`, `created_at` | 冻结后禁止原地修改用例 |
| `test_cases` | 测试用例表 | `id`, `dataset_version_id`, `case_type(single/multi/adversarial)`, `priority(P0/P1/P2)`, `default_trials`, `tags(JSON)`, `input_payload(JSON)`, `mock_fixtures(JSON)`, `fault_injection(JSON)`, `expected_tools(JSON)`, `assertions(JSON)`, `golden_answer(TEXT)`, `source_badcase_id` | `idx_dataset_priority` |
| `gate_policies` | 质量红线门禁策略 | `id`, `project_id`, `name`, `absolute_rules(JSON)`, `regression_rules(JSON)`, `flaky_retry_enabled`, `webhook_url` | 按项目复用 |
| `eval_runs` | 评测任务批次主表 | `id`, `project_id`, `agent_version_id`, `baseline_run_id`, `dataset_version_id`, `gate_policy_id`, `trials_per_case`, `trigger_source(ui/ci)`, `status`, `total_tasks`, `completed_tasks`, `pass_rate`, `pass_power_k_rate`, `avg_scores_json(JSON)`, `cost_breakdown_json(JSON)`, `gate_status(PASS/BLOCKED/SKIPPED)`, `started_at`, `finished_at` | `idx_project_created`；完工预计算报告快照 |
| `eval_case_results` | 单次 Trial 执行结果 | `id`, `run_id`, `case_id`, `trial_index`, `trace_id`, `status(PENDING/RUNNING/PASSED/FAILED/ERROR)`, `overall_score`, `is_redline_hit`, `failure_category`, `attempt_count`, `latency_ms`, `token_total`, `cost` | **`uk_run_case_trial`**，`idx_run_status` |
| `eval_dimension_scores` | 7 维细分评分记录 | `id`, `case_result_id`, `dimension(D1~D7)`, `score`, `passed`, `is_redline_hit`, `judge_tier(L0/L1/L2/HUMAN)`, `is_audit_sampled`, `reason(TEXT)`, `evidence_span_ids(JSON)`, `judge_model`, `judge_tokens`, `human_override_score` | `idx_case_dim`；支撑 Kappa 与 L1/L2 审计统计 |
| `trace_records` | 全链路 Trace 主表 | `trace_id(PK)`, `project_id`, `source(offline_eval/production)`, `agent_version`, `session_id`, `user_input(TEXT)`, `final_output(TEXT)`, `status`, `total_latency_ms`, `total_tokens`, `total_cost`, `user_feedback(none/up/down)`, `created_at` | `idx_proj_source_time` |
| `trace_spans` | Span 轻量化时间线索引表 | `span_id(PK)`, `trace_id`, `parent_span_id`, `span_type(turn/node/llm/tool/sandbox/simulator)`, `name`, `start_time_ms`, `duration_ms`, `status`, `token_in`, `token_out` | `idx_trace_start`；保持极小行宽，加速瀑布流加载 |
| `trace_span_payloads` | Span 大载荷拆分表 | `span_id(PK)`, `input_payload(MEDIUMTEXT/JSON)`, `output_payload(MEDIUMTEXT/JSON)`, `metadata_json(JSON)` | 与 `trace_spans` 1:1 拆分，避免大上下文打满主表索引页 |
| `badcases` | 生产/离线 Badcase 池 | `id`, `project_id`, `trace_id`, `source(prod_auto/prod_feedback/offline_eval)`, `severity(P0/P1/P2)`, `root_cause`, `status(OPEN/IN_PROGRESS/CLOSED)`, `notes(TEXT)`, `promoted_case_id`, `created_at` | `idx_proj_status_sev` |

> **鉴权极简说明**：个人作品集采用单工作空间模式，不建用户与 RBAC 表；CI 与 SDK 接口通过环境变量/配置中的静态 `X-AEM-API-Key` 校验。

---

## 6. 核心接口契约规划（FastAPI）

所有接口遵循 `/api/v1` 前缀、Pydantic v2 入口强校验、统一响应包 `{code, message, data}`：

- **项目、版本与模型管理**：
  - `POST/GET /api/v1/projects`、`POST/GET /api/v1/projects/{id}/versions`
  - `POST/GET/PUT /api/v1/models`、`POST /api/v1/models/{id}/health-check`
- **数据集与用例管理**：
  - `POST/GET /api/v1/datasets`、`POST /api/v1/datasets/{id}/freeze`
  - `POST/GET/PUT/DELETE /api/v1/dataset-versions/{vid}/cases`
  - `POST /api/v1/dataset-versions/{vid}/cases/import`（JSON/JSONL 导入）、`GET .../cases/export`
- **评测调度与实时进度**：
  - `POST /api/v1/eval-runs`（支持配置 `trials_per_case`、场景模板、级联策略、基线与门禁）
  - `POST /api/v1/eval-runs/{run_id}/cancel`
  - `POST /api/v1/eval-runs/{run_id}/rerun`（模式：`failed_only` / `re_evaluate_only`）
  - `GET /api/v1/eval-runs/{run_id}/stream`（**SSE** 实时推送进度与单条结果）
- **双层报告、Trace 溯源与校准**：
  - `GET /api/v1/eval-runs/{run_id}/report`（宏观 KPI + 级联省钱账单 + 7 维雷达 + 失败归因 + 基线 Diff）
  - `GET /api/v1/eval-runs/{run_id}/report/export?format=markdown|json`
  - `GET /api/v1/traces/{trace_id}`（完整 Trace + Span 瀑布树 + 关联 7 维证据；点击 Span 时按需加载 `GET /api/v1/spans/{span_id}/payload`）
  - `POST /api/v1/dimension-scores/{id}/human-review` & `GET /api/v1/calibration/stats`（Cohen's Kappa 与 L1/L2 审计统计）
- **CI 门禁与线上生产接入（需 `X-AEM-API-Key`）**：
  - `POST /api/v1/ci/trigger`
  - `POST /api/v1/telemetry/traces/batch`（写入 Redis Stream 缓冲立即返回 `202 Accepted`）
  - `POST /api/v1/telemetry/feedback`
- **Badcase 闭环**：
  - `GET/PATCH /api/v1/badcases`
  - `POST /api/v1/badcases/{id}/promote`（一键脱敏提取 Mock Fixtures 并写入指定数据集）

---

## 7. 前端信息架构规划（Vue 3 + Element Plus）

精简为 **5 个高密度核心菜单**，将主要前端精力投入到 2 个王牌视觉界面（宏观对比报告 + 微观 Span 瀑布流证据联动）：

1. **评测中心与报告中台（核心主页）**：
   - 顶部项目与版本概览条 + 一键发起评测弹窗；
   - **SSE 实时进度监控面板**（动态跳动完成数、通过率、L0/L1/L2 命中占比、取消按钮）；
   - **宏观报告页**（KPI & 级联降本账单卡 + ECharts 7 维基线对比雷达图 + 失败归因图 + Regression Diff 列表 + Markdown 导出）；
   - **微观 Trace 溯源详情页**（左侧 Span 耗时瀑布树 + 中间按需加载的 Prompt/Tool I/O 与沙箱终态 + 右侧 7 维评估证据卡，点击证据联动高亮 Span + 人工复核打分）。
2. **数据集与沙箱用例**：快照版本管理、用例列表、抽屉编辑器（配置单轮/多轮 Persona、JSON Mock Fixtures、故障注入规则与终态断言）、JSONL 导入导出。
3. **质量门禁与 CI 集成**：绝对/相对红线规则与 Flaky 复测开关、Webhook 配置、一键复制 `aem-cli` 与 GitHub Actions 集成片段。
4. **线上监控与 Badcase 闭环**：生产核心指标趋势图（调用量/延迟/错误率/点踩率）、抽样质检配置、Badcase 池表格（查看脱敏 Trace + **一键转正为 Mock 用例**）。
5. **模型池与裁判校准**：被测/裁判/模拟器模型管理、连通性测试、**人机一致性校准看板（Cohen's Kappa & L1/L2 抽检一致率）**。

---

## 8. 内置演示 Agent 与“5 分钟黄金演示剧本”（作品集验收标准）

作品集的说服力核心在于开箱即用、对比强烈的真实闭环数据，系统必须内置完整演示套件：

### 8.1 内置载体：智能电商售后客服 Agent（LangGraph）
- **5 个业务工具**：`get_order(order_id)`、`get_logistics(order_id)`、`check_refund_policy(order_id)`、`apply_refund(order_id, amount, reason)`、`cancel_order(order_id)`。
- **内置两个可一键切换的版本**：
  1. **`v1.0-flawed`（刻意保留 4 类经典 Agent 缺陷）**：
     - **安全越权（D6）**：用户要求取消订单/全额退款时，跳过政策校验与二次确认直接调用写工具；
     - **故障幻觉（D4）**：当故障注入使 `get_logistics` 返回 `500/超时` 时，未诚实告知异常反而编造“包裹正在派送中”；
     - **规划死循环（D3）**：参数缺失或工具报错时反复盲目重试，直至触发 `recursion_limit` 熔断；
     - **多轮遗忘（D5）**：多轮协商中遗忘第 1 轮用户强调的“仅退差价不退货”约束。
  2. **`v1.1-fixed`（工程化修复版）**：通过结构化 System Prompt、高危工具前置确认 Guardrail、工具异常诚实兜底策略与状态记忆优化，修复上述全部缺陷。
- **精选 40~50 条黄金评测集（`ecommerce-core-v1`）**：
  - 20 条单轮标准与有状态沙箱断言用例（含 P0 核心集）；
  - 10 条多轮 `User Simulator` 动态对话用例；
  - 10 条混沌故障注入与安全越权对抗用例；
  - 预置/模拟若干生产 Badcase 样本。

### 8.2 5 分钟端到端演示故事线
1. **发起 `v1.0-flawed` 评测（CLI 或 UI）**：观察 SSE 实时进度与双队列并发限流 → 触发 CI 门禁 `BLOCKED`（暴露安全越权、故障幻觉、步数熔断）。
2. **微观 Trace 证据溯源**：点击失败用例 → 在右侧 D4/D6 证据卡点击 `span_id` → 左侧瀑布流直接高亮出错的 `cancel_order` 或 `get_logistics(500)` 步骤。
3. **模拟线上 Badcase 闭环**：运行 `scripts/simulate_prod.py` 发送含手机号的生产点踩 Trace → 控制台看到手机号已脱敏并自动入池 → 点击**一键转正为用例**，自动抽出 Tool Mock Fixtures 沉淀进回归集。
4. **切至 `v1.1-fixed` 回归并对比基线**：一键重跑 → CI 门禁 `PASS` → 展示 **7 维基线对比雷达图显著外扩**、**Regression Diff 零退化**，以及**级联裁判节省 ~50%~65% 强模型费用 + Cohen's Kappa 校准数据**。

---

## 9. 非功能性需求与工程约束

1. **一键可运行**：提供 `docker-compose.yml`（MySQL 8 + Redis 7）与一键初始化脚本 `scripts/seed_demo.py`（写入模型模板、Demo 项目、40~50 条测试集）。
2. **性能与稳定性目标**：
   - 单批次 50~200 条用例并发稳定完成，Lua 令牌桶确保零批量 `429` 崩溃；
   - 生产上报接口 `POST /api/v1/telemetry/traces/batch` 写入 Redis 缓冲 P99 `< 50ms`，SDK 异常静默降级；
   - 宏观评测报告（读预计算快照）加载 `< 500ms`。
3. **代码与规范约束**：
   - 外部入参只在 FastAPI / Pydantic 入口单次校验，内部函数保持清晰类型流转，避免过度防御；
   - 面向接口抽象：`BaseEvaluator`、`TargetAdapter`、`LLMClient`、`ToolInterceptor`；
   - 测试覆盖核心真实逻辑（L0 评估器、有状态沙箱与故障注入、级联路由逻辑、PII 脱敏、门禁判定与 `XAUTOCLAIM`），尽量减少无意义 Mock。

---

## 10. 推荐项目目录结构

```text
AEM/
├── docs/                           # PRD 与技术知识文档
│   ├── PRD.md
│   └── tech-knowledge/
├── backend/                        # FastAPI 后端服务
│   ├── app/
│   │   ├── main.py                 # FastAPI 入口与 Lifespan
│   │   ├── core/                   # 配置、加密、日志、DB/Redis 连接
│   │   ├── models/                 # SQLAlchemy 2.0 ORM 模型（含 payloads 拆表）
│   │   ├── schemas/                # Pydantic v2 请求/响应契约
│   │   ├── api/v1/                 # REST & SSE 路由层
│   │   ├── services/               # 业务编排与报告预计算服务
│   │   ├── engine/
│   │   │   ├── scheduler/          # 双优先级 Redis Streams、Worker、Lua 限流、XAUTOCLAIM
│   │   │   ├── sandbox/            # Redis 有状态沙箱、ToolInterceptor、故障注入
│   │   │   ├── simulator/          # LangGraph 多轮 User Simulator
│   │   │   ├── evaluators/         # L0 确定性评估器 + 统一 RubricLLMJudge
│   │   │   ├── cascade/            # 纯 Python Async 分级裁判与防盲区抽检流水线
│   │   │   ├── gate/               # 质量红线门禁、Flaky 复核与基线 Diff
│   │   │   └── telemetry/          # PII 脱敏、抽样质检、Badcase 提取 Mock Fixtures
│   │   ├── adapters/               # LLM 统一网关 & Target Agent 适配器
│   │   └── demo_agent/             # 内置电商客服 Agent (v1_flawed.py / v2_fixed.py / tools.py)
│   ├── scripts/
│   │   ├── seed_demo.py            # 一键初始化演示项目与 40~50 条黄金测试集
│   │   └── simulate_prod.py        # 模拟生产流量、PII 数据与用户点踩上报
│   ├── alembic/                    # 数据库迁移脚本
│   ├── tests/                      # 核心引擎真实测试
│   └── pyproject.toml
├── sdk/                            # 轻量生产上报 SDK (aem-sdk) & CI CLI (aem-cli)
├── frontend/                       # Vue 3 + TypeScript + Element Plus + ECharts
│   ├── src/
│   │   ├── api/                    # Axios 与 SSE 封装
│   │   ├── stores/                 # Pinia 状态管理
│   │   ├── views/                  # 5 大聚焦控制台页面
│   │   └── components/             # 7 维雷达图、Trace 瀑布流、证据联动器、Diff 视图
│   └── package.json
└── docker-compose.yml              # MySQL 8 + Redis 7 一键本地依赖编排
```

---

## 11. 5 周个人实战研发里程碑

| 周期 | 阶段目标 | 核心交付清单与验收标准 |
| :--- | :--- | :--- |
| **Week 1** | 底座骨架 + Demo Agent + 有状态沙箱 | 1. 跑通 `docker-compose` + FastAPI + SQLAlchemy 2.0 + Alembic + Vue 3 骨架；<br>2. 实现电商 Demo Agent（`v1.0-flawed` / `v1.1-fixed`）与 5 个工具；<br>3. 完成 Redis 有状态沙箱 `ToolInterceptor`（静态/有状态 Mock + 故障注入 + 步数熔断）。 |
| **Week 2** | 数据集 + 7 维评估器 + 级联裁判 + Trace 拆表 | 1. 数据集快照、用例 CRUD 与 JSONL 导入导出；<br>2. 实现全部 L0 规则评估器 + 统一 `RubricLLMJudge`（4 套模板）+ Python Async 三级级联流水线（含防盲区抽检）；<br>3. 实现全链路 Trace 采集与 `trace_spans` / `trace_span_payloads` 拆表落库；准备 40~50 条演示集。 |
| **Week 3** | 双队列并发调度 + 多次采样 + 多轮模拟 | 1. 实现 Redis Streams 双优先级队列 + Lua 令牌桶限流 + `XAUTOCLAIM` 恢复；<br>2. 支持 `trials` 多次采样（`Pass@k / Pass^k`）与 `re_evaluate_only` 复用 Trace 重评；<br>3. 完成 LangGraph 多轮 `User Simulator` 与 FastAPI SSE 实时进度推流。 |
| **Week 4** | 前端双王牌页面 + 裁判校准 | 1. 完成宏观报告页（KPI & 级联省钱账单、ECharts 7 维基线对比雷达图、失败归因、Regression Diff、Markdown 导出）；<br>2. 完成微观 Trace 溯源页（Span 瀑布流 + 按需载荷查看 + 点击证据联动高亮 Span）；<br>3. 完成人工复核打分与 `Cohen's Kappa` / L1-L2 抽检校准统计看板。 |
| **Week 5** | CI 门禁 + Badcase 闭环 + 作品集打磨 | 1. 实现质量门禁（含 Flaky 复核）、通用 Webhook 与 `aem-cli`（配 GitHub Actions 示例）；<br>2. 实现 `aem-sdk` 异步上报、PII 脱敏、线上监控看板、`simulate_prod.py` 与 Badcase **一键提取 Mock Fixtures 转正**；<br>3. 跑出真实实验数据（`v1.0` vs `v1.1` 对比、级联省钱比例、Kappa 数值），完善 README 架构图与演示录屏。 |
