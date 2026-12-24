# 03. SQLAlchemy 2.0 (Async) + MySQL 8.0 + Alembic

> **在 AEM 中的定位**：承担整个中台的结构化与半结构化持久化存储，包括项目/版本快照、冻结数据集、评测批次与 7 维评分明细、全链路 Trace/Span 树形数据以及生产 Badcase 工单流转。

---

## 1. 核心知识点清单

1. **SQLAlchemy 2.0 声明式类型映射（`Mapped` & `mapped_column`）**：彻底告别 1.x `Column(...)` 的弱类型风格，原生兼容静态类型检查与 IDE 提示。
2. **完全异步引擎与会话管理（`create_async_engine` + `async_sessionmaker` + `aiomysql`）**：
   - **关键坑点**：在异步模式下访问未加载的关系属性会直接报 `MissingGreenlet` 错误！必须使用 `selectinload()` / `joinedload()` 显式预加载，或在 `async_sessionmaker` 设置 `expire_on_commit=False`。
3. **索引列 + JSON 列混合建模（MySQL 8.0 原生 JSON）**：
   - 高频筛选字段（`project_id`、`status`、`priority`、`created_at`）建普通 B-Tree 列和联合索引；
   - 灵活异构载荷（`mock_fixtures`、`assertions`、`input_payload`、`avg_scores_json`）用 MySQL 8.0 `JSON` 类型存储。
4. **大表垂直拆表（Index vs Payload 分离）**：
   - `trace_records` 只存聚合指标与摘要用于列表分页；`trace_spans` 存树形步骤与大文本 Prompt/Tool I/O，点开 Trace 详情时再按 `trace_id` 懒加载，避免列表页拖垮数据库。
5. **数据集快照防篡改设计**：评测绑定 `dataset_version_id`（冻结快照），避免修改用例后历史对比失真。
6. **Alembic 异步迁移**：管理表结构演进（`alembic revision --autogenerate`）。

---

## 2. 知识点小案例（独立可运行示例）

### 案例：SQLAlchemy 2.0 异步 CRUD 与 `selectinload` 预加载

```python
import asyncio
from sqlalchemy import ForeignKey, String, JSON, select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, selectinload

class Base(DeclarativeBase):
    pass

class DatasetVersion(Base):
    __tablename__ = "demo_dataset_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    version_tag: Mapped[str] = mapped_column(String(32))
    # 一对多关联
    cases: Mapped[list["TestCase"]] = relationship(back_populates="dataset_version")

class TestCase(Base):
    __tablename__ = "demo_test_cases"
    id: Mapped[int] = mapped_column(primary_key=True)
    dataset_version_id: Mapped[int] = mapped_column(ForeignKey("demo_dataset_versions.id"), index=True)
    priority: Mapped[str] = mapped_column(String(8), default="P1")
    mock_fixtures: Mapped[dict] = mapped_column(JSON, default=dict)
    dataset_version: Mapped["DatasetVersion"] = relationship(back_populates="cases")

async def demo_query(session: AsyncSession):
    # 异步下必须用 selectinload 显式加载 cases，否则访问 dv.cases 会触发 MissingGreenlet
    stmt = (
        select(DatasetVersion)
        .options(selectinload(DatasetVersion.cases))
        .where(DatasetVersion.version_tag == "v1.0")
    )
    dv = (await session.execute(stmt)).scalar_one_or_none()
    if dv:
        print(dv.version_tag, len(dv.cases))
```

---

## 3. AEM 项目实战对比（设计对照）

### 3.1 常规业务表 vs AEM 评测数据建模策略

