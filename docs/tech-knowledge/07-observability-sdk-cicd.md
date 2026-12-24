# 07. 可观测 Trace 模型、非侵入 SDK 与 CI/CD 门禁

> **在 AEM 中的定位**：打通“研发测试”与“线上生产”的最后两公里：
> 1. **OpenTelemetry 风格 Trace/Span 数据模型**：统一离线沙箱评测与线上生产监控的数据格式；
> 2. **非侵入异步 SDK（`aem-sdk`）**：生产 Agent 零侵入接入、内存批量缓冲、短超时静默降级、后端 PII 脱敏；
> 3. **CI/CD 质量门禁（`aem-cli`）**：将绝对红线与相对基线退化变成流水线可执行的退出码 `0 / 1` 和 PR 报告。

---

## 1. 核心知识点清单

1. **分布式追踪树形模型（Trace & Span）**：
   - `trace_id` 标识一次完整的用户请求/评测执行；
   - `span_id` + `parent_span_id` 构建嵌套执行树（如 `Turn` 包含 `LLM Call` 与 `Tool Call`）；
   - 记录关键时间指标：`start_time_ms`、`duration_ms`、`ttft_ms`（首 Token 延迟）。
2. **非侵入式埋点与有界异步队列（Bounded Queue + Drop Policy）**：
   - 生产 SDK 绝对不能同步发 HTTP 上报，也不能无限积压内存！使用有界队列（如 `maxsize=1000`）+ 后台批量 flush；队列满或中台不可达时直接丢弃（Drop-oldest / Drop-newest）并记本地 warning，**保护生产主链路 100% 可用**。
3. **PII 敏感信息自动脱敏管道**：
   - 在上报落库前和 Badcase 转正为回归用例前，通过正则管道遮蔽手机号、身份证、邮箱、银行卡与 Authorization Bearer Token。
4. **CI/CD 门禁机制（Exit Code & Webhook）**：
   - CLI 轮询或订阅评测结果，满足门禁规则返回 `sys.exit(0)`，触发绝对红线或基线退化返回 `sys.exit(1)` 阻断 GitLab CI / GitHub Actions 合并发布。

---

## 2. 知识点小案例（独立可运行示例）

### 案例 A：PII 敏感信息递归脱敏器

```python
import re
from typing import Any

PII_RULES = [
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[PHONE_REDACTED]"),
    (re.compile(r"\b\d{17}[\dXx]\b"), "[ID_CARD_REDACTED]"),
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "[API_KEY_REDACTED]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[EMAIL_REDACTED]"),
]

def mask_pii(data: Any) -> Any:
    """对任意嵌套的 dict/list/str 进行递归脱敏"""
    if isinstance(data, str):
        for pattern, replacement in PII_RULES:
            data = pattern.sub(replacement, data)
        return data
    if isinstance(data, list):
        return [mask_pii(item) for item in data]
    if isinstance(data, dict):
        return {k: mask_pii(v) for k, v in data.items()}
    return data

sample_trace = {"user": "我电话是13812345678", "headers": {"auth": "sk-abcd1234efgh5678ijkl9012"}}
print(mask_pii(sample_trace))
```

### 案例 B：生产 SDK 有界队列静默降级模式

```python
import queue
import threading
import time

class NonBlockingTraceReporter:
    def __init__(self, max_queue_size: int = 500):
        self._q: queue.Queue = queue.Queue(maxsize=max_queue_size)
        self._worker = threading.Thread(target=self._flush_loop, daemon=True)
        self._worker.start()

    def emit(self, trace_payload: dict) -> None:
        """主链路调用：永不阻塞，队列满时直接静默丢弃"""
        try:
            self._q.put_nowait(trace_payload)
        except queue.Full:
            pass  # 宁可丢监控数据，绝不拖慢业务 Agent

    def _flush_loop(self) -> None:
        while True:
            batch = []
            try:
                batch.append(self._q.get(timeout=2.0))
                while len(batch) < 20:
                    batch.append(self._q.get_nowait())
            except queue.Empty:
                pass
            if batch:
                try:
                    # 模拟带短超时的 HTTP 批量上报（如 timeout=1.5s）
                    _send_http_batch(batch, timeout=1.5)
                except Exception:
                    pass  # 中台宕机时静默忽略

def _send_http_batch(batch: list, timeout: float):
    time.sleep(0.01)
```

