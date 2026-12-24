import uuid

import httpx
import pytest
from sqlalchemy import delete

from app.adapters.target import execute_target_single_turn
from app.core.database import AsyncSessionLocal
from app.core.redis import close_redis, create_redis_client, init_redis
from app.engine.tracing.collector import persist_trace
from app.main import app
from app.models.project import AgentProject, AgentVersion


@pytest.mark.asyncio
async def test_trace_capture_split_payload_and_recursion_limit() -> None:
    await init_redis()
    redis = create_redis_client()
    code = f"tr-bot-{uuid.uuid4().hex[:8]}"

    try:
        async with AsyncSessionLocal() as db:
            project = AgentProject(name="Trace测试", code=code, adapter_type="langgraph")
            db.add(project)
            await db.flush()
            v1 = AgentVersion(project_id=project.id, version_tag="v1.0-flawed", model_name="demo")
            v2 = AgentVersion(project_id=project.id, version_tag="v1.1-fixed", model_name="demo")
            db.add_all([v1, v2])
            await db.commit()

            # Run v1.1-fixed normal logistics query with span capture
            res_ok = await execute_target_single_turn(
                project=project,
                version=v2,
                user_input="帮我查一下 ORD-1002 的物流",
                sandbox_id=f"tr:{uuid.uuid4().hex[:8]}",
                redis=redis,
            )
            assert res_ok.status == "OK"
            assert "京东物流" in res_ok.final_output
            assert any(s.span_type == "tool" and s.name == "get_logistics" for s in res_ok.collector.spans)

            await persist_trace(
                db=db,
                collector=res_ok.collector,
                project_id=project.id,
                agent_version=v2.version_tag,
                user_input="帮我查一下 ORD-1002 的物流",
                final_output=res_ok.final_output,
                status=res_ok.status,
            )
            await db.commit()

            # Run v1.0-flawed infinite retry loop -> triggers LangGraph recursion_limit
            res_loop = await execute_target_single_turn(
                project=project,
                version=v1,
                user_input="ORD-1001 故障请重试查询",
                sandbox_id=f"tr:{uuid.uuid4().hex[:8]}",
                redis=redis,
                recursion_limit=6,
            )
            assert res_loop.status == "ERROR"
            assert res_loop.error_type == "RECURSION_LIMIT_EXCEEDED"

        # Verify split Trace & Span Payload API
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            detail_resp = await client.get(f"/api/v1/traces/{res_ok.collector.trace_id}")
            assert detail_resp.status_code == 200
            detail = detail_resp.json()["data"]
            assert len(detail["spans"]) >= 4

            tool_span = next(s for s in detail["spans"] if s["span_type"] == "tool")
            payload_resp = await client.get(f"/api/v1/spans/{tool_span['span_id']}/payload")
            assert payload_resp.status_code == 200
            assert "京东物流" in str(payload_resp.json()["data"]["output_payload"])
    finally:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(AgentProject).where(AgentProject.code == code))
            await session.commit()
        await redis.aclose()
        await close_redis()
