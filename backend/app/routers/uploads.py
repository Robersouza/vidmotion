from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from redis.asyncio import Redis

from app.config import Settings
from app.deps import (
    get_app_settings,
    get_current_user,
    get_redis,
    get_storage,
    require_csrf,
)
from app.image_validation import (
    ImageValidationError,
    build_object_key,
    read_upload_bounded,
    validate_and_strip_image,
    validate_video_bytes,
)
from app.models import User
from app.rate_limit import enforce_sliding_window_rate_limit
from app.redis_client import mark_upload_cached
from app.schemas import UploadResponse
from app.storage import StorageProtocol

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
        raw_bytes = await read_upload_bounded(
            file,
            max_bytes=settings.upload_video_max_bytes,
        )
        ext, content_type = validate_video_bytes(raw_bytes)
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
