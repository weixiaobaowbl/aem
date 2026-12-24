import uuid

import httpx
import pytest
from sqlalchemy import delete

from app.core.database import AsyncSessionLocal
from app.core.redis import close_redis, init_redis
from app.main import app
from app.models.project import AgentProject, ModelProvider


@pytest.mark.asyncio
async def test_health_projects_and_models_end_to_end() -> None:
    await init_redis()
    suffix = uuid.uuid4().hex[:8]
    project_code = f"test-bot-{suffix}"
    model_name = f"test-model-{suffix}"

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health_resp = await client.get("/api/v1/health")
            assert health_resp.status_code == 200
            assert health_resp.json()["data"] == {
                "status": "healthy",
                "mysql": "ok",
                "redis": "ok",
            }

            proj_resp = await client.post(
                "/api/v1/projects",
                json={
                    "name": "测试电商客服",
                    "code": project_code,
                    "adapter_type": "langgraph",
                },
            )
            assert proj_resp.status_code == 201
            project_id = proj_resp.json()["data"]["id"]

            ver_resp = await client.post(
                f"/api/v1/projects/{project_id}/versions",
                json={
                    "version_tag": "v1.0-flawed",
                    "model_name": "deepseek-chat",
                    "set_as_baseline": True,
                },
            )
            assert ver_resp.status_code == 201
            version_id = ver_resp.json()["data"]["id"]

            list_proj_resp = await client.get("/api/v1/projects")
            created_proj = next(
                item for item in list_proj_resp.json()["data"] if item["id"] == project_id
            )
            assert created_proj["baseline_version_id"] == version_id

            model_resp = await client.post(
                "/api/v1/models",
                json={
                    "name": model_name,
                    "role": "fast_judge",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-secret-test-key-9999",
                    "model_id": "deepseek-chat",
                    "rpm_limit": 120,
                },
            )
            assert model_resp.status_code == 201
            assert model_resp.json()["data"]["api_key_masked"] == "sk-s****9999"
    finally:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(AgentProject).where(AgentProject.code == project_code))
            await session.execute(delete(ModelProvider).where(ModelProvider.name == model_name))
            await session.commit()
        await close_redis()
