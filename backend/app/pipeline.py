from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import logging
import random
from typing import Any
import uuid

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.image_validation import (
    ImageValidationError,
    build_output_frame_key,
    build_output_video_key,
    strip_exif_from_bytes,
)
from app.models import CreditLedger, Job, Template, User
from app.prompt_compiler import compile_prompt
from app.providers.deepstrip import (
    DeepStripProtocol,
    InvalidParamsError,
    InvalidPersonIdError,
    PermanentError,
    ProviderOutOfCreditsError,
    RetryableProviderError,
)
from app.providers.video import VideoProviderProtocol
from app.redis_client import (
    cache_job_analysis_url,
    clear_cached_job_analysis_url,
    get_cached_job_analysis_url,
    publish_job_event,
)
from app.storage import StorageProtocol

logger = logging.getLogger(__name__)

PIPELINE_STEPS: tuple[str, ...] = ("edit_frame", "animated")
TERMINAL_JOB_STATUSES = frozenset({"ready", "failed", "needs_review"})
RETRY_BACKOFF_SECONDS: tuple[int, ...] = (5, 20, 60)
MAX_RETRIES_BY_STEP: dict[str, int] = {
    "edit_frame": 2,
    "animated": 2,
}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _format_body_desc_v2(
    *,
    gender: str | None,
    body_shape: str | None = None,
    boobs: str | None = None,
) -> str:
    parts = [p for p in (gender, body_shape, boobs) if p]
    return ", ".join(parts)


async def _emit_job_event(redis: Redis | None, job: Job) -> None:
    if redis is None:
        return
    try:
        await publish_job_event(
            redis,
            job_id=str(job.id),
            payload={
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
                "error_code": job.error_code,
                "finished_at": job.finished_at.isoformat() if job.finished_at else None,
                "updated_at": _now_utc().isoformat(),
            },
        )
    except Exception:
        logger.warning(
            "Failed to publish job SSE update",
            extra={"job_id": str(job.id), "status": job.status},
        )


async def _refund_held_credits(db: AsyncSession, job: Job, *, reason: str) -> None:
    if job.credits_held <= 0:
        return
    user_result = await db.execute(select(User).where(User.id == job.user_id))
    user = user_result.scalar_one_or_none()
    if user is None:
        return
    refund_amount = job.credits_held
    user.credits += refund_amount
    job.credits_held = 0
    db.add(
        CreditLedger(
            user_id=user.id,
            job_id=job.id,
            delta=refund_amount,
            reason=reason,
        )
    )


