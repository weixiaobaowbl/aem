# 04. Redis 7 核心应用（Streams / PubSub / Lua 限流 / 沙箱隔离）

> **在 AEM 中的定位**：用单个轻量 Redis 7 替代 Celery + RabbitMQ/Kafka，一举解决 **四大核心工程难题**：
> 1. **Redis Streams**：百级评测用例 & 生产 Telemetry 的高可靠异步队列（支持消费组、ACK、故障转移）；
> 2. **Redis Pub/Sub**：Worker 与 FastAPI 进程间的实时进度广播（驱动前端 SSE）；
> 3. **Redis Lua 脚本**：原子化 LLM Provider 级令牌桶限流（防百级并发打爆 API 触发 429）；
> 4. **Key 命名空间 + TTL**：沙箱有状态 Mock 的会话级强隔离与自动过期回收。

---

## 1. 核心知识点清单

1. **Redis Streams（`XADD` / `XGROUP CREATE` / `XREADGROUP` / `XACK` / `XAUTOCLAIM`）**：
   - 与传统 `List (LPUSH/BRPOP)` 相比，Streams 原生支持 **Consumer Group（多 Worker 协同消费）** 与 **PEL（Pending Entries List，未确认消息列表）**；即使某台 Worker 突然崩溃，未 `XACK` 的用例任务也不会丢失，可被其他 Worker 接管重试。
2. **Redis Pub/Sub vs Streams 选型边界**：
   - **任务队列用 Streams**（必须不丢消息、需要 ACK）；
   - **实时进度推送用 Pub/Sub**（允许前端断连重连后直接查 DB 全量状态，不需要持久化历史进度包）。
3. **Lua 脚本原子限流（Token Bucket / Sliding Window）**：
   - 将“检查令牌余额 + 扣减令牌 + 刷新时间”打包成一个 Lua 脚本在 Redis 单线程内原子执行，杜绝多 Worker 并发读写竞争。
4. **命名空间隔离与 TTL 自动清理**：
   - 所有沙箱状态统一前缀 `aem:sandbox:{sandbox_id}:*`，附带 `EXPIRE 3600`，避免脏数据长期堆积内存。

---

## 2. 知识点小案例（独立可运行示例）

### 案例 A：Redis Streams 消费组任务派发与 ACK

```python
import asyncio
import redis.asyncio as aioredis

STREAM = "demo:eval:queue"
GROUP = "workers"

async def producer_and_consumer():
    r = aioredis.from_url("redis://localhost:6379/0", decode_responses=True)
    # 1. 创建消费组（若已存在则忽略 BUSYGROUP）
    try:
        await r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except Exception:
        pass

    # 2. 投递两条用例任务
    await r.xadd(STREAM, {"run_id": "101", "case_id": "1"})
    await r.xadd(STREAM, {"run_id": "101", "case_id": "2"})

    # 3. Worker 阻塞读取未分配消息 (">")
    msgs = await r.xreadgroup(GROUP, "worker-1", {STREAM: ">"}, count=2, block=1000)
    for _, entries in msgs:
        for msg_id, fields in entries:
            print("Processing:", fields)
            # 4. 执行完成后必须 ACK，否则留在 PEL 中
            await r.xack(STREAM, GROUP, msg_id)

    await r.aclose()
```

### 案例 B：Redis Lua 原子令牌桶限流

```lua
-- KEYS[1]: 限流 key, e.g. "aem:ratelimit:provider:openai-gpt4o"
-- ARGV[1]: 桶容量 (burst), ARGV[2]: 每秒补充速率 (rate), ARGV[3]: 当前时间戳(秒)
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])

local data = redis.call("HMGET", key, "tokens", "last_ts")
local tokens = tonumber(data[1])
local last_ts = tonumber(data[2])

if tokens == nil then
    tokens = capacity
    last_ts = now
else
    local elapsed = math.max(0, now - last_ts)
    tokens = math.min(capacity, tokens + elapsed * rate)
    last_ts = now
end

if tokens < 1 then
    redis.call("HMSET", key, "tokens", tokens, "last_ts", last_ts)
    redis.call("EXPIRE", key, 120)
    return 0  -- 被限流，需等待重试
end

tokens = tokens - 1
redis.call("HMSET", key, "tokens", tokens, "last_ts", last_ts)
redis.call("EXPIRE", key, 120)
return 1      -- 获取令牌成功
```

