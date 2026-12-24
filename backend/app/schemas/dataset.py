from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CaseType = Literal["single", "multi", "adversarial"]
Priority = Literal["P0", "P1", "P2"]


class DatasetCreate(BaseModel):
    project_id: int
    name: str = Field(..., min_length=1, max_length=128)
    description: str | None = None
    initial_version_tag: str = Field(default="v1.0", min_length=1, max_length=64)


class DatasetVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    dataset_id: int
    version_tag: str
    is_frozen: bool
    case_count: int
    created_at: datetime


class DatasetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    description: str | None
    created_at: datetime
    versions: list[DatasetVersionRead] = Field(default_factory=list)


class DatasetVersionCreate(BaseModel):
    version_tag: str = Field(..., min_length=1, max_length=64)
    clone_from_version_id: int | None = None


class FreezeDatasetRequest(BaseModel):
    version_id: int | None = None


class TestCaseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=256)
    case_type: CaseType = "single"
    priority: Priority = "P1"
    default_trials: int = Field(default=1, ge=1, le=10)
    tags: list[str] = Field(default_factory=list)
    input_payload: dict[str, Any]
    mock_fixtures: dict[str, Any] | None = None
    fault_injection: dict[str, Any] | None = None
    expected_tools: list[dict[str, Any]] | None = None
    assertions: list[dict[str, Any]] | None = None
    golden_answer: str | None = None
    source_badcase_id: int | None = None


class TestCaseUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=256)
    case_type: CaseType | None = None
    priority: Priority | None = None
    default_trials: int | None = Field(default=None, ge=1, le=10)
    tags: list[str] | None = None
    input_payload: dict[str, Any] | None = None
    mock_fixtures: dict[str, Any] | None = None
    fault_injection: dict[str, Any] | None = None
    expected_tools: list[dict[str, Any]] | None = None
    assertions: list[dict[str, Any]] | None = None
    golden_answer: str | None = None


class TestCaseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    dataset_version_id: int
    title: str
    case_type: str
    priority: str
    default_trials: int
    tags: list[str] | None
    input_payload: dict[str, Any]
    mock_fixtures: dict[str, Any] | None
    fault_injection: dict[str, Any] | None
    expected_tools: list[dict[str, Any]] | None
    assertions: list[dict[str, Any]] | None
    golden_answer: str | None
    source_badcase_id: int | None
    created_at: datetime


class CasesImportRequest(BaseModel):
    jsonl: str | None = None
    cases: list[TestCaseCreate] | None = None


class CasesImportResult(BaseModel):
    imported_count: int
    total_case_count: int
