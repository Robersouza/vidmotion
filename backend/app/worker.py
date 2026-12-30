from __future__ import annotations

from datetime import datetime, timezone
import logging
import shutil
import subprocess
from typing import Any

from arq import cron

from app.config import get_settings
from app.db import create_engine_and_sessionmaker
from app.logging_config import configure_logging
from app.pipeline import advance
from app.providers.deepstrip import DeepStripClient
from app.providers.video import create_video_provider
from app.redis_client import (
    WORKER_HEARTBEAT_KEY,
    build_arq_redis_settings,
    create_redis_client,
    publish_job_event,
)
from app.retention import purge_expired_media
from app.sentry_config import init_sentry
from app.services.metrics import check_failure_rate_and_alert
from app.services.scaling import sync_runpod_keep_warm
from app.storage import S3StorageService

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

    engine, session_factory = create_engine_and_sessionmaker(settings)
    redis_client = create_redis_client(settings)
    storage = S3StorageService(settings)

    ctx["settings"] = settings
    ctx["db_engine"] = engine
    ctx["session_factory"] = session_factory
    ctx["app_redis"] = redis_client
    ctx["storage"] = storage
    if settings.deepstrip_key:
        ctx["deepstrip"] = DeepStripClient(
            api_key=settings.deepstrip_key,
            base_url=settings.deepstrip_base_url,
        )
    video_provider = create_video_provider(settings)
    if video_provider is not None:
        ctx["video_provider"] = video_provider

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
    engine = ctx.get("db_engine")
    if engine is not None:
        await engine.dispose()
    logger.info("arq worker stopped")


async def worker_heartbeat(ctx: dict[str, Any]) -> None:
    redis_client = ctx.get("app_redis")
    if redis_client is not None:
        await redis_client.set(
            WORKER_HEARTBEAT_KEY,
            datetime.now(timezone.utc).isoformat(),
            ex=90,
        )


async def worker_purge_expired_media(ctx: dict[str, Any]) -> dict[str, int]:
    """Daily cron job to purge expired src (30d) and out (90d) media from B2."""
    session_factory = ctx.get("session_factory")
    storage = ctx.get("storage")
    redis_client = ctx.get("app_redis")
    if session_factory is None or storage is None:
        return {"uploads_purged": 0, "jobs_purged": 0, "objects_deleted": 0}
    return await purge_expired_media(
        session_factory=session_factory,
        storage=storage,
        redis=redis_client,
    )


async def worker_check_failure_alert(ctx: dict[str, Any]) -> dict[str, Any]:
    """Periodic check: alert by email if 15-min failure rate exceeds 25%."""
    session_factory = ctx.get("session_factory")
    settings = ctx.get("settings")
    if session_factory is None or settings is None:
        return {"alert_triggered": False, "alert_sent": False}
    return await check_failure_rate_and_alert(
        session_factory=session_factory,
        settings=settings,
    )


async def worker_sync_keep_warm(ctx: dict[str, Any]) -> dict[str, Any]:
    """Hourly cron syncing RunPod workersMin=1 inside KEEP_WARM_WINDOW (9h-23h) and 0 outside."""
    settings = ctx.get("settings")
    if settings is None or not settings.runpod_api_key or not settings.runpod_endpoint_id:
        return {"updated": False, "workers_min": 0}
    return await sync_runpod_keep_warm(
        api_key=settings.runpod_api_key,
        endpoint_id=settings.runpod_endpoint_id,
        window=settings.keep_warm_window,
        tz_name=settings.keep_warm_tz,
    )


async def process_job(ctx: dict[str, Any], job_id: str) -> dict[str, Any]:
    """Process a queued job through M2a pipeline (`edit_frame`).

    When DB/storage/DeepStrip are not wired in `ctx` (e.g. Phase 1 smoke call),
    keeps the Phase 1 acknowledge behavior cleanly.
    """
    session_factory = ctx.get("session_factory")
    storage = ctx.get("storage")
    deepstrip = ctx.get("deepstrip")
    redis_client = ctx.get("app_redis")
    settings = ctx.get("settings")

    video_provider = ctx.get("video_provider")
    if session_factory is not None and storage is not None and (
        deepstrip is not None or video_provider is not None
    ):
        read_ttl = (
            settings.s3_provider_read_ttl_seconds if settings is not None else 3600
        )
        return await advance(
            job_id,
            session_factory=session_factory,
            storage=storage,
            redis=redis_client,
            deepstrip=deepstrip,
            video_provider=video_provider,
            read_ttl=read_ttl,
            seed_count=settings.seed_count if settings is not None else 1,
            interpolate=settings.interpolate if settings is not None else False,
            edit_provider=(settings.edit_provider if settings is not None else "runpod"),
        )

    now_iso = datetime.now(timezone.utc).isoformat()
    logger.info(
        "Phase 1 job acknowledged (kept queued)",
        extra={"job_id": job_id, "status": "queued", "phase": 1},
    )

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
    cron_jobs = [
        cron(worker_heartbeat, second={0, 20, 40}, unique=True),
        cron(worker_purge_expired_media, hour=3, minute=15, unique=True),
        cron(
            worker_check_failure_alert,
            minute={0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55},
            unique=True,
        ),
        cron(worker_sync_keep_warm, minute=0, unique=True),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = build_arq_redis_settings(get_settings())
    max_jobs = 4
    job_timeout = 900
    keep_result = 3600


class HighPriorityWorkerSettings:
    functions = [process_job]
    cron_jobs = []
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = build_arq_redis_settings(get_settings())
    queue_name = "arq:queue:high"
    max_jobs = 4
    job_timeout = 900
    keep_result = 3600
