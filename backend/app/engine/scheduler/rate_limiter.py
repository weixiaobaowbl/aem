import asyncio
import time

from redis.asyncio import Redis

# Atomic token-bucket Lua script: refills tokens proportionally to elapsed seconds.
TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_per_sec = tonumber(ARGV[2])
local now = tonumber(ARGV[3])

local bucket = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(bucket[1])
local last_ts = tonumber(bucket[2])

if tokens == nil then
    tokens = capacity
    last_ts = now
else
    local delta = math.max(0, now - last_ts)
    tokens = math.min(capacity, tokens + delta * refill_per_sec)
    last_ts = now
end

if tokens >= 1 then
    tokens = tokens - 1
    redis.call('HMSET', key, 'tokens', tokens, 'ts', last_ts)
    redis.call('EXPIRE', key, 120)
    return 1
end

redis.call('HMSET', key, 'tokens', tokens, 'ts', last_ts)
redis.call('EXPIRE', key, 120)
return 0
"""


class RedisTokenBucketLimiter:
    """Provider-level RPM rate limiter backed by atomic Redis Lua script."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._script = redis.register_script(TOKEN_BUCKET_LUA)

    async def acquire(self, provider_key: str, rpm_limit: int) -> None:
        capacity = max(1, min(rpm_limit, 20))
        refill_per_sec = max(rpm_limit / 60.0, 0.1)
        redis_key = f"aem:ratelimit:{provider_key}"

        while True:
            allowed = await self._script(
                keys=[redis_key],
                args=[capacity, refill_per_sec, time.time()],
            )
            if int(allowed) == 1:
                return
            await asyncio.sleep(0.15)