async def _run_edit_frame_once(
    *,
    db: AsyncSession,
    job: Job,
    storage: StorageProtocol,
    redis: Redis | None,
    deepstrip: DeepStripProtocol,
    read_ttl: int,
    run_state: dict[str, Any],
) -> tuple[str, str, str]:
    """Run one attempt of the edit_frame step per m2.md section 4.

    Returns (result_url, provider_id, provider_mode).
    """
    image_url: str | None = None
    if job.person_id and redis is not None:
        image_url = await get_cached_job_analysis_url(redis, job_id=str(job.id))

    if not image_url:
        image_url = storage.presign_read(job.source_key, ttl=read_ttl)

    selected_gender: str | None = job.body_desc if job.body_desc in {"male", "female"} else None

    if not job.person_id:
        persons = await deepstrip.analyze_persons(image_url)
        if not persons:
            job.source_faces = 0
            raise PermanentError("no_person", "No person detected in source image")

        job.source_faces = len(persons)
        first_age = persons[0].get("age")
        if first_age is not None:
            job.estimated_age = float(first_age)

        ages = [float(p["age"]) for p in persons if p.get("age") is not None]
        if ages and min(ages) < 18.0:
            raise PermanentError("underage", "Detected person under 18")

        if len(persons) > 1:
            if redis is not None:
                await cache_job_analysis_url(
                    redis,
                    job_id=str(job.id),
                    image_url=image_url,
                    ttl_seconds=read_ttl,
                )
            steps = dict(job.steps or {})
            step_info = dict(steps.get("edit_frame") or {})
            step_info["status"] = "waiting_person"
            step_info["persons"] = persons
            steps["edit_frame"] = step_info
            job.steps = steps
            job.status = "needs_person_choice"
            await db.commit()
            await _emit_job_event(redis, job)
            return ("", "", "waiting_person")

        chosen = persons[0]
        job.person_id = str(chosen["id"])
        selected_gender = str(chosen.get("gender") or "") or None
        job.body_desc = selected_gender
        if redis is not None:
            await cache_job_analysis_url(
                redis,
                job_id=str(job.id),
                image_url=image_url,
                ttl_seconds=read_ttl,
            )
        await db.commit()

    # Submit v3 (primary path for both single and multi-person).
    # Fall back to premium_v2 + automask + base64 ONLY if v3 returns
    # invalid_person_id or invalid_params twice.
    v3_invalid_person_count = 0
    v3_invalid_params_count = 0

    while True:
        try:
            undress_id = await deepstrip.submit_undress_v3(
                image_url=image_url,
                person_id=str(job.person_id),
                person_gender=selected_gender,
            )
            run_state["last_v3_id"] = undress_id
            result_url = await deepstrip.poll_undress_v3(undress_id)
            if selected_gender:
                job.body_desc = selected_gender
            return (result_url, undress_id, "v3")
        except InvalidPersonIdError:
            v3_invalid_person_count += 1
            if v3_invalid_person_count < 2:
                image_url = storage.presign_read(job.source_key, ttl=read_ttl)
                persons = await deepstrip.analyze_persons(image_url)
                if not persons:
                    raise PermanentError("no_person", "No person detected on re-analysis")
                ages = [float(p["age"]) for p in persons if p.get("age") is not None]
                if ages and min(ages) < 18.0:
                    job.estimated_age = float(persons[0]["age"])
                    raise PermanentError("underage", "Detected person under 18")
                job.person_id = str(persons[0]["id"])
                selected_gender = str(persons[0].get("gender") or "") or selected_gender
                continue
            break
        except InvalidParamsError:
            v3_invalid_params_count += 1
            if v3_invalid_params_count < 2:
                continue
            break

    # Fallback to premium_v2 with automask=True and base64 in memory (never persisted in DB).
    logger.warning(
        "Falling back to DeepStrip premium_v2 after repeated v3 rejection",
        extra={
            "job_id": str(job.id),
            "invalid_person_count": v3_invalid_person_count,
            "invalid_params_count": v3_invalid_params_count,
        },
    )
    raw_source = await storage.get_object(key=job.source_key)
    source_b64 = base64.b64encode(raw_source).decode("ascii")
    try:
        v2_id = await deepstrip.submit_undress_v2(source_image_b64=source_b64)
        result_url = await deepstrip.poll_undress_v1(v2_id)
    except PermanentError:
        if v3_invalid_person_count >= 2:
            raise PermanentError("no_person", "v3 invalid_person_id x2 and v2 fallback failed")
        raise

    job.body_desc = _format_body_desc_v2(gender=selected_gender) or job.body_desc
    return (result_url, v2_id, "premium_v2")


