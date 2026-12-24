import json
from typing import Any

from redis.asyncio import Redis


class SandboxStateStore:
    """Isolated per-execution virtual business state stored in Redis with TTL."""

    def __init__(self, redis: Redis, sandbox_id: str, ttl_seconds: int = 3600) -> None:
        self._redis = redis
        self._sandbox_id = sandbox_id
        self._ttl_seconds = ttl_seconds

    def _collection_key(self, collection: str) -> str:
        return f"aem:sandbox:{self._sandbox_id}:{collection}"

    def _index_key(self) -> str:
        return f"aem:sandbox:{self._sandbox_id}:__collections__"

    async def initialize(self, initial_state: dict[str, dict[str, Any]]) -> None:
        if not initial_state:
            return

        pipe = self._redis.pipeline()
        for collection, items in initial_state.items():
            key = self._collection_key(collection)
            pipe.sadd(self._index_key(), collection)
            if items:
                serialized = {
                    item_id: json.dumps(value, ensure_ascii=False)
                    for item_id, value in items.items()
                }
                pipe.hset(key, mapping=serialized)
                pipe.expire(key, self._ttl_seconds)
        pipe.expire(self._index_key(), self._ttl_seconds)
        await pipe.execute()

    async def get_entity(self, collection: str, entity_id: str) -> dict[str, Any] | None:
        raw = await self._redis.hget(self._collection_key(collection), entity_id)
        if raw is None:
            return None
        return json.loads(raw)

    async def set_entity(self, collection: str, entity_id: str, value: dict[str, Any]) -> None:
        key = self._collection_key(collection)
        pipe = self._redis.pipeline()
        pipe.sadd(self._index_key(), collection)
        pipe.hset(key, entity_id, json.dumps(value, ensure_ascii=False))
        pipe.expire(key, self._ttl_seconds)
        pipe.expire(self._index_key(), self._ttl_seconds)
        await pipe.execute()

    async def dump_state(self) -> dict[str, dict[str, Any]]:
        collections = await self._redis.smembers(self._index_key())
        snapshot: dict[str, dict[str, Any]] = {}
        for collection in sorted(collections):
            raw_map = await self._redis.hgetall(self._collection_key(collection))
            snapshot[collection] = {k: json.loads(v) for k, v in raw_map.items()}
        return snapshot

    async def cleanup(self) -> None:
        collections = await self._redis.smembers(self._index_key())
        keys = [self._collection_key(c) for c in collections]
        keys.append(self._index_key())
        if keys:
            await self._redis.delete(*keys)
