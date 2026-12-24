from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class EvalRun(Base):
    __tablename__ = "eval_runs"
    __table_args__ = (Index("idx_project_created", "project_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("agent_projects.id", ondelete="CASCADE"), nullable=False
    )
    agent_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("agent_versions.id"), nullable=False
    )
    baseline_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    dataset_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dataset_versions.id"), nullable=False
    )
    gate_policy_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("gate_policies.id"), nullable=True
    )
    trials_per_case: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    trigger_source: Mapped[str] = mapped_column(String(32), nullable=False, default="ui")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    total_tasks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_tasks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pass_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    pass_at_k_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    pass_power_k_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_scores_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    cost_breakdown_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    gate_status: Mapped[str] = mapped_column(String(32), nullable=False, default="SKIPPED")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    case_results: Mapped[list["EvalCaseResult"]] = relationship(
        back_populates="eval_run", cascade="all, delete-orphan"
    )


class EvalCaseResult(Base):
    __tablename__ = "eval_case_results"
    __table_args__ = (
        UniqueConstraint("run_id", "case_id", "trial_index", name="uk_run_case_trial"),
        Index("idx_run_status", "run_id", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("eval_runs.id", ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("test_cases.id"), nullable=False)
    trial_index: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    overall_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_redline_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    failure_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    eval_run: Mapped["EvalRun"] = relationship(back_populates="case_results")
    dimension_scores: Mapped[list["EvalDimensionScore"]] = relationship(
        back_populates="case_result", cascade="all, delete-orphan"
    )


class EvalDimensionScore(Base):
    __tablename__ = "eval_dimension_scores"
    __table_args__ = (Index("idx_case_dim", "case_result_id", "dimension"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    case_result_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("eval_case_results.id", ondelete="CASCADE"), nullable=False
    )
    dimension: Mapped[str] = mapped_column(String(32), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    is_redline_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    judge_tier: Mapped[str] = mapped_column(String(16), nullable=False)
    is_audit_sampled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_span_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    judge_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    judge_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    judge_cost: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    l1_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    human_override_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    case_result: Mapped["EvalCaseResult"] = relationship(back_populates="dimension_scores")