async def _execute_edit_frame_step(
    *,
    db: AsyncSession,
    job: Job,
    storage: StorageProtocol,
    redis: Redis | None,
    deepstrip: DeepStripProtocol,
    read_ttl: int,
    sleep_fn: Callable[[float], Awaitable[None]],
) -> dict[str, Any] | None:
    """Execute `edit_frame`. Returns a response dict if pipeline should stop, or None to continue."""
    max_retries = MAX_RETRIES_BY_STEP["edit_frame"]
    started_at = _now_utc().isoformat()
    job.status = "running"
    steps_map = dict(job.steps or {})
    step_state = dict(steps_map.get("edit_frame") or {})
    step_state.update({"status": "running", "started_at": started_at})
    steps_map["edit_frame"] = step_state
    job.steps = steps_map
    await db.commit()
    await _emit_job_event(redis, job)

    attempts = 0
    run_state: dict[str, Any] = {}
    last_error: Exception | None = None

    for attempt_idx in range(max_retries + 1):
        attempts = attempt_idx + 1
        try:
            result_url, provider_id, provider_mode = await _run_edit_frame_once(
                db=db,
                job=job,
                storage=storage,
                redis=redis,
                deepstrip=deepstrip,
                read_ttl=read_ttl,
                run_state=run_state,
            )

            if provider_mode == "waiting_person":
                return {
                    "job_id": str(job.id),
                    "status": "needs_person_choice",
                    "current_step": job.current_step,
                }

            raw_result = await deepstrip.download_image(result_url)
            try:
                cleaned = await strip_exif_from_bytes(raw_result)
            except ImageValidationError as exc:
                raise PermanentError("bad_image", str(exc)) from exc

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
            job.current_step = "edit_frame"
            steps_done = dict(job.steps or {})
            steps_done["edit_frame"] = {
                "status": "done",
                "attempts": attempts,
                "provider_id": provider_id,
                "provider_mode": provider_mode,
                "started_at": started_at,
                "finished_at": _now_utc().isoformat(),
            }
            job.steps = steps_done
            await db.commit()

            if redis is not None:
                await clear_cached_job_analysis_url(redis, job_id=str(job.id))

            await _emit_job_event(redis, job)
            logger.info(
                "Step edit_frame completed",
                extra={
                    "job_id": str(job.id),
                    "provider_mode": provider_mode,
                    "attempts": attempts,
                    "result_frame_key": out_key,
                },
            )
            return None

        except PermanentError as exc:
            job.status = "failed"
            job.error_code = exc.code
            job.finished_at = _now_utc()
            steps_fail = dict(job.steps or {})
            steps_fail["edit_frame"] = {
                "status": "failed",
                "attempts": attempts,
                "error_code": exc.code,
                "started_at": started_at,
                "finished_at": job.finished_at.isoformat(),
            }
            job.steps = steps_fail
            await db.commit()
            if redis is not None:
                await clear_cached_job_analysis_url(redis, job_id=str(job.id))
            await _emit_job_event(redis, job)
            logger.info(
                "Job failed with permanent error",
                extra={
                    "job_id": str(job.id),
                    "error_code": exc.code,
                    "estimated_age": job.estimated_age,
                },
            )
            return {
                "job_id": str(job.id),
                "status": "failed",
                "error_code": exc.code,
            }

        except ProviderOutOfCreditsError:
            job.status = "needs_review"
            job.error_code = "provider_out_of_credits"
            steps_rev = dict(job.steps or {})
            steps_rev["edit_frame"] = {
                "status": "needs_review",
                "attempts": attempts,
                "error_code": "provider_out_of_credits",
                "started_at": started_at,
                "finished_at": _now_utc().isoformat(),
            }
            job.steps = steps_rev
            await _refund_held_credits(
                db,
                job,
                reason="refund:provider_out_of_credits",
            )
            await db.commit()
            await _emit_job_event(redis, job)
            return {
                "job_id": str(job.id),
                "status": "needs_review",
                "error_code": "provider_out_of_credits",
            }

        except RetryableProviderError as exc:
            last_error = exc
            logger.warning(
                "Retryable error in edit_frame",
                extra={
                    "job_id": str(job.id),
                    "attempt": attempts,
                    "max_attempts": max_retries + 1,
                    "error": str(exc),
                },
            )
            if attempt_idx < max_retries:
                delay = RETRY_BACKOFF_SECONDS[
                    min(attempt_idx, len(RETRY_BACKOFF_SECONDS) - 1)
                ]
                await sleep_fn(delay)
                continue

    # Retries exhausted: try free v3 regenerate once before marking needs_review.
    last_v3_id = run_state.get("last_v3_id")
    if last_v3_id is not None:
        try:
            regen_id = await deepstrip.regenerate_v3(last_v3_id)
            if regen_id:
                result_url = await deepstrip.poll_undress_v3(regen_id)
                raw_result = await deepstrip.download_image(result_url)
                cleaned = await strip_exif_from_bytes(raw_result)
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
                job.current_step = "edit_frame"
                steps_done = dict(job.steps or {})
                steps_done["edit_frame"] = {
                    "status": "done",
                    "attempts": attempts + 1,
                    "provider_id": regen_id,
                    "provider_mode": "v3_regenerate",
                    "started_at": started_at,
                    "finished_at": _now_utc().isoformat(),
                }
                job.steps = steps_done
                await db.commit()
                if redis is not None:
                    await clear_cached_job_analysis_url(redis, job_id=str(job.id))
                await _emit_job_event(redis, job)
                return None
        except Exception as regen_exc:
            logger.warning(
                "Free v3 regenerate attempt failed before needs_review",
                extra={"job_id": str(job.id), "error": str(regen_exc)},
            )

    job.status = "needs_review"
    job.error_code = "provider_error"
    steps_rev = dict(job.steps or {})
    steps_rev["edit_frame"] = {
        "status": "needs_review",
        "attempts": attempts,
        "error_code": "provider_error",
        "started_at": started_at,
        "finished_at": _now_utc().isoformat(),
    }
    job.steps = steps_rev
    await _refund_held_credits(db, job, reason="refund:edit_frame_retries_exhausted")
    await db.commit()
    await _emit_job_event(redis, job)
    logger.error(
        "Step edit_frame exhausted retries; moved to needs_review",
        extra={"job_id": str(job.id), "error": str(last_error)},
    )
    return {
        "job_id": str(job.id),
        "status": "needs_review",
        "error_code": "provider_error",
    }


