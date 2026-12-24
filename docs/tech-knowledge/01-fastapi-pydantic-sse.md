# 01. FastAPI + Pydantic v2 + SSE 实时推送

> **在 AEM 中的定位**：整个中台的 API 接入网关。负责外部请求单次严格校验、后台生命周期资源管理（DB/Redis 连接池）、CI Webhook 接入、生产 Telemetry 极速缓冲接收，以及评测进度的 **SSE（Server-Sent Events）** 实时推送。

---

## 1. 核心知识点清单

1. **FastAPI `lifespan` 上下文管理器**：替代旧版 `@app.on_event("startup")`，统一初始化和优雅关闭异步 MySQL 连接池、Redis 客户端与 HTTPX 客户端。
2. **Pydantic v2 入口强校验与 `model_validator`**：
   - 使用 `Field` 约束范围、`Literal` 限定枚举、`ConfigDict(from_attributes=True)` 从 ORM 直接映射。
   - **项目编码原则对应**：外部输入只在 FastAPI/Schema 入口校验一次，内部 Service 层直接信任已类型化的数据，不做重复防御检查。
3. **依赖注入（`Depends`）分层**：把数据库 `AsyncSession`、当前认证项目（CI Token / API Key）、Redis 客户端通过 `Depends` 注入路由，避免全局变量满天飞。
4. **SSE（Server-Sent Events）流式响应**：使用 `StreamingResponse(media_type="text/event-stream")` 单向推送百级用例评测进度，比 WebSocket 更轻量、天然支持断线重连且穿墙友好。
5. **非阻塞异步响应（`202 Accepted`）**：发起百级用例评测和生产 Trace 上报时，只完成入库/写 Redis Stream 即返回，绝不阻塞 HTTP 连接。

---

## 2. 知识点小案例（独立可运行示例）

### 案例 A：`lifespan` + Pydantic v2 + 统一校验

```python
from contextlib import asynccontextmanager
from typing import Literal
from fastapi import FastAPI, Depends
from pydantic import BaseModel, Field, model_validator

# 模拟全局资源容器
resources: dict = {}

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动时初始化连接池
    resources["redis"] = "AsyncRedisPool(connected)"
    yield
    # 关闭时释放连接池
    resources.clear()

app = FastAPI(lifespan=lifespan)

def get_redis():
    return resources["redis"]

class RunCreateReq(BaseModel):
    mode: Literal["full", "smoke"] = "full"
    concurrency: int = Field(default=10, ge=1, le=50)
    baseline_run_id: int | None = None
    require_regression_check: bool = False

    @model_validator(mode="after")
    def check_baseline_dependency(self):
        # 入口一次校验交叉业务规则
        if self.require_regression_check and self.baseline_run_id is None:
            raise ValueError("启用基线回归对比时，必须提供 baseline_run_id")
        return self

@app.post("/demo/runs", status_code=202)
async def create_run(req: RunCreateReq, redis=Depends(get_redis)):
    return {"accepted": True, "mode": req.mode, "redis": redis}
```

### 案例 B：FastAPI SSE 实时进度推流

```python
import asyncio
import json
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

app = FastAPI()

@app.get("/demo/progress/{task_id}")
async def stream_progress(task_id: str):
    async def event_generator():
        for step in range(1, 6):
            payload = json.dumps({"task_id": task_id, "done": step, "total": 5})
            # SSE 标准格式：event + data + 双换行
            yield f"event: progress\ndata: {payload}\n\n"
            await asyncio.sleep(0.5)
        yield 'event: finished\ndata: {"status": "COMPLETED"}\n\n'

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # 防止 Nginx 缓冲导致前端收不到实时包
        },
    )
```

---

## 3. AEM 项目实战对比（设计对照）

### 3.1 发起评测任务接口 vs 生产 Telemetry 上报接口

在 AEM 中，两类接口虽然都是 `POST` 异步接收，但**设计侧重点完全不同**：

| 对比维度 | 发起评测任务 (`POST /api/v1/eval-runs`) | 生产 Trace 批量上报 (`POST /api/v1/telemetry/traces/batch`) |
| :--- | :--- | :--- |
| **持久化时机** | 先写 MySQL（生成 `EvalRun` 和 N 条 `PENDING` 结果），再推 Redis Stream | **不直写 MySQL**！校验后直接 `XADD` 写入 Redis Stream，由后台消费者脱敏后异步落库 |
| **响应延迟目标** | `< 200ms` | P99 `< 50ms`（绝不能拖慢生产 Agent） |
| **返回状态码** | `201 Created` / `202 Accepted`（返回 `run_id`） | `202 Accepted`（返回接收条数） |

> 📌 代码状态：待实现（设计参考） | 目标路径：`backend/app/api/v1/eval_runs.py` & `backend/app/schemas/eval_run.py`

```python
# 【AEM 设计参考】评测批次创建与 SSE 进度流路由
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db, get_redis
from app.schemas.eval_run import EvalRunCreateRequest, EvalRunResponse
from app.services.eval_run_service import EvalRunService

router = APIRouter(prefix="/eval-runs", tags=["Evaluations"])

@router.post("", response_model=EvalRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_eval_run(
    payload: EvalRunCreateRequest,
    db: AsyncSession = Depends(get_db),
    redis=Depends(get_redis),
):
    """
    入口只做一次 Pydantic 校验；
    Service 内部创建 EvalRun + 拆分 EvalCaseResult + 投递 Redis Stream。
    """
    service = EvalRunService(db=db, redis=redis)
    return await service.launch_run(payload)

@router.get("/{run_id}/stream")
async def stream_eval_progress(
    run_id: int,
    request: Request,
    redis=Depends(get_redis),
):
    """
    订阅 Redis Pub/Sub 频道 `aem:run:progress:{run_id}`，
    向 Vue 前端推送实时完成进度；客户端断开时自动退订释放资源。
    """
    async def event_stream():
        pubsub = redis.pubsub()
        channel = f"aem:run:progress:{run_id}"
        await pubsub.subscribe(channel)
        try:
            async for message in pubsub.listen():
                if await request.is_disconnected():
                    break
                if message["type"] != "message":
                    continue
                data = message["data"]  # 已由 Worker 序列化为 JSON 字符串
                yield f"event: case_done\ndata: {data}\n\n"
        finally:
            await pubsub.unsubscribe(channel)
            await pubsub.close()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
```

---

## 4. 常见坑点与最佳实践

1. **SSE 被代理吞掉或延迟**：Nginx / Vite 代理默认可能开启响应缓冲，务必在后端加 `X-Accel-Buffering: no`，并在客户端断开 (`request.is_disconnected()`) 时退出循环释放 `pubsub` 连接，否则 Redis 连接数会泄露。
2. **同步阻塞事件循环**：FastAPI 异步路由 (`async def`) 内严禁调用 `requests.post` 或同步 `pymysql`，必须用 `httpx.AsyncClient` 与异步驱动 `aiomysql`。
3. **全局统一异常拦截**：使用 `@app.exception_handler` 将业务异常统一包装成 `{code, message, data}`，防止内部堆栈暴露给外部调用方。
