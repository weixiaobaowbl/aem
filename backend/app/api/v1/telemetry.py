import json
from collections import defaultdict
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.core.database import DbSession
from app.core.redis import get_redis
from app.core.security import require_api_key
from app.engine.telemetry.pipeline import (
    TELEMETRY_STREAM,
    promote_badcase_to_test_case,
    sample_rate_key,
)
from app.models.badcase import Badcase
from app.models.trace import TraceRecord
from app.schemas.common import ApiResponse, ok
from app.schemas.dataset import TestCaseRead

router = APIRouter(tags=["telemetry-badcases"])


class TelemetrySpanIn(BaseModel):
    span_id: str | None = None
    parent_span_id: str | None = None
    span_type: str = "tool"
    name: str
    start_time_ms: int | None = None
    duration_ms: int = 10
    status: str = "OK"
    token_in: int = 0
    token_out: int = 0
    input_payload: dict[str, Any] | None = None
    output_payload: dict[str, Any] | None = None
    metadata_json: dict[str, Any] | None = None


class TelemetryTraceIn(BaseModel):
    trace_id: str | None = None
    project_id: int
    agent_version: str = "prod"
    session_id: str | None = None
    user_input: str
    final_output: str = ""
    status: str = "OK"
    total_latency_ms: int = 0
    total_tokens: int = 0
    total_cost: float = 0.0
    user_feedback: Literal["none", "up", "down"] = "none"
    spans: list[TelemetrySpanIn] = Field(default_factory=list)


class TelemetryBatchRequest(BaseModel):
    traces: list[TelemetryTraceIn] = Field(..., min_length=1, max_length=100)


class FeedbackRequest(BaseModel):
    trace_id: str
    feedback: Literal["up", "down"]
    comment: str | None = None


class BadcaseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    trace_id: str
    source: str
    severity: str
    root_cause: str | None
    status: str
    notes: str | None
    promoted_case_id: int | None
    created_at: datetime


class BadcaseUpdate(BaseModel):
    severity: Literal["P0", "P1", "P2"] | None = None
    root_cause: str | None = None
    status: Literal["OPEN", "IN_PROGRESS", "CLOSED"] | None = None
    notes: str | None = None


class PromoteBadcaseRequest(BaseModel):
    dataset_version_id: int
    title: str | None = None
    priority: Literal["P0", "P1", "P2"] | None = None
    golden_answer: str | None = None


class MonitorConfigRequest(BaseModel):
    project_id: int
    sample_rate: float = Field(..., ge=0.0, le=1.0)


@router.post(
    "/telemetry/traces/batch",
    response_model=ApiResponse[dict[str, int]],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
)
async def ingest_traces_batch(
    payload: TelemetryBatchRequest,
) -> ApiResponse[dict[str, int]]:
    serialized = [t.model_dump() for t in payload.traces]
    redis = get_redis()
    pipe = redis.pipeline()
    for item in serialized:
        pipe.xadd(TELEMETRY_STREAM, {"payload": json.dumps(item, ensure_ascii=False)}, maxlen=10000)
    await pipe.execute()
    return ok({"accepted": len(serialized)})


@router.get("/monitor/config", response_model=ApiResponse[dict[str, Any]])
async def get_monitor_config(project_id: int = Query(...)) -> ApiResponse[dict[str, Any]]:
    raw = await get_redis().get(sample_rate_key(project_id))
    return ok({"project_id": project_id, "sample_rate": float(raw) if raw is not None else 0.10})


@router.put("/monitor/config", response_model=ApiResponse[dict[str, Any]])
async def update_monitor_config(payload: MonitorConfigRequest) -> ApiResponse[dict[str, Any]]:
    await get_redis().set(sample_rate_key(payload.project_id), str(payload.sample_rate))
    return ok({"project_id": payload.project_id, "sample_rate": payload.sample_rate})


@router.post(
    "/telemetry/feedback",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_api_key)],
)
async def submit_feedback(payload: FeedbackRequest, db: DbSession) -> ApiResponse[dict[str, Any]]:
    trace = await db.get(TraceRecord, payload.trace_id)
    if trace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Trace not found")

    trace.user_feedback = payload.feedback
    badcase_id: int | None = None
    if payload.feedback == "down":
        existing = (
            await db.execute(select(Badcase).where(Badcase.trace_id == trace.trace_id))
        ).scalars().first()
        if existing is None:
            bc = Badcase(
                project_id=trace.project_id,
                trace_id=trace.trace_id,
                source="prod_feedback",
                severity="P1",
                root_cause="user_thumbs_down",
                status="OPEN",
                notes=payload.comment or "生产用户点踩反馈",
            )
            db.add(bc)
            await db.flush()
            badcase_id = bc.id
        else:
            badcase_id = existing.id

    await db.commit()
    return ok({"trace_id": trace.trace_id, "feedback": trace.user_feedback, "badcase_id": badcase_id})