async def _execute_animated_step(
    *,
    db: AsyncSession,
    job: Job,
    storage: StorageProtocol,
    redis: Redis | None,
    video_provider: VideoProviderProtocol,
    read_ttl: int,
    sleep_fn: Callable[[float], Awaitable[None]],
) -> dict[str, Any]:
    """Execute `animated` step per m2.md sections 5 and 6."""
    if not job.result_frame_key:
        raise RuntimeError("animated step requires result_frame_key from edit_frame")

    template: Template | None = None
    if job.template_id is not None:
        tpl_result = await db.execute(
            select(Template).where(Template.id == job.template_id)
        )
        template = tpl_result.scalar_one_or_none()

    compiled = compile_prompt(
        mode=job.mode,
        prompt_base=template.prompt_base if template is not None else None,
        user_prompt=job.user_prompt,
        body_desc=job.body_desc,
        negative_prompt=template.negative_prompt if template is not None else None,
    )
    duration_s = template.duration_s if template is not None else 5
    seed = job.video_seed if job.video_seed is not None else random.randint(0, 2**31 - 1)

    max_retries = MAX_RETRIES_BY_STEP["animated"]
    started_at = _now_utc().isoformat()
    job.status = "running"
    job.video_seed = seed
    job.compiled_prompt = compiled.prompt
    steps_map = dict(job.steps or {})
    steps_map["animated"] = {
        "status": "running",
        "started_at": started_at,
    }
    job.steps = steps_map
    await db.commit()
    await _emit_job_event(redis, job)

    frame_url = storage.presign_read(job.result_frame_key, ttl=read_ttl)
    attempts = 0
    last_error: Exception | None = None

    for attempt_idx in range(max_retries + 1):
        attempts = attempt_idx + 1
        try:
            gen = await video_provider.generate_video(
                image_url=frame_url,
                prompt=compiled.prompt,
                negative_prompt=compiled.negative_prompt,
                duration=duration_s,
                resolution="480p",
                seed=seed,
            )

            video_key = build_output_video_key(user_id=job.user_id, job_id=job.id)
            await storage.put_object(
                key=video_key,
                data=gen.video_bytes,
                content_type=gen.content_type,
            )

            finished_at = _now_utc()
            job.result_video_key = video_key
            job.current_step = "ready"
            job.status = "ready"
            job.finished_at = finished_at
            steps_done = dict(job.steps or {})
            steps_done["animated"] = {
                "status": "done",
                "attempts": attempts,
                "provider_id": gen.provider_id,
                "started_at": started_at,
                "finished_at": finished_at.isoformat(),
            }
            job.steps = steps_done
            await db.commit()
            await _emit_job_event(redis, job)

            logger.info(
                "Step animated completed; job ready",
                extra={
                    "job_id": str(job.id),
                    "attempts": attempts,
                    "result_video_key": video_key,
                    "video_seed": seed,
                },
            )
            return {
                "job_id": str(job.id),
                "status": "ready",
                "current_step": "ready",
                "result_frame_key": job.result_frame_key,
                "result_video_key": video_key,
            }

        except PermanentError as exc:
            finished_at = _now_utc()
            job.status = "failed"
            job.error_code = exc.code
            job.finished_at = finished_at
            steps_fail = dict(job.steps or {})
            steps_fail["animated"] = {
                "status": "failed",
                "attempts": attempts,
                "error_code": exc.code,
                "started_at": started_at,
                "finished_at": finished_at.isoformat(),
            }
            job.steps = steps_fail
            await db.commit()
            await _emit_job_event(redis, job)
            return {
                "job_id": str(job.id),
                "status": "failed",
                "error_code": exc.code,
            }

        except ProviderOutOfCreditsError:
            job.status = "needs_review"
            job.error_code = "provider_out_of_credits"
            steps_rev = dict(job.steps or {})
            steps_rev["animated"] = {
                "status": "needs_review",
                "attempts": attempts,
                "error_code": "provider_out_of_credits",
                "started_at": started_at,
                "finished_at": _now_utc().isoformat(),
            }
            job.steps = steps_rev
            await _refund_held_credits(
                db,
                job,
                reason="refund:video_provider_out_of_credits",
            )
            await db.commit()
            await _emit_job_event(redis, job)
            return {
                "job_id": str(job.id),
                "status": "needs_review",
                "error_code": "provider_out_of_credits",
            }

        except RetryableProviderError as exc:
            last_error = exc
            logger.warning(
                "Retryable error in animated",
                extra={
                    "job_id": str(job.id),
                    "attempt": attempts,
                    "max_attempts": max_retries + 1,
                    "error": str(exc),
                },
            )
            if attempt_idx < max_retries:
                delay = RETRY_BACKOFF_SECONDS[
                    min(attempt_idx, len(RETRY_BACKOFF_SECONDS) - 1)
                ]
                await sleep_fn(delay)
                continue

    job.status = "needs_review"
    job.error_code = "video_provider_error"
    steps_rev = dict(job.steps or {})
    steps_rev["animated"] = {
        "status": "needs_review",
        "attempts": attempts,
        "error_code": "video_provider_error",
        "started_at": started_at,
        "finished_at": _now_utc().isoformat(),
    }
    job.steps = steps_rev
    await _refund_held_credits(db, job, reason="refund:animated_retries_exhausted")
    await db.commit()
    await _emit_job_event(redis, job)
    logger.error(
        "Step animated exhausted retries; moved to needs_review",
        extra={"job_id": str(job.id), "error": str(last_error)},
    )
    return {
        "job_id": str(job.id),
        "status": "needs_review",
        "error_code": "video_provider_error",
    }


