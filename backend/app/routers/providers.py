from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from redis.asyncio import Redis

from app.config import Settings
from app.deps import (
    get_app_settings,
    get_current_user,
    get_deepstrip,
    get_redis,
    get_storage,
    require_csrf,
)
from app.models import User
from app.providers.deepstrip import (
    FALLBACK_ANIMATION_TEMPLATES,
    DeepStripProtocol,
    PermanentError,
    RetryableProviderError,
)
from app.schemas import (
    AnimationTemplateItem,
    DeepStripBalanceResponse,
    FaceSwapVideoAnalyzeRequest,
    FaceSwapVideoAnalyzeResponse,
)
from app.storage import StorageProtocol

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/providers/deepstrip", tags=["providers"])
ANIMATION_TEMPLATES_CACHE_KEY = "deepstrip:animation_templates:v2"
HTTP_422_STATUS = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)


def _normalize_animation_template(raw: dict[str, Any]) -> AnimationTemplateItem:
    preview = (
        raw.get("preview_url")
        or raw.get("video_url")
        or raw.get("preview")
        or raw.get("example_video_url")
        or raw.get("gif_url")
        or raw.get("video")
        or raw.get("example_url")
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
        price=int(raw.get("price") or 7),
        price_hd=int(raw.get("price_hd") or 14),
        undress_before_animation=bool(raw.get("undress_before_animation", False)),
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
    redis: Redis = Depends(get_redis),
    deepstrip: DeepStripProtocol | None = Depends(get_deepstrip),
) -> list[AnimationTemplateItem]:
    cached = await redis.get(ANIMATION_TEMPLATES_CACHE_KEY)
    if cached:
        try:
            items = json.loads(cached)
            if isinstance(items, list) and items:
                return [_normalize_animation_template(it) for it in items]
        except Exception:
            pass

    raw_items: list[dict[str, Any]]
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

    return [_normalize_animation_template(it) for it in raw_items]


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
