# AEM 与 `EAP` 双向连接代码详解与改前/改后对比

本文档详细说明 **AEM（评测与监控中台）** 与 **`EAP`（智途车影电商智能客服与数据分析系统）** 之间是如何通过代码打通连接的，包含：
1. 两条连接链路的整体架构与端口/路径映射；
2. 连接代码分布在哪些文件；
3. **`EAP` 改前原代码 vs 改后代码逐文件对比与原理解释**；
4. **AEM 侧配套接收/调用代码位置与原理说明**。

---

## 1. 双向连接架构总览

两个项目部署在同一台虚拟机（`192.168.126.129`）的 Docker 环境中，之间存在 **两条互相独立的 HTTP 链路**：

```mermaid
flowchart LR
    subgraph EAP["EAP (:8083)"]
        E_API["eap-backend-agent :8001<br/>agents.py / analysis.py<br/>knowledge.py / conversations.py"]
        E_REP["aem_telemetry.py<br/>后台守护线程批量上报"]
        E_INVOKE["POST /api/agents/aem/invoke<br/>供 AEM 主动评测调用"]
        E_NGX["eap-frontend Nginx :8083<br/>/agent-api/ -> backend-agent:8001/api/"]
    end

    subgraph AEM["AEM 评测与监控中台 (:8081)"]
        A_NGX["aem-frontend Nginx :8081<br/>/api/ -> backend:8000/api/"]
        A_TEL["POST /api/v1/telemetry/traces/batch<br/>POST /api/v1/telemetry/feedback"]
        A_WORK["TelemetryWorker<br/>脱敏 + 真实LLM抽检 + Badcase"]
        A_EVAL["target.py & multi_turn.py<br/>invoke_http_agent_turn"]
    end

    E_API --> E_REP
    E_REP -- "链路① 线上监控(Push)<br/>http://host.docker.internal:8081" --> A_NGX --> A_TEL --> A_WORK
    A_EVAL -- "链路② 离线评测(Pull)<br/>http://host.docker.internal:8083/agent-api/agents/aem/invoke" --> E_NGX --> E_INVOKE
```

| 链路 | 方向 | 用途 | 鉴权方式 | 对应页面 |
| :--- | :--- | :--- | :--- | :--- |
| **链路 ①：线上监控上报（Push）** | `EAP` → `AEM` | 真实用户在 `8083` 对话、数据分析、知识库问答或打星评价后，由 `EAP` 后台异步推送给 AEM 脱敏、巡检、收集 Badcase | 请求头 `X-AEM-API-Key` | AEM「线上监控与 Badcase」 |
| **链路 ②：离线主动评测（Pull）** | `AEM` → `EAP` | 在 AEM 发起离线评测（单轮/多轮）时，AEM 主动 POST 调用 `EAP` 的评测接口，拿到真实回复与内部 Span 进行 7 维打分 | 请求头 `X-AEM-API-Key` | AEM「评测中心与报告」 |

---

## 2. 连接代码所在文件地图

### `EAP` 侧（共 8 个核心文件）
- `docker-compose.yml`：配置容器访问宿主机的 `host.docker.internal` 与 `AEM_*` 环境变量。
- `backend-agent/app/config.py`：读取 `AEM_*` 环境变量。
- `backend-agent/app/core/aem_telemetry.py`（**新增**）：后台线程批量异步上报器 + 标准 Span 构造器。
- `backend-agent/app/main.py`：服务关闭时刷出内存队列中的剩余上报数据。
- `backend-agent/app/api/agents.py`：客服对话/流式对话/单测上报埋点 + **新增 `POST /api/agents/aem/invoke` 离线评测入口**。
- `backend-agent/app/api/analysis.py`：数据分析同步/流式接口上报埋点。
- `backend-agent/app/api/knowledge.py`：知识库问答接口上报埋点。
- `backend-agent/app/api/conversations.py`：用户满意度评分自动转为 AEM 点赞/点踩反馈。

### `AEM` 侧（共 8 个核心文件）
- `docker-compose.yml`：为 `aem-backend` 增加 `host.docker.internal` 访问同机 `8083`。
- `backend/app/engine/telemetry/worker.py` & `pipeline.py`：消费 `EAP` 推送的线上 Trace，加载真实大模型做抽检并容错。
- `backend/app/adapters/target.py`：抽离 `invoke_http_agent_turn`，调用外部 HTTP Agent 并解析透传的 `spans`。
- `backend/app/engine/simulator/multi_turn.py`：多轮用户模拟器支持 `adapter_type == "http"`。
- `backend/app/schemas/project.py` & `backend/app/api/v1/projects.py`：新增 `PUT /api/v1/projects/{id}` 保存 HTTP `endpoint_config`。
- `frontend/src/api/client.ts` & `frontend/src/views/SettingsView.vue`：前端项目编辑弹窗支持配置 HTTP URL、Headers、超时时间。