async def advance(
    job_id: uuid.UUID | str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    storage: StorageProtocol,
    redis: Redis | None,
    deepstrip: DeepStripProtocol,
    video_provider: VideoProviderProtocol | None = None,
    read_ttl: int = 3600,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, Any]:
    """Idempotent job state machine advancing `edit_frame` -> `animated` -> `ready`."""
    parsed_id = job_id if isinstance(job_id, uuid.UUID) else uuid.UUID(str(job_id))

    async with session_factory() as db:
        result = await db.execute(select(Job).where(Job.id == parsed_id))
        job = result.scalar_one_or_none()
        if job is None:
            logger.warning("advance() called for missing job", extra={"job_id": str(parsed_id)})
            return {"job_id": str(parsed_id), "status": "not_found"}

        if job.status in TERMINAL_JOB_STATUSES:
            return {
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
            }

        if job.status == "needs_person_choice" and not job.person_id:
            return {
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
            }

        steps_map = dict(job.steps or {})
        if (steps_map.get("edit_frame") or {}).get("status") != "done":
            stop_result = await _execute_edit_frame_step(
                db=db,
                job=job,
                storage=storage,
                redis=redis,
                deepstrip=deepstrip,
                read_ttl=read_ttl,
                sleep_fn=sleep_fn,
            )
            if stop_result is not None:
                return stop_result

        # Refresh step status; if no video provider is wired (M2a mode), stop cleanly.
        steps_map = dict(job.steps or {})
        if video_provider is None:
            return {
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
                "result_frame_key": job.result_frame_key,
            }

        if (steps_map.get("animated") or {}).get("status") != "done":
            return await _execute_animated_step(
                db=db,
                job=job,
                storage=storage,
                redis=redis,
                video_provider=video_provider,
                read_ttl=read_ttl,
                sleep_fn=sleep_fn,
            )

        return {
            "job_id": str(job.id),
            "status": job.status,
            "current_step": job.current_step,
            "result_frame_key": job.result_frame_key,
            "result_video_key": job.result_video_key,
        }
