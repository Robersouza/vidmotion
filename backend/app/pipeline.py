from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import logging
from typing import Any
import uuid

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.image_validation import (
    ImageValidationError,
    build_output_frame_key,
    strip_exif_from_bytes,
)
from app.models import CreditLedger, Job, User
from app.providers.deepstrip import (
    DeepStripProtocol,
    InvalidParamsError,
    InvalidPersonIdError,
    PermanentError,
    ProviderOutOfCreditsError,
    RetryableProviderError,
)
from app.redis_client import (
    cache_job_analysis_url,
    clear_cached_job_analysis_url,
    get_cached_job_analysis_url,
    publish_job_event,
)
from app.storage import StorageProtocol

logger = logging.getLogger(__name__)

# M2a stops before the video adapter.
PIPELINE_STEPS: tuple[str, ...] = ("edit_frame",)
TERMINAL_JOB_STATUSES = frozenset({"ready", "failed", "needs_review"})
RETRY_BACKOFF_SECONDS: tuple[int, ...] = (5, 20, 60)
MAX_RETRIES_BY_STEP: dict[str, int] = {
    "edit_frame": 2,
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

    Returns (result_url, provider_id, provider_mode, last_v3_id).
    Raises PersonChoiceRequired sentinel via returning early after setting job.status.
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
                # Re-run persons/analyze with a fresh presigned URL once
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


async def advance(
    job_id: uuid.UUID | str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    storage: StorageProtocol,
    redis: Redis | None,
    deepstrip: DeepStripProtocol,
    read_ttl: int = 3600,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, Any]:
    """Idempotent job state machine advancing the first incomplete step.

    M2a scope: executes `edit_frame` and stops before the video adapter.
    """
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
        next_step: str | None = None
        for step_name in PIPELINE_STEPS:
            if (steps_map.get(step_name) or {}).get("status") != "done":
                next_step = step_name
                break

        if next_step is None:
            return {
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
            }

        # Currently only `edit_frame` is in M2a PIPELINE_STEPS.
        max_retries = MAX_RETRIES_BY_STEP[next_step]
        started_at = _now_utc().isoformat()
        job.status = "running"
        step_state = dict(steps_map.get(next_step) or {})
        step_state.update({"status": "running", "started_at": started_at})
        steps_map[next_step] = step_state
        job.steps = steps_map
        await db.commit()
        await _emit_job_event(redis, job)

        attempts = 0
        run_state: dict[str, Any] = {}
        last_error: Exception | None = None

        for attempt_idx in range(max_retries + 1):
            attempts = attempt_idx + 1
            try:
                (
                    result_url,
                    provider_id,
                    provider_mode,
                ) = await _run_edit_frame_once(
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
                return {
                    "job_id": str(job.id),
                    "status": job.status,
                    "current_step": job.current_step,
                    "result_frame_key": out_key,
                }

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
                    return {
                        "job_id": str(job.id),
                        "status": job.status,
                        "current_step": job.current_step,
                        "result_frame_key": out_key,
                    }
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