---

## 3. `EAP` 原代码 vs 改后代码逐文件对比

### 3.1 容器网络与环境变量：`docker-compose.yml`

**原代码（修改前）**：
```yaml
      DASHSCOPE_API_KEY: ${DASHSCOPE_API_KEY:-}
      DASHSCOPE_BASE_URL: ${DASHSCOPE_BASE_URL:-https://dashscope.aliyuncs.com/compatible-mode/v1}
      EMBEDDING_MODEL: ${EMBEDDING_MODEL:-text-embedding-v3}
    volumes:
      - ./knowledge_base:/app/knowledge_base
```

**改后代码（修改后）**：
```yaml
      DASHSCOPE_API_KEY: ${DASHSCOPE_API_KEY:-}
      DASHSCOPE_BASE_URL: ${DASHSCOPE_BASE_URL:-https://dashscope.aliyuncs.com/compatible-mode/v1}
      EMBEDDING_MODEL: ${EMBEDDING_MODEL:-text-embedding-v3}
      AEM_URL: ${AEM_URL:-http://host.docker.internal:8081}
      AEM_API_KEY: ${AEM_API_KEY:-aem-dev-api-key}
      AEM_PROJECT_ID: ${AEM_PROJECT_ID:-}
      AEM_PROJECT_CODE: ${AEM_PROJECT_CODE:-eap-data-center}
      AEM_AGENT_VERSION: ${AEM_AGENT_VERSION:-v2.0.0}
    extra_hosts:
      - "host.docker.internal:host-gateway"
    volumes:
      - ./knowledge_base:/app/knowledge_base
```

> **解释说明**：
> - 两个项目是两套独立的 `docker-compose.yml`，容器内访问 `127.0.0.1` 指向的是容器自己。
> - 在 Linux Docker 下加上 `extra_hosts: ["host.docker.internal:host-gateway"]` 后，容器内请求 `http://host.docker.internal:8081` 就能稳定穿透到宿主机暴露的 AEM `8081` 端口，不依赖硬编码虚拟机局域网 IP。
> - `AEM_PROJECT_ID` 留空即可，上报器会按 `AEM_PROJECT_CODE=eap-data-center` 自动在 AEM 查找或注册项目。

---

### 3.2 读取环境变量：`backend-agent/app/config.py`

**原代码（修改前）**：
```python
    MAX_UPLOAD_SIZE_BYTES: int = 50 * 1024 * 1024
    CHUNK_SIZE: int = 1000
    CHUNK_OVERLAP: int = 200
    MEMORY_WINDOW_MESSAGES: int = 12
```

**改后代码（修改后）**：
```python
    MAX_UPLOAD_SIZE_BYTES: int = 50 * 1024 * 1024
    CHUNK_SIZE: int = 1000
    CHUNK_OVERLAP: int = 200
    MEMORY_WINDOW_MESSAGES: int = 12

    # AEM 智能体监控中台配置（AEM_URL 留空则不开启上报）
    AEM_URL: str = ""
    AEM_API_KEY: str = "aem-dev-api-key"
    AEM_PROJECT_ID: str = ""
    AEM_PROJECT_CODE: str = "eap-data-center"
    AEM_AGENT_VERSION: str = "v2.0.0"

    ...

    @property
    def aem_project_id_int(self) -> Optional[int]:
        raw = self.AEM_PROJECT_ID.strip()
        return int(raw) if raw.isdigit() else None
```

> **解释说明**：
> - `AEM_PROJECT_ID` 用 `str` 接收再通过 `aem_project_id_int` 转整数，避免 Docker 传入空字符串 `AEM_PROJECT_ID=""` 时触发 Pydantic `int` 校验报错。
> - 本地单跑测试不填 `AEM_URL` 时，上报器自动静默关闭，不影响本地开发与单测。

---

### 3.3 核心异步上报器（新增文件）：`backend-agent/app/core/aem_telemetry.py`

该文件为**全新增加**，不包含原代码，核心包含 3 个职责：

