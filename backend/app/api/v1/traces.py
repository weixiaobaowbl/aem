from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.core.database import DbSession
from app.models.evaluation import EvalCaseResult, EvalDimensionScore
from app.models.trace import TraceRecord, TraceSpan, TraceSpanPayload
from app.schemas.common import ApiResponse, ok

router = APIRouter(tags=["traces"])


class TraceSpanRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    span_id: str
    trace_id: str
    parent_span_id: str | None
    span_type: str
    name: str
    start_time_ms: int
    duration_ms: int
    status: str
    token_in: int
    token_out: int


class DimensionScoreBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    dimension: str
    score: float
    passed: bool
    is_redline_hit: bool
    judge_tier: str
    is_audit_sampled: bool
    reason: str | None
    evidence_span_ids: list[str] | None
    judge_model: str | None
    judge_tokens: int
    human_override_score: float | None


class TraceDetailRead(BaseModel):
    trace_id: str
    project_id: int
    source: str
    agent_version: str
    session_id: str | None
    user_input: str
    final_output: str | None
    status: str
    total_latency_ms: int
    total_tokens: int
    total_cost: float
    user_feedback: str
    created_at: datetime
    spans: list[TraceSpanRead]
    dimension_scores: list[DimensionScoreBrief]


class SpanPayloadRead(BaseModel):
    span_id: str
    input_payload: dict[str, Any] | None
    output_payload: dict[str, Any] | None
    metadata_json: dict[str, Any] | None


@router.get("/traces/{trace_id}", response_model=ApiResponse[TraceDetailRead])
async def get_trace_detail(trace_id: str, db: DbSession) -> ApiResponse[TraceDetailRead]:
    trace = await db.get(TraceRecord, trace_id)
    if trace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Trace not found")

    spans_stmt = (
        select(TraceSpan)
        .where(TraceSpan.trace_id == trace_id)
        .order_by(TraceSpan.start_time_ms.asc())
    )
    spans = (await db.execute(spans_stmt)).scalars().all()

    case_result_stmt = select(EvalCaseResult).where(EvalCaseResult.trace_id == trace_id)
    case_result = (await db.execute(case_result_stmt)).scalars().first()
    dim_scores: list[DimensionScoreBrief] = []
    if case_result is not None:
        score_stmt = (
            select(EvalDimensionScore)
            .where(EvalDimensionScore.case_result_id == case_result.id)
            .order_by(EvalDimensionScore.dimension.asc())
        )
        score_rows = (await db.execute(score_stmt)).scalars().all()
        dim_scores = [DimensionScoreBrief.model_validate(s) for s in score_rows]

    return ok(
        TraceDetailRead(
            trace_id=trace.trace_id,
            project_id=trace.project_id,
            source=trace.source,
            agent_version=trace.agent_version,
            session_id=trace.session_id,
            user_input=trace.user_input,
            final_output=trace.final_output,
            status=trace.status,
            total_latency_ms=trace.total_latency_ms,
            total_tokens=trace.total_tokens,
            total_cost=trace.total_cost,
            user_feedback=trace.user_feedback,
            created_at=trace.created_at,
            spans=[TraceSpanRead.model_validate(s) for s in spans],
            dimension_scores=dim_scores,
        )
    )


@router.get("/spans/{span_id}/payload", response_model=ApiResponse[SpanPayloadRead])
async def get_span_payload(span_id: str, db: DbSession) -> ApiResponse[SpanPayloadRead]:
    payload = await db.get(TraceSpanPayload, span_id)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Span payload not found")
    return ok(
        SpanPayloadRead(
            span_id=payload.span_id,
            input_payload=payload.input_payload,
            output_payload=payload.output_payload,
            metadata_json=payload.metadata_json,
        )
    )
