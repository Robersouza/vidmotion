from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_current_user, get_db_session, require_csrf
from app.models import Template, TemplateInteraction, User
from app.schemas import TemplateInteractionResponse, TemplateItem

router = APIRouter(prefix="/v1", tags=["templates"])


@router.get("/templates", response_model=list[TemplateItem])
async def list_templates(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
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

    items: list[TemplateItem] = []
    for row in rows:
        inter = inter_map.get(row.id)
        items.append(
            TemplateItem(
                id=row.id,
                slug=row.slug,
                name_pt=row.name_pt,
                duration_s=row.duration_s,
                credit_cost=row.credit_cost,
                tags=list(row.tags or []),
                badge=row.badge,
                likes_count=row.likes_count,
                liked=bool(inter.liked) if inter else False,
                favorited=bool(inter.favorited) if inter else False,
            )
        )
    return items


@router.get("/templates/public", response_model=list[TemplateItem])
async def list_public_templates(
    db: AsyncSession = Depends(get_db_session),
) -> list[TemplateItem]:
    """Public read-only catalog for discovery before login."""
    result = await db.execute(
        select(Template)
        .where(Template.is_active.is_(True))
        .order_by(Template.id.asc())
    )
    return [
        TemplateItem(
            id=row.id,
            slug=row.slug,
            name_pt=row.name_pt,
            duration_s=row.duration_s,
            credit_cost=row.credit_cost,
            tags=list(row.tags or []),
            badge=row.badge,
            likes_count=row.likes_count,
        )
        for row in result.scalars().all()
    ]


async def _get_or_create_interaction(
    db: AsyncSession,
    *,
    user_id,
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
