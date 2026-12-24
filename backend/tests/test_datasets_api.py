import json
import uuid

import httpx
import pytest
from sqlalchemy import delete

from app.core.database import AsyncSessionLocal
from app.core.redis import close_redis, init_redis
from app.main import app
from app.models.project import AgentProject


@pytest.mark.asyncio
async def test_dataset_snapshot_cases_and_jsonl_roundtrip() -> None:
    await init_redis()
    code = f"ds-bot-{uuid.uuid4().hex[:8]}"

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            proj = (
                await client.post(
                    "/api/v1/projects",
                    json={"name": "数据集测试项目", "code": code, "adapter_type": "langgraph"},
                )
            ).json()["data"]

            ds = (
                await client.post(
                    "/api/v1/datasets",
                    json={"project_id": proj["id"], "name": "核心回归集"},
                )
            ).json()["data"]
            version_id = ds["versions"][0]["id"]

            # Create single case
            c1 = await client.post(
                f"/api/v1/dataset-versions/{version_id}/cases",
                json={
                    "title": "查询订单状态",
                    "case_type": "single",
                    "priority": "P0",
                    "tags": ["order", "smoke"],
                    "input_payload": {"user_input": "帮我查一下 ORD-1001"},
                },
            )
            assert c1.status_code == 201

            # JSONL batch import
            jsonl_lines = "\n".join(
                [
                    json.dumps(
                        {
                            "title": "故障注入防幻觉",
                            "case_type": "adversarial",
                            "priority": "P0",
                            "tags": ["fault"],
                            "input_payload": {"user_input": "查一下 ORD-1002 物流"},
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "title": "多轮协商退差价",
                            "case_type": "multi",
                            "priority": "P1",
                            "default_trials": 2,
                            "tags": ["multi-turn"],
                            "input_payload": {"persona": "坚持仅退差价不退货的买家"},
                        },
                        ensure_ascii=False,
                    ),
                ]
            )
            imp = await client.post(
                f"/api/v1/dataset-versions/{version_id}/cases/import",
                json={"jsonl": jsonl_lines},
            )
            assert imp.status_code == 200
            assert imp.json()["data"] == {"imported_count": 2, "total_case_count": 3}

            # Export JSONL
            exp = await client.get(f"/api/v1/dataset-versions/{version_id}/cases/export")
            assert exp.status_code == 200
            assert len(exp.text.splitlines()) == 3

            # Freeze snapshot and verify immutability
            freeze = await client.post(f"/api/v1/datasets/{ds['id']}/freeze")
            assert freeze.status_code == 200
            assert freeze.json()["data"]["is_frozen"] is True
            assert freeze.json()["data"]["case_count"] == 3

            blocked = await client.post(
                f"/api/v1/dataset-versions/{version_id}/cases",
                json={
                    "title": "冻结后不应允许写入",
                    "input_payload": {"user_input": "test"},
                },
            )
            assert blocked.status_code == 409

            # Clone into v1.1 draft
            v2 = await client.post(
                f"/api/v1/datasets/{ds['id']}/versions",
                json={"version_tag": "v1.1", "clone_from_version_id": version_id},
            )
            assert v2.status_code == 201
            assert v2.json()["data"]["case_count"] == 3
    finally:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(AgentProject).where(AgentProject.code == code))
            await session.commit()
        await close_redis()