---

## 3. AEM 项目实战对比（设计对照）

### 3.1 为什么 AEM 选 Redis Streams 而不是 Celery？

| 对比维度 | Celery + RabbitMQ | FastAPI + Redis Streams (AEM 方案) |
| :--- | :--- | :--- |
| **基础设施复杂度** | 需额外维护 Broker + Backend + Celery CLI | 项目本身已有 Redis 7，**零新增中间件** |
| **Asyncio 与 LangGraph 兼容性** | Celery 默认偏同步模型，跑大量 `async` LangGraph 图容易遇到 Event Loop 冲突 | 原生 `asyncio` Worker 消费 `redis.asyncio`，与 FastAPI/LangGraph/SQLAlchemy Async 无缝共享协程模型 |
| **颗粒度控制** | 取消单批任务、复用中间态较重 | 结合 `aem:run:cancelled:{run_id}` 标志位与两阶段调度，秒级响应暂停/取消 |

### 3.2 AEM 沙箱有状态 Mock 与进度广播设计

> 📌 代码状态：待实现（设计参考） | 目标路径：`backend/app/engine/sandbox/state_store.py` & `backend/app/engine/scheduler/worker.py`

```python
# 【AEM 设计参考】Redis 沙箱隔离状态存储（支撑有状态 Mock 与终态断言）
import json
from typing import Any

class RedisSandboxStateStore:
    def __init__(self, redis, sandbox_id: str, ttl_seconds: int = 3600):
        self.redis = redis
        self.prefix = f"aem:sandbox:{sandbox_id}"
        self.ttl = ttl_seconds

    async def seed_initial_state(self, initial_entities: dict[str, Any]) -> None:
        """用例启动前注入虚拟业务快照（如订单 ORD-001 的初始状态为 PAID）"""
        key = f"{self.prefix}:entities"
        pipe = self.redis.pipeline()
        for entity_key, value in initial_entities.items():
            pipe.hset(key, entity_key, json.dumps(value, ensure_ascii=False))
        pipe.expire(key, self.ttl)
        await pipe.execute()

    async def get_entity(self, entity_key: str) -> dict[str, Any] | None:
        raw = await self.redis.hget(f"{self.prefix}:entities", entity_key)
        return json.loads(raw) if raw else None

    async def set_entity(self, entity_key: str, value: dict[str, Any]) -> None:
        key = f"{self.prefix}:entities"
        await self.redis.hset(key, entity_key, json.dumps(value, ensure_ascii=False))
        await self.redis.expire(key, self.ttl)

    async def dump_final_state(self) -> dict[str, Any]:
        """执行结束导出全部沙箱终态，交给 D1 任务完成度断言评估器核验"""
        raw_map = await self.redis.hgetall(f"{self.prefix}:entities")
        return {k: json.loads(v) for k, v in raw_map.items()}
```

---

## 4. 常见坑点与最佳实践

1. **Stream 内存无限膨胀**：`XACK` 只是把消息从 PEL 移除，消息体仍留在 Stream 历史中！投递任务时务必带近似裁剪参数 `XADD key MAXLEN ~ 10000 * ...`，定期清理已消费历史。
2. **Zombie 任务回收**：Worker 启动或定时巡检时应调用 `XAUTOCLAIM` 扫描超过 `idle_time`（如 180 秒）仍未 ACK 的死信消息，防止容器重启导致部分用例永久卡在 `RUNNING`。
3. **取消任务与并发安全**：用户点击“取消评测”时，写入 `SET aem:run:cancelled:{run_id} 1 EX 86400`；Worker 从 Stream 取出用例执行前先检查该标志，若已取消则直接标记 `CANCELLED` 并 `XACK` 跳过。
