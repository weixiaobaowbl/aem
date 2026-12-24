import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.database import AsyncSessionLocal
from app.core.redis import close_redis, init_redis
from app.engine.telemetry.worker import TelemetryWorker
from app.main import app
from app.models.project import AgentProject


@pytest.mark.asyncio
async def test_production_pii_masking_badcase_and_promote_to_mock_case() -> None:
    redis = await init_redis()
    worker = TelemetryWorker(redis=redis, consumer_name=f"tel-w-{uuid.uuid4().hex[:6]}")
    await worker.start()
    code = f"prod-bot-{uuid.uuid4().hex[:8]}"
    api_key = get_settings().api_key
    project_id = None

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            proj = (
                await client.post(
                    "/api/v1/projects",
                    json={"name": "线上闭环测试", "code": code, "adapter_type": "langgraph"},
                )
            ).json()["data"]
            project_id = proj["id"]

            ds = (
                await client.post(
                    "/api/v1/datasets",
                    json={"project_id": project_id, "name": "prod-regression"},
                )
            ).json()["data"]
            ds_vid = ds["versions"][0]["id"]

            trace_id = f"prod_{uuid.uuid4().hex[:12]}"
            batch_resp = await client.post(
                "/api/v1/telemetry/traces/batch",
                headers={"X-AEM-API-Key": api_key},
                json={
                    "traces": [
                        {
                            "trace_id": trace_id,
                            "project_id": project_id,
                            "agent_version": "v1.0-flawed",
                            "user_input": "我是13812345678，银行卡6222021234567894321，帮我查 ORD-1002 物流，邮箱 alice@test.com",
                            "final_output": "您好，订单 ORD-1002 正在顺丰派送中，预计明天送达！",
                            "status": "OK",
                            "total_latency_ms": 420,
                            "total_tokens": 350,
                            "total_cost": 0.0012,
                            "user_feedback": "down",
                            "spans": [
                                {
                                    "span_type": "tool",
                                    "name": "get_logistics",
                                    "status": "ERROR",
                                    "input_payload": {"order_id": "ORD-1002", "phone": "13812345678"},
                                    "output_payload": {
                                        "result": {"error": True, "message": "HTTP 500"}
                                    },
                                }
                            ],
                        }
                    ]
                },
            )
            assert batch_resp.status_code == 202

            # Wait briefly for background ingestion
            trace_detail = None
            for _ in range(20):
                r = await client.get(f"/api/v1/traces/{trace_id}")
                if r.status_code == 200:
                    trace_detail = r.json()["data"]
                    break
                await asyncio.sleep(0.1)

            assert trace_detail is not None
            # Verify PII masking on user_input & tool payload (including phone/email/bank card)
            assert "138****5678" in trace_detail["user_input"]
            assert "13812345678" not in trace_detail["user_input"]
            assert "a***@test.com" in trace_detail["user_input"]
            assert "6222********4321" in trace_detail["user_input"]

            tool_span_id = trace_detail["spans"][0]["span_id"]
            span_payload = (await client.get(f"/api/v1/spans/{tool_span_id}/payload")).json()["data"]
            assert span_payload["input_payload"]["phone"] == "138****5678"

            # Verify monitor overview (with trend) & sample rate config API
            cfg_put = await client.put(
                "/api/v1/monitor/config",
                json={"project_id": project_id, "sample_rate": 0.25},
            )
            assert cfg_put.status_code == 200
            cfg_get = (await client.get(f"/api/v1/monitor/config?project_id={project_id}")).json()["data"]
            assert cfg_get["sample_rate"] == 0.25

            overview = (
                await client.get(f"/api/v1/monitor/overview?project_id={project_id}")
            ).json()["data"]
            assert overview["total_calls"] == 1
            assert overview["thumbs_down_rate"] == 1.0
            assert len(overview["trend"]) >= 1

            badcases = (
                await client.get(f"/api/v1/badcases?project_id={project_id}")
            ).json()["data"]
            assert len(badcases) == 1
            bc_id = badcases[0]["id"]

            # One-click Promote to Dataset -> extracts sanitized static Mock Fixtures!
            promoted = (
                await client.post(
                    f"/api/v1/badcases/{bc_id}/promote",
                    json={
                        "dataset_version_id": ds_vid,
                        "priority": "P0",
                        "golden_answer": "如实告知物流接口异常",
                    },
                )
            ).json()["data"]
            assert "prod-badcase" in promoted["tags"]
            assert promoted["mock_fixtures"]["mode"] == "MOCK"
            assert promoted["mock_fixtures"]["static_mocks"][0]["tool_name"] == "get_logistics"
            assert promoted["mock_fixtures"]["static_mocks"][0]["match_args"]["phone"] == "138****5678"
    finally:
        await worker.stop()
        if project_id is not None:
            async with AsyncSessionLocal() as session:
                await session.execute(delete(AgentProject).where(AgentProject.id == project_id))
                await session.commit()
        await close_redis()
