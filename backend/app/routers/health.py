from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_db_session, get_redis
from app.schemas import HealthResponse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def healthcheck(
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
) -> JSONResponse:
    checks: dict[str, str] = {"postgres": "error", "redis": "error"}

    try:
        await asyncio.wait_for(db.execute(text("SELECT 1")), timeout=2.0)
        checks["postgres"] = "ok"
    except Exception as exc:
        logger.error("Postgres healthcheck failed", extra={"error": str(exc)})

    try:
        pong = await asyncio.wait_for(redis.ping(), timeout=2.0)
        if pong:
            checks["redis"] = "ok"
    except Exception as exc:
        logger.error("Redis healthcheck failed", extra={"error": str(exc)})

    all_ok = all(value == "ok" for value in checks.values())
    payload = HealthResponse(
        status="ok" if all_ok else "degraded",
        checks=checks,
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload.model_dump(),
    )
