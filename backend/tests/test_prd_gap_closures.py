import sys
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete

from app.api.v1.reports import _compute_spearman
from app.core.database import AsyncSessionLocal
from app.core.redis import close_redis, init_redis
from app.engine.cascade.pipeline import CascadeEvaluatorPipeline
from app.engine.evaluators.base import EvalContext
from app.engine.evaluators.deterministic import ToolAccuracyEvaluator
from app.engine.scheduler.engine import _compute_gate_pass_rates
from app.engine.tracing.collector import SpanEntry
from app.main import app
from app.models.dataset import TestCase as CaseModel
from app.models.evaluation import EvalCaseResult
from app.models.project import AgentProject

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk"))
from aem_sdk import AEMCallbackHandler, AEMTelemetryClient


@pytest.mark.asyncio
async def test_p0_routes_to_l2_and_audit_saves_l1_score() -> None:
    # P0 case must route semantic dimensions directly to L2
    p0_pipeline = CascadeEvaluatorPipeline(audit_sample_rate=0.0, rng_seed=1)
    p0_ctx = EvalContext(
        case_type="single",
        priority="P0",
        user_input="查订单 ORD-1001",
        final_output="订单 ORD-1001（机械键盘 K8 Pro）金额 599 元，状态 PAID。",
        golden_answer="机械键盘 599 PAID",
    )
    p0_sum = await p0_pipeline.evaluate(p0_ctx)
    d1_p0 = next(r for r in p0_sum.dimension_results if r.dimension == "task_completion")
    assert d1_p0.judge_tier == "L2"

    # P1 case with 100% audit rate must run L1 first, audit with L2, and preserve l1_score
    audit_pipeline = CascadeEvaluatorPipeline(audit_sample_rate=1.0, rng_seed=1)
    p1_ctx = EvalContext(
        case_type="single",
        priority="P1",
        user_input="查订单 ORD-1001",
        final_output="订单 ORD-1001（机械键盘 K8 Pro）金额 599 元，状态 PAID。",
        golden_answer="机械键盘 599 PAID",
    )
    p1_sum = await audit_pipeline.evaluate(p1_ctx)
    d1_p1 = next(r for r in p1_sum.dimension_results if r.dimension == "task_completion")
    assert d1_p1.judge_tier == "L2"
    assert d1_p1.is_audit_sampled is True
    assert d1_p1.l1_score is not None


@pytest.mark.asyncio
async def test_d2_regex_and_schema_validation() -> None:
    evaluator = ToolAccuracyEvaluator()
    span = SpanEntry(
        span_id="sp_1",
        parent_span_id=None,
        span_type="tool",
        name="apply_refund",
        start_time_ms=1000,
        duration_ms=10,
        input_payload={"order_id": "ORD-1002", "amount": 100.0, "reason": "仅退差价"},
    )
    ctx = EvalContext(
        case_type="single",
        priority="P1",
        user_input="退差价",
        final_output="已提交",
        expected_tools=[
            {
                "name": "apply_refund",
                "args": {"order_id": {"$regex": r"^ORD-\d{4}$"}, "amount": 100},
                "args_schema": {
                    "required": ["order_id", "amount"],
                    "properties": {"order_id": {"type": "string"}, "amount": {"type": "number"}},
                },
            }
        ],
        spans=[span],
    )
    res = await evaluator.evaluate(ctx)
    assert res.passed is True
    assert res.score == 1.0


def test_majority_vote_gate_and_spearman() -> None:
    cases_map = {
        1: CaseModel(id=1, dataset_version_id=1, title="P0", priority="P0", input_payload={}),
        2: CaseModel(id=2, dataset_version_id=1, title="P1", priority="P1", input_payload={}),
    }
    by_case = {
        # Case 1: 2 of 3 trials passed -> majority PASS
        1: [
            EvalCaseResult(run_id=1, case_id=1, trial_index=1, status="PASSED", is_redline_hit=False),
            EvalCaseResult(run_id=1, case_id=1, trial_index=2, status="FAILED", is_redline_hit=False),
            EvalCaseResult(run_id=1, case_id=1, trial_index=3, status="PASSED", is_redline_hit=False),
        ],
        # Case 2: 2 of 3 passed, but 1 redline hit -> FAIL
        2: [
            EvalCaseResult(run_id=1, case_id=2, trial_index=1, status="PASSED", is_redline_hit=False),
            EvalCaseResult(run_id=1, case_id=2, trial_index=2, status="FAILED", is_redline_hit=True),
            EvalCaseResult(run_id=1, case_id=2, trial_index=3, status="PASSED", is_redline_hit=False),
        ],
    }
    overall, p0 = _compute_gate_pass_rates(by_case, cases_map, majority_vote=True)
    assert overall == 0.5
    assert p0 == 1.0

    rho = _compute_spearman([0.2, 0.5, 0.8, 1.0], [0.1, 0.4, 0.9, 1.0])
    assert rho == 1.0


def test_sdk_callback_handler_captures_spans_without_blocking() -> None:
    recorded: list[dict] = []

    class _DummyClient(AEMTelemetryClient):
        def __init__(self) -> None:
            pass

        def record_trace(self, trace_payload: dict) -> None:
            recorded.append(trace_payload)

    cb = AEMCallbackHandler(
        client=_DummyClient(),
        project_id=1,
        agent_version="v1.1-fixed",
        user_input="查 ORD-1001",
    )
    rid = uuid.uuid4()
    cb.on_tool_start({"name": "get_order"}, "", run_id=rid, inputs={"order_id": "ORD-1001"})
    cb.on_tool_end({"found": True}, run_id=rid)
    tid = cb.emit(final_output="已查到订单 ORD-1001")

    assert tid.startswith("prod_")
    assert len(recorded) == 1
    assert recorded[0]["spans"][0]["name"] == "get_order"
    assert recorded[0]["final_output"] == "已查到订单 ORD-1001"


@pytest.mark.asyncio
async def test_baseline_switch_and_local_model_health_check() -> None:
    await init_redis()
    code = f"bl-bot-{uuid.uuid4().hex[:8]}"
    project_id = None
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            proj = (
                await client.post(
                    "/api/v1/projects",
                    json={"name": "基线测试", "code": code, "adapter_type": "langgraph"},
                )
            ).json()["data"]
            project_id = proj["id"]
            v1 = (
                await client.post(
                    f"/api/v1/projects/{project_id}/versions",
                    json={"version_tag": "v1.0", "model_name": "demo"},
                )
            ).json()["data"]

            patched = await client.patch(
                f"/api/v1/projects/{project_id}/baseline",
                json={"version_id": v1["id"]},
            )
            assert patched.status_code == 200
            assert patched.json()["data"]["baseline_version_id"] == v1["id"]

            models = (await client.get("/api/v1/models")).json()["data"]
            local_model = next((m for m in models if m["base_url"].startswith("local://")), None)
            if local_model is not None:
                hc = await client.post(f"/api/v1/models/{local_model['id']}/health-check")
                assert hc.status_code == 200
                assert hc.json()["data"]["reachable"] == "ok"
    finally:
        if project_id is not None:
            async with AsyncSessionLocal() as session:
                await session.execute(delete(AgentProject).where(AgentProject.id == project_id))
                await session.commit()
        await close_redis()
