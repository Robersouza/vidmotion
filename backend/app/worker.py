from __future__ import annotations

from datetime import datetime, timezone
import logging
import shutil
import subprocess
from typing import Any

from arq import cron

from app.config import get_settings
from app.logging_config import configure_logging
from app.redis_client import (
    WORKER_HEARTBEAT_KEY,
    build_arq_redis_settings,
    create_redis_client,
    publish_job_event,
)
from app.sentry_config import init_sentry

logger = logging.getLogger(__name__)


def _check_ffmpeg_version() -> str | None:
    ffmpeg_path = shutil.which("ffmpeg")
    if not ffmpeg_path:
        return None
    proc = subprocess.run(
        [ffmpeg_path, "-version"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if proc.returncode != 0:
        return None
    first_line = proc.stdout.splitlines()[0] if proc.stdout else "ffmpeg"
    return first_line.strip()


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(level=settings.log_level, service_name="worker")
    init_sentry(settings, enable_arq=True)

    redis_client = create_redis_client(settings)
    ctx["settings"] = settings
    ctx["app_redis"] = redis_client

    ffmpeg_version = _check_ffmpeg_version()
    await redis_client.set(
        WORKER_HEARTBEAT_KEY,
        datetime.now(timezone.utc).isoformat(),
        ex=90,
    )
    logger.info(
        "arq worker started",
        extra={
            "max_jobs": WorkerSettings.max_jobs,
            "ffmpeg": ffmpeg_version or "not_found",
        },
    )


async def shutdown(ctx: dict[str, Any]) -> None:
    redis_client = ctx.get("app_redis")
    if redis_client is not None:
        await redis_client.aclose()
    logger.info("arq worker stopped")


async def worker_heartbeat(ctx: dict[str, Any]) -> None:
    redis_client = ctx.get("app_redis")
    if redis_client is not None:
        await redis_client.set(
            WORKER_HEARTBEAT_KEY,
            datetime.now(timezone.utc).isoformat(),
            ex=90,
        )


async def process_job(ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    """Phase 1 handler: acknowledges queued job without generating media.

    In Phase 1 the job remains in status 'queued' in PostgreSQL.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    logger.info(
        "Phase 1 job acknowledged (kept queued)",
        extra={"job_id": job_id, "status": "queued", "phase": 1},
    )

    redis_client = ctx.get("app_redis")
    if redis_client is not None:
        try:
            await publish_job_event(
                redis_client,
                job_id=job_id,
                payload={
                    "job_id": job_id,
                    "status": "queued",
                    "error_code": None,
                    "updated_at": now_iso,
                },
            )
        except Exception:
            logger.exception(
                "Failed to publish worker SSE update",
                extra={"job_id": job_id},
            )

    return {"job_id": job_id, "status": "queued", "phase": 1}


class WorkerSettings:
    functions = [process_job]
    cron_jobs = [cron(worker_heartbeat, second={0, 20, 40}, unique=True)]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = build_arq_redis_settings(get_settings())
    max_jobs = 4
    job_timeout = 300
    keep_result = 3600
