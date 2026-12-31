# AEM 监控接入改动说明与使用手册（`EAP` 实战版）

本文档记录将 **`EAP`（智途车影电商智能客服与数据分析系统）** 接入 **AEM（Agent 自动化评测与监控中台）** 所做的全部代码与部署改动，并提供完整的上线验证与日常使用指南。

---

## 1. 整体接入架构

两个项目部署在同一台虚拟机的 Docker 环境中，采用 **“业务端异步推（Push）→ AEM 接收脱敏、抽检、沉淀 Badcase”** 的零阻塞架构：

```mermaid
flowchart LR
    U["用户 / 管理员<br/>EAP 前端 :8083"] --> E["eap-backend-agent :8001<br/>售前 / 售后 / 技术支持 / 数据分析"]
    E -- "后台线程批量异步上报<br/>host.docker.internal:8081" --> N["aem-frontend Nginx :8081"]
    N -- "/api/ 反向代理" --> B["aem-backend :8000"]
    B --> R["Redis Stream<br/>aem:telemetry:ingest"]
    R --> W["TelemetryWorker<br/>PII脱敏 + 真实LLM抽检"]
    W --> M["MySQL 8.0<br/>Trace / Span / Badcase"]
    M --> UI["AEM 控制台 :8081<br/>监控趋势 / 瀑布流 / 一键转用例"]
```

核心设计原则：
- **不阻塞业务**：`eap-backend-agent` 通过守护线程 + 内存队列批量推送，主接口零等待。
- **故障隔离**：AEM 停机、重启或网络抖动时，上报器仅打日志告警，绝不导致业务 Agent 报错。
- **免手工配 ID**：首次上报自动按 `AEM_PROJECT_CODE` 在 AEM 查找或创建项目并缓存 `project_id`。

---

## 2. 本次改动清单

### 2.1 `EAP` 侧改动（业务端埋点与 Docker 连通）

| 文件路径 | 改动类型 | 改动内容说明 |
| :--- | :---: | :--- |
| `backend-agent/app/core/aem_telemetry.py` | 新增 | 实现 `AEMTelemetryReporter` 异步遥测上报器：支持批量推送 Trace、自动解析/注册 AEM 项目、构造 4 类链路 Span、按会话记录最新 `trace_id` 并回传用户满意度反馈。 |
| `backend-agent/app/config.py` | 修改 | 新增 `AEM_URL`、`AEM_API_KEY`、`AEM_PROJECT_ID`、`AEM_PROJECT_CODE`、`AEM_AGENT_VERSION` 5 个配置项及 `aem_project_id_int` 安全解析属性。 |
| `backend-agent/app/main.py` | 修改 | 在 FastAPI `lifespan` 关闭阶段调用 `aem_reporter.close()`，确保容器重启前刷出内存队列中的剩余 Trace。 |
| `backend-agent/app/api/agents.py` | 修改 | 在 `/api/agents/chat`、`/api/agents/chat/stream`、`/api/agents/{agent_type}/test` 三个入口埋点（成功与异常均上报），采集 `router`（路由）、`retrieval`（RAG 检索）、`tool`（工具调用）、`llm`（最终生成）全链路 Span。 |
| `backend-agent/app/api/analysis.py` | 修改 | 在 `/api/analysis/query`、`/api/analysis/stream` 两个数据分析入口埋点（成功与异常均上报），采集 `sql_executor` 工具 Span 与分析报告 Span。 |
| `backend-agent/app/api/conversations.py` | 修改 | 在 `PUT /api/conversations/{conversation_id}` 提交 `satisfaction_rating` 时自动回传用户反馈：`1~2 星 → down`（直接触发 AEM Badcase），`4~5 星 → up`，`3 星`忽略。 |
| `docker-compose.yml` | 修改 | 为 `backend-agent` 服务增加 `extra_hosts: ["host.docker.internal:host-gateway"]` 及 `AEM_*` 环境变量（默认 `AEM_URL=http://host.docker.internal:8081`）。 |
| `.env.example` / `backend-agent/.env.example` | 修改 | 补充 `AEM_*` 环境变量模板与说明注释。 |
| `backend-agent/tests/test_api.py` | 修改 | 新增端到端测试 `test_aem_telemetry_reporter_end_to_end`，起真实本地 HTTP 服务验证项目自动注册、对话/分析 Trace 批量上报与低星差评反馈回传。 |

### 2.2 `AEM` 侧改动（线上巡检接入真实大模型裁判）