| 场景 | 常见错误做法 | AEM 工程设计方案 |
| :--- | :--- | :--- |
| **Trace 列表分页卡顿** | 把几百 KB 的 Span 和 Prompt 全塞在一张 `traces` 表，`SELECT *` 分页 | **主从拆表**：`trace_records` 只留标量指标与输入输出摘要；`trace_spans` 单独存每步载荷并建 `(trace_id, start_time_ms)` 联合索引 |
| **宏观报告打开慢** | 每次打开报告实时 `AVG/SUM` 聚合几百条用例 × 7 维评分 | **写时预聚合**：Run 结束或最后一条用例落库时计算 `avg_scores_json` 与 `pass_rate` 存入 `eval_runs`，读取 `< 10ms` |
| **基线版本历史数据漂移** | 用例修改直接覆盖原行，导致上周跑的报告对应不上现在的用例 | **快照不可变**：`dataset_versions.is_frozen = True` 后禁止原地 `UPDATE/DELETE` 用例，编辑自动派生新版本 |

### 3.2 AEM 核心 ORM 与聚合查询片段

> 📌 代码状态：待实现（设计参考） | 目标路径：`backend/app/models/evaluation.py` & `backend/app/core/database.py`

```python
# 【AEM 设计参考】SQLAlchemy 2.0 异步引擎与评测核心模型
from datetime import datetime
from sqlalchemy import ForeignKey, Index, String, Float, Boolean, Text, JSON, DateTime, func
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

class Base(DeclarativeBase):
    pass

# 连接池配置示例（实际从 settings 读取）
def build_session_factory(mysql_dsn: str) -> async_sessionmaker[AsyncSession]:
    engine = create_async_engine(
        mysql_dsn,               # mysql+aiomysql://user:pwd@host:3306/aem?charset=utf8mb4
        pool_size=20,
        max_overflow=20,
        pool_recycle=1800,       # 防止 MySQL wait_timeout 断开导致 2006 错误
        pool_pre_ping=True,
    )
    return async_sessionmaker(engine, expire_on_commit=False)

class EvalCaseResult(Base):
    __tablename__ = "eval_case_results"
    __table_args__ = (
        Index("uk_run_case", "run_id", "case_id", unique=True),
        Index("idx_run_status", "run_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("eval_runs.id"), nullable=False)
    case_id: Mapped[int] = mapped_column(ForeignKey("test_cases.id"), nullable=False)
    trace_id: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")  # PENDING/RUNNING/PASSED/FAILED/ERROR
    overall_score: Mapped[float | None] = mapped_column(Float)
    is_redline_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    failure_category: Mapped[str | None] = mapped_column(String(32))
    latency_ms: Mapped[int] = mapped_column(default=0)
    token_total: Mapped[int] = mapped_column(default=0)

    dimension_scores: Mapped[list["EvalDimensionScore"]] = relationship(
        back_populates="case_result", cascade="all, delete-orphan"
    )

class EvalDimensionScore(Base):
    __tablename__ = "eval_dimension_scores"
    __table_args__ = (Index("idx_case_dim", "case_result_id", "dimension"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    case_result_id: Mapped[int] = mapped_column(ForeignKey("eval_case_results.id"), nullable=False)
    dimension: Mapped[str] = mapped_column(String(32), nullable=False)  # D1~D7
    score: Mapped[float] = mapped_column(Float, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    judge_tier: Mapped[str] = mapped_column(String(16), nullable=False)  # L0/L1/L2/HUMAN
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    reason: Mapped[str] = mapped_column(Text, default="")
    evidence_span_ids: Mapped[list] = mapped_column(JSON, default=list)
    human_override_score: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    case_result: Mapped["EvalCaseResult"] = relationship(back_populates="dimension_scores")
```

---

## 4. 常见坑点与最佳实践

1. **`expire_on_commit=False` 必设**：否则 `await session.commit()` 后读取 ORM 对象的 `id` 会触发隐式同步刷新并在异步上下文抛异常。
2. **批量更新并发死锁规避**：百级 Worker 并发回写各自 `eval_case_results`（通过主键或 `uk_run_case` 精准行锁更新），最后汇总更新 `eval_runs` 时使用原子 SQL（如 `UPDATE eval_runs SET completed_cases = completed_cases + 1 WHERE id = :id`），避免“读-改-写”丢失更新。
3. **字符集必须 `utf8mb4`**：LLM 回复、用户吐槽和 Prompt 中普遍包含 Emoji 或生僻符号，`utf8`（3 字节）会直接报错截断。
