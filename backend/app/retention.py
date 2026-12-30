from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Job, UserUpload
from app.redis_client import clear_cached_job_analysis_url, clear_upload_cache
from app.storage import StorageProtocol

logger = logging.getLogger(__name__)

SRC_RETENTION_DAYS = 30
OUT_RETENTION_DAYS = 90


def default_upload_expires_at(now: datetime | None = None) -> datetime:
    base = now or datetime.now(timezone.utc)
    return base + timedelta(days=SRC_RETENTION_DAYS)


def default_job_retention_at(now: datetime | None = None) -> datetime:
    base = now or datetime.now(timezone.utc)
    return base + timedelta(days=OUT_RETENTION_DAYS)


async def purge_expired_media(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    storage: StorageProtocol,
    redis: Redis | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Daily retention purge:
    - Deletes expired `user_uploads` (`expires_at <= now`), zeroes `object_key`, sets `expired_at`.
    - Deletes expired `jobs` (`retention_at <= now`), deletes `out` (and unreferenced `src`) objects,
      zeroes keys, and marks `status='expired'`.
    Never logs image/video contents or signed URLs.
    """
    cutoff = now or datetime.now(timezone.utc)
    uploads_purged = 0
    jobs_purged = 0
    objects_deleted = 0

    async with session_factory() as db:
        # 1) Expire uploads (src: 30 days)
        up_stmt = select(UserUpload).where(
            UserUpload.expires_at.is_not(None),
            UserUpload.expires_at <= cutoff,
            UserUpload.object_key.is_not(None),
        )
        expired_uploads = list((await db.execute(up_stmt)).scalars().all())
        for up in expired_uploads:
            key = up.object_key
            if key:
                await storage.delete_object(key=key)
                objects_deleted += 1
                if redis is not None:
                    await clear_upload_cache(redis, key=key)
            up.object_key = None
            up.expired_at = cutoff
            uploads_purged += 1

        # 2) Expire jobs (out: 90 days)
        job_stmt = select(Job).where(
            Job.retention_at.is_not(None),
            Job.retention_at <= cutoff,
            Job.status != "expired",
        )
        expired_jobs = list((await db.execute(job_stmt)).scalars().all())
        for job in expired_jobs:
            if job.result_frame_key:
                await storage.delete_object(key=job.result_frame_key)
                objects_deleted += 1
                job.result_frame_key = None
            if job.result_video_key:
                await storage.delete_object(key=job.result_video_key)
                objects_deleted += 1
                job.result_video_key = None

            if job.source_key:
                src_key = job.source_key
                other_refs = int(
                    (
                        await db.execute(
                            select(func.count())
                            .select_from(Job)
                            .where(
                                Job.source_key == src_key,
                                Job.id != job.id,
                                Job.status != "expired",
                            )
                        )
                    ).scalar_one()
                )
                if other_refs == 0:
                    await storage.delete_object(key=src_key)
                    objects_deleted += 1
                    if redis is not None:
                        await clear_upload_cache(redis, key=src_key)
                job.source_key = None

            job.status = "expired"
            job.current_step = "expired"
            if redis is not None:
                await clear_cached_job_analysis_url(redis, job_id=str(job.id))
            jobs_purged += 1

        if uploads_purged or jobs_purged:
            await db.commit()

    logger.info(
        "Retention purge completed",
        extra={
            "uploads_purged": uploads_purged,
            "jobs_purged": jobs_purged,
            "objects_deleted": objects_deleted,
        },
    )
    return {
        "uploads_purged": uploads_purged,
        "jobs_purged": jobs_purged,
        "objects_deleted": objects_deleted,
    }
