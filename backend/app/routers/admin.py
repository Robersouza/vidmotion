from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_current_user, get_db_session, get_storage, require_csrf
from app.image_validation import ImageValidationError, read_upload_bounded
from app.ml.compiler import SeedError, compile_prompt, validate_blocks
from app.models import AudioBed, Template, User
from app.services.metrics import compute_admin_metrics
from app.services.template_import import parse_bulk_templates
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


class AdminTemplateCreate(BaseModel):
    slug: str
    name_pt: str
    category: str = "geral"
    frame_fit: str = "medium"
    tags: list[str] = Field(default_factory=list)
    block_1: str = ""
    block_2: str = ""
    block_3: str = ""
    block_4: str = ""
    block_5: str = ""
    negative: str = ""
    negative_extra: str = ""
    duration_s: int = 5
    credit_cost: int = 10
    # Optional legacy fields kept for backward compatibility
    prompt_base: str | None = None
    negative_prompt: str | None = None
    badge: str | None = None
    preview_key: str | None = None
    reference_video_key: str | None = None
    is_active: bool = True


class AdminTemplatePatch(BaseModel):
    slug: str | None = None
    name_pt: str | None = None
    category: str | None = None
    frame_fit: str | None = None
    tags: list[str] | None = None
    block_1: str | None = None
    block_2: str | None = None
    block_3: str | None = None
    block_4: str | None = None
    block_5: str | None = None
    negative: str | None = None
    negative_extra: str | None = None
    duration_s: int | None = None
    credit_cost: int | None = None
    is_active: bool | None = None


class AdminTemplateImportRequest(BaseModel):
    text: str
    overwrite: bool = False


def _raise_field_422(field: str, message: str) -> None:
    raise HTTPException(
        status_code=HTTP_422_STATUS,
        detail=[{"loc": ["body", field], "msg": message, "type": "value_error"}],
    )


def _serialize_admin_template(
    tpl: Template,
    storage: StorageProtocol | None = None,
) -> dict[str, Any]:
    preview_url = (
        storage.generate_presigned_get_url(key=tpl.preview_key)
        if (storage is not None and tpl.preview_key)
        else None
    )
    return {
        "id": tpl.id,
        "slug": tpl.slug,
        "name_pt": tpl.name_pt,
        "category": tpl.category,
        "frame_fit": tpl.frame_fit,
        "tags": list(tpl.tags or []),
        "block_1": tpl.block_1,
        "block_2": tpl.block_2,
        "block_3": tpl.block_3,
        "block_4": tpl.block_4,
        "block_5": tpl.block_5,
        "negative": tpl.negative,
        "negative_extra": tpl.negative_extra,
        "prompt_base": tpl.prompt_base,
        "duration_s": tpl.duration_s,
        "credit_cost": tpl.credit_cost,
        "badge": tpl.badge,
        "preview_key": tpl.preview_key,
        "preview_url": preview_url,
        "reference_video_key": tpl.reference_video_key,
        "is_active": tpl.is_active,
        "verified": tpl.verified,
        "verified_at": tpl.verified_at.isoformat() if tpl.verified_at else None,
        "generation_count": tpl.generation_count,
        "success_rate": tpl.success_rate,
        "created_at": tpl.created_at.isoformat() if tpl.created_at else None,
    }


def _validate_admin_template_dict(data: dict[str, Any]) -> None:
    name_pt = str(data.get("name_pt") or "").strip()
    if not name_pt:
        _raise_field_422("name_pt", "name_pt é obrigatório e não pode ser vazio.")
    try:
        validate_blocks(data)
    except SeedError as exc:
        _raise_field_422(exc.field, exc.message)


def _build_template_from_dict(data: dict[str, Any]) -> Template:
    pos, neg = compile_prompt(data, "")
    tags = [str(t).strip() for t in (data.get("tags") or []) if str(t).strip()]
    raw_fit = str(data.get("frame_fit") or "medium").strip().lower()
    frame_fit = raw_fit if raw_fit in {"full_body", "medium", "close"} else "medium"
    return Template(
        slug=str(data["slug"]).strip(),
        name_pt=str(data["name_pt"]).strip(),
        category=(str(data.get("category") or "geral").strip() or "geral"),
        frame_fit=frame_fit,
        tags=tags,
        block_1=str(data["block_1"]).strip(),
        block_2=str(data["block_2"]).strip(),
        block_3=str(data["block_3"]).strip(),
        block_4=str(data["block_4"]).strip(),
        block_5=str(data["block_5"]).strip(),
        negative=str(data.get("negative") or "").strip(),
        negative_extra=str(data.get("negative_extra") or "").strip(),
        prompt_base=pos,
        negative_prompt=neg,
        duration_s=int(data.get("duration_s", 5)),
        credit_cost=int(data.get("credit_cost", 10)),
        is_active=True,
        verified=False,
        verified_at=None,
        generation_count=0,
        success_rate=None,
    )