@router.get("/monitor/overview", response_model=ApiResponse[dict[str, Any]])
async def get_monitor_overview(
    db: DbSession,
    project_id: int | None = Query(default=None),
) -> ApiResponse[dict[str, Any]]:
    stmt = (
        select(TraceRecord)
        .where(TraceRecord.source == "production")
        .order_by(TraceRecord.created_at.desc())
        .limit(200)
    )
    if project_id is not None:
        stmt = stmt.where(TraceRecord.project_id == project_id)
    traces = (await db.execute(stmt)).scalars().all()

    total = len(traces)
    errors = sum(1 for t in traces if t.status == "ERROR")
    thumbs_down = sum(1 for t in traces if t.user_feedback == "down")
    latencies = sorted(t.total_latency_ms for t in traces)
    p50 = latencies[len(latencies) // 2] if latencies else 0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0

    recent = [
        {
            "trace_id": t.trace_id,
            "agent_version": t.agent_version,
            "user_input": t.user_input,
            "final_output": t.final_output,
            "status": t.status,
            "total_latency_ms": t.total_latency_ms,
            "total_tokens": t.total_tokens,
            "total_cost": t.total_cost,
            "user_feedback": t.user_feedback,
            "created_at": t.created_at,
        }
        for t in traces[:20]
    ]

    # Bucket traces by minute for time-series trend chart
    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "errors": 0, "thumbs_down": 0, "latency_sum": 0}
    )
    for t in reversed(traces):
        key = t.created_at.strftime("%m-%d %H:%M")
        b = buckets[key]
        b["calls"] += 1
        if t.status == "ERROR":
            b["errors"] += 1
        if t.user_feedback == "down":
            b["thumbs_down"] += 1
        b["latency_sum"] += t.total_latency_ms

    trend = [
        {
            "bucket": k,
            "calls": v["calls"],
            "errors": v["errors"],
            "thumbs_down": v["thumbs_down"],
            "avg_latency_ms": round(v["latency_sum"] / v["calls"]),
        }
        for k, v in buckets.items()
    ]

    return ok(
        {
            "total_calls": total,
            "error_rate": round(errors / total, 4) if total else 0.0,
            "thumbs_down_rate": round(thumbs_down / total, 4) if total else 0.0,
            "p50_latency_ms": p50,
            "p95_latency_ms": p95,
            "total_tokens": sum(t.total_tokens for t in traces),
            "total_cost": round(sum(t.total_cost for t in traces), 6),
            "trend": trend,
            "recent_traces": recent,
        }
    )


@router.get("/badcases", response_model=ApiResponse[list[BadcaseRead]])
async def list_badcases(
    db: DbSession,
    project_id: int | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    severity: str | None = Query(default=None),
) -> ApiResponse[list[BadcaseRead]]:
    stmt = select(Badcase).order_by(Badcase.id.desc())
    if project_id is not None:
        stmt = stmt.where(Badcase.project_id == project_id)
    if status_filter:
        stmt = stmt.where(Badcase.status == status_filter)
    if severity:
        stmt = stmt.where(Badcase.severity == severity)
    rows = (await db.execute(stmt)).scalars().all()
    return ok([BadcaseRead.model_validate(r) for r in rows])


@router.patch("/badcases/{badcase_id}", response_model=ApiResponse[BadcaseRead])
async def update_badcase(
    badcase_id: int,
    payload: BadcaseUpdate,
    db: DbSession,
) -> ApiResponse[BadcaseRead]:
    bc = await db.get(Badcase, badcase_id)
    if bc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Badcase not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(bc, field, value)
    await db.commit()
    await db.refresh(bc)
    return ok(BadcaseRead.model_validate(bc))


@router.post("/badcases/{badcase_id}/promote", response_model=ApiResponse[TestCaseRead])
async def promote_badcase(
    badcase_id: int,
    payload: PromoteBadcaseRequest,
    db: DbSession,
) -> ApiResponse[TestCaseRead]:
    bc = await db.get(Badcase, badcase_id)
    if bc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Badcase not found")

    try:
        case = await promote_badcase_to_test_case(
            db=db,
            badcase=bc,
            dataset_version_id=payload.dataset_version_id,
            title=payload.title,
            priority=payload.priority,
            golden_answer=payload.golden_answer,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return ok(TestCaseRead.model_validate(case))
