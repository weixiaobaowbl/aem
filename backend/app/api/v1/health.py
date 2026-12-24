from fastapi import APIRouter
from sqlalchemy import text

from app.core.database import DbSession
from app.core.redis import get_redis
from app.schemas.common import ApiResponse, ok

router = APIRouter(tags=["health"])


@router.get("/health", response_model=ApiResponse[dict[str, str]])
async def health_check(db: DbSession) -> ApiResponse[dict[str, str]]:
    await db.execute(text("SELECT 1"))
    redis_pong = await get_redis().ping()
    return ok(
        {
            "status": "healthy",
            "mysql": "ok",
            "redis": "ok" if redis_pong else "error",
        }
    )