1. **标准 Span 构造（`_build_chat_spans` / `_build_analysis_spans`）**：
   把 `EAP` 业务结果里的 `routing`（路由结果）、`sources`（RAG 检索文档）、`tool_calls`（商品/订单/诊断/SQL 工具调用）与最终回复，统一转换成 AEM 瀑布流可渲染的 4 类 Span（`router`、`retrieval`、`tool`、`llm`）。
2. **非侵入异步队列与守护线程（`AEMTelemetryReporter`）**：
   - `report_chat(...)` / `report_analysis(...)` 只做一件事：**把组装好的字典塞进内存 `queue.Queue` 就立刻返回**（微秒级开销，绝不阻塞业务接口）；同时在内存字典 `_conv_traces` 记录 `conversation_id -> 最新 trace_id`。
   - 后台守护线程 `_worker()` 每隔 `1s` 或凑满 `10` 条批量 `POST /api/v1/telemetry/traces/batch`；所有网络异常都被捕获并只记 `logger.warning`，保证 AEM 宕机也不影响 `EAP`。
   - `_resolve_project_id()` 首次发送前自动查询 `GET /api/v1/projects`，找不到 `eap-data-center` 时自动 `POST /api/v1/projects` 创建并缓存 ID。
3. **满意度评分转反馈（`report_feedback`）**：
   根据 `conversation_id` 找到最近一次对话的 `trace_id`，将 `1~2 星` 映射为 `"down"`、`4~5 星` 映射为 `"up"`，异步 `POST /api/v1/telemetry/feedback`。

---

### 3.4 优雅停机刷出队列：`backend-agent/app/main.py`

**原代码（修改前）**：
```python
from app.config import settings
from app.database import ensure_tables
from app.core.rag_engine import rag_engine

@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_tables()
    rag_engine.load_all_documents()
    yield
```

**改后代码（修改后）**：
```python
from app.config import settings
from app.database import ensure_tables
from app.core.aem_telemetry import aem_reporter
from app.core.rag_engine import rag_engine

@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_tables()
    rag_engine.load_all_documents()
    yield
    aem_reporter.close()
```

> **解释说明**：容器重启或停服时调用 `aem_reporter.close()`，等待后台线程把队列里尚未发完的 Trace 刷出后再退出，避免丢最后几条数据。

---

### 3.5 客服对话埋点 + 离线评测入口：`backend-agent/app/api/agents.py`

这个文件同时承担 **链路 ①（线上上报）** 和 **链路 ②（接收 AEM 主动评测调用）**。

#### 改动 A：`/api/agents/chat`（同步对话埋点；`/chat/stream` 和 `/{agent_type}/test` 同理）

**原代码（修改前）**：
```python
    monitor.record_call_log(
        db,
        log_type="chat",
        endpoint="/api/agents/chat",
        latency_ms=elapsed,
        agent_type=result["agent_type"],
        user_id=user_id,
        mode=result["mode"],
        status="success",
        tool_calls_count=len(result["tool_calls"]),
        sources_count=len(result["sources"]),
        query_preview=payload.message,
    )
    return success_response(data={...})
```

**改后代码（修改后）**：
```python
    monitor.record_call_log(
        db,
        log_type="chat",
        endpoint="/api/agents/chat",
        latency_ms=elapsed,
        agent_type=result["agent_type"],
        user_id=user_id,
        mode=result["mode"],
        status="success",
        tool_calls_count=len(result["tool_calls"]),
        sources_count=len(result["sources"]),
        query_preview=payload.message,
    )
    aem_reporter.report_chat(
        message=payload.message,
        reply=result["reply"],
        agent_type=result["agent_type"],
        mode=result["mode"],
        latency_ms=elapsed,
        conversation_id=conversation.id,
        conversation_no=conversation.conversation_no,
        routing=result.get("routing"),
        sources=result.get("sources"),
        tool_calls=result.get("tool_calls"),
    )
    return success_response(data={...})
```
*(异常 `except Exception` 分支也同样追加了 `aem_reporter.report_chat(..., status="ERROR", error_message=str(exc))`，确保线上报错 100% 进 AEM 异常池。)*

#### 改动 B：新增 `POST /api/agents/aem/invoke`（供 AEM 主动评测的 HTTP 契约接口）

**原代码（修改前）**：无此接口。

