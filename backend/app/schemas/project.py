from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    code: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    description: str | None = None
    adapter_type: Literal["langgraph", "http"] = "langgraph"
    endpoint_config: dict[str, Any] | None = None


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    adapter_type: Literal["langgraph", "http"] | None = None
    endpoint_config: dict[str, Any] | None = None


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    code: str
    description: str | None
    adapter_type: str
    endpoint_config: dict[str, Any] | None
    baseline_version_id: int | None
    created_at: datetime


class AgentVersionCreate(BaseModel):
    version_tag: str = Field(..., min_length=1, max_length=64)
    git_commit: str | None = Field(default=None, max_length=64)
    model_name: str = Field(..., min_length=1, max_length=128)
    prompt_snapshot: str | None = None
    config_json: dict[str, Any] | None = None
    set_as_baseline: bool = False


class AgentVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    version_tag: str
    git_commit: str | None
    model_name: str
    prompt_snapshot: str | None
    config_json: dict[str, Any] | None
    created_at: datetime
