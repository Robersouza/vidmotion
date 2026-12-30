from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
from datetime import datetime, timezone
import json
import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from redis.asyncio import Redis
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.deps import (
    authenticate_user_from_request,
    get_age_gate,
    get_app_settings,
    get_arq_pool,
    get_current_user,
    get_db_session,
    get_deepstrip,
    get_redis,
    get_storage,
    require_csrf,
)
from app.image_validation import (
    ImageValidationError,
    build_output_frame_key,
    strip_exif_from_bytes,
)
from app.ml.age_gate import compute_image_sha256
from app.ml.frame_fit import (
    FramingTooCloseError,
    compute_source_fit_from_bbox,
    describe_body_from_person,
    ensure_base_frame_for_fit,
    needs_base_frame,
)
from app.models import CreditLedger, Job, Template, User
from app.providers.deepstrip import (
    DeepStripProtocol,
    PermanentError,
    ProviderOutOfCreditsError,
    RetryableProviderError,
)
from app.rate_limit import enforce_sliding_window_rate_limit
from app.redis_client import (
    JOB_EVENTS_CHANNEL_PREFIX,
    cache_job_analysis_url,
    clear_cached_job_analysis_url,
    clear_upload_cache,
    get_age_gate_rejected,
    is_upload_cached,
    mark_age_gate_rejected,
    publish_job_event,
)
from app.retention import default_job_retention_at
from app.services.scaling import queue_for_user_plan
from app.schemas import (
    DetectedPerson,
    JobCreateRequest,
    JobCreateResponse,
    JobItem,
    JobListResponse,
    JobReanimateRequest,
    JobRegenerateResponse,
    JobSelectPersonRequest,
    JobSelectPersonResponse,
)
from app.storage import StorageProtocol

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["jobs"])
HTTP_422_STATUS = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)

TERMINAL_EVENT_STATUSES = frozenset({"ready", "failed", "deleted", "expired", "cancelled"})
MAX_FREE_FRAME_REJECTS = 2


def _encode_cursor(created_at: datetime, job_id: UUID) -> str:
    raw = f"{created_at.isoformat()}|{job_id}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        ts_str, id_str = raw.split("|", 1)
        return datetime.fromisoformat(ts_str), UUID(id_str)
    except Exception as exc:
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail="Invalid pagination cursor.",
        ) from exc


def _to_job_item(job: Job, storage: StorageProtocol) -> JobItem:
    result_frame_url = (
        storage.generate_presigned_get_url(key=job.result_frame_key)
        if job.result_frame_key
        else None
    )
    result_video_url = (
        storage.generate_presigned_get_url(key=job.result_video_key)
        if job.result_video_key
        else None
    )
    return JobItem(
        id=job.id,
        source_key=job.source_key or "",
        source_url=(
            storage.generate_presigned_get_url(key=job.source_key)
            if job.source_key
            else ""
        ),
        mode=job.mode,  # type: ignore[arg-type]
        template_id=job.template_id,
        current_step=job.current_step,
        source_faces=job.source_faces,
        person_id=job.person_id,
        source_fit=job.source_fit,  # type: ignore[arg-type]
        estimated_age=job.estimated_age,
        face_distance=job.face_distance,
        consent_at=job.consent_at,
        credits_held=job.credits_held,
        frame_reject_count=int(getattr(job, "frame_reject_count", 0) or 0),
        video_seed=job.video_seed,
        compiled_prompt=job.compiled_prompt,
        params=dict(job.params or {}),
        steps=dict(job.steps or {}),
        result_frame_url=result_frame_url,
        result_video_url=result_video_url,
        discarded_key=job.discarded_key,
        status=job.status,  # type: ignore[arg-type]
        error_code=job.error_code,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


async def _hold_credits_for_job(
    db: AsyncSession,
    *,
    user: User,
    job: Job,
    credit_cost: int,
) -> None:
    if credit_cost <= 0 or job.credits_held > 0:
        return
    if user.credits < credit_cost:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail="Créditos insuficientes para gerar este vídeo.",
        )
    user.credits -= credit_cost
    job.credits_held = credit_cost
    db.add(
        CreditLedger(
            user_id=user.id,
            job_id=job.id,
            delta=-credit_cost,
            reason="hold:job_enqueue",
        )
    )