**改后代码（修改后）**：
```python
class AEMInvokeRequest(BaseModel):
    user_input: str = Field(..., min_length=1, max_length=2000)
    history: Optional[List[Dict[str, Any]]] = None
    agent_type: Optional[str] = Field(None, pattern="^(presales|aftersales|techsupport)$")


@router.post("/aem/invoke", summary="AEM 自动化评测中台 HTTP 协议评测入口")
async def aem_invoke_agent(
    payload: AEMInvokeRequest,
    x_aem_api_key: Optional[str] = Header(default=None, alias="X-AEM-API-Key"),
    db: Session = Depends(get_db),
):
    """供 AEM (adapter_type=http) 主动发起多维自动化评测与打分调用"""
    if not settings.AEM_API_KEY or x_aem_api_key != settings.AEM_API_KEY:
        raise HTTPException(status_code=401, detail="无效的 AEM API Key")

    normalized_history = []
    for item in (payload.history or [])[-12:]:
        role = item.get("role", "user")
        normalized_history.append({
            "role": "user" if role in ("user", "human") else "assistant",
            "content": str(item.get("content", "")),
        })

    started = time.perf_counter()
    result = await router_agent.route_and_handle(
        message=payload.user_input,
        history=normalized_history,
        token=None,
        preferred_agent=payload.agent_type,
    )
    elapsed = int((time.perf_counter() - started) * 1000)
    spans = _build_chat_spans(
        message=payload.user_input,
        agent_type=result["agent_type"],
        mode=result["mode"],
        latency_ms=elapsed,
        routing=result.get("routing"),
        sources=result.get("sources") or [],
        tool_calls=result.get("tool_calls") or [],
        reply=result["reply"],
        status="OK",
        error_message=None,
    )
    monitor.record_call_log(
        db, log_type="eval", endpoint="/api/agents/aem/invoke",
        latency_ms=elapsed, agent_type=result["agent_type"], mode=result["mode"],
        status="success", tool_calls_count=len(result.get("tool_calls") or []),
        sources_count=len(result.get("sources") or []), query_preview=payload.user_input,
    )
    return {
        "final_output": result["reply"],
        "agent_type": result["agent_type"],
        "agent_name": result["agent_name"],
        "sources": result.get("sources") or [],
        "tool_calls": result.get("tool_calls") or [],
        "spans": spans,
        "total_cost": 0.0,
    }
```

> **解释说明**：
> - `EAP` 原有的 `/api/agents/chat` 需要用户 JWT 登录态且会往业务聊天库写会话记录；专门开 `/api/agents/aem/invoke` 后，AEM 只需带 `X-AEM-API-Key` 即可无状态调用真实 `RouterAgent`，不会污染真实用户的聊天列表。
> - 将 AEM 传来的 LangChain 角色名 `human` / `ai` 统一转换为 `user` / `assistant`，使多轮上下文无缝衔接。
> - 返回体里带上 `spans`（含工具调用和 RAG 检索结果），AEM 收到后会直接写入 Trace 瀑布流，从而支持对 `D2 工具准确性`、`D3 规划效率`、`D4 事实忠实度` 做真实白盒评估。

---

### 3.6 数据分析 Agent 埋点：`backend-agent/app/api/analysis.py`

**原代码（修改前，以 `/query` 成功分支为例）**：
```python
    monitor.record_call_log(
        db, log_type="analysis", endpoint="/api/analysis/query", latency_ms=elapsed,
        agent_type="analysis", user_id=current_user["user_id"], status="success",
        mode=result.get("mode", "local"), query_preview=payload.question,
    )
    return success_response(data={**result, "latency_ms": elapsed})
```

**改后代码（修改后）**：
```python
    monitor.record_call_log(
        db, log_type="analysis", endpoint="/api/analysis/query", latency_ms=elapsed,
        agent_type="analysis", user_id=current_user["user_id"], status="success",
        mode=result.get("mode", "local"), query_preview=payload.question,
    )
    aem_reporter.report_analysis(
        question=payload.question,
        latency_ms=elapsed,
        sql=result.get("sql", ""),
        row_count=int(result.get("row_count", 0)),
        answer=result.get("answer", ""),
        report=result.get("report", ""),
        mode=result.get("mode", "local"),
    )
    return success_response(data={**result, "latency_ms": elapsed})
```
*(同步 `/query` 的异常/失败分支与流式 `/stream` 的成功/异常分支也同步加上了 `aem_reporter.report_analysis(...)`，在 AEM 瀑布流里会呈现为 `sql_executor` + `analysis:<mode>` 两个 Span。)*

---

### 3.7 知识库问答埋点：`backend-agent/app/api/knowledge.py`

**原代码（修改前）**：
```python
        monitor.record_call_log(
            db, log_type="rag", endpoint="/api/knowledge/ask", latency_ms=elapsed,
            mode=result["mode"], sources_count=len(result["sources"]), query_preview=payload.query,
        )
        return success_response(data=result)
```

