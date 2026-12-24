import asyncio
import json
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.core.database import DbSession
from app.core.redis import create_redis_client, get_redis
from app.engine.scheduler.engine import cancel_key, enqueue_case_tasks, progress_channel
from app.models.dataset import DatasetVersion, TestCase
from app.models.evaluation import EvalCaseResult, EvalRun
from app.models.project import AgentProject, AgentVersion
from app.schemas.common import ApiResponse, ok

router = APIRouter(prefix="/eval-runs", tags=["eval-runs"])


class EvalRunCreate(BaseModel):
    project_id: int
    agent_version_id: int
    dataset_version_id: int
    baseline_run_id: int | None = None
    gate_policy_id: int | None = None
    trials_per_case: int = Field(default=1, ge=1, le=5)
    template_name: str = "tool_agent_default"
    priority_filter: list[str] | None = None
    trigger_source: Literal["ui", "ci"] = "ui"


class EvalRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    agent_version_id: int
    baseline_run_id: int | None
    dataset_version_id: int
    gate_policy_id: int | None
    trials_per_case: int
    trigger_source: str
    status: str
    total_tasks: int
    completed_tasks: int
    pass_rate: float | None
    pass_at_k_rate: float | None
    pass_power_k_rate: float | None
    avg_scores_json: dict[str, Any] | None
    cost_breakdown_json: dict[str, Any] | None
    gate_status: str
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class EvalCaseResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: int
    case_id: int
    trial_index: int
    trace_id: str | None
    status: str
    overall_score: float | None
    is_redline_hit: bool
    failure_category: str | None
    attempt_count: int
    latency_ms: int
    token_total: int
    cost: float


class EvalRunDetailRead(EvalRunRead):
    case_results: list[EvalCaseResultRead] = Field(default_factory=list)


class RerunRequest(BaseModel):
    mode: Literal["failed_only", "re_evaluate_only"] = "failed_only"
    template_name: str = "tool_agent_default"


async def create_and_enqueue_eval_run(
    db: DbSession,
    payload: EvalRunCreate,
) -> EvalRun:
    project = await db.get(AgentProject, payload.project_id)
    version = await db.get(AgentVersion, payload.agent_version_id)
    ds_ver = await db.get(DatasetVersion, payload.dataset_version_id)
    if project is None or version is None or ds_ver is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project, agent version, or dataset version not found",
        )

    stmt = select(TestCase).where(TestCase.dataset_version_id == payload.dataset_version_id)
    if payload.priority_filter:
        stmt = stmt.where(TestCase.priority.in_(payload.priority_filter))
    cases = (await db.execute(stmt.order_by(TestCase.id.asc()))).scalars().all()
    if not cases:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No test cases found in dataset version",
        )

    run = EvalRun(
        project_id=payload.project_id,
        agent_version_id=payload.agent_version_id,
        baseline_run_id=payload.baseline_run_id,
        dataset_version_id=payload.dataset_version_id,
        gate_policy_id=payload.gate_policy_id,
        trials_per_case=payload.trials_per_case,
        trigger_source=payload.trigger_source,
        status="PENDING",
    )
    db.add(run)
    await db.flush()

    queue_tasks: list[dict[str, Any]] = []
    for case in cases:
        trials = max(payload.trials_per_case, case.default_trials)
        for trial_idx in range(1, trials + 1):
            cr = EvalCaseResult(
                run_id=run.id,
                case_id=case.id,
                trial_index=trial_idx,
                status="PENDING",
            )
            db.add(cr)
            await db.flush()
            queue_tasks.append(
                {
                    "run_id": run.id,
                    "case_result_id": cr.id,
                    "priority": case.priority,
                    "mode": "full",
                    "template_name": payload.template_name,
                }
            )

    run.total_tasks = len(queue_tasks)
    await db.commit()
    await db.refresh(run)

    await enqueue_case_tasks(get_redis(), queue_tasks)
    return run


@router.get("", response_model=ApiResponse[list[EvalRunRead]])
async def list_eval_runs(
    db: DbSession,
    project_id: int | None = Query(default=None),
) -> ApiResponse[list[EvalRunRead]]:
    stmt = select(EvalRun).order_by(EvalRun.id.desc())
    if project_id is not None:
        stmt = stmt.where(EvalRun.project_id == project_id)
    rows = (await db.execute(stmt)).scalars().all()
    return ok([EvalRunRead.model_validate(r) for r in rows])


