from __future__ import annotations

from typing import Literal
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile, status
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.deps import (
    authenticate_user_from_request,
    get_app_settings,
    get_current_user,
    get_db_session,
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
from app.models import Job, Template, TemplateInteraction, User
from app.schemas import (
    AdminMediaUploadResponse,
    TemplateAdminCreate,
    TemplateAdminUpdate,
    TemplateInteractionResponse,
    TemplateItem,
)
from app.seeds import DEFAULT_NEGATIVE_PROMPT
from app.storage import StorageProtocol

router = APIRouter(prefix="/v1", tags=["templates"])
HTTP_422_STATUS = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)


def _require_admin(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso restrito a administradores.",
        )


def _to_template_item(
    row: Template,
    storage: StorageProtocol,
    *,
    liked: bool = False,
    favorited: bool = False,
    include_prompt: bool = False,
) -> TemplateItem:
    preview_url = (
        storage.generate_presigned_get_url(key=row.preview_key)
        if row.preview_key
        else None
    )
    return TemplateItem(
        id=row.id,
        slug=row.slug,
        name_pt=row.name_pt,
        category=row.category,
        frame_fit=row.frame_fit or "medium",  # type: ignore[arg-type]
        duration_s=row.duration_s,
        credit_cost=row.credit_cost,
        tags=list(row.tags or []),
        badge=row.badge,
        likes_count=row.likes_count,
        liked=liked,
        favorited=favorited,
        preview_key=row.preview_key,
        preview_url=preview_url,
        reference_video_key=row.reference_video_key,
        prompt_base=row.prompt_base if include_prompt else None,
        verified=bool(row.verified),
        generation_count=int(row.generation_count or 0),
        success_rate=row.success_rate,
    )


