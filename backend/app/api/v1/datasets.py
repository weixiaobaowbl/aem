import json

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.core.database import DbSession
from app.models.dataset import Dataset, DatasetVersion, TestCase
from app.models.project import AgentProject
from app.schemas.common import ApiResponse, ok
from app.schemas.dataset import (
    CasesImportRequest,
    CasesImportResult,
    DatasetCreate,
    DatasetRead,
    DatasetVersionCreate,
    DatasetVersionRead,
    FreezeDatasetRequest,
    TestCaseCreate,
    TestCaseRead,
    TestCaseUpdate,
)

router = APIRouter(tags=["datasets"])


async def _get_mutable_version(db: DbSession, version_id: int) -> DatasetVersion:
    version = await db.get(DatasetVersion, version_id)
    if version is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Dataset version not found"
        )
    if version.is_frozen:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Dataset version is frozen and cannot be modified",
        )
    return version


async def _sync_case_count(db: DbSession, version: DatasetVersion) -> int:
    count_stmt = select(func.count(TestCase.id)).where(TestCase.dataset_version_id == version.id)
    version.case_count = int((await db.execute(count_stmt)).scalar_one())
    return version.case_count


def _parse_import_cases(payload: CasesImportRequest) -> list[TestCaseCreate]:
    if payload.cases:
        return payload.cases
    if not payload.jsonl:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provide either 'jsonl' or 'cases'",
        )

    parsed: list[TestCaseCreate] = []
    for line_no, raw_line in enumerate(payload.jsonl.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            parsed.append(TestCaseCreate.model_validate(obj))
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid JSONL at line {line_no}: {exc}",
            ) from exc
    return parsed


@router.get("/datasets", response_model=ApiResponse[list[DatasetRead]])
async def list_datasets(
    db: DbSession,
    project_id: int | None = Query(default=None),
) -> ApiResponse[list[DatasetRead]]:
    stmt = select(Dataset).options(selectinload(Dataset.versions)).order_by(Dataset.id.desc())
    if project_id is not None:
        stmt = stmt.where(Dataset.project_id == project_id)
    rows = (await db.execute(stmt)).scalars().all()
    return ok([DatasetRead.model_validate(row) for row in rows])


@router.post("/datasets", response_model=ApiResponse[DatasetRead], status_code=status.HTTP_201_CREATED)
async def create_dataset(payload: DatasetCreate, db: DbSession) -> ApiResponse[DatasetRead]:
    project = await db.get(AgentProject, payload.project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    dataset = Dataset(
        project_id=payload.project_id,
        name=payload.name,
        description=payload.description,
    )
    db.add(dataset)
    await db.flush()

    initial_version = DatasetVersion(
        dataset_id=dataset.id,
        version_tag=payload.initial_version_tag,
        is_frozen=False,
        case_count=0,
    )
    db.add(initial_version)
    await db.commit()

    stmt = select(Dataset).options(selectinload(Dataset.versions)).where(Dataset.id == dataset.id)
    created = (await db.execute(stmt)).scalar_one()
    return ok(DatasetRead.model_validate(created))


@router.post(
    "/datasets/{dataset_id}/versions",
    response_model=ApiResponse[DatasetVersionRead],
    status_code=status.HTTP_201_CREATED,
)
async def create_dataset_version(
    dataset_id: int,
    payload: DatasetVersionCreate,
    db: DbSession,
) -> ApiResponse[DatasetVersionRead]:
    dataset = await db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found")

    version = DatasetVersion(
        dataset_id=dataset_id,
        version_tag=payload.version_tag,
        is_frozen=False,
        case_count=0,
    )
    db.add(version)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Version '{payload.version_tag}' already exists",
        ) from exc

    if payload.clone_from_version_id is not None:
        source_stmt = select(TestCase).where(
            TestCase.dataset_version_id == payload.clone_from_version_id
        )
        source_cases = (await db.execute(source_stmt)).scalars().all()
        for src in source_cases:
            db.add(
                TestCase(
                    dataset_version_id=version.id,
                    title=src.title,
                    case_type=src.case_type,
                    priority=src.priority,
                    default_trials=src.default_trials,
                    tags=src.tags,
                    input_payload=src.input_payload,
                    mock_fixtures=src.mock_fixtures,
                    fault_injection=src.fault_injection,
                    expected_tools=src.expected_tools,
                    assertions=src.assertions,
                    golden_answer=src.golden_answer,
                    source_badcase_id=src.source_badcase_id,
                )
            )
        version.case_count = len(source_cases)

    await db.commit()
    await db.refresh(version)
    return ok(DatasetVersionRead.model_validate(version))


