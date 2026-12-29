from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from typing import Any
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_deepstrip,
    get_redis,
    get_storage,
    require_csrf,
)
from app.image_validation import (
    ImageValidationError,
    read_upload_bounded,
    strip_exif_from_bytes,
    validate_video_bytes,
)
from app.models import AnimationTemplatePreview, User
from app.providers.deepstrip import (
    FALLBACK_ANIMATION_TEMPLATES,
    DeepStripProtocol,
    PermanentError,
    RetryableProviderError,
)
from app.schemas import (
    AnimationTemplateItem,
    AnimationTemplatePreviewResponse,
    DeepStripBalanceResponse,
    FaceSwapVideoAnalyzeRequest,
    FaceSwapVideoAnalyzeResponse,
)
from app.storage import StorageProtocol

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/providers/deepstrip", tags=["providers"])
ANIMATION_TEMPLATES_CACHE_KEY = "deepstrip:animation_templates:v2"
HTTP_422_STATUS = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)


def _normalize_animation_template(
    raw: dict[str, Any],
    *,
    db_preview_key: str | None = None,
    storage: StorageProtocol | None = None,
) -> AnimationTemplateItem:
    preview = (
        storage.generate_presigned_get_url(key=db_preview_key)
        if (db_preview_key and storage is not None)
        else (
            raw.get("preview_url")
            or raw.get("video_url")
            or raw.get("preview")
            or raw.get("example_video_url")
            or raw.get("gif_url")
            or raw.get("video")
            or raw.get("example_url")
        )
    )
    thumb = (
        raw.get("thumbnail_url")
        or raw.get("thumbnail")
        or raw.get("poster_url")
        or raw.get("poster")
        or raw.get("image_url")
        or raw.get("image")
        or raw.get("cover_url")
    )
    return AnimationTemplateItem(
        id=int(raw["id"]),
        name=str(raw.get("name") or f"Template {raw['id']}"),
        name_pt=str(raw["name_pt"]) if raw.get("name_pt") else None,
        duration_seconds=int(raw.get("duration_seconds") or 5),
        price=int(raw.get("price") or 7),
        price_hd=int(raw.get("price_hd") or 14),
        undress_before_animation=bool(raw.get("undress_before_animation", False)),
        preview_key=db_preview_key,
        preview_url=str(preview) if isinstance(preview, str) and preview else None,
        thumbnail_url=str(thumb) if isinstance(thumb, str) and thumb else None,
    )


@router.get("/balance", response_model=DeepStripBalanceResponse)
async def get_deepstrip_balance(
    current_user: User = Depends(get_current_user),
    deepstrip: DeepStripProtocol | None = Depends(get_deepstrip),
) -> DeepStripBalanceResponse:
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso restrito a administradores.",
        )
    if deepstrip is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="DEEPSTRIP_KEY não configurada.",
        )
    try:
        credits = await deepstrip.get_balance()
    except RetryableProviderError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return DeepStripBalanceResponse(credits=credits)


@router.get("/animation-templates", response_model=list[AnimationTemplateItem])
async def list_deepstrip_animation_templates(
    _current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    storage: StorageProtocol = Depends(get_storage),
    deepstrip: DeepStripProtocol | None = Depends(get_deepstrip),
) -> list[AnimationTemplateItem]:
    raw_items: list[dict[str, Any]] | None = None
    cached = await redis.get(ANIMATION_TEMPLATES_CACHE_KEY)
    if cached:
        try:
            parsed = json.loads(cached)
            if isinstance(parsed, list) and parsed:
                raw_items = parsed
        except Exception:
            raw_items = None

    if raw_items is None:
        if deepstrip is not None:
            try:
                raw_items = await deepstrip.list_animation_templates()
                if raw_items:
                    await redis.set(
                        ANIMATION_TEMPLATES_CACHE_KEY,
                        json.dumps(raw_items),
                        ex=600,
                    )
            except Exception as exc:
                logger.warning(
                    "Falling back to static DeepStrip animation templates",
                    extra={"error": str(exc)},
                )
                raw_items = list(FALLBACK_ANIMATION_TEMPLATES)
        else:
            raw_items = list(FALLBACK_ANIMATION_TEMPLATES)

    previews_res = await db.execute(select(AnimationTemplatePreview))
    preview_map = {
        row.template_id: row.preview_key for row in previews_res.scalars().all()
    }

    return [
        _normalize_animation_template(
            it,
            db_preview_key=preview_map.get(int(it["id"])),
            storage=storage,
        )
        for it in raw_items
    ]