@router.post(
    "/jobs",
    response_model=JobCreateResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_job(
    request: Request,
    payload: JobCreateRequest,
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_app_settings),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    arq_pool: Any = Depends(get_arq_pool),
    storage: StorageProtocol = Depends(get_storage),
    deepstrip: DeepStripProtocol | None = Depends(get_deepstrip),
    age_gate: Any | None = Depends(get_age_gate),
) -> JobCreateResponse | JSONResponse:
    expected_prefix = f"uploads/{current_user.id}/"
    is_shared_template_media = payload.source_key.startswith("templates/")
    if not payload.source_key.startswith(expected_prefix) and not is_shared_template_media:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Source key does not belong to the authenticated user.",
        )

    await enforce_sliding_window_rate_limit(
        redis,
        scope="jobs",
        subject_id=str(current_user.id),
        limit=settings.rate_limit_jobs_per_hour,
        window_seconds=3600,
    )

    selected_template: Template | None = None
    if payload.template_id is not None:
        tpl_res = await db.execute(
            select(Template).where(
                Template.id == payload.template_id,
                Template.is_active.is_(True),
            )
        )
        selected_template = tpl_res.scalar_one_or_none()
        if selected_template is None:
            raise HTTPException(
                status_code=HTTP_422_STATUS,
                detail="Selected template was not found or is inactive.",
            )
    credit_cost = selected_template.credit_cost if selected_template is not None else 0

    exists = await is_upload_cached(
        redis,
        key=payload.source_key,
        user_id=str(current_user.id),
    )
    if not exists:
        exists = await storage.head_object(key=payload.source_key)
    if not exists:
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail="Uploaded source object was not found.",
        )

    # Validate ownership of any secondary media keys in params
    params = dict(payload.params or {})
    for key_field in ("face_key", "video_key", "mask_key"):
        extra_key = params.get(key_field)
        if extra_key:
            extra_key_str = str(extra_key).strip()
            is_tpl_video = key_field == "video_key" and extra_key_str.startswith("templates/")
            if not extra_key_str.startswith(expected_prefix) and not is_tpl_video:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"{key_field} does not belong to the authenticated user.",
                )
            extra_exists = (
                False
                if is_tpl_video
                else await is_upload_cached(
                    redis, key=extra_key_str, user_id=str(current_user.id)
                )
            )
            if not extra_exists:
                extra_exists = await storage.head_object(key=extra_key_str)
            if not extra_exists:
                raise HTTPException(
                    status_code=HTTP_422_STATUS,
                    detail=f"Uploaded {key_field} object was not found.",
                )

    recreate_scene_direct = (
        payload.mode == "manual" and bool(params.get("recreate_scene", False))
    )
    require_frame_approval = (
        bool(settings.frame_approval_required)
        or bool(params.get("require_frame_approval", False))
    ) and payload.mode in {"template", "manual"} and not recreate_scene_direct
    if require_frame_approval:
        params["require_frame_approval"] = True
    enqueue_credit_cost = 0 if require_frame_approval else credit_cost
    now = datetime.now(timezone.utc)
    job = Job(
        user_id=current_user.id,
        mode=payload.mode,
        template_id=payload.template_id,
        user_prompt=payload.user_prompt,
        source_key=payload.source_key,
        result_frame_key=payload.source_key if recreate_scene_direct else None,
        params=params,
        consent_at=now,
        retention_at=default_job_retention_at(now),
        current_step="edit_frame" if recreate_scene_direct else "uploaded",
        status="queued",
        steps=(
            {
                "edit_frame": {
                    "status": "done",
                    "provider_mode": "skipped_recreate_scene",
                }
            }
            if recreate_scene_direct
            else {}
        ),
    )

    # Fase A: Local age gate (InsightFace buffalo_l genderage) BEFORE holding credits.
    # Never retries an already-rejected input hash; never logs image bytes or base64.
    age_gate_target_key: str | None = None
    if age_gate is not None:
        if payload.source_key.lower().endswith((".jpg", ".png", ".webp")):
            age_gate_target_key = payload.source_key
        elif params.get("face_key") and str(params["face_key"]).lower().endswith(
            (".jpg", ".png", ".webp")
        ):
            age_gate_target_key = str(params["face_key"]).strip()

    if age_gate is not None and age_gate_target_key is not None:
        raw_image_bytes = await storage.get_object(key=age_gate_target_key)
        content_hash = compute_image_sha256(raw_image_bytes)
        cached_rejection = await get_age_gate_rejected(redis, content_hash=content_hash)
        if cached_rejection is not None:
            cached_age = cached_rejection.get("estimated_age")
            job.estimated_age = float(cached_age) if cached_age is not None else None
            job.status = "failed"
            job.error_code = str(cached_rejection["error_code"])
            job.finished_at = datetime.now(timezone.utc)
            job.credits_held = 0
            db.add(job)
            await db.commit()
            await db.refresh(job)
            logger.info(
                "Age gate rejected cached input without retry",
                extra={
                    "job_id": str(job.id),
                    "source_key": age_gate_target_key,
                    "error_code": job.error_code,
                },
            )
            return JobCreateResponse(
                job_id=job.id,
                status="failed",
                error_code=job.error_code,
            )

        try:
            age_est = await age_gate(raw_image_bytes)
        except PermanentError as exc:
            est_age = getattr(exc, "estimated_age", None)
            job.estimated_age = float(est_age) if est_age is not None else None
            job.status = "failed"
            job.error_code = exc.code
            job.finished_at = datetime.now(timezone.utc)
            job.credits_held = 0
            db.add(job)
            await db.commit()
            await db.refresh(job)
            await mark_age_gate_rejected(
                redis,
                content_hash=content_hash,
                error_code=exc.code,
                estimated_age=job.estimated_age,
            )
            logger.info(
                "Age gate rejected input before credit hold",
                extra={
                    "job_id": str(job.id),
                    "source_key": age_gate_target_key,
                    "error_code": job.error_code,
                    "estimated_age": job.estimated_age,
                },
            )
            return JobCreateResponse(
                job_id=job.id,
                status="failed",
                error_code=job.error_code,
            )

        job.estimated_age = float(age_est.age)
        steps_ag = dict(job.steps or {})
        steps_ag["age_gate"] = {
            "status": "done",
            "age": float(age_est.age),
            "face_px": int(age_est.face_px),
            "score": float(age_est.score),
        }
        job.steps = steps_ag

    use_deepstrip_for_edit = (
        settings.edit_provider.lower() == "deepstrip"
        or settings.app_env == "test"
    )
    needs_upfront_person_analysis = (
        (
            payload.mode in {"template", "manual"}
            and not recreate_scene_direct
            and use_deepstrip_for_edit
        )
        or (
            payload.mode == "undress_still"
            and str(params.get("style") or "premium_v3") == "premium_v3"
        )
        or (
            payload.mode == "animate_photo"
            and bool(params.get("undress_before_animation", False))
        )
    )

    # When DeepStrip is configured and the mode uses persons/analyze, run it up front
    # so multi-person photos immediately return 202 needs_person_choice without enqueueing.
    if deepstrip is not None and needs_upfront_person_analysis:
        image_url = storage.presign_read(
            payload.source_key,
            ttl=settings.s3_provider_read_ttl_seconds,
        )
        try:
            persons = await deepstrip.analyze_persons(image_url)
        except PermanentError as exc:
            job.status = "failed"
            job.error_code = exc.code
            job.finished_at = datetime.now(timezone.utc)
            db.add(job)
            await db.commit()
            await db.refresh(job)
            return JobCreateResponse(
                job_id=job.id,
                status="failed",
                error_code=job.error_code,
            )
        except ProviderOutOfCreditsError:
            job.status = "needs_review"
            job.error_code = "provider_out_of_credits"
            db.add(job)
            await db.commit()
            await db.refresh(job)
            return JobCreateResponse(
                job_id=job.id,
                status="needs_review",
                error_code=job.error_code,
            )
        except RetryableProviderError:
            # Transient failure during pre-analysis: fall back to queueing so
            # the worker retries with exponential backoff.
            persons = None

        if persons is not None:
            if len(persons) == 0:
                job.source_faces = 0
                job.status = "failed"
                job.error_code = "no_person"
                job.finished_at = datetime.now(timezone.utc)
                db.add(job)
                await db.commit()
                await db.refresh(job)
                return JobCreateResponse(
                    job_id=job.id,
                    status="failed",
                    error_code="no_person",
                )

            job.source_faces = len(persons)
            first_age = persons[0].get("age")
            if first_age is not None:
                job.estimated_age = float(first_age)

            ages = [float(p["age"]) for p in persons if p.get("age") is not None]
            if ages and min(ages) < 18.0:
                job.status = "failed"
                job.error_code = "underage"
                job.finished_at = datetime.now(timezone.utc)
                db.add(job)
                await db.commit()
                await db.refresh(job)
                return JobCreateResponse(
                    job_id=job.id,
                    status="failed",
                    error_code="underage",
                )

            if len(persons) > 1:
                job.status = "needs_person_choice"
                job.steps = {
                    "edit_frame": {
                        "status": "waiting_person",
                        "persons": persons,
                    }
                }
                db.add(job)
                await db.commit()
                await db.refresh(job)
                await cache_job_analysis_url(
                    redis,
                    job_id=str(job.id),
                    image_url=image_url,
                    ttl_seconds=settings.s3_provider_read_ttl_seconds,
                )
                response_model = JobCreateResponse(
                    job_id=job.id,
                    status="needs_person_choice",
                    persons=[DetectedPerson.model_validate(p) for p in persons],
                )
                return JSONResponse(
                    status_code=status.HTTP_202_ACCEPTED,
                    content=response_model.model_dump(mode="json"),
                )

            # Single adult person detected: pre-populate person_id, body_desc and source_fit.
            chosen = persons[0]
            job.person_id = str(chosen["id"])
            if any(
                chosen.get(k)
                for k in ("build", "porte", "body_type", "skin_tone", "tom_de_pele", "hair", "cabelo")
            ):
                job.body_desc = describe_body_from_person(chosen)
            else:
                job.body_desc = str(chosen.get("gender") or "") or None
            bbox = chosen.get("bbox")
            if isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
                img_h = int((payload.params or {}).get("image_height") or 0)
                if img_h <= 0:
                    try:
                        import io as _io
                        from PIL import Image as _Image

                        raw_src = await storage.get_object(key=payload.source_key)
                        with _Image.open(_io.BytesIO(raw_src)) as _im:
                            img_h = int(_im.height)
                    except Exception:
                        img_h = 1000
                job.source_fit = compute_source_fit_from_bbox(bbox, img_h or 1000)

            if (
                selected_template is not None
                and job.source_fit
                and needs_base_frame(job.source_fit, selected_template.frame_fit)
                and getattr(request.app.state, "base_frame_builder", None) is not None
                and getattr(request.app.state, "frame_checker", None) is not None
            ):
                raw_src = await storage.get_object(key=payload.source_key)
                try:
                    await ensure_base_frame_for_fit(
                        source_bytes=raw_src,
                        source_fit=job.source_fit,
                        template_frame_fit=selected_template.frame_fit,
                        body_desc=job.body_desc or "",
                        base_frame_builder=request.app.state.base_frame_builder,
                        checklist_fn=request.app.state.frame_checker,
                        max_attempts=2,
                    )
                except FramingTooCloseError as exc:
                    raise HTTPException(
                        status_code=HTTP_422_STATUS,
                        detail=exc.message,
                    ) from exc

            db.add(job)
            await db.flush()
            await _hold_credits_for_job(
                db, user=current_user, job=job, credit_cost=enqueue_credit_cost
            )
            await db.commit()
            await db.refresh(job)
            await cache_job_analysis_url(
                redis,
                job_id=str(job.id),
                image_url=image_url,
                ttl_seconds=settings.s3_provider_read_ttl_seconds,
            )
        else:
            db.add(job)
            await db.flush()
            await _hold_credits_for_job(
                db, user=current_user, job=job, credit_cost=enqueue_credit_cost
            )
            await db.commit()
            await db.refresh(job)
    else:
        db.add(job)
        await db.flush()
        await _hold_credits_for_job(
            db, user=current_user, job=job, credit_cost=enqueue_credit_cost
        )
        await db.commit()
        await db.refresh(job)

    target_queue = queue_for_user_plan(
        getattr(current_user, "plan", "free"),
        getattr(current_user, "role", "user"),
    )
    await arq_pool.enqueue_job(
        "process_job",
        str(job.id),
        _job_id=f"job:{job.id}",
        _queue_name=target_queue,
    )

    try:
        await publish_job_event(
            redis,
            job_id=str(job.id),
            payload={
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
                "error_code": job.error_code,
                "created_at": job.created_at.isoformat(),
                "finished_at": None,
            },
        )
    except Exception:
        logger.warning(
            "Failed to publish initial job SSE event",
            extra={"job_id": str(job.id)},
        )

    logger.info(
        "Job queued",
        extra={
            "job_id": str(job.id),
            "user_id": str(current_user.id),
            "source_key": job.source_key,
            "status": job.status,
        },
    )
    return JobCreateResponse(job_id=job.id, status="queued")


