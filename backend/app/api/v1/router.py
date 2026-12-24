from fastapi import APIRouter

from app.api.v1.datasets import router as datasets_router
from app.api.v1.eval_runs import router as eval_runs_router
from app.api.v1.gates import router as gates_router
from app.api.v1.health import router as health_router
from app.api.v1.models import router as models_router
from app.api.v1.projects import router as projects_router
from app.api.v1.reports import router as reports_router
from app.api.v1.telemetry import router as telemetry_router
from app.api.v1.traces import router as traces_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health_router)
api_v1_router.include_router(projects_router)
api_v1_router.include_router(models_router)
api_v1_router.include_router(datasets_router)
api_v1_router.include_router(eval_runs_router)
api_v1_router.include_router(reports_router)
api_v1_router.include_router(gates_router)
api_v1_router.include_router(telemetry_router)
api_v1_router.include_router(traces_router)
