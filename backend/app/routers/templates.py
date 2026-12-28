from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_current_user, get_db_session
from app.models import Template, User
from app.schemas import TemplateItem

router = APIRouter(prefix="/v1", tags=["templates"])


@router.get("/templates", response_model=list[TemplateItem])
async def list_templates(
    _current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> list[TemplateItem]:
    result = await db.execute(
        select(Template)
        .where(Template.is_active.is_(True))
        .order_by(Template.id.asc())
    )
    rows = result.scalars().all()
    return [TemplateItem.model_validate(row) for row in rows]
