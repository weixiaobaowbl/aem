import asyncio
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.api.v1.eval_runs import EvalRunCreate, create_and_enqueue_eval_run
from app.core.database import AsyncSessionLocal, DbSession
from app.core.security import require_api_key
from app.models.dataset import Dataset, DatasetVersion
from app.models.evaluation import EvalRun
from app.models.project import AgentProject, AgentVersion, GatePolicy
from app.schemas.common import ApiResponse, ok

router = APIRouter(tags=["gates-ci"])


class GatePolicyCreate(BaseModel):
    project_id: int
    name: str = Field(..., min_length=1, max_length=128)
    absolute_rules: dict[str, Any] = Field(
        default_factory=lambda: {
            "min_p0_pass_rate": 1.0,
            "max_redline_hits": 0,
            "min_pass_rate": 0.85,
            "max_p95_latency_ms": 8000,
        }
    )
    regression_rules: dict[str, Any] = Field(
        default_factory=lambda: {
            "max_pass_rate_drop": 0.03,
            "max_dimension_drop": 0.05,
            "max_cost_increase_ratio": 0.20,
        }
    )
    flaky_retry_enabled: bool = True
    webhook_url: str | None = None


class GatePolicyUpdate(BaseModel):
    name: str | None = None
    absolute_rules: dict[str, Any] | None = None
    regression_rules: dict[str, Any] | None = None
    flaky_retry_enabled: bool | None = None
    webhook_url: str | None = None


class GatePolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    absolute_rules: dict[str, Any]
    regression_rules: dict[str, Any]
    flaky_retry_enabled: bool
    webhook_url: str | None
    created_at: datetime


class CITriggerRequest(BaseModel):
    project_code: str
    version_tag: str
    dataset_name: str
    gate_name: str | None = None
    trials_per_case: int = Field(default=1, ge=1, le=5)
    wait: bool = True
    timeout_seconds: int = Field(default=60, ge=5, le=300)


@router.get("/gates", response_model=ApiResponse[list[GatePolicyRead]])
async def list_gates(
    db: DbSession,
    project_id: int | None = Query(default=None),
) -> ApiResponse[list[GatePolicyRead]]:
    stmt = select(GatePolicy).order_by(GatePolicy.id.desc())
    if project_id is not None:
        stmt = stmt.where(GatePolicy.project_id == project_id)
    rows = (await db.execute(stmt)).scalars().all()
    return ok([GatePolicyRead.model_validate(r) for r in rows])


@router.post("/gates", response_model=ApiResponse[GatePolicyRead], status_code=status.HTTP_201_CREATED)
async def create_gate(payload: GatePolicyCreate, db: DbSession) -> ApiResponse[GatePolicyRead]:
    project = await db.get(AgentProject, payload.project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    policy = GatePolicy(**payload.model_dump())
    db.add(policy)
    await db.commit()
    await db.refresh(policy)
    return ok(GatePolicyRead.model_validate(policy))


@router.put("/gates/{gate_id}", response_model=ApiResponse[GatePolicyRead])
async def update_gate(
    gate_id: int,
    payload: GatePolicyUpdate,
    db: DbSession,
) -> ApiResponse[GatePolicyRead]:
    policy = await db.get(GatePolicy, gate_id)
    if policy is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gate policy not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(policy, field, value)
    await db.commit()
    await db.refresh(policy)
    return ok(GatePolicyRead.model_validate(policy))


@router.post(
    "/ci/trigger",
    response_model=ApiResponse[dict[str, Any]],
    dependencies=[Depends(require_api_key)],
)
async def ci_trigger_eval(payload: CITriggerRequest, db: DbSession) -> ApiResponse[dict[str, Any]]:
    project = (
        await db.execute(select(AgentProject).where(AgentProject.code == payload.project_code))
    ).scalars().first()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    version = (
        await db.execute(
            select(AgentVersion).where(
                AgentVersion.project_id == project.id,
                AgentVersion.version_tag == payload.version_tag,
            )
        )
    ).scalars().first()
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent version not found")

    dataset = (
        await db.execute(
            select(Dataset).where(
                Dataset.project_id == project.id,
                Dataset.name == payload.dataset_name,
            )
        )
    ).scalars().first()
    if dataset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found")

    ds_ver = (
        await db.execute(
            select(DatasetVersion)
            .where(DatasetVersion.dataset_id == dataset.id)
            .order_by(DatasetVersion.id.desc())
        )
    ).scalars().first()
    if ds_ver is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset version not found")

    gate_policy_id: int | None = None
    if payload.gate_name:
        gate = (
            await db.execute(
                select(GatePolicy).where(
                    GatePolicy.project_id == project.id,
                    GatePolicy.name == payload.gate_name,
                )
            )
        ).scalars().first()
        if gate is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gate policy not found")
        gate_policy_id = gate.id

    # Auto-link baseline run if project has a baseline version
    baseline_run_id: int | None = None
    if project.baseline_version_id and project.baseline_version_id != version.id:
        base_run = (
            await db.execute(
                select(EvalRun)
                .where(
                    EvalRun.project_id == project.id,
                    EvalRun.agent_version_id == project.baseline_version_id,
                    EvalRun.status == "COMPLETED",
                )
                .order_by(EvalRun.id.desc())
            )
        ).scalars().first()
        if base_run is not None:
            baseline_run_id = base_run.id

    run = await create_and_enqueue_eval_run(
        db,
        EvalRunCreate(
            project_id=project.id,
            agent_version_id=version.id,
            dataset_version_id=ds_ver.id,
            baseline_run_id=baseline_run_id,
            gate_policy_id=gate_policy_id,
            trials_per_case=payload.trials_per_case,
            trigger_source="ci",
        ),
    )

    run_id = run.id
    if payload.wait:
        deadline = asyncio.get_running_loop().time() + payload.timeout_seconds
        while asyncio.get_running_loop().time() < deadline:
            # Use fresh session so MySQL REPEATABLE READ sees worker commits
            async with AsyncSessionLocal() as poll_db:
                refreshed = await poll_db.get(EvalRun, run_id)
            if refreshed and refreshed.status in ("COMPLETED", "CANCELLED"):
                run = refreshed
                break
            await asyncio.sleep(0.25)

    return ok(
        {
            "run_id": run.id,
            "status": run.status,
            "gate_status": run.gate_status,
            "pass_rate": run.pass_rate,
            "pass_at_k_rate": run.pass_at_k_rate,
            "pass_power_k_rate": run.pass_power_k_rate,
            "avg_scores": run.avg_scores_json,
            "cost_breakdown": run.cost_breakdown_json,
            "report_url": f"/evaluations?runId={run.id}",
        }
    )
