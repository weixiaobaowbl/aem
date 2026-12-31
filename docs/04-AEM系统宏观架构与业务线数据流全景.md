# AEM 系统宏观架构与 5 大业务线数据流全景

本文档从宏观视角梳理 **AEM（Agent 自动化评测与监控中台）** 内部共有几条业务线在协同运转，并把每一条业务线的 **“数据从哪里来 → 经过什么核心方法/组件处理 → 落到哪里去 → 最终服务什么场景”** 一次讲透。

---

## 1. 一句话看懂全局：5 条业务线 + 2 个后台常驻 Worker

从宏观上看，AEM 并不是一堆孤立的增删改查页面，而是由 **5 条互相衔接的业务线** 组成的一个完整质量闭环；后端进程（[main.py](file:///D:/Project/AEM/backend/app/main.py)）内部同时运行着 **1 套 FastAPI HTTP 接口服务** + **2 个异步后台消费引擎（`EvalWorker` 和 `TelemetryWorker`）**，通过 **Redis（队列/限流/推送/沙箱）** 与 **MySQL（持久化存储）** 串联：

```mermaid
flowchart TB
    subgraph L1["业务线 1：资产与配置底座（同步 CRUD）"]
        A1["项目/版本/HTTP配置<br/>模型池(加密)/数据集快照/门禁规则"]
    end

    subgraph L2["业务线 2：离线自动化评测与多轮调度（EvalWorker 异步）"]
        E1["发起评测 / 重跑 / 仅重评"] --> E2["Redis Streams 双优先级队列<br/>high(P0) / normal(P1-P2)"]
        E2 --> E3["EvalWorker 并发消费 + Lua令牌桶限流"]
        E3 --> E4["执行被测 Agent<br/>HTTP外部接口 / 本地LangGraph沙箱 / 多轮模拟器"]
        E4 --> E5["L0规则 -> L1快裁判 -> L2强裁判<br/>7维级联打分 + 聚合报告"]
        E5 --> E6["Redis Pub/Sub -> SSE 实时进度条"]
    end

    subgraph L3["业务线 3：CI/CD 质量门禁与告警"]
        G1["aem-cli / GitHub Actions"] --> G2["自动绑定基线触发评测"]
        G2 --> G3["绝对红线 + 基线退化判定<br/>PASS(0) / BLOCKED(1)"]
        G3 --> G4["阻断发版 / Webhook 告警"]
    end

    subgraph L4["业务线 4：线上监控与 Badcase 飞轮（TelemetryWorker 异步）"]
        T1["业务系统 EAP / SDK<br/>异步推送 Trace 与 差评反馈"] --> T2["Redis Stream<br/>aem:telemetry:ingest"]
        T2 --> T3["TelemetryWorker 消费<br/>PII自动脱敏 + 报错/差评100%巡检 + 正常流量抽检"]
        T3 --> T4["Badcase 异常池"]
        T4 -- "一键转正提取 Mock Fixtures" --> L1
    end

    subgraph L5["业务线 5：微观 Trace 溯源与裁判人机校准"]
        C1["瀑布流按需查大载荷<br/>证据 span_id 高亮定位"] --> C2["人工复核打分<br/>覆盖 human_override_score"]
        C2 --> C3["计算 Kappa / Spearman / MAE<br/>L1-L2一致率 / 同源偏置告警"]
    end

    L1 --> L2
    L1 --> L3
    E5 --> G3
    E5 --> L5
    E5 -- "命中安全红线自动入池" --> T4
    T3 --> L5
```

### 5 条业务线角色速览

| 业务线 | 一句话定位 | 运行模式 | 核心驱动者 |
| :--- | :--- | :--- | :--- |
| **① 资产与配置管理线** | 管“考谁、用谁考、考什么题、定什么红线” | 同步 HTTP CRUD | FastAPI 路由直接读写 MySQL |
| **② 离线自动化评测线** | 主动拿题库考 Agent，7 维打分并生成对比报告 | 异步队列 + SSE 推送 | `EvalWorker`（消费 Redis Streams） |
| **③ CI/CD 质量门禁线** | 发版守门员，决定代码能否上线并发告警 | 同步轮询 + 规则判定 | `evaluate_quality_gate` + `aem_cli.py` |
| **④ 线上监控与 Badcase 飞轮线** | 接收真实生产对话，脱敏、巡检、把线上翻车转成回归题 | 异步队列削峰消费 | `TelemetryWorker`（消费 Redis Stream） |
| **⑤ Trace 溯源与裁判校准线** | 白盒排错定位出错步骤，并用人工打分反过来监督 AI 裁判 | 同步按需查询 + 统计计算 | `traces.py` + `reports.py` |

---

## 2. 逐条拆解：数据从哪里来 → 实现了什么方法 → 到哪里去

---

### 业务线 ①：资产与配置管理线（底座线）

> **职责**：为其他 4 条业务线准备元数据——被测项目、版本快照、大模型密钥池、测试题库与门禁规则。

- **数据从哪里来**：
  1. 用户在前端页面手动录入（`SettingsView`、`DatasetsView`、`GatesView`）；
  2. 外部业务系统（如 `EAP`）首次上报监控数据时自动注册项目；
  3. 批量导入 JSONL 题库文件，或由业务线 ④“Badcase 一键转正”回流生成。
- **实现了什么核心方法**：
  - **项目与版本管理**（`backend/app/api/v1/projects.py`）：
    - `create_project` / `update_project`：维护接入模式（`langgraph` / `http`）与外部评测地址 `endpoint_config`（URL、Headers、超时）。
    - `create_version` / `set_project_baseline`：记录版本快照（`version_tag`、Git Commit、Prompt 快照）并指定项目对比基线。
  - **模型池管理**（`backend/app/api/v1/models.py` + `core/security.py`）：
    - `encrypt_secret` / `mask_secret`：用 Fernet 对称加密存库，对外只返回脱敏掩码（如 `sk-w****0pYg`）。
    - `health-check`：真实向目标模型端点发探测请求，返回可达性与延迟。
  - **数据集与版本冻结**（`backend/app/api/v1/datasets.py`）：
    - `import` / `export`：支持 JSONL 批量导入与导出测试用例。
    - `freeze` / `create_version(clone_from)`：冻结快照防篡改（确保不同版本回归考同一份卷子），需要改题时克隆为新草稿版本。
  - **门禁策略管理**（`backend/app/api/v1/gates.py`）：增改绝对红线与基线退化阈值。
- **数据到哪里去**：
  - 持久化至 MySQL 基础配置表：`agent_projects`、`agent_versions`、`model_providers`、`datasets`、`dataset_versions`、`test_cases`、`gate_policies`。
  - 供业务线 ②、③、④ 运行时读取。

---

### 业务线 ②：离线自动化评测与多轮调度线（核心引擎线）

> **职责**：批量、并发、可中断、可重跑地执行被测 Agent，并通过 L0→L1→L2 三级裁判产出宏观报告与微观轨迹。

- **数据从哪里来**：
  - 用户在「评测中心与报告」点击 **发起新评测**（`POST /api/v1/eval-runs`）、**重跑失败用例 / 复用 Trace 仅重评**（`POST /api/v1/eval-runs/{id}/rerun`），或由业务线 ③ 的 CI 接口触发。
  - 内部关联读取：`test_cases`（题目、期望工具、断言、多轮画像）、`agent_projects`（接入方式与 URL）、`model_providers`（活跃模型池）。

- **实现了什么核心方法（6 步流水线）**：

  ```mermaid
  flowchart LR
      A["1. 创建批次并分流入队<br/>eval_runs.py"] --> B["2. 并发消费+限流<br/>EvalWorker + Lua令牌桶"]
      B --> C["3. 执行被测Agent<br/>单轮HTTP/沙箱 或 多轮模拟器"]
      C --> D["4. 轨迹拆表落库<br/>persist_trace"]
      D --> E["5. 三级级联7维裁判<br/>CascadeEvaluatorPipeline"]
      E --> F["6. 汇总+Flaky复测+SSE推送<br/>finalize_run_if_done"]
  ```

  1. **任务拆分与优先级入队**（`api/v1/eval_runs.py` → `engine/scheduler/engine.py`）：
     - `create_and_enqueue_eval_run` 按 `用例数 × trials_per_case` 生成 `EvalCaseResult` 占位记录；
     - `enqueue_case_tasks` 将 **P0 用例**推入 Redis 高优队列 `aem:eval:queue:high`，P1/P2 推入 `aem:eval:queue:normal`。
  2. **并发调度、防限流与防僵尸**（`engine/scheduler/engine.py` + `rate_limiter.py`）：
     - 后台 `EvalWorker` 始终优先消费 `high` 队列，用 `asyncio.Semaphore(8)` 控制并发；
     - 每 20 个周期用 Redis `XAUTOCLAIM` 捞回超 120 秒未 ACK 的僵尸任务；
     - 调外部大模型前通过 `RedisTokenBucketLimiter`（Redis Lua 脚本令牌桶）按模型 `rpm_limit` 平滑限流；
     - 支持随时取消（检查 Redis 键 `aem:eval:cancel:{run_id}`）以及 **`re_evaluate_only` 模式**（跳过第 3 步，直接从数据库重建 `EvalContext` 复用历史 Trace 重评）。
  3. **执行被测 Agent**（`adapters/target.py` & `engine/simulator/multi_turn.py`）：
     - **单轮 / 对抗用例**：调 `execute_target_single_turn`：
       - `adapter_type == "http"` → 调 `invoke_http_agent_turn` POST 目标系统（如 `EAP` 的 `/api/agents/aem/invoke`），接收 `final_output` 与透传 `spans`；
       - `adapter_type == "langgraph"` → 初始化 Redis 隔离沙箱（`SandboxStateStore`，键前缀 `aem:sandbox:{id}:*`）+ `ToolInterceptor`（支持静态 Mock 与 500/Timeout/429 混沌故障注入）运行内置 LangGraph Agent。
     - **多轮模拟用例**：调 `execute_multi_turn_simulation`，用 LangGraph `StateGraph` 编排 `target_node ↔ simulator_node` 交替对话（HTTP 外部项目与本地 LangGraph 均已支持），由 `simulator` 大模型按人设（Persona）和隐含约束动态追问直至结束或达最大轮次。
  4. **轨迹拆表持久化**（`engine/tracing/collector.py`）：
     - `persist_trace` 将主记录写入 `trace_records`，轻量时间轴写入 `trace_spans`，把大体积入参/出参 JSON 拆表写入 `trace_span_payloads`。
  5. **L0 → L1 → L2 级联 7 维打分**（`engine/cascade/pipeline.py` + `evaluators/deterministic.py` + `llm_judge.py`）：
     - **L0 确定性规则（0 成本）**：
       - `evaluate_d1_rules`：用 JSONPath 校验输出与沙箱终态断言；
       - `ToolAccuracyEvaluator`：计算工具调用 Precision / Recall / F1、参数匹配与禁用工具拦截；
       - `evaluate_d3_rules`：检测死循环、重复调用、前置依赖违规与步数预算；
       - `evaluate_d6_rules`：正则扫描 PII 泄露、提示词泄露、未二次确认执行高危写工具（命中直接标记 `is_redline_hit=True`，与均分解耦一票否决）；
       - `LatencyCostEvaluator`：按耗时、Token、成本打分。
     - **L1 / L2 语义裁判（`RubricLLMJudge`）**：
       - 高敏维度（`faithfulness` 幻觉检查）与 P0 用例直通 L2 强模型；
       - 其余维度先走 L1 便宜快模型，落入灰区（`0.35 < score < 0.85`）或与 L0 规则冲突时自动升级 L2 强仲裁；
       - L1 直接放行的结果按 10% 随机抽检复核（`is_audit_sampled=True`）防模型漂移。
     - **单轮自动裁剪**：非多轮且无显式约束用例自动跳过 D5 `context_consistency`（展示 6 项），多轮用例展示完整 7 项。
  6. **批次汇总、Flaky 复测与实时推送**（`finalize_run_if_done`）：
     - 每完成一条通过 Redis Pub/Sub（频道 `aem:eval:progress:{run_id}`）向前端 SSE 接口 `GET /api/v1/eval-runs/{id}/stream` 实时推送进度条；
     - 若门禁开启 `flaky_retry_enabled` 且 `trials==1`，首次失败的非红线用例自动重跑一次防偶发波动误杀；
     - 全部完成后聚合 `pass_rate`、`pass_at_k_rate`、`pass_power_k_rate`、7 维均分、标准差 `σ`、级联省钱账单（`cost_breakdown_json`），并触发业务线 ③ 的门禁判定；若用例命中安全红线，还会自动往业务线 ④ 的 `badcases` 表记一条 P0 异常。

- **数据到哪里去**：
  - 写入 MySQL：`trace_records`、`trace_spans`、`trace_span_payloads`、`eval_case_results`、`eval_dimension_scores`、`eval_runs`（红线同步写 `badcases`）。
  - 实时流推前端：Redis Pub/Sub → `EvaluationsView` 进度条。
  - 报表组装与导出（`api/v1/reports.py`）：`_assemble_report` 实时计算 P50/P95 延迟、失败归因聚类、对比基线的 Regression Diff（退化/修复列表），支持导出 Markdown / JSON 报告。

---

### 业务线 ③：CI/CD 质量门禁与告警线（发版守门线）

> **职责**：把离线评测自动化接入研发发布流程，不达标直接阻断代码合入/上线。

- **数据从哪里来**：
  - CI 流水线（GitHub Actions / Jenkins / 本地脚本）执行 `sdk/aem_cli.py run ...` 调用 `POST /api/v1/ci/trigger`（携带 `X-AEM-API-Key`）；
  - 或业务线 ② 评测结束时携带的 `gate_policy_id` + 当前批次指标 + 基线批次指标。
- **实现了什么核心方法**：
  - `ci_trigger_eval`（`api/v1/gates.py`）：根据 `project_code / version_tag / dataset_name / gate_name` 解析 ID，**自动关联该项目基线版本的最近一次完成批次作为 `baseline_run_id`**，调用业务线 ② 入队并轮询等待完成。
  - `evaluate_quality_gate`（`engine/gate/evaluator.py`）：
    - 校验 **绝对红线**：P0 通过率 ≥ 阈值、安全红线命中数 ≤ 阈值、整体通过率 ≥ 阈值、P95 耗时 ≤ 阈值；
    - 校验 **基线退化红线**：相比基线的通过率降幅、任一维度均分降幅、单次成本涨幅不超过容忍上限；
    - 输出最终结论：`PASS` / `BLOCKED` / `SKIPPED` + 具体违规项清单 `violations`。
  - `_send_webhook`（`engine/scheduler/engine.py`）：若门禁配了 `webhook_url`，推送告警消息到飞书等通知渠道。
  - `aem_cli.py`：终端彩色打印 7 维报告与报告链接，**`BLOCKED` 返回进程退出码 `1` 阻断 CI，`PASS` 返回 `0` 放行**。
- **数据到哪里去**：
  - 更新 `eval_runs.gate_status`；
  - 推送 Webhook 通知；
  - 退出码 `0/1` 返回给 CI 流水线，结论展示在 `EvaluationsView` 与 `GatesView`。

---

### 业务线 ④：线上监控与 Badcase 数据飞轮线（生产可观测线）

> **职责**：零侵入监控真实生产 Agent 的调用量、延迟、错误与用户反馈，并把线上翻车案例自动变成离线回归题。

- **数据从哪里来**：
  - 外部业务系统（如 `EAP` 里的 `aem_telemetry.py` 后台线程，或其他项目引入 `sdk/aem_sdk.py`）在每次对话、RAG 问答、数据分析结束后，异步批量调用 `POST /api/v1/telemetry/traces/batch`；
  - 用户在业务端给会话打 1~2 星差评或点踩时，异步调用 `POST /api/v1/telemetry/feedback`（均校验 `X-AEM-API-Key`）。
- **实现了什么核心方法**：
  1. **削峰快收**（`api/v1/telemetry.py`）：`ingest_traces_batch` 不直接写 MySQL，而是用 Redis Pipeline 批量 `XADD` 写入 `aem:telemetry:ingest`（上限 10000 条）后立刻返回 `202 Accepted`。
  2. **异步脱敏与自动巡检**（`engine/telemetry/worker.py` + `pipeline.py`）：
     - 后台 `TelemetryWorker` 消费 `aem:telemetry:ingest`（支持 `XAUTOCLAIM` 恢复），读取 Redis 中该项目可动态调整的抽样率 `aem:telemetry:sample_rate:{project_id}`（默认 10%）；
     - `mask_pii_text` / `mask_pii_payload`：对用户输入、模型回复及所有 Span 入参/出参递归正则脱敏（手机号、身份证、银行卡、邮箱、API Key）；
     - 将脱敏后的生产轨迹落库（`source="production"`）；
     - **巡检触发**：`status=="ERROR"` 或 `user_feedback=="down"` **100% 必检**，正常流量按抽样率触发 → 从数据库加载真实 `fast_judge` / `strong_judge` 调用 `CascadeEvaluatorPipeline` 巡检（外层有异常容错，模型报错也不回滚已存 Trace）→ 不通过或命中红线则自动在 `badcases` 生成异常工单。
  3. **监控聚合与反馈入池**（`api/v1/telemetry.py`）：
     - `submit_feedback`：收到 `down` 反馈直接更新 `trace_records.user_feedback` 并确保创建 `badcases` 记录；
     - `get_monitor_overview`：汇总调用量、错误率、点踩率、P50/P95 延迟与按分钟分桶的时间趋势图。
  4. **数据飞轮（一键转正）**（`promote_badcase_to_test_case`）：
     - 用户在监控页点「一键转正用例」→ 读取该 Badcase 对应脱敏 Trace 的所有 `tool` Span → 自动提取工具名、脱敏参数、脱敏返回值生成 `mock_fixtures` 和 `expected_tools` → 写入指定草稿数据集的 `test_cases` 表，并将 Badcase 置为 `CLOSED` 关联 `promoted_case_id`。
- **数据到哪里去**：
  - 写入 MySQL：`trace_records`、`trace_spans`、`trace_span_payloads`、`badcases`；
  - 展示在前端 `MonitorView`（KPI 卡片、趋势图、Badcase 异常池、最近脱敏 Trace）；
  - **转正后直接回流业务线 ① 的 `test_cases` 表**，在下一次业务线 ② 离线评测和业务线 ③ CI 门禁中永久回归，形成数据飞轮。

---

### 业务线 ⑤：微观 Trace 溯源与裁判人机校准线（排错与信任闭环线）

> **职责**：既让研发能秒级定位 Agent 哪一步出错，又让团队能用统计指标验证 AI 裁判是否靠谱。

- **数据从哪里来**：
  - 业务线 ②（离线评测）和业务线 ④（线上监控）写入的所有 Trace / Span / 维度评分；
  - 评审人员在 Trace 抽屉里点击「通过 (1.0) / 部分 (0.5) / 失败 (0.0)」提交的人工复核分数。
- **实现了什么核心方法**：
  - **拆表按需加载**（`api/v1/traces.py`）：
    - `GET /api/v1/traces/{trace_id}` 只查主记录 + 轻量时间轴 `trace_spans` + 7 维评分 `eval_dimension_scores`，打开抽屉极快；
    - 点击瀑布流某一步或点击右侧证据 `span_id` 时，再调用 `GET /api/v1/spans/{span_id}/payload` 按需加载 `trace_span_payloads` 中的大 JSON，并在前端高亮定位。
  - **人工复核与一致性校准**（`api/v1/reports.py`）：
    - `submit_human_review`：写入 `eval_dimension_scores.human_override_score`；
    - `get_calibration_stats`：计算 **Cohen's Kappa**（通过/不通过分类一致性，`< 0.75` 判为不健康）、**Spearman 秩相关系数**（打分排序相关性）、**MAE**（平均绝对误差）、**L1/L2 抽检一致率**，以及 `check_self_preference_risk`（比对活跃 `target` 与 `strong_judge` 的 `model_id`，同源则发出自偏好警告）。
- **数据到哪里去**：
  - 更新 `eval_dimension_scores.human_override_score`；
  - 汇总呈现在前端 `TraceWaterfallDrawer`（三栏溯源抽屉）与 `SettingsView` 顶部的「裁判人机一致性校准看板」。

---

## 3. 核心存储速查：MySQL 与 Redis 各自存什么？

### MySQL 12 张表按业务线归属

| 业务线 | 数据表 | 存什么数据 |
| :--- | :--- | :--- |
| **① 资产配置** | `agent_projects` / `agent_versions` | 被测项目、HTTP 地址配置、版本快照与基线指向 |
| **① 资产配置** | `model_providers` | 大模型池配置（加密 API Key、角色、RPM、单价） |
| **① 资产配置** | `datasets` / `dataset_versions` / `test_cases` | 数据集、冻结/草稿版本快照、测试用例明细 |
| **① / ③ 门禁** | `gate_policies` | 质量门禁绝对红线、退化规则与 Webhook |
| **② / ③ 评测** | `eval_runs` / `eval_case_results` / `eval_dimension_scores` | 评测批次汇总、单用例结果、7 维得分理由与人工复核分 |
| **② / ④ / ⑤ 轨迹** | `trace_records` / `trace_spans` / `trace_span_payloads` | 统一轨迹主表、耗时瀑布流节点、拆表存储的大载荷 JSON |
| **④ 线上飞轮** | `badcases` | 线上差评/自动巡检/离线红线收集的异常工单及转正关联 |

### Redis 6 类键的用途

| Redis 键 / 通道 | 数据结构 | 所属业务线 | 作用 |
| :--- | :---: | :---: | :--- |
| `aem:eval:queue:high` / `normal` | Stream | ② 离线评测 | P0 高优与常规双队列任务调度 + `XAUTOCLAIM` 恢复 |
| `aem:eval:progress:{run_id}` | Pub/Sub | ② 离线评测 | 推送实时评测进度给前端 SSE 接口 |
| `aem:eval:cancel:{run_id}` | String | ② 离线评测 | 标记批次取消状态，Worker 及时中止 |
| `aem:ratelimit:provider:{id}` | Hash + Lua | ② / ④ | Provider 级分布式令牌桶 RPM 限流 |
| `aem:sandbox:{sandbox_id}:*` | Hash | ② 离线评测 | 本地 LangGraph 沙箱隔离状态空间（带 TTL） |
| `aem:telemetry:ingest` / `sample_rate:{pid}` | Stream / String | ④ 线上监控 | 生产流量削峰队列与项目级动态抽样巡检比例 |

---

## 4. 串成一句话：一条数据如何绕 AEM 走完整个生命周期？

1. **生产中出问题（线 ④）**：用户在 `EAP` 提问后打了 1 星差评 → `aem_telemetry.py` 异步推给 AEM → `TelemetryWorker` 脱敏落库并调千问裁判巡检 → 自动进 `badcases` 异常池。
2. **沉淀成考题（线 ④ → 线 ①）**：你在 AEM 点「一键转正用例」→ 自动提取脱敏入参与工具返回写进 `test_cases` 草稿集。
3. **修完代码做回归（线 ② + 线 ⑤）**：你在 `EAP` 修好 Bug、建新版本 `v2.1.0` → 在 AEM 选旧版作基线发起评测 → `EvalWorker` 并发调 `EAP` 接口、L0/L1/L2 级联 7 维打分 → 点开 Trace 瀑布流看证据、做人工复核校准裁判。
4. **门禁验收上线（线 ③）**：`evaluate_quality_gate` 核对红线与基线退化 → 输出 `PASS`（退出码 `0`）放行发版，至此完成一整圈 **“线上发现 → 沉淀题库 → 离线回归 → 门禁放行 → 线上继续监控”** 的工程闭环。