| 文件路径 | 改动类型 | 改动内容说明 |
| :--- | :---: | :--- |
| `backend/app/engine/telemetry/pipeline.py` | 修改 | `ingest_production_trace` 新增 `fast_judge_provider`、`strong_judge_provider`、`limiter` 参数并传入 `CascadeEvaluatorPipeline`，修复此前线上巡检固定回退本地假规则的问题。 |
| `backend/app/engine/telemetry/worker.py` | 修改 | `TelemetryWorker` 初始化 `RedisTokenBucketLimiter`，消费每条线上 Trace 前从数据库查询当前启用的 `fast_judge` 与 `strong_judge` 模型传入巡检流水线。 |

---

## 3. 虚拟机部署与上线步骤

将两个项目的最新代码同步到虚拟机后，按顺序执行：

### 步骤 1：重建 AEM 后端容器
```bash
cd <虚拟机上的 AEM 目录>
docker compose up -d --build backend
```

### 步骤 2：配置（按需）并重建 `EAP` 的 Agent 容器
- 如果你**没有修改过** AEM 的默认 `AEM_API_KEY`（`aem-dev-api-key`），直接跳过配置修改。
- 如果你**修改过** AEM 的 `AEM_API_KEY`，请在 `EAP/.env` 中增加：
  ```env
  AEM_API_KEY=你的实际API_KEY
  ```
- 重建并重启 `backend-agent`：
  ```bash
  cd <虚拟机上的 EAP 目录>
  docker compose up -d --build backend-agent
  ```

### 步骤 3：验证容器间网络连通性
在虚拟机上执行以下命令，确认 `eap-backend-agent` 容器内部可以访问 AEM：
```bash
docker exec -it eap-backend-agent python -c "import httpx; print(httpx.get('http://host.docker.internal:8081/api/v1/health', timeout=3).text)"
```
预期返回包含 `"status":"healthy"`。

> **若连接超时（常见于 Linux 开启了 UFW / firewalld）**：
> 1. 临时测试或直接改用虚拟机局域网 IP：在 `EAP/.env` 中设置 `AEM_URL=http://<虚拟机IP>:8081`，然后执行 `docker compose up -d backend-agent`；
> 2. 或在防火墙放行 Docker 网桥到宿主机 `8081` 端口（例如 UFW：`sudo ufw allow in on docker0 to any port 8081`）。

---

## 4. AEM 日常使用手册

访问地址：`http://<虚拟机IP>:8081`

### 4.1 首次使用必做：模型池配置（避坑要点）

进入左侧 **「模型池与裁判校准」**：

1. **停用默认本地假模型**：将预置的 `demo-fast-judge`、`demo-strong-arbiter`、`demo-user-simulator` 点「编辑」关闭「启用状态」（后端按角色取第一条启用的记录，不关掉会继续命中 `local://demo`）。
2. **新增你的真实模型**（OpenAI 兼容接口，如 DeepSeek / 通义千问 / OpenAI）：
   - `fast_judge`（L1 轻量裁判）：选便宜快速的模型，做常规初筛。
   - `strong_judge`（L2 强力仲裁）：选推理能力强的模型，做幻觉/安全审查与灰区仲裁。
   - `simulator`（多轮用户模拟器）：用于离线多轮对话模拟测试。
   - `target`（被测模型）：**监控或评测外部 HTTP 项目不需要配**；仅当你希望用真实大模型驱动 AEM 内置电商 Demo 时才需要配（且建议不要与 `strong_judge` 用同一个 `model_id`，避免触发同源偏置警告）。
3. 每新增一条点击 **「连通性测试」**，提示连通正常即可。

### 4.2 查看 `EAP` 线上监控与 Badcase 闭环

1. **产生业务流量**：打开 `EAP` 前端（`http://<虚拟机IP>:8083`），在智能客服里提问几条消息（如咨询商品、查订单、查报错码），或在数据分析页问一个经营问题；顺手给其中一次对话打 **1~2 星差评**。
2. **切到对应项目**：刷新 AEM 控制台，点击顶部左上角项目下拉框，选择自动注册好的 **`智途车影电商智能客服与数据分析 (eap-data-center)`**。
3. **查看实时监控**：进入 **「线上监控与 Badcase」**：
   - **顶部 KPI 与趋势图**：查看调用量、错误率、用户点踩率、P95 延迟及按分钟统计的趋势。
   - **调整抽样巡检比例**：右上角可设置正常流量的抽样质检比例（默认 `10%`）；注意 **接口报错 (`ERROR`) 与用户差评 (`down`) 会 100% 强制巡检**。
   - **查看脱敏 Trace 瀑布流**：点击任意 Trace 的「详情」，可在抽屉里看到：
     - 手机号、身份证号、银行卡号、邮箱、API Key 均已自动脱敏；
     - 完整步骤瀑布流（`router` → `retrieval` → `tool` → `llm` 或 `sql_executor` → `analysis`）及每步入参/出参。
