from __future__ import annotations

from typing import Any
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_current_user, get_db_session, get_storage, require_csrf
from app.image_validation import ImageValidationError, read_upload_bounded
from app.models import AudioBed, Template, User
from app.services.metrics import compute_admin_metrics
from app.storage import StorageProtocol

router = APIRouter(prefix="/v1/admin", tags=["admin"])
HTTP_422_STATUS = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)
MAX_AUDIO_BED_BYTES = 15 * 1024 * 1024
ALLOWED_AUDIO_EXTS = {
    ".mp3": ("mp3", "audio/mpeg"),
    ".wav": ("wav", "audio/wav"),
    ".m4a": ("m4a", "audio/mp4"),
    ".ogg": ("ogg", "audio/ogg"),
}


def _require_admin(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso restrito a administradores.",
        )


@router.get("/metrics")
async def get_admin_metrics(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    _require_admin(current_user)
    return await compute_admin_metrics(db)


@router.get("/audio-beds")
async def list_audio_beds(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> list[dict[str, Any]]:
    _require_admin(current_user)
    rows = list((await db.execute(select(AudioBed).order_by(AudioBed.id.desc()))).scalars().all())
    return [
        {
            "id": r.id,
            "template_id": r.template_id,
            "key": r.key,
            "is_active": r.is_active,
        }
        for r in rows
    ]


@router.post(
    "/templates/{template_id}/audio-bed",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def upload_template_audio_bed(
    template_id: int,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> dict[str, Any]:
    _require_admin(current_user)
    tpl = (
        await db.execute(select(Template).where(Template.id == template_id))
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")

    filename = (file.filename or "").lower()
    matched = next(
        (val for suffix, val in ALLOWED_AUDIO_EXTS.items() if filename.endswith(suffix)),
        None,
    )
    if matched is None:
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail="Formato de áudio não suportado. Envie MP3, WAV, M4A ou OGG.",
        )
    ext, content_type = matched

    try:
        raw_bytes = await read_upload_bounded(file, max_bytes=MAX_AUDIO_BED_BYTES)
    except ImageValidationError as exc:
        raise HTTPException(status_code=HTTP_422_STATUS, detail=str(exc)) from exc
    finally:
        await file.close()

    if not raw_bytes:
        raise HTTPException(status_code=HTTP_422_STATUS, detail="Arquivo de áudio vazio.")

    key = f"audio_beds/{template_id}/{uuid.uuid4()}.{ext}"
    await storage.put_object(key=key, data=raw_bytes, content_type=content_type)

    # Deactivate previous beds for this template so the new one is the active bed
    existing = list(
        (
            await db.execute(
                select(AudioBed).where(
                    AudioBed.template_id == template_id,
                    AudioBed.is_active.is_(True),
                )
            )
        ).scalars().all()
    )
    for old in existing:
        old.is_active = False

    bed = AudioBed(template_id=template_id, key=key, is_active=True)
    db.add(bed)
    await db.commit()
    await db.refresh(bed)

    return {
        "id": bed.id,
        "template_id": bed.template_id,
        "key": bed.key,
        "is_active": bed.is_active,
    }