@router.get("/templates")
async def list_admin_templates(
    verified: bool | None = Query(default=None),
    include_inactive: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> list[dict[str, Any]]:
    _require_admin(current_user)
    stmt = select(Template)
    if not include_inactive:
        stmt = stmt.where(Template.is_active.is_(True))
    if verified is not None:
        stmt = stmt.where(Template.verified.is_(verified))
    stmt = stmt.order_by(Template.id.desc())
    rows = list((await db.execute(stmt)).scalars().all())
    return [_serialize_admin_template(r) for r in rows]


@router.post(
    "/templates",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_admin_template(
    body: AdminTemplateCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> dict[str, Any]:
    _require_admin(current_user)
    data = body.model_dump()
    data["slug"] = data["slug"].strip()

    has_any_block = any(str(data.get(f"block_{i}") or "").strip() for i in range(1, 6))
    is_legacy = bool(data.get("prompt_base")) and not has_any_block
    if not is_legacy:
        _validate_admin_template_dict(data)
    elif not str(data.get("name_pt") or "").strip():
        _raise_field_422("name_pt", "name_pt é obrigatório e não pode ser vazio.")

    existing = (
        await db.execute(select(Template).where(Template.slug == data["slug"]))
    ).scalar_one_or_none()
    if existing is not None:
        _raise_field_422("slug", f"slug '{data['slug']}' já existe.")

    tpl = _build_template_from_dict(data)
    if is_legacy:
        tpl.prompt_base = str(data["prompt_base"]).strip()
        tpl.negative_prompt = str(data.get("negative_prompt") or "").strip()
    tpl.badge = (str(data.get("badge") or "").strip().lower() or None)
    tpl.preview_key = data.get("preview_key") or None
    tpl.reference_video_key = data.get("reference_video_key") or None
    tpl.is_active = bool(data.get("is_active", True))

    db.add(tpl)
    await db.commit()
    await db.refresh(tpl)
    return _serialize_admin_template(tpl, storage)


@router.post(
    "/templates/import",
    dependencies=[Depends(require_csrf)],
)
async def import_admin_templates(
    body: AdminTemplateImportRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    _require_admin(current_user)
    items, errors = parse_bulk_templates(body.text)

    # Check DB slug collisions before persisting anything (atomic batch)
    existing_by_slug: dict[str, Template] = {}
    conflicts: list[str] = []
    if items:
        candidate_slugs = [it["slug"] for it in items]
        existing_rows = list(
            (
                await db.execute(
                    select(Template).where(Template.slug.in_(candidate_slugs))
                )
            )
            .scalars()
            .all()
        )
        existing_by_slug = {r.slug: r for r in existing_rows}
        if not body.overwrite:
            for idx, it in enumerate(items, start=1):
                if it["slug"] in existing_by_slug:
                    conflicts.append(it["slug"])
                    errors.append(
                        {
                            "index": idx,
                            "slug": it["slug"],
                            "field": "slug",
                            "message": f"slug '{it['slug']}' já existe no banco.",
                        }
                    )

    if errors:
        return JSONResponse(
            status_code=HTTP_422_STATUS,
            content={"created": 0, "updated": 0, "conflicts": conflicts, "errors": errors},
        )

    created_count = 0
    updated_count = 0
    for it in items:
        existing_tpl = existing_by_slug.get(it["slug"])
        if existing_tpl is not None and body.overwrite:
            pos, neg = compile_prompt(it, "")
            existing_tpl.name_pt = str(it["name_pt"]).strip()
            existing_tpl.category = (str(it.get("category") or "geral").strip() or "geral")
            existing_tpl.tags = [str(t).strip() for t in (it.get("tags") or []) if str(t).strip()]
            existing_tpl.block_1 = str(it["block_1"]).strip()
            existing_tpl.block_2 = str(it["block_2"]).strip()
            existing_tpl.block_3 = str(it["block_3"]).strip()
            existing_tpl.block_4 = str(it["block_4"]).strip()
            existing_tpl.block_5 = str(it["block_5"]).strip()
            existing_tpl.negative = str(it.get("negative") or "").strip()
            existing_tpl.negative_extra = str(it.get("negative_extra") or "").strip()
            existing_tpl.prompt_base = pos
            existing_tpl.negative_prompt = neg
            existing_tpl.duration_s = int(it.get("duration_s", 5))
            existing_tpl.credit_cost = int(it.get("credit_cost", 10))
            existing_tpl.is_active = True
            existing_tpl.verified = False
            existing_tpl.verified_at = None
            updated_count += 1
        else:
            db.add(_build_template_from_dict(it))
            created_count += 1
    await db.commit()

    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content={"created": created_count, "updated": updated_count, "conflicts": [], "errors": []},
    )


@router.patch(
    "/templates/{template_id}",
    dependencies=[Depends(require_csrf)],
)
async def patch_admin_template(
    template_id: int,
    body: AdminTemplatePatch,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    _require_admin(current_user)
    tpl = (
        await db.execute(select(Template).where(Template.id == template_id))
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")

    updates = body.model_dump(exclude_unset=True)
    merged = {
        "slug": (updates.get("slug", tpl.slug) or "").strip(),
        "name_pt": updates.get("name_pt", tpl.name_pt),
        "category": updates.get("category", tpl.category),
        "tags": updates.get("tags", list(tpl.tags or [])),
        "block_1": updates.get("block_1", tpl.block_1),
        "block_2": updates.get("block_2", tpl.block_2),
        "block_3": updates.get("block_3", tpl.block_3),
        "block_4": updates.get("block_4", tpl.block_4),
        "block_5": updates.get("block_5", tpl.block_5),
        "negative": updates.get("negative", tpl.negative),
        "negative_extra": updates.get("negative_extra", tpl.negative_extra),
        "duration_s": updates.get("duration_s", tpl.duration_s),
        "credit_cost": updates.get("credit_cost", tpl.credit_cost),
    }
    _validate_admin_template_dict(merged)

    if merged["slug"] != tpl.slug:
        conflict = (
            await db.execute(select(Template).where(Template.slug == merged["slug"]))
        ).scalar_one_or_none()
        if conflict is not None:
            _raise_field_422("slug", f"slug '{merged['slug']}' já existe.")

    tpl.slug = merged["slug"]
    tpl.name_pt = str(merged["name_pt"]).strip()
    tpl.category = (str(merged["category"] or "geral").strip() or "geral")
    if "frame_fit" in updates and updates["frame_fit"] is not None:
        raw_fit = str(updates["frame_fit"]).strip().lower()
        if raw_fit not in {"full_body", "medium", "close"}:
            _raise_field_422("frame_fit", "frame_fit deve ser full_body, medium ou close.")
        tpl.frame_fit = raw_fit
    tpl.tags = [str(t).strip() for t in (merged["tags"] or []) if str(t).strip()]
    tpl.block_1 = str(merged["block_1"]).strip()
    tpl.block_2 = str(merged["block_2"]).strip()
    tpl.block_3 = str(merged["block_3"]).strip()
    tpl.block_4 = str(merged["block_4"]).strip()
    tpl.block_5 = str(merged["block_5"]).strip()
    tpl.negative = str(merged["negative"] or "").strip()
    tpl.negative_extra = str(merged["negative_extra"] or "").strip()
    tpl.duration_s = int(merged["duration_s"])
    tpl.credit_cost = int(merged["credit_cost"])
    if "is_active" in updates and updates["is_active"] is not None:
        tpl.is_active = bool(updates["is_active"])

    pos, neg = compile_prompt(tpl, "")
    tpl.prompt_base = pos
    tpl.negative_prompt = neg

    await db.commit()
    await db.refresh(tpl)
    return _serialize_admin_template(tpl)


@router.post(
    "/templates/{template_id}/duplicate",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def duplicate_admin_template(
    template_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    _require_admin(current_user)
    src = (
        await db.execute(select(Template).where(Template.id == template_id))
    ).scalar_one_or_none()
    if src is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")

    base_slug = f"{src.slug}-copia"
    candidate = base_slug
    suffix = 2
    while (
        await db.execute(select(Template.id).where(Template.slug == candidate))
    ).scalar_one_or_none() is not None:
        candidate = f"{base_slug}-{suffix}"
        suffix += 1

    copy_tpl = Template(
        slug=candidate,
        name_pt=f"{src.name_pt} (cópia)",
        category=src.category,
        tags=list(src.tags or []),
        block_1=src.block_1,
        block_2=src.block_2,
        block_3=src.block_3,
        block_4=src.block_4,
        block_5=src.block_5,
        negative=src.negative,
        negative_extra=src.negative_extra,
        prompt_base=src.prompt_base,
        negative_prompt=src.negative_prompt,
        duration_s=src.duration_s,
        credit_cost=src.credit_cost,
        is_active=True,
        verified=False,
        verified_at=None,
        generation_count=0,
        success_rate=None,
    )
    db.add(copy_tpl)
    await db.commit()
    await db.refresh(copy_tpl)
    return _serialize_admin_template(copy_tpl)


@router.post(
    "/templates/{template_id}/verify",
    dependencies=[Depends(require_csrf)],
)
async def verify_admin_template(
    template_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    _require_admin(current_user)
    tpl = (
        await db.execute(select(Template).where(Template.id == template_id))
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")

    tpl.verified = True
    tpl.verified_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(tpl)
    return _serialize_admin_template(tpl)


@router.post(
    "/templates/{template_id}/unpublish",
    dependencies=[Depends(require_csrf)],
)
async def unpublish_admin_template(
    template_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    _require_admin(current_user)
    tpl = (
        await db.execute(select(Template).where(Template.id == template_id))
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")

    tpl.verified = False
    await db.commit()
    await db.refresh(tpl)
    return _serialize_admin_template(tpl)


@router.delete(
    "/templates/{template_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def soft_delete_admin_template(
    template_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    _require_admin(current_user)
    tpl = (
        await db.execute(select(Template).where(Template.id == template_id))
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")

    tpl.is_active = False
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
