from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.database import DbSession
from app.models.project import AgentProject, AgentVersion
from app.schemas.common import ApiResponse, ok
from app.schemas.project import (
    AgentVersionCreate,
    AgentVersionRead,
    ProjectCreate,
    ProjectRead,
    ProjectUpdate,
)

router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("", response_model=ApiResponse[list[ProjectRead]])
async def list_projects(db: DbSession) -> ApiResponse[list[ProjectRead]]:
    result = await db.execute(select(AgentProject).order_by(AgentProject.id.desc()))
    items = [ProjectRead.model_validate(row) for row in result.scalars().all()]
    return ok(items)


@router.post("", response_model=ApiResponse[ProjectRead], status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: ProjectCreate,
    db: DbSession,
) -> ApiResponse[ProjectRead]:
    project = AgentProject(**payload.model_dump())
    db.add(project)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Project code '{payload.code}' already exists",
        ) from exc
    await db.refresh(project)
    return ok(ProjectRead.model_validate(project))


@router.put("/{project_id}", response_model=ApiResponse[ProjectRead])
async def update_project(
    project_id: int,
    payload: ProjectUpdate,
    db: DbSession,
) -> ApiResponse[ProjectRead]:
    project = await db.get(AgentProject, project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(project, field, value)
    await db.commit()
    await db.refresh(project)
    return ok(ProjectRead.model_validate(project))


@router.get("/{project_id}/versions", response_model=ApiResponse[list[AgentVersionRead]])
async def list_versions(
    project_id: int,
    db: DbSession,
) -> ApiResponse[list[AgentVersionRead]]:
    result = await db.execute(
        select(AgentVersion)
        .where(AgentVersion.project_id == project_id)
        .order_by(AgentVersion.id.desc())
    )
    items = [AgentVersionRead.model_validate(row) for row in result.scalars().all()]
    return ok(items)


@router.post(
    "/{project_id}/versions",
    response_model=ApiResponse[AgentVersionRead],
    status_code=status.HTTP_201_CREATED,
)
async def create_version(
    project_id: int,
    payload: AgentVersionCreate,
    db: DbSession,
) -> ApiResponse[AgentVersionRead]:
    project = await db.get(AgentProject, project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    version_data = payload.model_dump(exclude={"set_as_baseline"})
    version = AgentVersion(project_id=project_id, **version_data)
    db.add(version)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Version '{payload.version_tag}' already exists for this project",
        ) from exc

    if payload.set_as_baseline:
        project.baseline_version_id = version.id

    await db.commit()
    await db.refresh(version)
    return ok(AgentVersionRead.model_validate(version))


class BaselineUpdateRequest(BaseModel):
    version_id: int


@router.patch("/{project_id}/baseline", response_model=ApiResponse[ProjectRead])
async def set_project_baseline(
    project_id: int,
    payload: BaselineUpdateRequest,
    db: DbSession,
) -> ApiResponse[ProjectRead]:
    project = await db.get(AgentProject, project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    version = await db.get(AgentVersion, payload.version_id)
    if version is None or version.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Version not found")

    project.baseline_version_id = version.id
    await db.commit()
    await db.refresh(project)
    return ok(ProjectRead.model_validate(project))


@router.put("/{project_id}", response_model=ApiResponse[ProjectRead])
async def update_project(
    project_id: int,
    payload: ProjectUpdate,
    db: DbSession,
) -> ApiResponse[ProjectRead]:
    project = await db.get(AgentProject, project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(project, field, value)
    await db.commit()
    await db.refresh(project)
    return ok(ProjectRead.model_validate(project))
