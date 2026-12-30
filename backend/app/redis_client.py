from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any
from urllib.parse import unquote, urlparse

from arq import ArqRedis, create_pool
from arq.connections import RedisSettings
from redis.asyncio import Redis

from app.config import Settings

SESSION_KEY_PREFIX = "session:"
UPLOAD_KEY_PREFIX = "upload:"
JOB_EVENTS_CHANNEL_PREFIX = "job_events:"
JOB_ANALYSIS_URL_PREFIX = "job_analysis_url:"
AGE_GATE_REJECTED_PREFIX = "age_gate:rejected:"
WORKER_HEARTBEAT_KEY = "worker:heartbeat"


def create_redis_client(settings: Settings) -> Redis:
    return Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )


def build_arq_redis_settings(settings: Settings) -> RedisSettings:
    parsed = urlparse(settings.redis_url)
    host = parsed.hostname or "redis"
    port = parsed.port or 6379
    password = unquote(parsed.password) if parsed.password else None
    username = unquote(parsed.username) if parsed.username else None
    db_path = (parsed.path or "/0").lstrip("/")
    database = int(db_path) if db_path.isdigit() else 0
    ssl_enabled = parsed.scheme == "rediss"

    return RedisSettings(
        host=host,
        port=port,
        database=database,
        username=username,
        password=password,
        ssl=ssl_enabled,
        conn_timeout=5,
        conn_retries=5,
    )


async def create_arq_pool(settings: Settings) -> ArqRedis:
    return await create_pool(build_arq_redis_settings(settings))


async def store_session(
    redis: Redis,
    *,
    token_hash: str,
    user_id: str,
    ttl_seconds: int,
) -> None:
    payload = json.dumps(
        {
            "user_id": user_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    await redis.set(f"{SESSION_KEY_PREFIX}{token_hash}", payload, ex=ttl_seconds)


async def get_session(redis: Redis, *, token_hash: str) -> dict[str, Any] | None:
    raw = await redis.get(f"{SESSION_KEY_PREFIX}{token_hash}")
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and "user_id" in data:
            return data
    except json.JSONDecodeError:
        return None
    return None


async def delete_session(redis: Redis, *, token_hash: str) -> None:
    await redis.delete(f"{SESSION_KEY_PREFIX}{token_hash}")


async def mark_upload_cached(
    redis: Redis,
    *,
    key: str,
    user_id: str,
    ttl_seconds: int,
) -> None:
    await redis.set(f"{UPLOAD_KEY_PREFIX}{key}", user_id, ex=ttl_seconds)


async def is_upload_cached(redis: Redis, *, key: str, user_id: str) -> bool:
    cached_owner = await redis.get(f"{UPLOAD_KEY_PREFIX}{key}")
    return cached_owner == user_id


async def clear_upload_cache(redis: Redis, *, key: str) -> None:
    await redis.delete(f"{UPLOAD_KEY_PREFIX}{key}")


async def publish_job_event(
    redis: Redis,
    *,
    job_id: str,
    payload: dict[str, Any],
) -> None:
    channel = f"{JOB_EVENTS_CHANNEL_PREFIX}{job_id}"
    await redis.publish(channel, json.dumps(payload, default=str))


async def cache_job_analysis_url(
    redis: Redis,
    *,
    job_id: str,
    image_url: str,
    ttl_seconds: int = 3600,
) -> None:
    """Cache the presigned analysis URL temporarily in Redis (never logged or persisted in Postgres)."""
    await redis.set(f"{JOB_ANALYSIS_URL_PREFIX}{job_id}", image_url, ex=ttl_seconds)


async def get_cached_job_analysis_url(
    redis: Redis,
    *,
    job_id: str,
) -> str | None:
    value = await redis.get(f"{JOB_ANALYSIS_URL_PREFIX}{job_id}")
    return str(value) if value else None


async def clear_cached_job_analysis_url(
    redis: Redis,
    *,
    job_id: str,
) -> None:
    await redis.delete(f"{JOB_ANALYSIS_URL_PREFIX}{job_id}")


async def mark_age_gate_rejected(
    redis: Redis,
    *,
    content_hash: str,
    error_code: str,
    estimated_age: float | None = None,
    ttl_seconds: int = 86400 * 30,
) -> None:
    """Persist rejected image hash in Redis so the same rejected input is never retried."""
    payload = json.dumps(
        {
            "error_code": error_code,
            "estimated_age": estimated_age,
            "rejected_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    await redis.set(f"{AGE_GATE_REJECTED_PREFIX}{content_hash}", payload, ex=ttl_seconds)


async def get_age_gate_rejected(
    redis: Redis,
    *,
    content_hash: str,
) -> dict[str, Any] | None:
    raw = await redis.get(f"{AGE_GATE_REJECTED_PREFIX}{content_hash}")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) and "error_code" in parsed else None
    except json.JSONDecodeError:
        return None
