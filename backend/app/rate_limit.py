from __future__ import annotations

from dataclasses import dataclass
import math
import time
import uuid

from fastapi import HTTPException, status
from redis.asyncio import Redis
from redis.exceptions import ResponseError

_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)

if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry_after = window
  if oldest[2] then
    retry_after = math.ceil((tonumber(oldest[2]) + window) - now)
    if retry_after < 1 then
      retry_after = 1
    end
  end
  return {0, count, retry_after}
end

redis.call('ZADD', key, now, member)
redis.call('EXPIRE', key, math.ceil(window))
return {1, count + 1, 0}
"""


@dataclass(slots=True)
class RateLimitResult:
    allowed: bool
    current_count: int
    retry_after_seconds: int


async def _check_with_pipeline(
    redis: Redis,
    *,
    key: str,
    now: float,
    window_seconds: int,
    limit: int,
    member: str,
) -> RateLimitResult:
    cutoff = now - window_seconds
    await redis.zremrangebyscore(key, "-inf", cutoff)
    count = int(await redis.zcard(key))
    if count >= limit:
        oldest = await redis.zrange(key, 0, 0, withscores=True)
        retry_after = window_seconds
        if oldest:
            oldest_score = float(oldest[0][1])
            retry_after = max(1, math.ceil((oldest_score + window_seconds) - now))
        return RateLimitResult(
            allowed=False,
            current_count=count,
            retry_after_seconds=retry_after,
        )

    async with redis.pipeline(transaction=True) as pipe:
        pipe.zadd(key, {member: now})
        pipe.expire(key, window_seconds)
        await pipe.execute()

    return RateLimitResult(
        allowed=True,
        current_count=count + 1,
        retry_after_seconds=0,
    )


async def enforce_sliding_window_rate_limit(
    redis: Redis,
    *,
    scope: str,
    subject_id: str,
    limit: int,
    window_seconds: int = 3600,
) -> RateLimitResult:
    key = f"rl:{scope}:{subject_id}"
    now = time.time()
    member = f"{now:.6f}:{uuid.uuid4().hex}"

    try:
        raw_result = await redis.eval(
            _SLIDING_WINDOW_LUA,
            1,
            key,
            str(now),
            str(window_seconds),
            str(limit),
            member,
        )
        result = RateLimitResult(
            allowed=bool(int(raw_result[0])),
            current_count=int(raw_result[1]),
            retry_after_seconds=int(raw_result[2]),
        )
    except (ResponseError, NotImplementedError):
        result = await _check_with_pipeline(
            redis,
            key=key,
            now=now,
            window_seconds=window_seconds,
            limit=limit,
            member=member,
        )

    if not result.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded for {scope}. Limit is {limit} per hour.",
            headers={"Retry-After": str(result.retry_after_seconds)},
        )
    return result