@router.get("/templates", response_model=list[TemplateItem])
async def list_templates(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> list[TemplateItem]:
    result = await db.execute(
        select(Template)
        .where(Template.is_active.is_(True))
        .order_by(Template.id.asc())
    )
    rows = result.scalars().all()

    inter_res = await db.execute(
        select(TemplateInteraction).where(
            TemplateInteraction.user_id == current_user.id
        )
    )
    inter_map = {it.template_id: it for it in inter_res.scalars().all()}

    return [
        _to_template_item(
            row,
            storage,
            liked=bool(inter_map[row.id].liked) if row.id in inter_map else False,
            favorited=bool(inter_map[row.id].favorited) if row.id in inter_map else False,
            include_prompt=True,
        )
        for row in rows
    ]


@router.get("/templates/public", response_model=list[TemplateItem])
async def list_public_templates(
    request: Request,
    category: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    sort: Literal["success_rate", "recent"] = Query(default="success_rate"),
    favorites: bool = Query(default=False),
    settings: Settings = Depends(get_app_settings),
    redis: Redis = Depends(get_redis),
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> list[TemplateItem]:
    """Public read-only catalog: only active and verified templates."""
    current_user: User | None = None
    try:
        current_user = await authenticate_user_from_request(request, settings, redis, db)
    except HTTPException:
        current_user = None

    inter_map: dict[int, TemplateInteraction] = {}
    if current_user is not None:
        inter_res = await db.execute(
            select(TemplateInteraction).where(
                TemplateInteraction.user_id == current_user.id
            )
        )
        inter_map = {it.template_id: it for it in inter_res.scalars().all()}

    if favorites:
        if current_user is None:
            return []
        fav_ids = [tid for tid, it in inter_map.items() if it.favorited]
        if not fav_ids:
            return []
    else:
        fav_ids = None

    stmt = select(Template).where(
        Template.is_active.is_(True),
        Template.verified.is_(True),
    )
    if category and category.strip():
        stmt = stmt.where(Template.category == category.strip())
    if fav_ids is not None:
        stmt = stmt.where(Template.id.in_(fav_ids))

    if sort == "recent":
        stmt = stmt.order_by(Template.created_at.desc(), Template.id.desc())
    else:
        stmt = stmt.order_by(Template.success_rate.desc().nullslast(), Template.id.desc())

    rows = list((await db.execute(stmt)).scalars().all())
    if tag and tag.strip():
        needle = tag.strip().lower()
        rows = [
            r
            for r in rows
            if any(str(t).strip().lower() == needle for t in (r.tags or []))
        ]

    return [
        _to_template_item(
            row,
            storage,
            liked=bool(inter_map[row.id].liked) if row.id in inter_map else False,
            favorited=bool(inter_map[row.id].favorited) if row.id in inter_map else False,
        )
        for row in rows
    ]


async def _get_or_create_interaction(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    template_id: int,
) -> tuple[Template, TemplateInteraction]:
    tpl = (
        await db.execute(select(Template).where(Template.id == template_id))
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Template not found.",
        )
    inter = (
        await db.execute(
            select(TemplateInteraction).where(
                TemplateInteraction.user_id == user_id,
                TemplateInteraction.template_id == template_id,
            )
        )
    ).scalar_one_or_none()
    if inter is None:
        inter = TemplateInteraction(
            user_id=user_id,
            template_id=template_id,
            liked=False,
            favorited=False,
        )
        db.add(inter)
    return tpl, inter


@router.post(
    "/templates/{template_id}/like",
    response_model=TemplateInteractionResponse,
    dependencies=[Depends(require_csrf)],
)
async def toggle_template_like(
    template_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> TemplateInteractionResponse:
    tpl, inter = await _get_or_create_interaction(
        db, user_id=current_user.id, template_id=template_id
    )
    if inter.liked:
        inter.liked = False
        tpl.likes_count = max(0, tpl.likes_count - 1)
    else:
        inter.liked = True
        tpl.likes_count += 1
    await db.commit()
    return TemplateInteractionResponse(
        template_id=tpl.id,
        liked=inter.liked,
        favorited=inter.favorited,
        likes_count=tpl.likes_count,
    )


@router.post(
    "/templates/{template_id}/favorite",
    response_model=TemplateInteractionResponse,
    dependencies=[Depends(require_csrf)],
)
async def toggle_template_favorite(
    template_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> TemplateInteractionResponse:
    tpl, inter = await _get_or_create_interaction(
        db, user_id=current_user.id, template_id=template_id
    )
    inter.favorited = not inter.favorited
    await db.commit()
    return TemplateInteractionResponse(
        template_id=tpl.id,
        liked=inter.liked,
        favorited=inter.favorited,
        likes_count=tpl.likes_count,
    )


# ------------------------------------------------------------------
# Admin Catalog Management (CRUD + B2 Media Upload)
# ------------------------------------------------------------------
@router.post(
    "/admin/templates/upload-media",
    response_model=AdminMediaUploadResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def upload_admin_template_media(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_app_settings),
    storage: StorageProtocol = Depends(get_storage),
) -> AdminMediaUploadResponse:
    _require_admin(current_user)
    try:
        raw_bytes = await read_upload_bounded(
            file,
            max_bytes=settings.upload_video_max_bytes,
        )
    except ImageValidationError as exc:
        raise HTTPException(status_code=HTTP_422_STATUS, detail=str(exc)) from exc
    finally:
        await file.close()

    # Try video first if magic bytes match MP4/MOV/WEBM, otherwise image (EXIF stripped)
    media_type: str = "image"
    try:
        ext, content_type = validate_video_bytes(raw_bytes)
        data = raw_bytes
        media_type = "video"
    except ImageValidationError:
        try:
            cleaned = await strip_exif_from_bytes(
                raw_bytes,
                max_bytes=settings.upload_max_bytes,
            )
            ext = cleaned.ext
            content_type = cleaned.content_type
            data = cleaned.data
            media_type = "image"
        except ImageValidationError as exc:
            raise HTTPException(
                status_code=HTTP_422_STATUS,
                detail="Arquivo inválido. Envie imagem (JPEG/PNG/WEBP) ou vídeo (MP4/MOV/WEBM).",
            ) from exc

    key = f"templates/{uuid.uuid4()}.{ext}"
    await storage.put_object(key=key, data=data, content_type=content_type)
    return AdminMediaUploadResponse(
        key=key,
        url=storage.generate_presigned_get_url(key=key),
        media_type=media_type,  # type: ignore[arg-type]
    )


@router.put(
    "/admin/templates/{template_id}",
    response_model=TemplateItem,
    dependencies=[Depends(require_csrf)],
)
async def update_admin_template(
    template_id: int,
    payload: TemplateAdminUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> TemplateItem:
    _require_admin(current_user)
    tpl = (
        await db.execute(select(Template).where(Template.id == template_id))
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")

    if payload.name_pt is not None:
        tpl.name_pt = payload.name_pt.strip()
    if payload.prompt_base is not None:
        tpl.prompt_base = payload.prompt_base.strip()
    if payload.negative_prompt is not None:
        tpl.negative_prompt = payload.negative_prompt.strip() or DEFAULT_NEGATIVE_PROMPT
    if payload.duration_s is not None:
        tpl.duration_s = payload.duration_s
    if payload.credit_cost is not None:
        tpl.credit_cost = payload.credit_cost
    if payload.tags is not None:
        tpl.tags = [t.strip().lower() for t in payload.tags if t.strip()]
    if payload.badge is not None:
        tpl.badge = payload.badge.strip().lower() or None
    if payload.preview_key is not None:
        tpl.preview_key = payload.preview_key or None
    if payload.reference_video_key is not None:
        tpl.reference_video_key = payload.reference_video_key or None
    if payload.is_active is not None:
        tpl.is_active = payload.is_active

    await db.commit()
    await db.refresh(tpl)
    return _to_template_item(tpl, storage, include_prompt=True)