@router.post(
    "/jobs/{job_id}/person",
    response_model=JobSelectPersonResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_csrf)],
)
async def select_job_person(
    job_id: UUID,
    payload: JobSelectPersonRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    arq_pool: Any = Depends(get_arq_pool),
) -> JobSelectPersonResponse:
    result = await db.execute(
        select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found.",
        )

    if job.status != "needs_person_choice":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Job is not waiting for person selection.",
        )

    steps = dict(job.steps or {})
    step_key = "head_swap_video" if job.mode == "head_swap_video" else "edit_frame"
    edit_step = dict(steps.get(step_key) or {})
    detected_persons = edit_step.get("persons")
    chosen_person: dict[str, Any] | None = None

    if isinstance(detected_persons, list) and detected_persons:
        for candidate in detected_persons:
            if isinstance(candidate, dict) and str(candidate.get("id")) == payload.person_id:
                chosen_person = candidate
                break
        if chosen_person is None:
            raise HTTPException(
                status_code=HTTP_422_STATUS,
                detail="Selected person_id was not found in detected persons.",
            )

    job.person_id = payload.person_id
    if chosen_person is not None:
        if chosen_person.get("gender"):
            job.body_desc = str(chosen_person["gender"])
        if chosen_person.get("age") is not None:
            job.estimated_age = float(chosen_person["age"])

    if job.template_id is not None and job.credits_held == 0:
        tpl_res = await db.execute(
            select(Template).where(Template.id == job.template_id)
        )
        tpl = tpl_res.scalar_one_or_none()
        if tpl is not None:
            await _hold_credits_for_job(
                db, user=current_user, job=job, credit_cost=tpl.credit_cost
            )

    job.status = "queued"
    edit_step["status"] = "queued"
    steps[step_key] = edit_step
    job.steps = steps
    await db.commit()
    await db.refresh(job)

    await arq_pool.enqueue_job(
        "process_job",
        str(job.id),
        _job_id=f"job:{job.id}:person",
    )

    try:
        await publish_job_event(
            redis,
            job_id=str(job.id),
            payload={
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
                "error_code": job.error_code,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    except Exception:
        logger.warning(
            "Failed to publish person selection SSE event",
            extra={"job_id": str(job.id)},
        )

    return JobSelectPersonResponse(
        job_id=job.id,
        status="queued",
        person_id=payload.person_id,
    )


@router.post(
    "/jobs/{job_id}/regenerate",
    response_model=JobRegenerateResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(require_csrf)],
)
async def regenerate_job_v3(
    job_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    storage: StorageProtocol = Depends(get_storage),
    deepstrip: DeepStripProtocol | None = Depends(get_deepstrip),
) -> JobRegenerateResponse:
    if deepstrip is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="DEEPSTRIP_KEY não configurada.",
        )
    result = await db.execute(
        select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")

    edit_step = dict((job.steps or {}).get("edit_frame") or {})
    provider_id = str(edit_step.get("provider_id") or "")
    if not provider_id or edit_step.get("provider_mode") != "v3":
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail="Regeneração gratuita disponível apenas para jobs concluídos com DeepStrip v3.",
        )

    new_id = await deepstrip.regenerate_v3(provider_id)
    if not new_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Regeneração gratuita indisponível (já utilizada ou expirada >24h).",
        )

    try:
        result_url = await deepstrip.poll_undress_v3(new_id)
        raw_bytes = await deepstrip.download_image(result_url)
        cleaned = await strip_exif_from_bytes(raw_bytes)
    except (PermanentError, RetryableProviderError, ImageValidationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Falha ao regenerar imagem v3: {exc}",
        ) from exc

    out_key = build_output_frame_key(
        user_id=job.user_id,
        job_id=job.id,
        ext=cleaned.ext,
    )
    await storage.put_object(
        key=out_key,
        data=cleaned.data,
        content_type=cleaned.content_type,
    )
    job.result_frame_key = out_key
    steps = dict(job.steps or {})
    edit_step["provider_id"] = new_id
    edit_step["regenerated"] = True
    steps["edit_frame"] = edit_step
    job.steps = steps
    await db.commit()
    await db.refresh(job)

    return JobRegenerateResponse(
        job_id=job.id,
        status=job.status,  # type: ignore[arg-type]
        result_frame_url=storage.generate_presigned_get_url(key=out_key),
    )


