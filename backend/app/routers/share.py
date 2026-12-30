from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import secrets
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_current_user, get_db_session, get_storage, require_csrf
from app.models import Job, ShareLink, User
from app.storage import StorageProtocol

router = APIRouter(tags=["share"])

SHARE_TTL_DAYS = 30


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


async def _load_active_share(
    token: str,
    db: AsyncSession,
    storage: StorageProtocol,
) -> dict[str, Any]:
    link = (
        await db.execute(select(ShareLink).where(ShareLink.token == token))
    ).scalar_one_or_none()
    if link is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Link de compartilhamento não encontrado.",
        )

    now = datetime.now(timezone.utc)
    if _ensure_utc(link.expires_at) <= now:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Link de compartilhamento expirado.",
        )

    job = (
        await db.execute(select(Job).where(Job.id == link.job_id))
    ).scalar_one_or_none()
    if job is None or job.status == "expired":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conteúdo não disponível.",
        )

    thumb_key = job.result_frame_key or job.source_key
    thumb_url = (
        storage.generate_presigned_get_url(key=thumb_key) if thumb_key else ""
    )
    video_url = (
        storage.generate_presigned_get_url(key=job.result_video_key)
        if job.result_video_key
        else ""
    )
    return {
        "token": link.token,
        "job_id": str(job.id),
        "thumb_url": thumb_url,
        "video_url": video_url,
        "expires_at": link.expires_at.isoformat(),
    }


@router.post(
    "/v1/jobs/{job_id}/share",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_share_link(
    job_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    job = (
        await db.execute(
            select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
        )
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    if job.status != "ready":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Apenas jobs concluídos (ready) podem ser compartilhados.",
        )

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=SHARE_TTL_DAYS)
    token = secrets.token_urlsafe(24)

    link = ShareLink(token=token, job_id=job.id, expires_at=expires_at)
    db.add(link)
    await db.commit()

    return {
        "token": token,
        "job_id": str(job.id),
        "share_path": f"/s/{token}",
        "expires_at": expires_at.isoformat(),
    }


@router.get("/v1/share/{token}")
async def get_share_metadata(
    token: str,
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> dict[str, Any]:
    """Public JSON metadata for a valid share token (404 when expired/missing)."""
    return await _load_active_share(token, db, storage)


@router.get("/s/{token}", response_class=HTMLResponse)
async def public_share_page(
    token: str,
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> HTMLResponse:
    """Public share page with OpenGraph thumb image and CTA (no login required)."""
    data = await _load_active_share(token, db, storage)
    og_image = html.escape(data["thumb_url"], quote=True)
    video_src = html.escape(data["video_url"], quote=True)

    media_html = (
        f'<video src="{video_src}" poster="{og_image}" controls playsinline '
        f'style="max-width:100%;max-height:70vh;border-radius:12px;background:#000;"></video>'
        if video_src
        else f'<img src="{og_image}" alt="Preview" style="max-width:100%;border-radius:12px;" />'
    )

    page = f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>VidMotion — Vídeo Compartilhado</title>
  <meta property="og:type" content="video.other" />
  <meta property="og:title" content="VidMotion — Vídeo Compartilhado" />
  <meta property="og:description" content="Crie seus próprios vídeos com IA no VidMotion." />
  <meta property="og:image" content="{og_image}" />
</head>
<body style="margin:0;background:#0b0812;color:#f5f3ff;font-family:system-ui,sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center;padding:24px;">
  <main style="max-width:720px;width:100%;text-align:center;">
    <h1 style="font-size:1.5rem;margin-bottom:16px;">VidMotion</h1>
    {media_html}
    <div style="margin-top:24px;">
      <a href="/register" style="display:inline-block;padding:12px 24px;border-radius:10px;background:#a855f7;color:#fff;text-decoration:none;font-weight:700;">
        Criar minha conta no VidMotion
      </a>
    </div>
  </main>
</body>
</html>"""
    return HTMLResponse(content=page, status_code=200)
