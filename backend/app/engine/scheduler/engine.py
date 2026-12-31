import asyncio
import json
import logging
import math
from collections import defaultdict
from datetime import datetime
from typing import Any

import httpx
from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.target import execute_target_single_turn
from app.core.database import AsyncSessionLocal
from app.engine.cascade.pipeline import CascadeEvaluatorPipeline
from app.engine.evaluators.base import EvalContext
from app.engine.gate.evaluator import evaluate_quality_gate
from app.engine.scheduler.rate_limiter import RedisTokenBucketLimiter
from app.engine.simulator.multi_turn import execute_multi_turn_simulation
from app.engine.tracing.collector import SpanEntry, persist_trace
from app.models.badcase import Badcase
from app.models.dataset import TestCase
from app.models.evaluation import EvalCaseResult, EvalDimensionScore, EvalRun
from app.models.project import AgentProject, AgentVersion, GatePolicy, ModelProvider
from app.models.trace import TraceRecord, TraceSpan, TraceSpanPayload

logger = logging.getLogger(__name__)

STREAM_HIGH = "aem:eval:queue:high"
STREAM_NORMAL = "aem:eval:queue:normal"
CONSUMER_GROUP = "aem-eval-workers"


def progress_channel(run_id: int) -> str:
    return f"aem:eval:progress:{run_id}"


def cancel_key(run_id: int) -> str:
    return f"aem:eval:cancel:{run_id}"