@router.post("", response_model=ApiResponse[EvalRunRead], status_code=status.HTTP_201_CREATED)
async def create_eval_run(
    payload: EvalRunCreate,
    db: DbSession,
) -> ApiResponse[EvalRunRead]:
    run = await create_and_enqueue_eval_run(db, payload)
    return ok(EvalRunRead.model_validate(run))


@router.get("/{run_id}", response_model=ApiResponse[EvalRunDetailRead])
async def get_eval_run(run_id: int, db: DbSession) -> ApiResponse[EvalRunDetailRead]:
    run = await db.get(EvalRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Eval run not found")

    results = (
        await db.execute(
            select(EvalCaseResult)
            .where(EvalCaseResult.run_id == run_id)
            .order_by(EvalCaseResult.case_id.asc(), EvalCaseResult.trial_index.asc())
        )
    ).scalars().all()

    base = EvalRunRead.model_validate(run)
    detail = EvalRunDetailRead(
        **base.model_dump(),
        case_results=[EvalCaseResultRead.model_validate(r) for r in results],
    )
    return ok(detail)


@router.post("/{run_id}/cancel", response_model=ApiResponse[dict[str, str | int]])
async def cancel_eval_run(run_id: int, db: DbSession) -> ApiResponse[dict[str, str | int]]:
    run = await db.get(EvalRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Eval run not found")
    await get_redis().set(cancel_key(run_id), "1", ex=3600)
    run.status = "CANCELLED"
    await db.commit()
    return ok({"run_id": run_id, "status": "CANCELLED"})


@router.post("/{run_id}/rerun", response_model=ApiResponse[dict[str, int | str]])
async def rerun_eval_run(
    run_id: int,
    payload: RerunRequest,
    db: DbSession,
) -> ApiResponse[dict[str, int | str]]:
    run = await db.get(EvalRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Eval run not found")

    await get_redis().delete(cancel_key(run_id))
    stmt = select(EvalCaseResult).where(EvalCaseResult.run_id == run_id)
    if payload.mode == "failed_only":
        stmt = stmt.where(EvalCaseResult.status.in_(["FAILED", "ERROR", "CANCELLED"]))
    targets = (await db.execute(stmt)).scalars().all()
    if not targets:
        return ok({"run_id": run_id, "requeued_count": 0, "mode": payload.mode})

    case_ids = [t.case_id for t in targets]
    cases = {
        c.id: c
        for c in (await db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))).scalars().all()
    }

    queue_tasks: list[dict[str, Any]] = []
    for cr in targets:
        cr.status = "PENDING"
        priority = cases[cr.case_id].priority if cr.case_id in cases else "P1"
        queue_tasks.append(
            {
                "run_id": run_id,
                "case_result_id": cr.id,
                "priority": priority,
                "mode": payload.mode,
                "template_name": payload.template_name,
            }
        )

    run.status = "RUNNING"
    await db.commit()
    await enqueue_case_tasks(get_redis(), queue_tasks)
    return ok({"run_id": run_id, "requeued_count": len(queue_tasks), "mode": payload.mode})


@router.get("/{run_id}/stream")
async def stream_eval_run_progress(run_id: int) -> StreamingResponse:
    async def _event_generator() -> AsyncGenerator[str, None]:
        sub_redis = create_redis_client()
        pubsub = sub_redis.pubsub()
        await pubsub.subscribe(progress_channel(run_id))
        try:
            while True:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg and msg.get("data"):
                    raw = str(msg["data"])
                    yield f"data: {raw}\n\n"
                    parsed = json.loads(raw)
                    if parsed.get("type") == "completed":
                        break
                else:
                    yield ": heartbeat\n\n"
                    await asyncio.sleep(0.2)
        finally:
            await pubsub.unsubscribe(progress_channel(run_id))
            await pubsub.aclose()
            await sub_redis.aclose()

    return StreamingResponse(_event_generator(), media_type="text/event-stream")