4. **Badcase 一键转正回归用例**：
   - 先在 **「数据集与沙箱用例」** 为 `eap-data-center` 新建一个草稿数据集（如 `prod-regression`）；
   - 回到 **「线上监控与 Badcase」** 的 Badcase 异常池，点击 **「一键转正用例」**，系统会自动把线上脱敏后的用户输入与工具返回提取为 Mock Fixtures，沉淀为一条可复现的回归测试用例。

### 4.3 离线评测、Trace 7 维溯源与 CI 门禁（以内置项目为例）

1. **发起对比评测**：进入 **「评测中心与报告」** → 点击 **「发起新评测」**：
   - 选被测版本、数据集快照、门禁策略；选填「对比基线批次」可生成双线对比雷达图与 Regression Diff。
   - 评测运行期间顶部展示 **SSE 实时进度** 与 L0/L1/L2 级联命中分布。
2. **Trace 瀑布流与 7 维证据联动**：
   - 点击明细表任意用例的 **「Trace 溯源」** → 点击右侧评分理由中的 **`span_id`**，左侧瀑布流自动滚动并高亮出错步骤；
   - 点击右侧 **「人工复核（通过 / 部分 / 失败）」**，数据会自动汇入「模型池与裁判校准」页计算 `Cohen's Kappa`、`Spearman` 与 `MAE`。
   - **为什么单轮用例右侧只显示 6 项？** `context_consistency`（D5 多轮上下文一致性）仅在 `multi` 多轮用例或显式跨轮约束用例下启用，单轮/对抗用例自动跳过并重新归一化权重，属正常设计；点开 `multi` 类型用例即可看到完整 7 项。
3. **CI/CD 质量红线门禁**：
   - 在 **「质量门禁与 CI」** 配置红线规则（P0 通过率、安全红线命中数、相比基线最大降幅等）及 Webhook 告警地址。
   - 流水线调用 CLI 触发门禁（门禁 `BLOCKED` 返回退出码 `1` 阻断发版，`PASS` 返回 `0`）：
     ```bash
     python sdk/aem_cli.py run \
       --url http://<虚拟机IP>:8081 \
       --api-key aem-dev-api-key \
       --agent ecommerce-bot \
       --version v1.1-fixed \
       --dataset ecommerce-core-v1 \
       --gate release-gate \
       --wait
     ```

---

## 5. 常用配置速查与排障

### 环境变量一览（`EAP`）

| 变量名 | 默认值（Docker） | 说明 |
| :--- | :--- | :--- |
| `AEM_URL` | `http://host.docker.internal:8081` | AEM 访问地址；**留空则彻底关闭上报** |
| `AEM_API_KEY` | `aem-dev-api-key` | 需与 AEM `docker-compose.yml` 中的 `AEM_API_KEY` 一致 |
| `AEM_PROJECT_ID` | 空（自动解析） | 显式指定 AEM 项目 ID；留空时按 `AEM_PROJECT_CODE` 自动查找或创建 |
| `AEM_PROJECT_CODE` | `eap-data-center` | 在 AEM 中的项目唯一标识 |
| `AEM_AGENT_VERSION` | `v2.0.0` | 上报版本号前缀（最终记录为 `v2.0.0/aftersales`、`v2.0.0/analysis` 等） |

### 常见问题排查

1. **发了对话但 AEM 监控页没数据？**
   - 检查 `eap-backend-agent` 日志：`docker logs --tail 50 eap-backend-agent`，看是否有 `AEM 项目解析失败` 或 `AEM Trace 批量上报失败`。
   - 确认容器内能访问 `AEM_URL` 且 `AEM_API_KEY` 与 AEM 后端一致（401 会导致被拒）。
   - 确认 AEM 控制台左上角已切换到 `eap-data-center` 项目（默认选中 `ecommerce-bot`）。
2. **线上正常对话没进 Badcase 池？**
   - 正常对话按「抽样质检比例」（默认 10%）抽检，且仅当裁判判分未通过或命中安全红线时才进 Badcase；想立刻看到 Badcase，可给会话打 **1~2 星差评**，或临时把抽样比例调到 `100%`。
3. **其他新项目怎么接入 AEM 监控？**
   - **Python 项目**：直接复用 `EAP/backend-agent/app/core/aem_telemetry.py` 或 AEM 仓库的 `sdk/aem_sdk.py`，改一下 `AEM_PROJECT_CODE` 即可。
   - **Java / Go / Node.js 等其他语言**：异步 `POST http://<AEM地址>:8081/api/v1/telemetry/traces/batch`（Header 带 `X-AEM-API-Key`），按 `{"traces": [{...}]}` 格式推送即可。