---

## 3. AEM 项目实战对比（设计对照）

### 3.1 生产监控 Trace 如何一键变为离线回归用例？

在 AEM 的闭环飞轮中，一条线上出错的 Trace 转化为回归用例时，最难解决的问题是**“如何自动生成可复现的 Tool Mock”**。AEM 的做法是自动解析 `trace_spans` 中所有 `span_type == "tool"` 的节点：

> 📌 代码状态：待实现（设计参考） | 目标路径：`backend/app/engine/telemetry/promoter.py`

```python
# 【AEM 设计参考】将脱敏后的生产 Trace 自动转化为含 Mock Fixtures 的回归用例
from app.engine.telemetry.masking import mask_pii

def build_test_case_draft_from_trace(trace_record, spans: list) -> dict:
    """
    1. 抽取用户输入作为用例 input_payload
    2. 抽取生产真实执行过的 tool spans，自动生成静态 Mock Fixtures
    3. 抽取 tool 名称列表预填为 expected_tools，供研发微调后入库
    """
    mock_fixtures = {}
    expected_tools = []

    for span in sorted(spans, key=lambda s: s.start_time_ms):
        if span.span_type != "tool":
            continue
        tool_name = span.name
        expected_tools.append({
            "name": tool_name,
            "args_subset": mask_pii(span.input_payload),
        })
        mock_fixtures.setdefault(tool_name, []).append({
            "match_args": mask_pii(span.input_payload),
            "response": mask_pii(span.output_payload),
        })

    return {
        "case_type": "single",
        "priority": "P0",
        "tags": ["prod-badcase", f"trace:{trace_record.trace_id}"],
        "input_payload": {"query": mask_pii(trace_record.user_input)},
        "mock_fixtures": mock_fixtures,
        "expected_tools": expected_tools,
        "golden_answer": "",  # 留给研发或运营补充期望正确回复
        "source_badcase_id": trace_record.trace_id,
    }
```

### 3.2 `aem-cli` 流水线质量门禁脚本骨架

> 📌 代码状态：待实现（设计参考） | 目标路径：`sdk/aem_cli/main.py`

```python
# 【AEM 设计参考】CI/CD 命令行门禁工具核心流程
import sys
import time
import httpx

def run_ci_gate(base_url: str, token: str, agent: str, version: str, dataset: str, gate: str):
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(base_url=base_url, headers=headers, timeout=10.0) as client:
        # 1. 触发评测批次
        resp = client.post("/api/v1/ci/trigger", json={
            "agent_code": agent,
            "version_tag": version,
            "dataset_name": dataset,
            "gate_policy": gate,
        })
        resp.raise_for_status()
        run_id = resp.json()["data"]["run_id"]

        # 2. 轮询直到结束，读取 gate_status
        while True:
            status_resp = client.get(f"/api/v1/eval-runs/{run_id}/report").json()["data"]
            if status_resp["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
                break
            time.sleep(3)

        gate_status = status_resp["gate_status"]
        print(f"[AEM Gate] Run #{run_id} | PassRate: {status_resp['pass_rate']:.1%} | Gate: {gate_status}")

        # 3. 门禁拦截直接返回非 0 退出码，阻断 CI 流水线
        sys.exit(0 if gate_status == "PASS" else 1)
```

---

## 4. 常见坑点与最佳实践

1. **Trace 采样与条件触发结合**：线上如果 QPS 很高，切勿把 100% 正常流量都送去 LLM 质检（费用会爆炸）。应采用 **“异常/点踩 100% 必检 + 正常流量按 1%~5% 随机抽样”** 的混合策略。
2. **CLI 轮询超时保护**：`aem-cli` 必须设置最大等待超时（如 `max_wait_seconds=600`），并区分“中台自身异常”与“门禁不通过”，避免中台重启导致 CI 永远挂起卡死。
3. **跨时区时间精度**：Trace 的 `start_time_ms` 统一使用 UTC 毫秒时间戳或单调时钟计算 `duration_ms`，避免服务器时间漂移造成前端瀑布流出现负数耗时。