@router.post(
    "/jobs/{job_id}/reanimate",
    response_model=JobCreateResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def reanimate_job_frame(
    job_id: UUID,
    payload: JobReanimateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    arq_pool: Any = Depends(get_arq_pool),
) -> JobCreateResponse:
    """Create a new queued job reusing an existing `result_frame_key` (0 DeepStrip credits)."""
    result = await db.execute(
        select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
    )
    parent = result.scalar_one_or_none()
    if parent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    if not parent.result_frame_key:
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail="Este job ainda não possui um frame editado para reanimar.",
        )

    now = datetime.now(timezone.utc)
    custom_prompt = (payload.prompt or "").strip() or None
    reanimate_params: dict[str, Any] = {
        "resolution": payload.resolution,
        "duration_s": payload.duration_s,
        "reused_from_job_id": str(parent.id),
        "raw_prompt": payload.raw_prompt,
        "recreate_scene": payload.recreate_scene,
        "identity_strength": payload.identity_strength,
        "force_rebuild_base_frame": payload.rebuild_base_frame,
    }
    if payload.negative_prompt and payload.negative_prompt.strip():
        reanimate_params["negative_prompt"] = payload.negative_prompt.strip()
    if payload.scene_prompt and payload.scene_prompt.strip():
        reanimate_params["scene_prompt"] = payload.scene_prompt.strip()

    new_job = Job(
        user_id=current_user.id,
        mode="manual" if (custom_prompt and not payload.rebuild_base_frame) else parent.mode,
        template_id=(
            parent.template_id
            if payload.rebuild_base_frame
            else (None if custom_prompt else parent.template_id)
        ),
        user_prompt=custom_prompt or parent.user_prompt,
        source_key=parent.source_key,
        source_faces=parent.source_faces,
        person_id=parent.person_id,
        body_desc=parent.body_desc,
        source_fit=parent.source_fit,
        estimated_age=parent.estimated_age,
        consent_at=parent.consent_at or now,
        retention_at=default_job_retention_at(now),
        result_frame_key=parent.result_frame_key,
        current_step="edit_frame",
        status="queued",
        params=reanimate_params,
        steps={
            "edit_frame": {
                "status": "done",
                "provider_mode": "reused",
                "reused_from": str(parent.id),
            }
        },
    )
    db.add(new_job)
    await db.commit()
    await db.refresh(new_job)

    target_queue = queue_for_user_plan(
        getattr(current_user, "plan", "free"),
        getattr(current_user, "role", "user"),
    )
    await arq_pool.enqueue_job(
        "process_job",
        str(new_job.id),
        _job_id=f"job:{new_job.id}",
        _queue_name=target_queue,
    )

    try:
        await publish_job_event(
            redis,
            job_id=str(new_job.id),
            payload={
                "job_id": str(new_job.id),
                "status": new_job.status,
                "current_step": new_job.current_step,
                "error_code": None,
                "created_at": new_job.created_at.isoformat(),
                "finished_at": None,
            },
        )
    except Exception:
        pass

    return JobCreateResponse(job_id=new_job.id, status="queued")