@router.post("/datasets/{dataset_id}/freeze", response_model=ApiResponse[DatasetVersionRead])
async def freeze_dataset(
    dataset_id: int,
    db: DbSession,
    payload: FreezeDatasetRequest | None = None,
) -> ApiResponse[DatasetVersionRead]:
    target_id = payload.version_id if payload else None
    if target_id is not None:
        version = await db.get(DatasetVersion, target_id)
    else:
        stmt = (
            select(DatasetVersion)
            .where(DatasetVersion.dataset_id == dataset_id, DatasetVersion.is_frozen.is_(False))
            .order_by(DatasetVersion.id.desc())
        )
        version = (await db.execute(stmt)).scalars().first()

    if version is None or version.dataset_id != dataset_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Unfrozen dataset version not found"
        )

    version.is_frozen = True
    await _sync_case_count(db, version)
    await db.commit()
    await db.refresh(version)
    return ok(DatasetVersionRead.model_validate(version))


@router.get("/dataset-versions/{version_id}/cases", response_model=ApiResponse[list[TestCaseRead]])
async def list_cases(
    version_id: int,
    db: DbSession,
    priority: str | None = Query(default=None),
    case_type: str | None = Query(default=None),
    tag: str | None = Query(default=None),
) -> ApiResponse[list[TestCaseRead]]:
    stmt = (
        select(TestCase)
        .where(TestCase.dataset_version_id == version_id)
        .order_by(TestCase.id.asc())
    )
    if priority:
        stmt = stmt.where(TestCase.priority == priority)
    if case_type:
        stmt = stmt.where(TestCase.case_type == case_type)

    rows = (await db.execute(stmt)).scalars().all()
    if tag:
        rows = [row for row in rows if row.tags and tag in row.tags]
    return ok([TestCaseRead.model_validate(row) for row in rows])


@router.post(
    "/dataset-versions/{version_id}/cases",
    response_model=ApiResponse[TestCaseRead],
    status_code=status.HTTP_201_CREATED,
)
async def create_case(
    version_id: int,
    payload: TestCaseCreate,
    db: DbSession,
) -> ApiResponse[TestCaseRead]:
    version = await _get_mutable_version(db, version_id)
    case = TestCase(dataset_version_id=version_id, **payload.model_dump())
    db.add(case)
    await db.flush()
    await _sync_case_count(db, version)
    await db.commit()
    await db.refresh(case)
    return ok(TestCaseRead.model_validate(case))


@router.put(
    "/dataset-versions/{version_id}/cases/{case_id}",
    response_model=ApiResponse[TestCaseRead],
)
async def update_case(
    version_id: int,
    case_id: int,
    payload: TestCaseUpdate,
    db: DbSession,
) -> ApiResponse[TestCaseRead]:
    await _get_mutable_version(db, version_id)
    case = await db.get(TestCase, case_id)
    if case is None or case.dataset_version_id != version_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Test case not found")

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(case, field, value)

    await db.commit()
    await db.refresh(case)
    return ok(TestCaseRead.model_validate(case))


@router.delete(
    "/dataset-versions/{version_id}/cases/{case_id}",
    response_model=ApiResponse[dict[str, int]],
)
async def delete_case(
    version_id: int,
    case_id: int,
    db: DbSession,
) -> ApiResponse[dict[str, int]]:
    version = await _get_mutable_version(db, version_id)
    case = await db.get(TestCase, case_id)
    if case is None or case.dataset_version_id != version_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Test case not found")

    await db.delete(case)
    await db.flush()
    remaining = await _sync_case_count(db, version)
    await db.commit()
    return ok({"deleted_id": case_id, "remaining_cases": remaining})


@router.post(
    "/dataset-versions/{version_id}/cases/import",
    response_model=ApiResponse[CasesImportResult],
)
async def import_cases(
    version_id: int,
    payload: CasesImportRequest,
    db: DbSession,
) -> ApiResponse[CasesImportResult]:
    version = await _get_mutable_version(db, version_id)
    cases = _parse_import_cases(payload)
    for item in cases:
        db.add(TestCase(dataset_version_id=version_id, **item.model_dump()))
    await db.flush()
    total = await _sync_case_count(db, version)
    await db.commit()
    return ok(CasesImportResult(imported_count=len(cases), total_case_count=total))


@router.get("/dataset-versions/{version_id}/cases/export")
async def export_cases(
    version_id: int,
    db: DbSession,
    export_format: str = Query(default="jsonl", alias="format"),
) -> Response:
    stmt = (
        select(TestCase)
        .where(TestCase.dataset_version_id == version_id)
        .order_by(TestCase.id.asc())
    )
    rows = (await db.execute(stmt)).scalars().all()
    serialized = [TestCaseRead.model_validate(r).model_dump(mode="json") for r in rows]

    if export_format == "json":
        return Response(
            content=json.dumps(serialized, ensure_ascii=False, indent=2),
            media_type="application/json",
        )
    lines = [json.dumps(item, ensure_ascii=False) for item in serialized]
    return Response(content="\n".join(lines), media_type="application/x-ndjson")
