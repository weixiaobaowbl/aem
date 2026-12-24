import time

import httpx
from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.database import DbSession
from app.core.security import decrypt_secret, encrypt_secret, mask_secret
from app.models.project import ModelProvider
from app.schemas.common import ApiResponse, ok
from app.schemas.model_provider import (
    ModelProviderCreate,
    ModelProviderRead,
    ModelProviderUpdate,
)

router = APIRouter(prefix="/models", tags=["models"])


def _to_read(model: ModelProvider) -> ModelProviderRead:
    plaintext_key = decrypt_secret(model.api_key_encrypted)
    return ModelProviderRead(
        id=model.id,
        name=model.name,
        role=model.role,
        base_url=model.base_url,
        api_key_masked=mask_secret(plaintext_key),
        model_id=model.model_id,
        rpm_limit=model.rpm_limit,
        price_in_1k=model.price_in_1k,
        price_out_1k=model.price_out_1k,
        is_active=model.is_active,
        created_at=model.created_at,
    )


@router.get("", response_model=ApiResponse[list[ModelProviderRead]])
async def list_models(db: DbSession) -> ApiResponse[list[ModelProviderRead]]:
    result = await db.execute(select(ModelProvider).order_by(ModelProvider.id.desc()))
    items = [_to_read(row) for row in result.scalars().all()]
    return ok(items)


@router.post("", response_model=ApiResponse[ModelProviderRead], status_code=status.HTTP_201_CREATED)
async def create_model(
    payload: ModelProviderCreate,
    db: DbSession,
) -> ApiResponse[ModelProviderRead]:
    data = payload.model_dump(exclude={"api_key"})
    provider = ModelProvider(**data, api_key_encrypted=encrypt_secret(payload.api_key))
    db.add(provider)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Model provider '{payload.name}' already exists",
        ) from exc
    await db.refresh(provider)
    return ok(_to_read(provider))


@router.put("/{model_id}", response_model=ApiResponse[ModelProviderRead])
async def update_model(
    model_id: int,
    payload: ModelProviderUpdate,
    db: DbSession,
) -> ApiResponse[ModelProviderRead]:
    provider = await db.get(ModelProvider, model_id)
    if provider is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Model not found")

    updates = payload.model_dump(exclude_unset=True)
    if "api_key" in updates:
        provider.api_key_encrypted = encrypt_secret(updates.pop("api_key"))
    for field, value in updates.items():
        setattr(provider, field, value)

    await db.commit()
    await db.refresh(provider)
    return ok(_to_read(provider))


@router.post("/{model_id}/health-check", response_model=ApiResponse[dict[str, str | int]])
async def check_model_health(
    model_id: int,
    db: DbSession,
) -> ApiResponse[dict[str, str | int]]:
    provider = await db.get(ModelProvider, model_id)
    if provider is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Model not found")

    started = time.perf_counter()
    if provider.base_url.startswith("local://"):
        return ok(
            {
                "provider": provider.name,
                "http_status": 200,
                "reachable": "ok",
                "latency_ms": max(1, int((time.perf_counter() - started) * 1000)),
                "detail": "内置本地零成本模拟引擎就绪",
            }
        )

    api_key = decrypt_secret(provider.api_key_encrypted)
    url = f"{provider.base_url.rstrip('/')}/models"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})
        latency_ms = int((time.perf_counter() - started) * 1000)
        return ok(
            {
                "provider": provider.name,
                "http_status": resp.status_code,
                "reachable": "ok" if resp.status_code < 500 else "error",
                "latency_ms": latency_ms,
                "detail": f"HTTP {resp.status_code}",
            }
        )
    except httpx.HTTPError as exc:
        return ok(
            {
                "provider": provider.name,
                "http_status": 0,
                "reachable": "error",
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "detail": str(exc)[:180],
            }
        )
