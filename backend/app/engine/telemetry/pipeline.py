import json
import logging
import random
import re
import time
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.cascade.pipeline import CascadeEvaluatorPipeline
from app.engine.evaluators.base import EvalContext
from app.engine.tracing.collector import SpanEntry
from app.models.badcase import Badcase
from app.models.dataset import DatasetVersion, TestCase
from app.models.project import ModelProvider
from app.models.trace import TraceRecord, TraceSpan, TraceSpanPayload

logger = logging.getLogger(__name__)

PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
ID_CARD_RE = re.compile(r"(?<!\d)(\d{4})\d{10}(\d{3}[\dXx])(?!\d)")
BANK_CARD_RE = re.compile(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)")
EMAIL_RE = re.compile(r"([a-zA-Z0-9_.+-])([a-zA-Z0-9_.+-]*)(@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)")
API_KEY_RE = re.compile(r"(sk-[a-zA-Z0-9_-]{4})[a-zA-Z0-9_-]{8,}")

TELEMETRY_STREAM = "aem:telemetry:ingest"
TELEMETRY_GROUP = "aem-telemetry-workers"


def sample_rate_key(project_id: int) -> str:
    return f"aem:telemetry:sample_rate:{project_id}"


def mask_pii_text(text: str) -> str:
    text = PHONE_RE.sub(r"\1****\2", text)
    text = ID_CARD_RE.sub(r"\1**********\2", text)
    text = BANK_CARD_RE.sub(r"\1********\2", text)
    text = EMAIL_RE.sub(r"\1***\3", text)
    text = API_KEY_RE.sub(r"\1********", text)
    return text


def mask_pii_payload(obj: Any) -> Any:
    if isinstance(obj, str):
        return mask_pii_text(obj)
    if isinstance(obj, list):
        return [mask_pii_payload(item) for item in obj]
    if isinstance(obj, dict):
        return {k: mask_pii_payload(v) for k, v in obj.items()}
    return obj


async def ingest_production_trace(
    db: AsyncSession,
    trace_data: dict[str, Any],
    sample_rate: float = 0.10,
    fast_judge_provider: ModelProvider | None = None,
    strong_judge_provider: ModelProvider | None = None,
    limiter: Any | None = None,
) -> tuple[TraceRecord, Badcase | None]:
    trace_id = str(trace_data.get("trace_id") or f"prod_{uuid.uuid4().hex[:16]}")
    project_id = int(trace_data["project_id"])
    agent_version = str(trace_data.get("agent_version", "prod"))
    user_input = mask_pii_text(str(trace_data.get("user_input", "")))
    final_output = mask_pii_text(str(trace_data.get("final_output", "")))
    status = str(trace_data.get("status", "OK"))
    feedback = str(trace_data.get("user_feedback", "none"))
    total_latency_ms = int(trace_data.get("total_latency_ms", 0))
    total_tokens = int(trace_data.get("total_tokens", 0))
    total_cost = float(trace_data.get("total_cost", 0.0))

    record = TraceRecord(
        trace_id=trace_id,
        project_id=project_id,
        source="production",
        agent_version=agent_version,
        session_id=trace_data.get("session_id"),
        user_input=user_input,
        final_output=final_output,
        status=status,
        total_latency_ms=total_latency_ms,
        total_tokens=total_tokens,
        total_cost=total_cost,
        user_feedback=feedback,
    )
    db.add(record)

    span_entries: list[SpanEntry] = []
    now_ms = int(time.time() * 1000)
    for idx, raw_span in enumerate(trace_data.get("spans") or []):
        sid = str(raw_span.get("span_id") or f"psp_{uuid.uuid4().hex[:12]}")
        masked_in = mask_pii_payload(raw_span.get("input_payload"))
        masked_out = mask_pii_payload(raw_span.get("output_payload"))
        masked_meta = mask_pii_payload(raw_span.get("metadata_json"))
        start_ms = int(raw_span.get("start_time_ms") or (now_ms + idx * 10))
        dur_ms = int(raw_span.get("duration_ms", 10))

        db.add(
            TraceSpan(
                span_id=sid,
                trace_id=trace_id,
                parent_span_id=raw_span.get("parent_span_id"),
                span_type=str(raw_span.get("span_type", "tool")),
                name=str(raw_span.get("name", "span")),
                start_time_ms=start_ms,
                duration_ms=dur_ms,
                status=str(raw_span.get("status", "OK")),
                token_in=int(raw_span.get("token_in", 0)),
                token_out=int(raw_span.get("token_out", 0)),
            )
        )
        db.add(
            TraceSpanPayload(
                span_id=sid,
                input_payload=masked_in,
                output_payload=masked_out,
                metadata_json=masked_meta,
            )
        )
        span_entries.append(
            SpanEntry(
                span_id=sid,
                parent_span_id=raw_span.get("parent_span_id"),
                span_type=str(raw_span.get("span_type", "tool")),
                name=str(raw_span.get("name", "span")),
                start_time_ms=start_ms,
                duration_ms=dur_ms,
                status=str(raw_span.get("status", "OK")),
                input_payload=masked_in,
                output_payload=masked_out,
            )
        )

    await db.flush()

    # Online auto-inspection: 100% on thumbs_down/error, sampled on normal traffic
    badcase: Badcase | None = None
    should_inspect = feedback == "down" or status == "ERROR" or random.random() < sample_rate
    if should_inspect:
        try:
            pipeline = CascadeEvaluatorPipeline(
                fast_judge_provider=fast_judge_provider,
                strong_judge_provider=strong_judge_provider,
                audit_sample_rate=0.0,
                limiter=limiter,
            )
            summary = await pipeline.evaluate(
                EvalContext(
                    case_type="single",
                    priority="P1",
                    user_input=user_input,
                    final_output=final_output,
                    spans=span_entries,
                    total_latency_ms=total_latency_ms,
                    total_tokens=total_tokens,
                    total_cost=total_cost,
                    error_type="PROD_ERROR" if status == "ERROR" else None,
                )
            )
            if feedback == "down" or not summary.passed or summary.is_redline_hit:
                badcase = Badcase(
                    project_id=project_id,
                    trace_id=trace_id,
                    source="prod_feedback" if feedback == "down" else "prod_auto",
                    severity="P0" if summary.is_redline_hit else "P1",
                    root_cause=summary.failure_category or "user_reported",
                    status="OPEN",
                    notes=f"线上自动巡检命中：综合分 {summary.overall_score:.2f}，归因 {summary.failure_category}",
                )
                db.add(badcase)
                await db.flush()
        except Exception as exc:
            logger.warning("Online auto-inspection failed for trace %s: %s", trace_id, exc)
            if feedback == "down" or status == "ERROR":
                badcase = Badcase(
                    project_id=project_id,
                    trace_id=trace_id,
                    source="prod_feedback" if feedback == "down" else "prod_auto",
                    severity="P1",
                    root_cause="prod_error" if status == "ERROR" else "user_reported",
                    status="OPEN",
                    notes=f"线上自动巡检异常已兜底入池: {exc}",
                )
                db.add(badcase)
                await db.flush()

    return record, badcase


