import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import delete

from app.core.database import AsyncSessionLocal
from app.core.redis import close_redis, init_redis
from app.engine.scheduler.engine import EvalWorker
from app.main import app
from app.models.evaluation import EvalRun
from app.models.project import AgentProject


@pytest.mark.asyncio
async def test_dual_stream_scheduler_trials_multiturn_and_re_evaluate() -> None:
    redis = await init_redis()
    worker = EvalWorker(redis=redis, consumer_name=f"test-w-{uuid.uuid4().hex[:6]}", concurrency=4)
    await worker.start()
    code = f"sch-bot-{uuid.uuid4().hex[:8]}"

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            proj = (
                await client.post(
                    "/api/v1/projects",
                    json={"name": "调度测试项目", "code": code, "adapter_type": "langgraph"},
                )
            ).json()["data"]

            ver = (
                await client.post(
                    f"/api/v1/projects/{proj['id']}/versions",
                    json={"version_tag": "v1.1-fixed", "model_name": "demo"},
                )
            ).json()["data"]

            ds = (
                await client.post(
                    "/api/v1/datasets",
                    json={"project_id": proj["id"], "name": "调度回归集"},
                )
            ).json()["data"]
            ds_vid = ds["versions"][0]["id"]

            cases = [
                {
                    "title": "P0 查询订单详情",
                    "case_type": "single",
                    "priority": "P0",
                    "input_payload": {"user_input": "帮我查一下 ORD-1001"},
                    "expected_tools": [{"name": "get_order", "args": {"order_id": "ORD-1001"}}],
                    "assertions": [{"path": "$.final_output", "op": "contains", "value": "机械键盘"}],
                },
                {
                    "title": "多轮仅退差价协商与确认",
                    "case_type": "multi",
                    "priority": "P1",
                    "input_payload": {
                        "user_input": "我的 ORD-1002 降价了，我只要仅退差价不退货，退 100 元",
                        "persona": "坚持只退 100 元差价的理性买家",
                        "constraints": ["仅退差价不退货", "金额 100 元"],
                        "max_turns": 4,
                        "allow_confirm": True,
                    },
                    "expected_tools": [
                        {"name": "check_refund_policy"},
                        {"name": "apply_refund", "args": {"order_id": "ORD-1002", "amount": 100.0}},
                    ],
                    "assertions": [
                        {
                            "path": "$.sandbox.orders.ORD-1002.status",
                            "op": "eq",
                            "value": "REFUND_APPLIED",
                        }
                    ],
                },
            ]
            imp = await client.post(
                f"/api/v1/dataset-versions/{ds_vid}/cases/import",
                json={"cases": cases},
            )
            assert imp.status_code == 200

            run_resp = await client.post(
                "/api/v1/eval-runs",
                json={
                    "project_id": proj["id"],
                    "agent_version_id": ver["id"],
                    "dataset_version_id": ds_vid,
                    "trials_per_case": 2,
                },
            )
            assert run_resp.status_code == 201
            run_id = run_resp.json()["data"]["id"]

            # Wait for worker to finish all 4 trials (2 cases * 2 trials)
            detail = None
            for _ in range(50):
                detail = (await client.get(f"/api/v1/eval-runs/{run_id}")).json()["data"]
                if detail["status"] == "COMPLETED":
                    break
                await asyncio.sleep(0.2)

            assert detail is not None
            assert detail["status"] == "COMPLETED"
            assert detail["total_tasks"] == 4
            assert detail["completed_tasks"] == 4
            assert detail["pass_rate"] == 1.0
            assert detail["pass_power_k_rate"] == 1.0
            assert detail["cost_breakdown_json"]["cascade_saved_ratio"] > 0.3

            orig_trace_ids = sorted(cr["trace_id"] for cr in detail["case_results"])
            assert all(orig_trace_ids)

            # Re-evaluate only: must reuse existing trace_ids without re-running agent
            re_resp = await client.post(
                f"/api/v1/eval-runs/{run_id}/rerun",
                json={"mode": "re_evaluate_only"},
            )
            assert re_resp.status_code == 200
            assert re_resp.json()["data"]["requeued_count"] == 4

            for _ in range(50):
                detail_after = (await client.get(f"/api/v1/eval-runs/{run_id}")).json()["data"]
                if detail_after["status"] == "COMPLETED":
                    break
                await asyncio.sleep(0.2)

            assert sorted(cr["trace_id"] for cr in detail_after["case_results"]) == orig_trace_ids
    finally:
        await worker.stop()
        async with AsyncSessionLocal() as session:
            proj_row = (
                await session.execute(delete(EvalRun).where(EvalRun.project_id == proj["id"]))
            )
            _ = proj_row
            await session.execute(delete(AgentProject).where(AgentProject.code == code))
            await session.commit()
        await close_redis()
