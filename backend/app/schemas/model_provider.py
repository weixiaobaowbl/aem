from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ModelRole = Literal["target", "fast_judge", "strong_judge", "simulator"]


class ModelProviderCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    role: ModelRole
    base_url: str = Field(..., min_length=1, max_length=512)
    api_key: str = Field(..., min_length=1)
    model_id: str = Field(..., min_length=1, max_length=128)
    rpm_limit: int = Field(default=60, ge=1, le=10000)
    price_in_1k: float = Field(default=0.0, ge=0.0)
    price_out_1k: float = Field(default=0.0, ge=0.0)


class ModelProviderUpdate(BaseModel):
    role: ModelRole | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    api_key: str | None = Field(default=None, min_length=1)
    model_id: str | None = Field(default=None, min_length=1, max_length=128)
    rpm_limit: int | None = Field(default=None, ge=1, le=10000)
    price_in_1k: float | None = Field(default=None, ge=0.0)
    price_out_1k: float | None = Field(default=None, ge=0.0)
    is_active: bool | None = None


class ModelProviderRead(BaseModel):
    id: int
    name: str
    role: str
    base_url: str
    api_key_masked: str
    model_id: str
    rpm_limit: int
    price_in_1k: float
    price_out_1k: float
    is_active: bool
    created_at: datetime