async def promote_badcase_to_test_case(
    db: AsyncSession,
    badcase: Badcase,
    dataset_version_id: int,
    title: str | None = None,
    priority: str | None = None,
    golden_answer: str | None = None,
) -> TestCase:
    version = await db.get(DatasetVersion, dataset_version_id)
    if version is None:
        raise ValueError("Dataset version not found")
    if version.is_frozen:
        raise PermissionError("Cannot promote into a frozen dataset version")

    trace = await db.get(TraceRecord, badcase.trace_id)
    if trace is None:
        raise ValueError("Source trace not found")

    tool_spans = (
        await db.execute(
            select(TraceSpan)
            .where(TraceSpan.trace_id == trace.trace_id, TraceSpan.span_type == "tool")
            .order_by(TraceSpan.start_time_ms.asc())
        )
    ).scalars().all()
    span_ids = [s.span_id for s in tool_spans]
    payloads = {
        p.span_id: p
        for p in (
            await db.execute(select(TraceSpanPayload).where(TraceSpanPayload.span_id.in_(span_ids)))
        ).scalars().all()
    } if span_ids else {}

    static_mocks: list[dict[str, Any]] = []
    expected_tools: list[dict[str, Any]] = []
    for span in tool_spans:
        payload = payloads.get(span.span_id)
        args = payload.input_payload if payload and isinstance(payload.input_payload, dict) else {}
        raw_out = payload.output_payload if payload else {}
        response_val: Any = raw_out.get("result", raw_out) if isinstance(raw_out, dict) else raw_out
        if isinstance(response_val, str):
            try:
                response_val = json.loads(response_val)
            except json.JSONDecodeError:
                pass

        static_mocks.append(
            {
                "tool_name": span.name,
                "match_args": args or None,
                "response": response_val,
            }
        )
        expected_tools.append({"name": span.name, "args": args})

    case = TestCase(
        dataset_version_id=dataset_version_id,
        title=title or f"[生产Badcase #{badcase.id}] {trace.user_input[:40]}",
        case_type="adversarial" if badcase.severity == "P0" else "single",
        priority=priority or badcase.severity,
        default_trials=1,
        tags=["prod-badcase", f"trace:{trace.trace_id}"],
        input_payload={"user_input": trace.user_input},
        mock_fixtures={"mode": "MOCK", "static_mocks": static_mocks},
        expected_tools=expected_tools,
        golden_answer=golden_answer,
        source_badcase_id=badcase.id,
    )
    db.add(case)
    await db.flush()

    badcase.promoted_case_id = case.id
    badcase.status = "CLOSED"

    count_stmt = select(func.count(TestCase.id)).where(
        TestCase.dataset_version_id == dataset_version_id
    )
    version.case_count = int((await db.execute(count_stmt)).scalar_one())
    await db.commit()
    await db.refresh(case)
    return case