**改后代码（修改后）**：
```python
        monitor.record_call_log(
            db, log_type="rag", endpoint="/api/knowledge/ask", latency_ms=elapsed,
            mode=result["mode"], sources_count=len(result["sources"]), query_preview=payload.query,
        )
        aem_reporter.report_chat(
            message=payload.query,
            reply=result["answer"],
            agent_type="rag",
            mode=result["mode"],
            latency_ms=elapsed,
            sources=result.get("sources"),
        )
        return success_response(data=result)
```

> **解释说明**：你在 `EAP` 知识库页面测试 RAG 问答时，也能实时同步到 AEM 监控面板（版本标记为 `v2.0.0/rag`），并带出命中的知识库文档名。

---

### 3.8 用户满意度评分联动 AEM Badcase：`backend-agent/app/api/conversations.py`

**原代码（修改前）**：
```python
    if payload.satisfaction_rating is not None:
        conv.satisfaction_rating = payload.satisfaction_rating

    conv.updated_at = datetime.now()
    db.commit()
    db.refresh(conv)
    return success_response(data=memory_manager.serialize_conversation(conv), message="会话更新成功")
```

**改后代码（修改后）**：
```python
    if payload.satisfaction_rating is not None:
        conv.satisfaction_rating = payload.satisfaction_rating

    conv.updated_at = datetime.now()
    db.commit()
    db.refresh(conv)
    if payload.satisfaction_rating is not None:
        aem_reporter.report_feedback(conv.id, payload.satisfaction_rating)
    return success_response(data=memory_manager.serialize_conversation(conv), message="会话更新成功")
```

> **解释说明**：用户在前端给某次客服对话打 **1~2 星** 时，`aem_reporter.report_feedback` 会向 AEM 发送 `feedback: "down"`，AEM 收到后会自动把对应 Trace 标记为差评并推入 **Badcase 异常池**，等待排查与转正为回归用例。

---

## 4. AEM 侧配套连接代码说明

为了让 AEM 能真正消费 `EAP` 的数据并反过来调用 `EAP` 做单轮/多轮评测，AEM 侧同步补齐了 4 处代码：

1. **线上巡检接入真实大模型 + 容错**（`backend/app/engine/telemetry/worker.py` & `pipeline.py`）：
   - `TelemetryWorker` 消费 Redis Stream 时，从数据库加载启用的 `fast_judge` 与 `strong_judge` 并传给 `CascadeEvaluatorPipeline`。
   - 巡检外层加了异常隔离：即使外部大模型偶尔超时/限流，原始脱敏 Trace 仍会正常落库不丢失。
2. **HTTP 协议单轮 & 多轮统一调用**（`backend/app/adapters/target.py` & `backend/app/engine/simulator/multi_turn.py`）：
   - 从 `_execute_http_contract` 抽离出 `invoke_http_agent_turn(...)`，并捕获所有 `httpx.HTTPError`（不再因 401/500/断连导致 Worker 报错）。
   - `multi_turn.py` 判断 `project.adapter_type == "http"` 时，每轮调用 `invoke_http_agent_turn` 传入累积对话历史，再交给 `simulator` 大模型生成下一轮用户追问，彻底解决了此前多轮用例误跑到内置机械键盘 Demo 的问题。
3. **项目 HTTP 地址可视化编辑**（`backend/app/api/v1/projects.py`、`backend/app/schemas/project.py`、`frontend/src/api/client.ts`、`frontend/src/views/SettingsView.vue`）：
   - 后端新增 `PUT /api/v1/projects/{project_id}`；前端项目列表新增「HTTP 评测地址」列与「编辑」按钮，选择 `http` 模式即可填 URL、Headers JSON、超时秒数。
4. **容器访问同机 `EAP` 网络打通**（`AEM/docker-compose.yml`）：
   - 为 `aem-backend` 增加 `extra_hosts: ["host.docker.internal:host-gateway"]`，使 `aem-backend` 可以通过 `http://host.docker.internal:8083/agent-api/agents/aem/invoke` 调用 `EAP`。

> **Nginx 路径小贴士**：`EAP/frontend/nginx.conf` 配置了 `location /agent-api/ { proxy_pass http://backend-agent:8001/api/; }`（自带 `/api/`），因此外部通过 `8083` 调 `/api/agents/aem/invoke` 时，路径是 **`/agent-api/agents/aem/invoke`**（不要多写一层 `/api/`）。