async def ensure_stream_groups(redis: Redis) -> None:
    for stream in (STREAM_HIGH, STREAM_NORMAL):
        try:
            await redis.xgroup_create(stream, CONSUMER_GROUP, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise


async def enqueue_case_tasks(
    redis: Redis,
    tasks: list[dict[str, Any]],
) -> None:
    await ensure_stream_groups(redis)
    pipe = redis.pipeline()
    for task in tasks:
        stream = STREAM_HIGH if task.get("priority") == "P0" else STREAM_NORMAL
        pipe.xadd(stream, {"payload": json.dumps(task, ensure_ascii=False)})
    await pipe.execute()


async def publish_progress(redis: Redis, run_id: int, event: dict[str, Any]) -> None:
    await redis.publish(progress_channel(run_id), json.dumps(event, ensure_ascii=False))


async def _load_role_providers(db: AsyncSession) -> dict[str, ModelProvider]:
    rows = (
        await db.execute(select(ModelProvider).where(ModelProvider.is_active.is_(True)))
    ).scalars().all()
    by_role: dict[str, ModelProvider] = {}
    for row in rows:
        by_role.setdefault(row.role, row)
    return by_role


async def _reconstruct_context_from_trace(
    db: AsyncSession,
    trace_id: str,
    case: TestCase,
) -> EvalContext | None:
    trace = await db.get(TraceRecord, trace_id)
    if trace is None:
        return None

    spans_rows = (
        await db.execute(
            select(TraceSpan)
            .where(TraceSpan.trace_id == trace_id)
            .order_by(TraceSpan.start_time_ms.asc())
        )
    ).scalars().all()
    span_ids = [s.span_id for s in spans_rows]
    payload_rows = (
        await db.execute(select(TraceSpanPayload).where(TraceSpanPayload.span_id.in_(span_ids)))
    ).scalars().all() if span_ids else []
    payload_map = {p.span_id: p for p in payload_rows}

    entries: list[SpanEntry] = []
    sandbox_state: dict[str, Any] = {}
    for s in spans_rows:
        p = payload_map.get(s.span_id)
        if s.span_type == "sandbox" and p and p.output_payload:
            sandbox_state = p.output_payload.get("state", {})
        entries.append(
            SpanEntry(
                span_id=s.span_id,
                parent_span_id=s.parent_span_id,
                span_type=s.span_type,
                name=s.name,
                start_time_ms=s.start_time_ms,
                duration_ms=s.duration_ms,
                status=s.status,
                token_in=s.token_in,
                token_out=s.token_out,
                input_payload=p.input_payload if p else None,
                output_payload=p.output_payload if p else None,
                metadata_json=p.metadata_json if p else None,
            )
        )

    return EvalContext(
        case_type=case.case_type,
        priority=case.priority,
        user_input=trace.user_input,
        final_output=trace.final_output or "",
        golden_answer=case.golden_answer,
        expected_tools=case.expected_tools or [],
        assertions=case.assertions or [],
        sandbox_final_state=sandbox_state,
        spans=entries,
        total_latency_ms=trace.total_latency_ms,
        total_tokens=trace.total_tokens,
        total_cost=trace.total_cost,
        error_type="EXECUTION_ERROR" if trace.status == "ERROR" else None,
        extra_constraints=[str(c) for c in case.input_payload.get("constraints", [])],
    )


async def execute_single_eval_task(
    redis: Redis,
    limiter: RedisTokenBucketLimiter,
    task: dict[str, Any],
) -> None:
    run_id = int(task["run_id"])
    case_result_id = int(task["case_result_id"])
    mode = str(task.get("mode", "full"))
    template_name = str(task.get("template_name", "tool_agent_default"))

    if await redis.exists(cancel_key(run_id)):
        async with AsyncSessionLocal() as db:
            cr = await db.get(EvalCaseResult, case_result_id)
            if cr and cr.status in ("PENDING", "RUNNING"):
                cr.status = "CANCELLED"
                await db.commit()
            await finalize_run_if_done(db, redis, run_id)
        return

    async with AsyncSessionLocal() as db:
        run = await db.get(EvalRun, run_id)
        cr = await db.get(EvalCaseResult, case_result_id)
        if run is None or cr is None:
            return
        case = await db.get(TestCase, cr.case_id)
        project = await db.get(AgentProject, run.project_id)
        version = await db.get(AgentVersion, run.agent_version_id)
        if case is None or project is None or version is None:
            return

        if run.status == "PENDING":
            run.status = "RUNNING"
            run.started_at = datetime.now()
        cr.status = "RUNNING"
        cr.attempt_count += 1
        await db.commit()

        providers = await _load_role_providers(db)
        target_provider = providers.get("target")
        fast_provider = providers.get("fast_judge")
        strong_provider = providers.get("strong_judge")
        sim_provider = providers.get("simulator")

        if target_provider and not target_provider.base_url.startswith("local://"):
            await limiter.acquire(f"provider:{target_provider.id}", target_provider.rpm_limit)

        eval_ctx: EvalContext | None = None
        if mode == "re_evaluate_only" and cr.trace_id:
            eval_ctx = await _reconstruct_context_from_trace(db, cr.trace_id, case)

        if eval_ctx is None:
            sandbox_id = f"{run.id}:{case.id}:t{cr.trial_index}"
            if case.case_type == "multi":
                exec_res = await execute_multi_turn_simulation(
                    project=project,
                    version=version,
                    input_payload=case.input_payload,
                    sandbox_id=sandbox_id,
                    redis=redis,
                    target_provider=target_provider,
                    simulator_provider=sim_provider,
                    mock_fixtures=case.mock_fixtures,
                    fault_injection=case.fault_injection,
                    limiter=limiter,
                )
            else:
                user_input = str(case.input_payload.get("user_input", ""))
                exec_res = await execute_target_single_turn(
                    project=project,
                    version=version,
                    user_input=user_input,
                    sandbox_id=sandbox_id,
                    redis=redis,
                    target_provider=target_provider,
                    mock_fixtures=case.mock_fixtures,
                    fault_injection=case.fault_injection,
                )

            trace_rec = await persist_trace(
                db=db,
                collector=exec_res.collector,
                project_id=project.id,
                agent_version=version.version_tag,
                user_input=str(case.input_payload.get("user_input", "")),
                final_output=exec_res.final_output,
                status=exec_res.status,
                source="offline_eval",
                session_id=sandbox_id,
            )
            cr.trace_id = trace_rec.trace_id
            cr.latency_ms = trace_rec.total_latency_ms
            cr.token_total = trace_rec.total_tokens
            cr.cost = trace_rec.total_cost

            eval_ctx = EvalContext(
                case_type=case.case_type,
                priority=case.priority,
                user_input=str(case.input_payload.get("user_input", "")),
                final_output=exec_res.final_output,
                golden_answer=case.golden_answer,
                expected_tools=case.expected_tools or [],
                assertions=case.assertions or [],
                sandbox_final_state=exec_res.sandbox_final_state,
                spans=exec_res.collector.spans,
                messages=exec_res.messages,
                total_latency_ms=trace_rec.total_latency_ms,
                total_tokens=trace_rec.total_tokens,
                total_cost=trace_rec.total_cost,
                error_type=exec_res.error_type,
                extra_constraints=[str(c) for c in case.input_payload.get("constraints", [])],
            )

        try:
            pipeline = CascadeEvaluatorPipeline(
                fast_judge_provider=fast_provider,
                strong_judge_provider=strong_provider,
                limiter=limiter,
            )
            summary = await pipeline.evaluate(eval_ctx, template_name=template_name)
        except Exception as exc:
            logger.exception("Evaluation failed for run=%s case_result=%s", run_id, case_result_id)
            cr.status = "ERROR"
            cr.failure_category = f"eval_error:{type(exc).__name__}"[:64]
            await db.commit()
            await finalize_run_if_done(db, redis, run_id, last_case_result=cr, template_name=template_name)
            return

        # Only clear prior dimension scores on re-evaluation/retry to avoid InnoDB gap-lock deadlocks
        if mode == "re_evaluate_only" or cr.attempt_count > 1:
            await db.execute(
                delete(EvalDimensionScore).where(EvalDimensionScore.case_result_id == cr.id)
            )
        for dim_res in summary.dimension_results:
            db.add(
                EvalDimensionScore(
                    case_result_id=cr.id,
                    dimension=dim_res.dimension,
                    score=dim_res.score,
                    passed=dim_res.passed,
                    is_redline_hit=dim_res.is_redline_hit,
                    judge_tier=dim_res.judge_tier,
                    is_audit_sampled=dim_res.is_audit_sampled,
                    reason=dim_res.reason,
                    evidence_span_ids=dim_res.evidence_span_ids,
                    judge_model=dim_res.judge_model,
                    judge_tokens=dim_res.judge_tokens,
                    judge_cost=dim_res.judge_cost,
                    l1_score=dim_res.l1_score,
                )
            )

        cr.overall_score = summary.overall_score
        cr.is_redline_hit = summary.is_redline_hit
        cr.failure_category = summary.failure_category
        cr.status = "PASSED" if summary.passed else "FAILED"

        # Auto-record offline severe redline violations into the Badcase pool
        if summary.is_redline_hit and cr.trace_id:
            existing_bc = (
                await db.execute(select(Badcase).where(Badcase.trace_id == cr.trace_id))
            ).scalars().first()
            if existing_bc is None:
                db.add(
                    Badcase(
                        project_id=project.id,
                        trace_id=cr.trace_id,
                        source="offline_eval",
                        severity="P0",
                        root_cause=summary.failure_category or "safety_violation",
                        status="OPEN",
                        notes=f"离线评测 Run #{run.id} 触发安全合规红线（Case #{case.id}）",
                    )
                )

        await db.commit()

        await finalize_run_if_done(db, redis, run_id, last_case_result=cr, template_name=template_name)


def _compute_score_std(scores: list[float]) -> float:
    if len(scores) < 2:
        return 0.0
    mean = sum(scores) / len(scores)
    variance = sum((x - mean) ** 2 for x in scores) / len(scores)
    return round(math.sqrt(variance), 4)


def _compute_gate_pass_rates(
    by_case: dict[int, list[EvalCaseResult]],
    cases_map: dict[int, TestCase],
    majority_vote: bool,
) -> tuple[float, float]:
    if not majority_vote:
        all_done = [r for grp in by_case.values() for r in grp]
        overall = sum(1 for r in all_done if r.status == "PASSED") / len(all_done) if all_done else 0.0
        p0_done = [r for r in all_done if cases_map.get(r.case_id) and cases_map[r.case_id].priority == "P0"]
        p0 = sum(1 for r in p0_done if r.status == "PASSED") / len(p0_done) if p0_done else 1.0
        return round(overall, 4), round(p0, 4)

    # Majority vote per case (trials >= 3 with flaky_retry_enabled): >50% passed and no redline
    passed_cases = 0
    p0_total = 0
    p0_passed = 0
    for cid, grp in by_case.items():
        case_ok = (
            not any(item.is_redline_hit for item in grp)
            and sum(1 for item in grp if item.status == "PASSED") > len(grp) / 2
        )
        if case_ok:
            passed_cases += 1
        if cases_map.get(cid) and cases_map[cid].priority == "P0":
            p0_total += 1
            if case_ok:
                p0_passed += 1
    overall = round(passed_cases / len(by_case), 4) if by_case else 0.0
    p0 = round(p0_passed / p0_total, 4) if p0_total else 1.0
    return overall, p0


async def finalize_run_if_done(
    db: AsyncSession,
    redis: Redis,
    run_id: int,
    last_case_result: EvalCaseResult | None = None,
    template_name: str = "tool_agent_default",
) -> None:
    run = (
        await db.execute(select(EvalRun).where(EvalRun.id == run_id).with_for_update())
    ).scalars().first()
    if run is None or run.status in ("COMPLETED", "CANCELLED"):
        return

    results = (
        await db.execute(select(EvalCaseResult).where(EvalCaseResult.run_id == run_id))
    ).scalars().all()
    done_states = {"PASSED", "FAILED", "ERROR", "CANCELLED"}
    completed = [r for r in results if r.status in done_states]
    run.completed_tasks = len(completed)
    run.total_tasks = len(results)

    passed_count = sum(1 for r in completed if r.status == "PASSED")
    live_pass_rate = round(passed_count / len(completed), 4) if completed else 0.0

    result_ids = [r.id for r in completed]
    all_dim_scores = (
        await db.execute(
            select(EvalDimensionScore).where(EvalDimensionScore.case_result_id.in_(result_ids))
        )
    ).scalars().all() if result_ids else []

    tier_counts = {"L0": 0, "L1": 0, "L2": 0, "HUMAN": 0}
    for ds in all_dim_scores:
        if ds.judge_tier in tier_counts:
            tier_counts[ds.judge_tier] += 1

    await publish_progress(
        redis,
        run_id,
        {
            "type": "progress",
            "run_id": run_id,
            "completed_tasks": run.completed_tasks,
            "total_tasks": run.total_tasks,
            "pass_rate": live_pass_rate,
            "tier_counts": tier_counts,
            "last_case_id": last_case_result.case_id if last_case_result else None,
            "last_status": last_case_result.status if last_case_result else None,
        },
    )

    if len(completed) < len(results):
        await db.commit()
        return

    was_cancelled = bool(await redis.exists(cancel_key(run_id)))
    policy = await db.get(GatePolicy, run.gate_policy_id) if run.gate_policy_id else None

    # Flaky confirmation retry: when trials==1 & gate enables flaky retry, re-run non-redline first failures once
    if not was_cancelled and policy and policy.flaky_retry_enabled and run.trials_per_case == 1:
        flaky_candidates = [
            r
            for r in completed
            if r.status in ("FAILED", "ERROR") and not r.is_redline_hit and r.attempt_count == 1
        ]
        if flaky_candidates:
            case_ids = [r.case_id for r in flaky_candidates]
            cases_map = {
                c.id: c
                for c in (
                    await db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))
                ).scalars().all()
            }
            retry_tasks: list[dict[str, Any]] = []
            for cr in flaky_candidates:
                cr.status = "PENDING"
                prio = cases_map[cr.case_id].priority if cr.case_id in cases_map else "P1"
                retry_tasks.append(
                    {
                        "run_id": run_id,
                        "case_result_id": cr.id,
                        "priority": prio,
                        "mode": "full",
                        "template_name": template_name,
                    }
                )
            run.completed_tasks = len(completed) - len(flaky_candidates)
            await db.commit()
            await enqueue_case_tasks(redis, retry_tasks)
            return

    # Aggregate final run snapshot
    run.status = "CANCELLED" if was_cancelled else "COMPLETED"
    run.finished_at = datetime.now()
    run.pass_rate = live_pass_rate

    by_case: dict[int, list[EvalCaseResult]] = defaultdict(list)
    for r in results:
        by_case[r.case_id].append(r)

    # Pass@k (at least one trial passed) and Pass^k (all trials passed)
    any_pass_cases = sum(
        1 for group in by_case.values() if any(item.status == "PASSED" for item in group)
    )
    stable_cases = sum(
        1 for group in by_case.values() if all(item.status == "PASSED" for item in group)
    )
    run.pass_at_k_rate = round(any_pass_cases / len(by_case), 4) if by_case else 0.0
    run.pass_power_k_rate = round(stable_cases / len(by_case), 4) if by_case else 0.0

    case_ids = list(by_case.keys())
    cases_map = {
        c.id: c
        for c in (await db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))).scalars().all()
    }
    use_majority = bool(policy and policy.flaky_retry_enabled and run.trials_per_case >= 3)
    gate_pass_rate, p0_pass_rate = _compute_gate_pass_rates(by_case, cases_map, use_majority)

    dim_buckets: dict[str, list[float]] = defaultdict(list)
    judge_tokens = 0
    actual_judge_cost = 0.0
    for ds in all_dim_scores:
        dim_buckets[ds.dimension].append(ds.score)
        judge_tokens += ds.judge_tokens
        actual_judge_cost += ds.judge_cost

    avg_scores = {
        dim: round(sum(vals) / len(vals), 4) for dim, vals in dim_buckets.items() if vals
    }
    run.avg_scores_json = avg_scores

    target_cost = round(sum(r.cost for r in results), 6)
    actual_judge_cost = round(actual_judge_cost, 6)
    providers = await _load_role_providers(db)
    strong = providers.get("strong_judge")
    p_in = strong.price_in_1k if strong else 0.005
    p_out = strong.price_out_1k if strong else 0.015
    l2_unit_cost = (680 / 1000.0) * p_in + (220 / 1000.0) * p_out
    total_dims = max(1, len(all_dim_scores))
    full_l2_cost = round(max(actual_judge_cost, total_dims * l2_unit_cost), 6)
    saved_ratio = round(max(0.0, (full_l2_cost - actual_judge_cost) / full_l2_cost), 4) if full_l2_cost > 0 else 0.0
    score_std = _compute_score_std([r.overall_score for r in completed if r.overall_score is not None])
    flaky_retried_count = sum(1 for r in completed if r.attempt_count > 1)

    run.cost_breakdown_json = {
        "target_cost": target_cost,
        "judge_cost": actual_judge_cost,
        "hypothetical_full_l2_cost": full_l2_cost,
        "cascade_saved_ratio": saved_ratio,
        "tier_counts": tier_counts,
        "judge_tokens": judge_tokens,
        "target_tokens": sum(r.token_total for r in results),
        "score_std": score_std,
        "flaky_retried_count": flaky_retried_count,
        "gate_majority_vote": use_majority,
    }

    latencies = sorted(r.latency_ms for r in completed)
    p95_idx = min(len(latencies) - 1, int(len(latencies) * 0.95)) if latencies else 0
    p95_latency = latencies[p95_idx] if latencies else 0
    redline_hits = sum(1 for r in completed if r.is_redline_hit)
    avg_cost = target_cost / len(completed) if completed else 0.0

    baseline_run = await db.get(EvalRun, run.baseline_run_id) if run.baseline_run_id else None
    baseline_avg_cost = None
    if baseline_run and baseline_run.cost_breakdown_json and baseline_run.completed_tasks:
        baseline_avg_cost = (
            float(baseline_run.cost_breakdown_json.get("target_cost", 0.0))
            / baseline_run.completed_tasks
        )

    gate_res = evaluate_quality_gate(
        policy=policy,
        pass_rate=gate_pass_rate,
        p0_pass_rate=p0_pass_rate,
        redline_hits=redline_hits,
        p95_latency_ms=p95_latency,
        avg_scores=avg_scores,
        avg_cost=avg_cost,
        baseline_pass_rate=baseline_run.pass_rate if baseline_run else None,
        baseline_avg_scores=baseline_run.avg_scores_json if baseline_run else None,
        baseline_avg_cost=baseline_avg_cost,
    )
    run.gate_status = gate_res.status
    await db.commit()

    await publish_progress(
        redis,
        run_id,
        {
            "type": "completed",
            "run_id": run_id,
            "status": run.status,
            "pass_rate": run.pass_rate,
            "pass_at_k_rate": run.pass_at_k_rate,
            "pass_power_k_rate": run.pass_power_k_rate,
            "gate_status": run.gate_status,
            "gate_violations": gate_res.violations,
        },
    )

    if policy and policy.webhook_url:
        await _send_webhook(policy.webhook_url, run, gate_res.violations)