@router.post(
    "/jobs/{job_id}/approve",
    response_model=JobCreateResponse,
    dependencies=[Depends(require_csrf)],
)
async def approve_job_frame(
    job_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    arq_pool: Any = Depends(get_arq_pool),
) -> JobCreateResponse:
    """Approve generated preview frame, debit credits ONCE, and enqueue `animated`."""
    result = await db.execute(
        select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    if job.status != "awaiting_frame_approval":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Job não está aguardando aprovação de frame.",
        )

    credit_cost = 0
    if job.template_id is not None:
        tpl = (
            await db.execute(select(Template).where(Template.id == job.template_id))
        ).scalar_one_or_none()
        if tpl is not None:
            credit_cost = int(tpl.credit_cost)

    await _hold_credits_for_job(db, user=current_user, job=job, credit_cost=credit_cost)

    steps = dict(job.steps or {})
    steps["frame_approval"] = {
        "status": "approved",
        "approved_at": datetime.now(timezone.utc).isoformat(),
    }
    job.steps = steps
    job.status = "queued"
    await db.commit()
    await db.refresh(job)

    await arq_pool.enqueue_job(
        "process_job",
        str(job.id),
        _job_id=f"job:{job.id}:approve",
    )

    try:
        await publish_job_event(
            redis,
            job_id=str(job.id),
            payload={
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
                "progress": 55,
                "stage_label": "Frame aprovado! Animando vídeo...",
                "error_code": None,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    except Exception:
        pass

    return JobCreateResponse(job_id=job.id, status="queued")


@router.post(
    "/jobs/{job_id}/reject",
    response_model=JobCreateResponse,
    dependencies=[Depends(require_csrf)],
)
async def reject_job_frame(
    job_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    arq_pool: Any = Depends(get_arq_pool),
) -> JobCreateResponse:
    """Reject preview frame and regenerate free up to 2x (no credit debit)."""
    result = await db.execute(
        select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    if job.status != "awaiting_frame_approval":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Job não está aguardando aprovação de frame.",
        )

    if int(job.frame_reject_count or 0) >= MAX_FREE_FRAME_REJECTS:
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail="Limite de 2 regenerações gratuitas atingido. Aprove o frame atual ou cancele o job.",
        )

    job.frame_reject_count = int(job.frame_reject_count or 0) + 1
    steps = dict(job.steps or {})
    steps["edit_frame"] = {"status": "pending", "retry_reject": job.frame_reject_count}
    steps["frame_approval"] = {"status": "rejected", "count": job.frame_reject_count}
    job.steps = steps
    job.current_step = "uploaded"
    job.status = "queued"
    await db.commit()
    await db.refresh(job)

    await arq_pool.enqueue_job(
        "process_job",
        str(job.id),
        _job_id=f"job:{job.id}:reject:{job.frame_reject_count}",
    )

    try:
        await publish_job_event(
            redis,
            job_id=str(job.id),
            payload={
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
                "progress": 20,
                "stage_label": f"Gerando novo frame grátis ({job.frame_reject_count}/{MAX_FREE_FRAME_REJECTS})...",
                "error_code": None,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    except Exception:
        pass

    return JobCreateResponse(job_id=job.id, status="queued")


@router.post(
    "/jobs/{job_id}/cancel",
    response_model=JobCreateResponse,
    dependencies=[Depends(require_csrf)],
)
async def cancel_job(
    job_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
) -> JobCreateResponse:
    """Cancel a pending/awaiting_frame_approval job without debiting credits."""
    result = await db.execute(
        select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    if job.status not in {"awaiting_frame_approval", "queued", "needs_person_choice"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Job não pode ser cancelado neste estado.",
        )

    if job.credits_held > 0:
        refund = job.credits_held
        current_user.credits += refund
        job.credits_held = 0
        db.add(
            CreditLedger(
                user_id=current_user.id,
                job_id=job.id,
                delta=refund,
                reason="refund:user_cancelled",
            )
        )

    job.status = "cancelled"
    job.finished_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(job)

    try:
        await publish_job_event(
            redis,
            job_id=str(job.id),
            payload={
                "job_id": str(job.id),
                "status": "cancelled",
                "current_step": job.current_step,
                "error_code": None,
                "finished_at": job.finished_at.isoformat() if job.finished_at else None,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    except Exception:
        pass

    return JobCreateResponse(job_id=job.id, status="cancelled")


@router.get("/jobs", response_model=JobListResponse)
async def list_jobs(
    page: int = Query(default=1, ge=1, le=10000),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> JobListResponse:
    total_result = await db.execute(
        select(func.count()).select_from(Job).where(Job.user_id == current_user.id)
    )
    total = int(total_result.scalar_one())

    stmt = select(Job).where(Job.user_id == current_user.id)
    if cursor:
        cursor_ts, cursor_id = _decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                Job.created_at < cursor_ts,
                and_(Job.created_at == cursor_ts, Job.id < cursor_id),
            )
        )
        stmt = stmt.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit + 1)
    else:
        offset = (page - 1) * limit
        stmt = (
            stmt.order_by(Job.created_at.desc(), Job.id.desc())
            .offset(offset)
            .limit(limit + 1)
        )

    rows = list((await db.execute(stmt)).scalars().all())
    has_next = len(rows) > limit
    page_rows = rows[:limit]
    next_cursor = (
        _encode_cursor(page_rows[-1].created_at, page_rows[-1].id)
        if has_next and page_rows
        else None
    )

    return JobListResponse(
        items=[_to_job_item(job, storage) for job in page_rows],
        total=total,
        page=page,
        limit=limit,
        has_next=has_next,
        next_cursor=next_cursor,
    )


@router.get("/jobs/{job_id}", response_model=JobItem)
async def get_job(
    job_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    storage: StorageProtocol = Depends(get_storage),
) -> JobItem:
    result = await db.execute(
        select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found.",
        )
    return _to_job_item(job, storage)


@router.delete(
    "/jobs/{job_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_job(
    job_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis: Redis = Depends(get_redis),
    storage: StorageProtocol = Depends(get_storage),
) -> Response:
    result = await db.execute(
        select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found.",
        )

    source_key = job.source_key
    result_frame_key = job.result_frame_key
    result_video_key = job.result_video_key
    other_refs = 0
    if source_key:
        other_refs_result = await db.execute(
            select(func.count())
            .select_from(Job)
            .where(Job.source_key == source_key, Job.id != job.id)
        )
        other_refs = int(other_refs_result.scalar_one())

        if other_refs == 0:
            await storage.delete_object(key=source_key)
            await clear_upload_cache(redis, key=source_key)

    if result_frame_key:
        await storage.delete_object(key=result_frame_key)
    if result_video_key:
        await storage.delete_object(key=result_video_key)

    await clear_cached_job_analysis_url(redis, job_id=str(job_id))

    await db.delete(job)
    await db.commit()

    try:
        await publish_job_event(
            redis,
            job_id=str(job_id),
            payload={
                "job_id": str(job_id),
                "status": "deleted",
                "error_code": None,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    except Exception:
        logger.warning(
            "Failed to publish job deletion SSE event",
            extra={"job_id": str(job_id)},
        )

    logger.info(
        "Job deleted",
        extra={
            "job_id": str(job_id),
            "user_id": str(current_user.id),
            "object_deleted": other_refs == 0,
        },
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/jobs/{job_id}/events")
async def stream_job_events(
    job_id: UUID,
    request: Request,
    settings: Settings = Depends(get_app_settings),
    redis: Redis = Depends(get_redis),
) -> StreamingResponse:
    # Use a short-lived DB session so SSE streams never hold a pooled DB connection.
    async with request.app.state.session_factory() as db:
        current_user = await authenticate_user_from_request(
            request, settings, redis, db
        )
        result = await db.execute(
            select(Job).where(Job.id == job_id, Job.user_id == current_user.id)
        )
        job = result.scalar_one_or_none()
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Job not found.",
            )
        initial_status = job.status
        initial_snapshot = {
            "job_id": str(job.id),
            "status": job.status,
            "current_step": job.current_step,
            "error_code": job.error_code,
            "created_at": job.created_at.isoformat(),
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        }

    async def event_generator() -> AsyncIterator[str]:
        yield f"event: status\ndata: {json.dumps(initial_snapshot)}\n\n"

        if initial_status in TERMINAL_EVENT_STATUSES:
            return

        channel = f"{JOB_EVENTS_CHANNEL_PREFIX}{job_id}"
        pubsub = redis.pubsub()
        await pubsub.subscribe(channel)
        loop = asyncio.get_running_loop()
        last_heartbeat = loop.time()

        try:
            while True:
                if await request.is_disconnected():
                    break

                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=1.0,
                )
                if message and message.get("type") == "message":
                    raw_data = message.get("data")
                    data_str = (
                        raw_data.decode("utf-8")
                        if isinstance(raw_data, bytes)
                        else str(raw_data)
                    )
                    yield f"event: status\ndata: {data_str}\n\n"
                    try:
                        parsed = json.loads(data_str)
                        if parsed.get("status") in TERMINAL_EVENT_STATUSES:
                            break
                    except json.JSONDecodeError:
                        pass
                else:
                    now = loop.time()
                    if now - last_heartbeat >= settings.sse_heartbeat_seconds:
                        yield ": keepalive\n\n"
                        last_heartbeat = now
        except asyncio.CancelledError:
            raise
        finally:
            try:
                await pubsub.unsubscribe(channel)
                await pubsub.aclose()
            except Exception:
                pass

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
