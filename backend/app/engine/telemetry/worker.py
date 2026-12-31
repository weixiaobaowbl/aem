import asyncio
import json
import logging
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.engine.scheduler.rate_limiter import RedisTokenBucketLimiter
from app.engine.telemetry.pipeline import (
    TELEMETRY_GROUP,
    TELEMETRY_STREAM,
    ingest_production_trace,
    sample_rate_key,
)
from app.models.project import ModelProvider

logger = logging.getLogger(__name__)


async def ensure_telemetry_group(redis: Redis) -> None:
    try:
        await redis.xgroup_create(TELEMETRY_STREAM, TELEMETRY_GROUP, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


class TelemetryWorker:
    """Consumes production traces from Redis Stream with PII masking, auto-inspection & XAUTOCLAIM."""

    def __init__(self, redis: Redis, consumer_name: str = "telemetry-w1") -> None:
        self._redis = redis
        self._consumer_name = consumer_name
        self._limiter = RedisTokenBucketLimiter(redis)
        self._stop_event = asyncio.Event()
        self._bg_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await ensure_telemetry_group(self._redis)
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

    async def _loop(self) -> None:
        reclaim_tick = 0
        while not self._stop_event.is_set():
            try:
                entries = await self._redis.xreadgroup(
                    groupname=TELEMETRY_GROUP,
                    consumername=self._consumer_name,
                    streams={TELEMETRY_STREAM: ">"},
                    count=20,
                    block=500,
                )
                if entries:
                    await self._handle_entries(entries)

                reclaim_tick += 1
                if reclaim_tick >= 20:
                    reclaim_tick = 0
                    await self._reclaim_stalled()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("TelemetryWorker loop error")
                await asyncio.sleep(1.0)

    async def _handle_entries(self, entries: list[Any]) -> None:
        for stream_name, messages in entries:
            for msg_id, fields in messages:
                if "payload" not in fields:
                    await self._redis.xack(stream_name, TELEMETRY_GROUP, msg_id)
                    continue
                await self._process_message(stream_name, msg_id, json.loads(fields["payload"]))

    async def _process_message(
        self, stream_name: str, msg_id: str, trace_data: dict[str, Any]
    ) -> None:
        project_id = int(trace_data["project_id"])
        raw_rate = await self._redis.get(sample_rate_key(project_id))
        sample_rate = float(raw_rate) if raw_rate is not None else 0.10

        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(
                    select(ModelProvider).where(
                        ModelProvider.is_active.is_(True),
                        ModelProvider.role.in_(["fast_judge", "strong_judge"]),
                    )
                )
            ).scalars().all()
            by_role: dict[str, ModelProvider] = {}
            for row in rows:
                by_role.setdefault(row.role, row)

            await ingest_production_trace(
                db,
                trace_data,
                sample_rate=sample_rate,
                fast_judge_provider=by_role.get("fast_judge"),
                strong_judge_provider=by_role.get("strong_judge"),
                limiter=self._limiter,
            )
            await db.commit()
        await self._redis.xack(stream_name, TELEMETRY_GROUP, msg_id)

    async def _reclaim_stalled(self, min_idle_ms: int = 60_000) -> None:
        claimed = await self._redis.xautoclaim(
            TELEMETRY_STREAM,
            TELEMETRY_GROUP,
            self._consumer_name,
            min_idle_time=min_idle_ms,
            start_id="0-0",
            count=10,
        )
        messages = claimed[1] if len(claimed) > 1 else []
        for msg_id, fields in messages:
            if "payload" in fields:
                await self._process_message(TELEMETRY_STREAM, msg_id, json.loads(fields["payload"]))
