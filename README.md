# AEM · Agent 自动化评测与监控中台

**AEM（Agent Evaluation Middleware）** 是一个面向 AI Agent 全生命周期的自动化评测、质量门禁与生产可观测中台，打通 **“离线有状态沙箱评测 → CI/CD 质量红线拦截 → 线上脱敏监控 → Badcase 一键转 Mock 用例”** 完整工程闭环。

## 核心架构特性

1. **7 维评估体系**：覆盖任务完成度（D1）、工具调用准确性（D2）、推理规划效率（D3）、事实忠实度与幻觉控制（D4）、多轮上下文一致性（D5）、安全合规红线（D6，与均分解耦）与性能成本（D7）。
2. **有状态沙箱 Mock + 混沌故障注入**：基于 Redis 会话隔离空间（`aem:sandbox:{sandbox_id}:*`）隔离读写副作用并支持终态 JSONPath 断言；支持按调用次数注入 `HTTP 500 / Timeout / 429 / 畸形返回` 与步数熔断。
3. **L0 → L1 → L2 分级级联裁判 + 防盲区机制**：L0 确定性规则短路 + 高敏维度（D4/D6）直通 L2 + 灰区/冲突升级 + 10% 随机审计抽检 + 人工复核 `Cohen's Kappa` 一致性校准，降低 50%+ 强模型成本。
4. **双优先级并发调度 + 多次采样（`Pass@k / Pass^k`）**：Redis Streams `high/normal` 双队列 + Provider 级 Lua 令牌桶限流 + `XAUTOCLAIM` 僵尸任务恢复 + 复用 Trace 仅重评 + SSE 实时进度推送。
5. **双层可视化报告与微观 Trace 溯源**：宏观 7 维基线对比雷达图 + Regression Diff；微观 Span 耗时瀑布流 + `trace_span_payloads` 拆表按需加载 + 点击评估证据高亮定位出错 Span。
6. **CI/CD 门禁与生产 Badcase 数据飞轮**：提供 `aem-cli`（退出码 `0/1` 阻断发版）与非侵入异步 `aem-sdk`、PII 自动脱敏、线上自动巡检及 **一键提取生产 Tool 返回生成 Mock Fixtures**。

## 快速启动

### Windows 一键启动/关闭脚本（推荐）
确认 MySQL 8.0 与 Redis 7 已按 `backend/.env` 配置启动后，在项目根目录直接执行：
```powershell
.\start-aem.bat   # 自动连通性检查 → Alembic 迁移 → Seed → 启动后端(8000)与前端(5173)
.\stop-aem.bat    # 一键停止后端与前端服务并释放端口
```

### 1. 启动基础设施（MySQL 8.0 + Redis 7）
```bash
docker compose up -d
```

### 2. 初始化后端与 40 条黄金演示集
```bash
cd backend
cp .env.example .env   # 按需修改 MySQL/Redis 地址
uv sync
uv run alembic upgrade head
uv run python scripts/seed_demo.py
uv run uvicorn app.main:app --reload --port 8000
```

### 3. 启动前端控制台
```bash
cd frontend
pnpm install
pnpm dev   # http://localhost:5173
```

## 5 分钟黄金演示链路

1. **运行 `v1.0-flawed` 暴露 4 类缺陷并触发 CI 拦截（退出码 `1`）**：
   ```bash
   python sdk/aem_cli.py run --agent ecommerce-bot --version v1.0-flawed --dataset ecommerce-core-v1 --gate release-gate --wait
   ```
2. **在控制台查看宏观报告与微观 Trace 瀑布流**：点击失败用例 → 点击右侧 D4/D6 证据 `span_id` 自动高亮左侧出错步骤，顺手提交一次人工复核校准。
3. **模拟线上生产流量与 PII 脱敏 Badcase 闭环**：
   ```bash
   cd backend && uv run python scripts/simulate_prod.py
   ```
   进入「线上监控与 Badcase」页验证手机号/身份证已自动脱敏，点击 **一键转正用例** 自动提取 Mock Fixtures 沉淀进 `prod-badcase-regression`。
4. **切换 `v1.1-fixed` 回归验收（退出码 `0`）**：
   ```bash
   python sdk/aem_cli.py run --agent ecommerce-bot --version v1.1-fixed --dataset ecommerce-core-v1 --gate release-gate --wait
   ```
   在控制台对比 `v1.1-fixed` vs `v1.0-flawed` 的 **7 维基线雷达图**、**Regression Diff** 与**级联省钱账单**。
