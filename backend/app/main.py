from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.database import engine
from app.core.redis import close_redis, init_redis
from app.engine.scheduler.engine import EvalWorker
from app.engine.telemetry.worker import TelemetryWorker


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    redis = await init_redis()
    eval_worker = EvalWorker(redis=redis)
    telemetry_worker = TelemetryWorker(redis=redis)
    await eval_worker.start()
    await telemetry_worker.start()
    try:
        yield
    finally:
        await telemetry_worker.stop()
        await eval_worker.stop()
        await close_redis()
        await engine.dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=f"{settings.app_name} API",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_v1_router)
    return app


app = create_app()
