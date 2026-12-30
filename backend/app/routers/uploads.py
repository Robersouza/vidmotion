from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_redis,
    get_storage,
    get_video_prober,
    require_csrf,
)
from app.image_validation import (
    ImageValidationError,
    build_object_key,
    read_upload_bounded,
    validate_and_strip_image,
    validate_video_bytes,
)
from app.models import User, UserUpload
from app.rate_limit import enforce_sliding_window_rate_limit
from app.redis_client import clear_upload_cache, mark_upload_cached
from app.retention import default_upload_expires_at
from app.schemas import GalleryItem, UploadResponse
from app.storage import StorageProtocol
from app.video_probe import probe_and_validate_video

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["uploads"])
HTTP_422_STATUS = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)


@router.post(
    "/uploads",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def upload_photo(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_app_settings),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    storage: StorageProtocol = Depends(get_storage),
) -> UploadResponse:
    await enforce_sliding_window_rate_limit(
        redis,
        scope="uploads",
        subject_id=str(current_user.id),
        limit=settings.rate_limit_uploads_per_hour,
        window_seconds=3600,
    )

    try:
        validated = await validate_and_strip_image(
            file,
            max_bytes=settings.upload_max_bytes,
            min_dimension_px=settings.upload_min_dimension_px,
        )
    except ImageValidationError as exc:
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail=str(exc),
        ) from exc
    finally:
        await file.close()

    object_key = build_object_key(user_id=current_user.id, ext=validated.ext)
    await storage.put_object(
        key=object_key,
        data=validated.data,
        content_type=validated.content_type,
    )
    await mark_upload_cached(
        redis,
        key=object_key,
        user_id=str(current_user.id),
        ttl_seconds=settings.upload_cache_ttl_seconds,
    )

    db.add(
        UserUpload(
            user_id=current_user.id,
            object_key=object_key,
            media_type="image",
            filename=(file.filename or "")[:120] or None,
            expires_at=default_upload_expires_at(),
        )
    )
    await db.commit()

    logger.info(
        "Photo uploaded to object storage",
        extra={
            "user_id": str(current_user.id),
            "key": object_key,
            "size_bytes": len(validated.data),
            "width": validated.width,
            "height": validated.height,
            "content_type": validated.content_type,
        },
    )
    return UploadResponse(key=object_key)


@router.post(
    "/uploads/video",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def upload_video(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_app_settings),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    storage: StorageProtocol = Depends(get_storage),
    video_prober: Any | None = Depends(get_video_prober),
) -> UploadResponse:
    await enforce_sliding_window_rate_limit(
        redis,
        scope="uploads",
        subject_id=str(current_user.id),
        limit=settings.rate_limit_uploads_per_hour,
        window_seconds=3600,
    )

    try:
        raw_bytes = await read_upload_bounded(
            file,
            max_bytes=settings.upload_video_max_bytes,
        )
        ext, content_type = validate_video_bytes(raw_bytes)
        if video_prober is not None:
            await probe_and_validate_video(
                raw_bytes,
                ext=ext,
                max_bytes=settings.upload_video_max_bytes,
                max_duration_s=settings.upload_video_max_duration_s,
                timeout_s=settings.upload_video_probe_timeout_s,
                runner=video_prober,
            )
        elif settings.app_env != "test":
            await probe_and_validate_video(
                raw_bytes,
                ext=ext,
                max_bytes=settings.upload_video_max_bytes,
                max_duration_s=settings.upload_video_max_duration_s,
                timeout_s=settings.upload_video_probe_timeout_s,
            )
    except ImageValidationError as exc:
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail=str(exc),
        ) from exc
    finally:
        await file.close()

    object_key = build_object_key(user_id=current_user.id, ext=ext)
    await storage.put_object(
        key=object_key,
        data=raw_bytes,
        content_type=content_type,
    )
    await mark_upload_cached(
        redis,
        key=object_key,
        user_id=str(current_user.id),
        ttl_seconds=settings.upload_cache_ttl_seconds,
    )

    db.add(
        UserUpload(
            user_id=current_user.id,
            object_key=object_key,
            media_type="video",
            filename=(file.filename or "")[:120] or None,
            expires_at=default_upload_expires_at(),
        )
    )
    await db.commit()

    logger.info(
        "Reference video uploaded to object storage",
        extra={
            "user_id": str(current_user.id),
            "key": object_key,
            "size_bytes": len(raw_bytes),
            "content_type": content_type,
        },
    )
    return UploadResponse(key=object_key)


@router.get("/gallery", response_model=list[GalleryItem])
async def list_gallery(
    media_type: str | None = Query(default=None, pattern="^(image|video)$"),
    limit: int = Query(default=40, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> list[GalleryItem]:
    stmt = select(UserUpload).where(
        UserUpload.user_id == current_user.id,
        UserUpload.object_key.is_not(None),
    )
    if media_type:
        stmt = stmt.where(UserUpload.media_type == media_type)
    stmt = stmt.order_by(UserUpload.created_at.desc()).limit(limit)

    rows = list((await db.execute(stmt)).scalars().all())
    return [
        GalleryItem(
            id=row.id,
            key=str(row.object_key),
            url=storage.generate_presigned_get_url(key=str(row.object_key)),
            media_type=row.media_type,  # type: ignore[arg-type]
            filename=row.filename,
            created_at=row.created_at,
        )
        for row in rows
        if row.object_key
    ]


@router.delete(
    "/uploads/{upload_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_upload(
    upload_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    storage: StorageProtocol = Depends(get_storage),
) -> Response:
    """Immediately delete a user's `src` upload object from B2 and return 204."""
    row = (
        await db.execute(
            select(UserUpload).where(
                UserUpload.id == upload_id,
                UserUpload.user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Upload not found.",
        )

    if row.object_key:
        await storage.delete_object(key=row.object_key)
        await clear_upload_cache(redis, key=row.object_key)
    await db.delete(row)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/gallery/{upload_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_gallery_item(
    upload_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    storage: StorageProtocol = Depends(get_storage),
) -> Response:
    row = (
        await db.execute(
            select(UserUpload).where(
                UserUpload.id == upload_id,
                UserUpload.user_id == current_user.id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Gallery item not found.",
        )

    if row.object_key:
        await storage.delete_object(key=row.object_key)
        await clear_upload_cache(redis, key=row.object_key)
    await db.delete(row)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