@router.post(
    "/animation-templates/{template_id}/preview",
    response_model=AnimationTemplatePreviewResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def upload_animation_template_preview(
    template_id: int,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_app_settings),
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> AnimationTemplatePreviewResponse:
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso restrito a administradores.",
        )
    try:
        raw_bytes = await read_upload_bounded(
            file,
            max_bytes=settings.upload_video_max_bytes,
        )
    except ImageValidationError as exc:
        raise HTTPException(status_code=HTTP_422_STATUS, detail=str(exc)) from exc
    finally:
        await file.close()

    try:
        ext, content_type = validate_video_bytes(raw_bytes)
        data = raw_bytes
    except ImageValidationError:
        try:
            cleaned = await strip_exif_from_bytes(
                raw_bytes,
                max_bytes=settings.upload_max_bytes,
            )
            ext = cleaned.ext
            content_type = cleaned.content_type
            data = cleaned.data
        except ImageValidationError as exc:
            raise HTTPException(
                status_code=HTTP_422_STATUS,
                detail="Arquivo inválido. Envie imagem (JPEG/PNG/WEBP) ou vídeo (MP4/MOV/WEBM).",
            ) from exc

    key = f"templates/anim_{template_id}_{uuid.uuid4()}.{ext}"
    await storage.put_object(key=key, data=data, content_type=content_type)

    existing = (
        await db.execute(
            select(AnimationTemplatePreview).where(
                AnimationTemplatePreview.template_id == template_id
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        old_key = existing.preview_key
        existing.preview_key = key
        existing.updated_at = datetime.now(timezone.utc)
        if old_key != key:
            await storage.delete_object(key=old_key)
    else:
        db.add(AnimationTemplatePreview(template_id=template_id, preview_key=key))
    await db.commit()

    return AnimationTemplatePreviewResponse(
        template_id=template_id,
        preview_key=key,
        preview_url=storage.generate_presigned_get_url(key=key),
    )


@router.post(
    "/face-swap-video/analyze",
    response_model=FaceSwapVideoAnalyzeResponse,
    dependencies=[Depends(require_csrf)],
)
async def analyze_face_swap_video(
    payload: FaceSwapVideoAnalyzeRequest,
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_app_settings),
    storage: StorageProtocol = Depends(get_storage),
    deepstrip: DeepStripProtocol | None = Depends(get_deepstrip),
) -> FaceSwapVideoAnalyzeResponse:
    expected_prefix = f"uploads/{current_user.id}/"
    if not payload.video_key.startswith(expected_prefix):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Video key does not belong to the authenticated user.",
        )
    if deepstrip is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="DEEPSTRIP_KEY não configurada.",
        )
    video_url = storage.presign_read(
        payload.video_key,
        ttl=settings.s3_provider_read_ttl_seconds,
    )
    try:
        data = await deepstrip.analyze_face_swap_video(
            video_url=video_url,
            preview=payload.preview,
            version=payload.version,
        )
    except PermanentError as exc:
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail=exc.detail or exc.code,
        ) from exc
    except RetryableProviderError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return FaceSwapVideoAnalyzeResponse(
        price=float(data.get("price") or 0.0),
        duration=float(data.get("duration") or 0.0),
    )