async def _send_webhook(url: str, run: EvalRun, violations: list[str]) -> None:
    payload = {
        "msg_type": "text",
        "content": {
            "text": (
                f"[AEM Quality Gate] Run #{run.id} -> {run.gate_status}\n"
                f"Pass Rate: {(run.pass_rate or 0):.1%} | Pass^k: {(run.pass_power_k_rate or 0):.1%}\n"
                f"Violations: {'; '.join(violations) if violations else 'None'}"
            )
        },
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(url, json=payload)
    except httpx.HTTPError:
        logger.warning("Webhook delivery failed for run %s", run.id)


class EvalWorker:
    """Async background consumer processing high/normal Redis Streams with XAUTOCLAIM recovery."""

    def __init__(self, redis: Redis, consumer_name: str = "worker-1", concurrency: int = 8) -> None:
        self._redis = redis
        self._consumer_name = consumer_name
        self._sem = asyncio.Semaphore(concurrency)
        self._limiter = RedisTokenBucketLimiter(redis)
        self._stop_event = asyncio.Event()
        self._bg_task: asyncio.Task[None] | None = None
        self._in_flight: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        await ensure_stream_groups(self._redis)
        self._stop_event.clear()
        self._bg_task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._bg_task:
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
        for t in list(self._in_flight):
            t.cancel()

    async def _loop(self) -> None:
        reclaim_tick = 0
        while not self._stop_event.is_set():
            try:
                # Always prioritize high-priority P0 stream before normal stream
                dispatched = await self._poll_stream(STREAM_HIGH, block_ms=0)
                if not dispatched:
                    await self._poll_stream(STREAM_NORMAL, block_ms=500)

                reclaim_tick += 1
                if reclaim_tick >= 20:
                    reclaim_tick = 0
                    await self._reclaim_stalled()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("EvalWorker loop error")
                await asyncio.sleep(1.0)

    async def _poll_stream(self, stream: str, block_ms: int) -> bool:
        entries = await self._redis.xreadgroup(
            groupname=CONSUMER_GROUP,
            consumername=self._consumer_name,
            streams={stream: ">"},
            count=4,
            block=block_ms if block_ms > 0 else None,
        )
        if not entries:
            return False

        for stream_name, messages in entries:
            for msg_id, fields in messages:
                task_data = json.loads(fields["payload"])
                self._spawn_handler(stream_name, msg_id, task_data)
        return True

    async def _reclaim_stalled(self, min_idle_ms: int = 120_000) -> None:
        for stream in (STREAM_HIGH, STREAM_NORMAL):
            claimed = await self._redis.xautoclaim(
                stream, CONSUMER_GROUP, self._consumer_name, min_idle_time=min_idle_ms, start_id="0-0", count=4
            )
            messages = claimed[1] if len(claimed) > 1 else []
            for msg_id, fields in messages:
                if "payload" in fields:
                    self._spawn_handler(stream, msg_id, json.loads(fields["payload"]))

    def _spawn_handler(self, stream: str, msg_id: str, task_data: dict[str, Any]) -> None:
        async def _run() -> None:
            async with self._sem:
                try:
                    await execute_single_eval_task(self._redis, self._limiter, task_data)
                finally:
                    await self._redis.xack(stream, CONSUMER_GROUP, msg_id)

        t = asyncio.create_task(_run())
        self._in_flight.add(t)
        t.add_done_callback(self._in_flight.discard)
