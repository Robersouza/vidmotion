from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import logging
import os
import random
import shutil
import subprocess
import tempfile
import time
from typing import Any
import uuid

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audio_mix import mix_audio_bed_nonblocking
from app.video_interpolate import TARGET_FPS as INTERPOLATE_TARGET_FPS, interpolate_video_32fps
from app.image_validation import (
    ImageValidationError,
    build_output_frame_key,
    build_output_video_key,
    strip_exif_from_bytes,
)
from app.models import AudioBed, CreditLedger, Job, Template, User
from app.ml.compiler import compile_prompt as compile_template_blocks
from app.ml.frame_fit import (
    FramingTooCloseError,
    build_base_frame,
    compute_source_fit_from_bbox,
    describe_body_from_person,
    ensure_base_frame_for_fit,
    needs_base_frame,
)
from app.prompt_compiler import CompiledPrompt, compile_prompt
from app.providers.deepstrip import (
    DeepStripProtocol,
    InvalidParamsError,
    InvalidPersonIdError,
    PermanentError,
    ProviderOutOfCreditsError,
    RetryableProviderError,
)
from app.providers.video import VideoProviderProtocol
from app.services.template_metrics import update_template_success_metrics
from app.redis_client import (
    cache_job_analysis_url,
    clear_cached_job_analysis_url,
    get_cached_job_analysis_url,
    publish_job_event,
)
from app.services.metrics import record_job_metric
from app.storage import StorageProtocol

logger = logging.getLogger(__name__)

PIPELINE_STEPS: tuple[str, ...] = ("edit_frame", "animated")
TERMINAL_JOB_STATUSES = frozenset({"ready", "failed", "needs_review", "expired", "cancelled"})
RETRY_BACKOFF_SECONDS: tuple[int, ...] = (5, 20, 60)
MAX_RETRIES_BY_STEP: dict[str, int] = {
    "edit_frame": 2,
    "animated": 2,
    "direct": 2,
}
FFMPEG_SEMAPHORE = asyncio.Semaphore(2)


def _transcode_webm_to_mp4_sync(webm_bytes: bytes) -> bytes:
    """Convert .webm bytes to H.264/AAC .mp4 using ffmpeg (-threads 2)."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg not found")
    with tempfile.TemporaryDirectory(prefix="vidmotion_webm_") as tmpdir:
        in_path = os.path.join(tmpdir, "in.webm")
        out_path = os.path.join(tmpdir, "out.mp4")
        with open(in_path, "wb") as f_in:
            f_in.write(webm_bytes)
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-threads",
                "1",
                "-i",
                in_path,
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-filter_threads",
                "1",
                "-vf",
                "scale='min(1280,trunc(iw/2)*2)':'-2'",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-x264-params",
                "rc-lookahead=0:threads=1:ref=1:bframes=0",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-movflags",
                "+faststart",
                out_path,
            ],
            capture_output=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0 or not os.path.exists(out_path):
            stderr_tail = (proc.stderr or b"").decode("utf-8", errors="ignore")[-400:]
            raise RetryableProviderError(
                f"ffmpeg webm->mp4 failed (rc={proc.returncode}): {stderr_tail}"
            )
        with open(out_path, "rb") as f_out:
            return f_out.read()


async def _ensure_mp4_video_key(
    *,
    video_key: str,
    job: Job,
    storage: StorageProtocol,
) -> str:
    """If input reference video is .webm and ffmpeg is available, transcode to .mp4 in B2.

    Falls back to the original .webm key if ffmpeg cannot transcode within container RAM.
    """
    if not video_key.lower().endswith(".webm"):
        return video_key
    if not shutil.which("ffmpeg"):
        return video_key
    raw_webm = await storage.get_object(key=video_key)
    try:
        async with FFMPEG_SEMAPHORE:
            mp4_bytes = await asyncio.to_thread(_transcode_webm_to_mp4_sync, raw_webm)
    except Exception as exc:
        logger.warning(
            "ffmpeg webm->mp4 skipped; falling back to original .webm URL",
            extra={"job_id": str(job.id), "error": str(exc)},
        )
        return video_key
    converted_key = f"out/{job.user_id}/{job.id}/input_converted.mp4"
    await storage.put_object(
        key=converted_key,
        data=mp4_bytes,
        content_type="video/mp4",
    )
    return converted_key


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


def _guess_mime_from_key(key: str) -> str:
    lower = key.lower()
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


async def _emit_job_event(
    redis: Redis | None,
    job: Job,
    *,
    progress: int | None = None,
    stage_label: str | None = None,
) -> None:
    if redis is None:
        return
    try:
        payload: dict[str, Any] = {
            "job_id": str(job.id),
            "status": job.status,
            "current_step": job.current_step,
            "error_code": job.error_code,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
            "updated_at": _now_utc().isoformat(),
        }
        if progress is not None:
            payload["progress"] = max(0, min(100, int(progress)))
        if stage_label:
            payload["stage_label"] = stage_label
        await publish_job_event(redis, job_id=str(job.id), payload=payload)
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
    """Run one attempt of the edit_frame step per m2.md section 4."""
    params = dict(job.params or {})
    image_url: str | None = None
    if job.person_id and redis is not None:
        image_url = await get_cached_job_analysis_url(redis, job_id=str(job.id))

    if not image_url:
        image_url = storage.presign_read(job.source_key, ttl=read_ttl)

    selected_gender: str | None = (
        params.get("person_gender")
        or (job.body_desc if job.body_desc in {"male", "female"} else None)
    )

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
        selected_gender = params.get("person_gender") or str(chosen.get("gender") or "") or None
        if any(
            chosen.get(k)
            for k in ("build", "porte", "body_type", "skin_tone", "tom_de_pele", "hair", "cabelo")
        ):
            job.body_desc = describe_body_from_person(chosen)
        else:
            job.body_desc = selected_gender
        bbox = chosen.get("bbox")
        if isinstance(bbox, (list, tuple)) and len(bbox) >= 4 and not job.source_fit:
            img_h = int(params.get("image_height") or 0)
            if img_h <= 0 and job.source_key:
                try:
                    import io as _io
                    from PIL import Image as _Image

                    raw_src = await storage.get_object(key=job.source_key)
                    with _Image.open(_io.BytesIO(raw_src)) as _im:
                        img_h = int(_im.height)
                except Exception:
                    img_h = 1000
            job.source_fit = compute_source_fit_from_bbox(bbox, img_h or 1000)
        if redis is not None:
            await cache_job_analysis_url(
                redis,
                job_id=str(job.id),
                image_url=image_url,
                ttl_seconds=read_ttl,
            )
        await db.commit()

    # Submit v3 (primary path for both single and multi-person).
    v3_invalid_person_count = 0
    v3_invalid_params_count = 0
    v3_body_shape = params.get("body_shape")
    v3_boobs = params.get("boobs")

    while True:
        try:
            submit_kwargs: dict[str, Any] = {
                "image_url": image_url,
                "person_id": str(job.person_id),
                "person_gender": selected_gender,
            }
            if v3_body_shape:
                submit_kwargs["body_shape"] = v3_body_shape
            if v3_boobs:
                submit_kwargs["boobs"] = v3_boobs

            undress_id = await deepstrip.submit_undress_v3(**submit_kwargs)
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
        v2_id = await deepstrip.submit_undress_v2(
            source_image_b64=source_b64,
            body_shape=params.get("body_shape"),
            boobs=params.get("boobs"),
            hair=params.get("hair"),
        )
        result_url = await deepstrip.poll_undress_v1(v2_id)
    except PermanentError:
        if v3_invalid_person_count >= 2:
            raise PermanentError("no_person", "v3 invalid_person_id x2 and v2 fallback failed")
        raise

    job.body_desc = (
        _format_body_desc_v2(
            gender=selected_gender,
            body_shape=params.get("body_shape"),
            boobs=params.get("boobs"),
        )
        or job.body_desc
    )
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


HIGH_PLANS = frozenset({"pro", "high", "enterprise"})


async def _execute_animated_step(
    *,
    db: AsyncSession,
    job: Job,
    storage: StorageProtocol,
    redis: Redis | None,
    video_provider: VideoProviderProtocol,
    read_ttl: int,
    sleep_fn: Callable[[float], Awaitable[None]],
    video_qc: Callable[[bytes, bytes], Awaitable[Any]] | None = None,
    audio_mix_runner: Callable[[list[str]], bytes] | None = None,
    seed_count: int = 1,
    interpolate: bool = False,
    interpolate_runner: Callable[[list[str]], bytes] | None = None,
) -> dict[str, Any]:
    """Execute `animated` step via fal.ai Wan I2V (supports template + manual + 480p/720p)."""
    if not job.result_frame_key:
        raise RuntimeError("animated step requires result_frame_key from edit_frame")

    params = dict(job.params or {})
    template: Template | None = None
    if job.template_id is not None:
        tpl_result = await db.execute(
            select(Template).where(Template.id == job.template_id)
        )
        template = tpl_result.scalar_one_or_none()

    custom_template_prompt = (job.user_prompt or "").strip() or None
    has_five_blocks = (
        template is not None
        and bool((template.block_1 or "").strip())
        and bool((template.block_2 or "").strip())
        and bool((template.block_3 or "").strip())
        and bool((template.block_4 or "").strip())
        and bool((template.block_5 or "").strip())
    )
    recreate_scene = bool(params.get("recreate_scene", False))
    raw_prompt = bool(params.get("raw_prompt", False)) or recreate_scene
    custom_negative = str(params.get("negative_prompt") or "").strip() or None
    scene_prompt = str(params.get("scene_prompt") or "").strip() or None
    identity_strength = float(params.get("identity_strength", 0.75))

    if job.mode == "template" and not custom_template_prompt and has_five_blocks:
        pos_blocks, neg_blocks = compile_template_blocks(template, job.body_desc or "")
        compiled = CompiledPrompt(
            prompt=pos_blocks,
            negative_prompt=custom_negative or neg_blocks,
        )
    else:
        effective_prompt_base = (
            custom_template_prompt
            if (job.mode == "template" and custom_template_prompt)
            else (template.prompt_base if template is not None else None)
        )
        compiled = compile_prompt(
            mode=job.mode,
            prompt_base=effective_prompt_base,
            user_prompt=job.user_prompt,
            body_desc=job.body_desc,
            negative_prompt=custom_negative
            or (template.negative_prompt if template is not None else None),
            append_suffix=not raw_prompt,
            general_negative=recreate_scene or raw_prompt,
        )
    duration_s = int(params.get("duration_s") or (template.duration_s if template is not None else 5))
    resolution = str(params.get("resolution") or "480p")
    if resolution not in {"480p", "720p"}:
        resolution = "480p"
    seed = job.video_seed if job.video_seed is not None else random.randint(0, 2**31 - 1)
    requested_seeds = max(1, min(2, int(params.get("seed_count") or seed_count or 1)))
    effective_seed_count = 1
    if requested_seeds > 1:
        owner = (
            await db.execute(select(User).where(User.id == job.user_id))
        ).scalar_one_or_none()
        if owner is not None and (owner.plan in HIGH_PLANS or owner.role == "admin"):
            effective_seed_count = requested_seeds

    max_retries = MAX_RETRIES_BY_STEP["animated"]
    started_at = _now_utc().isoformat()
    job.status = "running"
    job.video_seed = seed
    job.compiled_prompt = compiled.prompt
    steps_map = dict(job.steps or {})
    steps_map["animated"] = {
        "status": "running",
        "recreate_scene": recreate_scene,
        "started_at": started_at,
    }
    job.steps = steps_map
    await db.commit()
    await _emit_job_event(
        redis,
        job,
        progress=25,
        stage_label=(
            "Etapa 1/2: Recriando novo cenário (mantendo rosto/corpo) e animando no RunPod..."
            if recreate_scene
            else "Animando vídeo na GPU..."
        ),
    )

    frame_url = storage.presign_read(job.result_frame_key, ttl=read_ttl)
    attempts = 0
    qc_failures = 0
    last_error: Exception | None = None
    provider_label = video_provider.__class__.__name__.lower().replace("videoprovider", "") or "video"
    phase_t0 = time.perf_counter()

    for attempt_idx in range(max_retries + 1):
        attempts = attempt_idx + 1
        try:
            gen_kwargs: dict[str, Any] = {
                "image_url": frame_url,
                "prompt": compiled.prompt,
                "negative_prompt": compiled.negative_prompt,
                "duration": duration_s,
                "resolution": resolution,
                "seed": seed,
            }
            if recreate_scene:
                gen_kwargs["recreate_scene"] = True
                gen_kwargs["scene_prompt"] = scene_prompt or compiled.prompt
                gen_kwargs["identity_strength"] = identity_strength

            if effective_seed_count > 1:
                seeds_to_run = [seed, (seed + 104729) % (2**31 - 1)]
                candidates: list[tuple[int, Any, float, Any | None]] = []
                src_bytes = (
                    await storage.get_object(key=job.source_key)
                    if (video_qc is not None and job.source_key)
                    else b""
                )
                for idx_s, cand_seed in enumerate(seeds_to_run):
                    cand_kwargs = {**gen_kwargs, "seed": cand_seed}
                    cand_gen = await video_provider.generate_video(**cand_kwargs)
                    if video_qc is not None:
                        cand_qc = await video_qc(cand_gen.video_bytes, src_bytes)
                        cand_dist = float(cand_qc.face_distance)
                    else:
                        cand_qc = None
                        cand_dist = float(idx_s)
                    candidates.append((cand_seed, cand_gen, cand_dist, cand_qc))

                # Pick candidate with smallest face_distance
                candidates.sort(key=lambda item: item[2])
                winner_seed, gen, winner_dist, winner_qc = candidates[0]
                loser_seed, _loser_gen, _loser_dist, _loser_qc = candidates[1]
                job.video_seed = winner_seed
                job.discarded_key = f"out/{job.user_id}/{job.id}/discarded_{loser_seed}.mp4"
                if winner_qc is not None:
                    job.face_distance = winner_dist
                elapsed_ms = int((time.perf_counter() - phase_t0) * 1000)
                gpu_ms = int(getattr(gen, "gpu_ms", 0) or elapsed_ms)
                cold_ms = int(getattr(gen, "cold_start_ms", 0) or 0)

                if winner_qc is not None and not winner_qc.passed:
                    qc_failures += 1
                    if qc_failures == 1:
                        seed = random.randint(0, 2**31 - 1)
                        job.video_seed = seed
                        await db.commit()
                        continue
                    job.status = "needs_review"
                    job.error_code = "video_qc_failed"
                    await _refund_held_credits(db, job, reason="refund:video_qc_failed")
                    await db.commit()
                    await _emit_job_event(redis, job)
                    return {
                        "job_id": str(job.id),
                        "status": "needs_review",
                        "error_code": "video_qc_failed",
                        "face_distance": winner_dist,
                    }
            else:
                gen = await video_provider.generate_video(**gen_kwargs)
                elapsed_ms = int((time.perf_counter() - phase_t0) * 1000)
                gpu_ms = int(getattr(gen, "gpu_ms", 0) or elapsed_ms)
                cold_ms = int(getattr(gen, "cold_start_ms", 0) or 0)

                # Fase H: Blocking video QC on frames 10/40/70 (cosine > 0.45 -> retry once, 2nd fail -> needs_review + refund)
                if video_qc is not None:
                    src_bytes = (
                        await storage.get_object(key=job.source_key)
                        if job.source_key
                        else b""
                    )
                    qc_res = await video_qc(gen.video_bytes, src_bytes)
                    job.face_distance = float(qc_res.face_distance)
                    if not qc_res.passed:
                        qc_failures += 1
                        if qc_failures == 1:
                            # Retry animated once with a fresh seed
                            seed = random.randint(0, 2**31 - 1)
                            job.video_seed = seed
                            steps_retry = dict(job.steps or {})
                            steps_retry["qc"] = {
                                "status": "retry_animated",
                                "attempt": 1,
                                "face_distance": float(qc_res.face_distance),
                                "reason": qc_res.reason,
                            }
                            job.steps = steps_retry
                            await db.commit()
                            continue

                        # 2nd QC failure -> needs_review + refund held credits
                        job.status = "needs_review"
                        job.error_code = "video_qc_failed"
                        steps_qc_fail = dict(job.steps or {})
                        steps_qc_fail["qc"] = {
                            "status": "failed",
                            "attempt": qc_failures,
                            "face_distance": float(qc_res.face_distance),
                            "reason": qc_res.reason,
                        }
                        steps_qc_fail["animated"] = {
                            "status": "needs_review",
                            "attempts": attempts,
                            "error_code": "video_qc_failed",
                            "started_at": started_at,
                            "finished_at": _now_utc().isoformat(),
                        }
                        job.steps = steps_qc_fail
                        await _refund_held_credits(db, job, reason="refund:video_qc_failed")
                        record_job_metric(
                            db,
                            job_id=job.id,
                            phase="animated",
                            cold_start_ms=cold_ms,
                            gpu_ms=gpu_ms,
                            provider=provider_label,
                            outcome="video_qc_failed",
                        )
                        await db.commit()
                        await _emit_job_event(redis, job)
                        return {
                            "job_id": str(job.id),
                            "status": "needs_review",
                            "error_code": "video_qc_failed",
                            "face_distance": float(qc_res.face_distance),
                        }

            if getattr(gen, "scene_frame_bytes", None):
                try:
                    cleaned_scene = await strip_exif_from_bytes(gen.scene_frame_bytes)  # type: ignore[arg-type]
                    scene_key = build_output_frame_key(
                        user_id=job.user_id,
                        job_id=job.id,
                        ext=cleaned_scene.ext,
                    )
                    await storage.put_object(
                        key=scene_key,
                        data=cleaned_scene.data,
                        content_type=cleaned_scene.content_type,
                    )
                    job.result_frame_key = scene_key
                except Exception as scene_exc:
                    logger.warning(
                        "Failed to persist generated scene frame",
                        extra={"job_id": str(job.id), "error": str(scene_exc)},
                    )

            final_video_bytes = gen.video_bytes
            interpolated_fps: int | None = None
            if interpolate or bool(params.get("interpolate", False)):
                final_video_bytes, did_interp = await interpolate_video_32fps(
                    final_video_bytes,
                    target_fps=INTERPOLATE_TARGET_FPS,
                    runner=interpolate_runner,
                )
                if did_interp:
                    interpolated_fps = INTERPOLATE_TARGET_FPS

            audio_mixed = False
            if job.template_id is not None:
                bed = (
                    await db.execute(
                        select(AudioBed)
                        .where(
                            AudioBed.template_id == job.template_id,
                            AudioBed.is_active.is_(True),
                        )
                        .order_by(AudioBed.id.desc())
                    )
                ).scalars().first()
                if bed is not None and bed.key:
                    try:
                        audio_bytes = await storage.get_object(key=bed.key)
                        final_video_bytes, audio_mixed = await mix_audio_bed_nonblocking(
                            final_video_bytes,
                            audio_bytes,
                            duration_s=float(duration_s),
                            runner=audio_mix_runner,
                        )
                    except Exception as audio_exc:
                        logger.warning(
                            "Failed to load audio bed; continuing without audio",
                            extra={"job_id": str(job.id), "error": str(audio_exc)},
                        )

            video_key = build_output_video_key(user_id=job.user_id, job_id=job.id)
            await storage.put_object(
                key=video_key,
                data=final_video_bytes,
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
                "resolution": resolution,
                "audio_mixed": audio_mixed,
                "interpolated_fps": interpolated_fps,
                "started_at": started_at,
                "finished_at": finished_at.isoformat(),
            }
            job.steps = steps_done
            record_job_metric(
                db,
                job_id=job.id,
                phase="animated",
                cold_start_ms=cold_ms,
                gpu_ms=gpu_ms,
                provider=provider_label,
                outcome="ok",
            )
            await db.commit()
            await _emit_job_event(redis, job)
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
            record_job_metric(
                db,
                job_id=job.id,
                phase="animated",
                cold_start_ms=0,
                gpu_ms=int((time.perf_counter() - phase_t0) * 1000),
                provider=provider_label,
                outcome=exc.code,
            )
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


async def _execute_direct_deepstrip_mode(
    *,
    db: AsyncSession,
    job: Job,
    storage: StorageProtocol,
    redis: Redis | None,
    deepstrip: DeepStripProtocol,
    read_ttl: int,
    sleep_fn: Callable[[float], Awaitable[None]],
) -> dict[str, Any]:
    """Execute single-provider DeepStrip modes:
    undress_still, undress_video, face_swap_photo, face_swap_video,
    head_swap_video, animate_photo.
    """
    mode = job.mode
    params = dict(job.params or {})
    started_at = _now_utc().isoformat()
    max_retries = MAX_RETRIES_BY_STEP["direct"]

    # undress_still with premium_v3 reuses the full edit_frame v3 flow + marks ready.
    if mode == "undress_still" and str(params.get("style") or "premium_v3") == "premium_v3":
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
        job.status = "ready"
        job.current_step = "ready"
        job.finished_at = _now_utc()
        await db.commit()
        await _emit_job_event(redis, job)
        return {
            "job_id": str(job.id),
            "status": "ready",
            "current_step": "ready",
            "result_frame_key": job.result_frame_key,
        }

    job.status = "running"
    steps_map = dict(job.steps or {})
    step_state = dict(steps_map.get(mode) or {})
    step_state.update({"status": "running", "started_at": started_at})
    steps_map[mode] = step_state
    job.steps = steps_map
    await db.commit()
    await _emit_job_event(redis, job)

    attempts = 0
    for attempt_idx in range(max_retries + 1):
        attempts = attempt_idx + 1
        try:
            provider_id = ""
            is_video_output = mode in {
                "undress_video",
                "face_swap_video",
                "head_swap_video",
                "animate_photo",
            }
            result_url = ""

            if mode == "undress_still":
                style = str(params.get("style") or "premium_v2")
                raw_source = await storage.get_object(key=job.source_key)
                source_b64 = base64.b64encode(raw_source).decode("ascii")
                if style == "standard":
                    provider_id = await deepstrip.submit_undress_standard(
                        source_image_b64=source_b64
                    )
                else:
                    mask_b64: str | None = None
                    if params.get("mask_key"):
                        mask_bytes = await storage.get_object(key=str(params["mask_key"]))
                        mask_b64 = base64.b64encode(mask_bytes).decode("ascii")
                    provider_id = await deepstrip.submit_undress_v2(
                        source_image_b64=source_b64,
                        mask_b64=mask_b64,
                        automask=not bool(mask_b64),
                        body_shape=params.get("body_shape"),
                        boobs=params.get("boobs"),
                        hair=params.get("hair"),
                    )
                result_url = await deepstrip.poll_undress_v1(provider_id)

            elif mode == "undress_video":
                parent_id = params.get("parent_provider_id")
                source_b64: str | None = None
                if not parent_id:
                    raw_source = await storage.get_object(key=job.source_key)
                    source_b64 = base64.b64encode(raw_source).decode("ascii")
                provider_id = await deepstrip.submit_undress_video(
                    source_image_b64=source_b64,
                    parent=str(parent_id) if parent_id else None,
                )
                result_url = await deepstrip.poll_undress_v1(provider_id)
                if params.get("face_swap_after"):
                    swap_id = await deepstrip.submit_undress_video_face_swap(
                        undress_id=provider_id
                    )
                    result_url = await deepstrip.poll_undress_video_face_swap(swap_id)

            elif mode == "face_swap_photo":
                face_key = str(params.get("face_key") or "")
                if not face_key:
                    raise PermanentError("bad_image", "face_key is required")
                raw_img = await storage.get_object(key=job.source_key)
                raw_face = await storage.get_object(key=face_key)
                provider_id = await deepstrip.submit_face_swap_photo(
                    image_b64=base64.b64encode(raw_img).decode("ascii"),
                    face_b64=base64.b64encode(raw_face).decode("ascii"),
                    mode=str(params.get("swap_mode") or "face_swap"),
                )
                result_url = await deepstrip.poll_face_swap_photo(provider_id)

            elif mode == "face_swap_video":
                video_key = str(params.get("video_key") or job.source_key)
                face_key = str(params.get("face_key") or "")
                if not face_key:
                    raise PermanentError("bad_image", "face_key is required")
                if video_key.lower().endswith(".webm"):
                    await _emit_job_event(redis, job, progress=10, stage_label="Convertendo vídeo (.webm → .mp4)...")
                effective_video_key = await _ensure_mp4_video_key(
                    video_key=video_key, job=job, storage=storage
                )
                video_url = storage.presign_read(effective_video_key, ttl=read_ttl)
                face_url = storage.presign_read(face_key, ttl=read_ttl)
                await _emit_job_event(redis, job, progress=20, stage_label="Enviando para DeepStrip...")
                provider_id = await deepstrip.submit_face_swap_video(
                    video_url=video_url,
                    face_url=face_url,
                    preview=bool(params.get("preview", False)),
                    version=params.get("version"),
                )

                async def _on_fsv_progress(pct: int | None, label: str) -> None:
                    await _emit_job_event(redis, job, progress=pct, stage_label=label)

                try:
                    result_url = await deepstrip.poll_face_swap_video(
                        provider_id, on_progress=_on_fsv_progress
                    )
                except TypeError:
                    result_url = await deepstrip.poll_face_swap_video(provider_id)

            elif mode == "head_swap_video":
                existing_provider_id = str(
                    (job.steps or {}).get("head_swap_video", {}).get("provider_id") or ""
                )
                if existing_provider_id and job.person_id:
                    provider_id = existing_provider_id
                    await _emit_job_event(redis, job, progress=35, stage_label="Iniciando render Head Swap...")
                    await deepstrip.select_head_swap_video_person(
                        job_id=provider_id,
                        person_id=str(job.person_id),
                    )
                    await deepstrip.start_head_swap_video(job_id=provider_id)
                else:
                    video_key = str(params.get("video_key") or job.source_key)
                    face_key = str(params.get("face_key") or "")
                    if not face_key:
                        raise PermanentError("bad_image", "face_key is required")
                    trim_start = float(params.get("trim_start", 0))
                    trim_end = float(params.get("trim_end", 5))
                    if video_key.lower().endswith(".webm"):
                        await _emit_job_event(redis, job, progress=10, stage_label="Convertendo vídeo (.webm → .mp4)...")
                    effective_video_key = await _ensure_mp4_video_key(
                        video_key=video_key, job=job, storage=storage
                    )
                    video_url = storage.presign_read(effective_video_key, ttl=read_ttl)
                    face_url = storage.presign_read(face_key, ttl=read_ttl)
                    await _emit_job_event(redis, job, progress=18, stage_label="Enviando para análise no DeepStrip...")
                    created = await deepstrip.submit_head_swap_video(
                        video_url=video_url,
                        face_url=face_url,
                        trim_start=trim_start,
                        trim_end=trim_end,
                        auto_start=bool(params.get("auto_start", True)),
                    )
                    provider_id = str(created.get("id") or "")

                async def _on_hsv_progress(pct: int | None, label: str) -> None:
                    await _emit_job_event(redis, job, progress=pct, stage_label=label)

                try:
                    poll_data = await deepstrip.poll_head_swap_video(
                        provider_id, on_progress=_on_hsv_progress
                    )
                except TypeError:
                    poll_data = await deepstrip.poll_head_swap_video(provider_id)
                poll_status = str(poll_data.get("status") or "").lower()
                if poll_status == "choosing_person":
                    raw_persons = poll_data.get("persons") or []
                    persons = [
                        {
                            "id": str(p.get("id") or ""),
                            "bbox": list(p.get("bbox") or []),
                            "age": float(p["age"]) if p.get("age") is not None else None,
                            "gender": str(p.get("gender") or ""),
                        }
                        for p in raw_persons
                        if isinstance(p, dict)
                    ]
                    steps_wait = dict(job.steps or {})
                    steps_wait["head_swap_video"] = {
                        "status": "waiting_person",
                        "provider_id": provider_id,
                        "persons": persons,
                        "started_at": started_at,
                    }
                    job.steps = steps_wait
                    job.source_faces = max(len(persons), 2)
                    job.status = "needs_person_choice"
                    await db.commit()
                    await _emit_job_event(redis, job)
                    return {
                        "job_id": str(job.id),
                        "status": "needs_person_choice",
                        "current_step": job.current_step,
                    }
                if poll_status == "ready":
                    await deepstrip.start_head_swap_video(job_id=provider_id)
                    poll_data = await deepstrip.poll_head_swap_video(provider_id)

                result_url = str(
                    poll_data.get("result_url") or poll_data.get("result") or ""
                )
                if not result_url:
                    raise RetryableProviderError("head_swap_video completed without result_url")

            elif mode == "animate_photo":
                anim_tpl_id = int(params.get("animation_template_id") or 121)
                quality = str(params.get("quality") or "sd")
                parent_id = params.get("parent_provider_id")
                undress_first = bool(params.get("undress_before_animation", False))

                if parent_id:
                    provider_id = await deepstrip.submit_animation(
                        template_id=anim_tpl_id,
                        quality=quality,
                        parent_id=str(parent_id),
                    )
                elif undress_first:
                    image_url = (
                        await get_cached_job_analysis_url(redis, job_id=str(job.id))
                        if (job.person_id and redis is not None)
                        else None
                    )
                    if not image_url:
                        image_url = storage.presign_read(job.source_key, ttl=read_ttl)
                    if not job.person_id:
                        persons = await deepstrip.analyze_persons(image_url)
                        if not persons:
                            raise PermanentError("no_person", "No person detected")
                        job.source_faces = len(persons)
                        if persons[0].get("age") is not None:
                            job.estimated_age = float(persons[0]["age"])
                        ages = [float(p["age"]) for p in persons if p.get("age") is not None]
                        if ages and min(ages) < 18.0:
                            raise PermanentError("underage", "Detected person under 18")
                        if len(persons) > 1:
                            if redis is not None:
                                await cache_job_analysis_url(
                                    redis, job_id=str(job.id), image_url=image_url, ttl_seconds=read_ttl
                                )
                            steps_wait = dict(job.steps or {})
                            steps_wait["edit_frame"] = {
                                "status": "waiting_person",
                                "persons": persons,
                            }
                            job.steps = steps_wait
                            job.status = "needs_person_choice"
                            await db.commit()
                            await _emit_job_event(redis, job)
                            return {
                                "job_id": str(job.id),
                                "status": "needs_person_choice",
                                "current_step": job.current_step,
                            }
                        job.person_id = str(persons[0]["id"])
                    provider_id = await deepstrip.submit_animation(
                        template_id=anim_tpl_id,
                        quality=quality,
                        undress_before_animation=True,
                        image_url=image_url,
                        person_id=str(job.person_id),
                    )
                else:
                    raw_source = await storage.get_object(key=job.source_key)
                    mime = _guess_mime_from_key(job.source_key)
                    data_uri = f"data:{mime};base64,{base64.b64encode(raw_source).decode('ascii')}"
                    provider_id = await deepstrip.submit_animation(
                        source_image_data_uri=data_uri,
                        template_id=anim_tpl_id,
                        quality=quality,
                    )
                result_url = await deepstrip.poll_animation(provider_id)

            # Download and store result in B2
            media_bytes, content_type = await deepstrip.download_media(result_url)
            if is_video_output:
                video_key = build_output_video_key(user_id=job.user_id, job_id=job.id)
                await storage.put_object(
                    key=video_key,
                    data=media_bytes,
                    content_type=content_type if content_type.startswith("video/") else "video/mp4",
                )
                job.result_video_key = video_key
            else:
                try:
                    cleaned = await strip_exif_from_bytes(media_bytes)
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

            finished_at = _now_utc()
            job.status = "ready"
            job.current_step = "ready"
            job.finished_at = finished_at
            steps_done = dict(job.steps or {})
            steps_done[mode] = {
                "status": "done",
                "attempts": attempts,
                "provider_id": provider_id,
                "started_at": started_at,
                "finished_at": finished_at.isoformat(),
            }
            job.steps = steps_done
            await db.commit()
            if redis is not None:
                await clear_cached_job_analysis_url(redis, job_id=str(job.id))
            await _emit_job_event(redis, job)
            return {
                "job_id": str(job.id),
                "status": "ready",
                "current_step": "ready",
                "result_frame_key": job.result_frame_key,
                "result_video_key": job.result_video_key,
            }

        except PermanentError as exc:
            finished_at = _now_utc()
            job.status = "failed"
            job.error_code = exc.code
            job.finished_at = finished_at
            steps_fail = dict(job.steps or {})
            steps_fail[mode] = {
                "status": "failed",
                "attempts": attempts,
                "error_code": exc.code,
                "started_at": started_at,
                "finished_at": finished_at.isoformat(),
            }
            job.steps = steps_fail
            await db.commit()
            await _emit_job_event(redis, job)
            return {"job_id": str(job.id), "status": "failed", "error_code": exc.code}

        except ProviderOutOfCreditsError:
            job.status = "needs_review"
            job.error_code = "provider_out_of_credits"
            steps_rev = dict(job.steps or {})
            steps_rev[mode] = {
                "status": "needs_review",
                "attempts": attempts,
                "error_code": "provider_out_of_credits",
                "started_at": started_at,
                "finished_at": _now_utc().isoformat(),
            }
            job.steps = steps_rev
            await _refund_held_credits(db, job, reason="refund:provider_out_of_credits")
            await db.commit()
            await _emit_job_event(redis, job)
            return {
                "job_id": str(job.id),
                "status": "needs_review",
                "error_code": "provider_out_of_credits",
            }

        except RetryableProviderError as exc:
            logger.warning(
                "Retryable error in direct DeepStrip mode",
                extra={"job_id": str(job.id), "mode": mode, "attempt": attempts, "error": str(exc)},
            )
            if attempt_idx < max_retries:
                delay = RETRY_BACKOFF_SECONDS[
                    min(attempt_idx, len(RETRY_BACKOFF_SECONDS) - 1)
                ]
                await sleep_fn(delay)
                continue

    job.status = "needs_review"
    job.error_code = "provider_error"
    steps_rev = dict(job.steps or {})
    steps_rev[mode] = {
        "status": "needs_review",
        "attempts": attempts,
        "error_code": "provider_error",
        "started_at": started_at,
        "finished_at": _now_utc().isoformat(),
    }
    job.steps = steps_rev
    await _refund_held_credits(db, job, reason=f"refund:{mode}_retries_exhausted")
    await db.commit()
    await _emit_job_event(redis, job)
    return {
        "job_id": str(job.id),
        "status": "needs_review",
        "error_code": "provider_error",
    }


async def _execute_runpod_video_swap(
    *,
    db: AsyncSession,
    job: Job,
    storage: StorageProtocol,
    redis: Redis | None,
    video_provider: Any,
    read_ttl: int,
    sleep_fn: Callable[[float], Awaitable[None]],
) -> dict[str, Any]:
    """Execute Face Swap or Head Swap on a reference video via RunPod GPU (0 DeepStrip credits)."""
    mode = job.mode
    params = dict(job.params or {})
    video_key = str(params.get("video_key") or job.source_key)
    face_key = str(params.get("face_key") or "")
    if not face_key:
        job.status = "failed"
        job.error_code = "bad_image"
        job.finished_at = _now_utc()
        await db.commit()
        await _emit_job_event(redis, job)
        return {"job_id": str(job.id), "status": "failed", "error_code": "bad_image"}

    swap_mode = "head_swap" if mode == "head_swap_video" else "face_swap"
    trim_start = float(params.get("trim_start") or 0.0)
    trim_end = float(params.get("trim_end") or 0.0)
    enhance_face = bool(params.get("enhance_face", True))
    swap_prompt = (job.user_prompt or "").strip() or str(params.get("prompt") or "").strip() or None
    swap_negative = str(params.get("negative_prompt") or "").strip() or None
    denoise_strength = float(params.get("denoise_strength") or 0.45)
    seed = job.video_seed if job.video_seed is not None else random.randint(0, 2**31 - 1)
    job.video_seed = seed
    if swap_prompt:
        job.compiled_prompt = swap_prompt

    started_at = _now_utc().isoformat()
    max_retries = MAX_RETRIES_BY_STEP["direct"]
    job.status = "running"
    steps_map = dict(job.steps or {})
    steps_map[mode] = {
        "status": "running",
        "provider": "runpod",
        "swap_mode": swap_mode,
        "started_at": started_at,
    }
    job.steps = steps_map
    await db.commit()
    await _emit_job_event(redis, job, progress=10, stage_label="Preparando vídeo para RunPod GPU...")

    if video_key.lower().endswith(".webm"):
        await _emit_job_event(redis, job, progress=15, stage_label="Convertendo vídeo (.webm → .mp4)...")
    effective_video_key = await _ensure_mp4_video_key(
        video_key=video_key, job=job, storage=storage
    )
    video_url = storage.presign_read(effective_video_key, ttl=read_ttl)
    face_url = storage.presign_read(face_key, ttl=read_ttl)

    await _emit_job_event(
        redis,
        job,
        progress=30,
        stage_label=(
            "Processando Head Swap por difusão guiada por prompt (RealVisXL + GFPGAN) no RunPod GPU..."
            if swap_mode == "head_swap"
            else "Processando Face Swap (rosto + GFPGAN HD) no RunPod GPU..."
        ),
    )

    attempts = 0
    swap_t0 = time.perf_counter()
    for attempt_idx in range(max_retries + 1):
        attempts = attempt_idx + 1
        try:
            gen = await video_provider.swap_video(
                video_url=video_url,
                face_url=face_url,
                swap_mode=swap_mode,
                trim_start=trim_start,
                trim_end=trim_end,
                enhance_face=enhance_face,
                prompt=swap_prompt,
                negative_prompt=swap_negative,
                denoise_strength=denoise_strength,
                seed=seed,
            )
            swap_elapsed_ms = int((time.perf_counter() - swap_t0) * 1000)
            swap_gpu_ms = int(getattr(gen, "gpu_ms", 0) or swap_elapsed_ms)
            swap_cold_ms = int(getattr(gen, "cold_start_ms", 0) or 0)
            out_video_key = build_output_video_key(user_id=job.user_id, job_id=job.id)
            await storage.put_object(
                key=out_video_key,
                data=gen.video_bytes,
                content_type=gen.content_type,
            )
            finished_at = _now_utc()
            job.result_video_key = out_video_key
            job.status = "ready"
            job.current_step = "ready"
            job.finished_at = finished_at
            steps_done = dict(job.steps or {})
            steps_done[mode] = {
                "status": "done",
                "provider": "runpod",
                "swap_mode": swap_mode,
                "attempts": attempts,
                "provider_id": gen.provider_id,
                "started_at": started_at,
                "finished_at": finished_at.isoformat(),
            }
            job.steps = steps_done
            record_job_metric(
                db,
                job_id=job.id,
                phase=mode,
                cold_start_ms=swap_cold_ms,
                gpu_ms=swap_gpu_ms,
                provider="runpod",
                outcome="ok",
            )
            await db.commit()
            await _emit_job_event(redis, job, progress=100, stage_label="Concluído!")
            return {
                "job_id": str(job.id),
                "status": "ready",
                "current_step": "ready",
                "result_video_key": out_video_key,
            }
        except PermanentError as exc:
            finished_at = _now_utc()
            job.status = "failed"
            job.error_code = exc.code
            job.finished_at = finished_at
            steps_fail = dict(job.steps or {})
            steps_fail[mode] = {
                "status": "failed",
                "provider": "runpod",
                "attempts": attempts,
                "error_code": exc.code,
                "started_at": started_at,
                "finished_at": finished_at.isoformat(),
            }
            job.steps = steps_fail
            await db.commit()
            await _emit_job_event(redis, job)
            return {"job_id": str(job.id), "status": "failed", "error_code": exc.code}
        except ProviderOutOfCreditsError:
            job.status = "needs_review"
            job.error_code = "provider_out_of_credits"
            await _refund_held_credits(db, job, reason="refund:provider_out_of_credits")
            await db.commit()
            await _emit_job_event(redis, job)
            return {
                "job_id": str(job.id),
                "status": "needs_review",
                "error_code": "provider_out_of_credits",
            }
        except RetryableProviderError as exc:
            logger.warning(
                "Retryable error in RunPod video_swap",
                extra={"job_id": str(job.id), "mode": mode, "attempt": attempts, "error": str(exc)},
            )
            if attempt_idx < max_retries:
                delay = RETRY_BACKOFF_SECONDS[min(attempt_idx, len(RETRY_BACKOFF_SECONDS) - 1)]
                await sleep_fn(delay)
                continue

    job.status = "needs_review"
    job.error_code = "video_provider_error"
    steps_rev = dict(job.steps or {})
    steps_rev[mode] = {
        "status": "needs_review",
        "provider": "runpod",
        "attempts": attempts,
        "error_code": "video_provider_error",
        "started_at": started_at,
        "finished_at": _now_utc().isoformat(),
    }
    job.steps = steps_rev
    await _refund_held_credits(db, job, reason="refund:runpod_video_swap_retries_exhausted")
    await db.commit()
    await _emit_job_event(redis, job)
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
    deepstrip: DeepStripProtocol | None,
    video_provider: VideoProviderProtocol | None = None,
    read_ttl: int = 3600,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    frame_checker: Callable[[bytes, bytes], Awaitable[Any]] | None = None,
    base_frame_builder: Callable[..., Awaitable[bytes]] | None = None,
    video_qc: Callable[[bytes, bytes], Awaitable[Any]] | None = None,
    audio_mix_runner: Callable[[list[str]], bytes] | None = None,
    seed_count: int = 1,
    interpolate: bool = False,
    interpolate_runner: Callable[[list[str]], bytes] | None = None,
    edit_provider: str = "deepstrip",
) -> dict[str, Any]:
    """Idempotent job state machine supporting all M2 + M3 DeepStrip & RunPod/fal modes."""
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

        try:
            return await _advance_active_job(
                db=db,
                job=job,
                storage=storage,
                redis=redis,
                deepstrip=deepstrip,
                video_provider=video_provider,
                read_ttl=read_ttl,
                sleep_fn=sleep_fn,
                frame_checker=frame_checker,
                base_frame_builder=base_frame_builder,
                video_qc=video_qc,
                audio_mix_runner=audio_mix_runner,
                seed_count=seed_count,
                interpolate=interpolate,
                interpolate_runner=interpolate_runner,
                edit_provider=edit_provider,
            )
        finally:
            if job.template_id is not None and job.status in TERMINAL_JOB_STATUSES:
                await update_template_success_metrics(db, template_id=job.template_id)


async def _advance_active_job(
    *,
    db: AsyncSession,
    job: Job,
    storage: StorageProtocol,
    redis: Redis,
    deepstrip: DeepStripProtocol | None,
    video_provider: VideoProviderProtocol | None,
    read_ttl: int,
    sleep_fn: Callable[[float], Awaitable[None]],
    frame_checker: Callable[[bytes, bytes], Awaitable[Any]] | None,
    base_frame_builder: Callable[..., Awaitable[bytes]] | None,
    video_qc: Callable[[bytes, bytes], Awaitable[Any]] | None,
    audio_mix_runner: Callable[[list[str]], bytes] | None,
    seed_count: int,
    interpolate: bool,
    interpolate_runner: Callable[[bytes, int], bytes] | None,
    edit_provider: str = "deepstrip",
) -> dict[str, Any]:
        if job.status == "needs_person_choice" and not job.person_id:
            return {
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
            }

        if job.status == "awaiting_frame_approval":
            return {
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
                "result_frame_key": job.result_frame_key,
            }

        # RunPod GPU Face Swap / Head Swap in Video (0 DeepStrip credits)
        if (
            job.mode in {"face_swap_video", "head_swap_video"}
            and str((job.params or {}).get("provider") or "").lower() == "runpod"
            and video_provider is not None
            and hasattr(video_provider, "swap_video")
        ):
            return await _execute_runpod_video_swap(
                db=db,
                job=job,
                storage=storage,
                redis=redis,
                video_provider=video_provider,
                read_ttl=read_ttl,
                sleep_fn=sleep_fn,
            )

        # Direct DeepStrip modes
        if job.mode not in {"template", "manual"}:
            return await _execute_direct_deepstrip_mode(
                db=db,
                job=job,
                storage=storage,
                redis=redis,
                deepstrip=deepstrip,
                read_ttl=read_ttl,
                sleep_fn=sleep_fn,
            )

        # Standard M2 pipeline: edit_frame -> (optional frame_checklist up to 2x regen) -> animated
        steps_map = dict(job.steps or {})
        use_runpod_direct_edit = (
            (edit_provider or "").lower() == "runpod" or deepstrip is None
        )
        if (steps_map.get("edit_frame") or {}).get("status") != "done" and use_runpod_direct_edit:
            job.result_frame_key = job.source_key
            job.current_step = "edit_frame"
            job_params = dict(job.params or {})
            if "recreate_scene" not in job_params:
                job_params["recreate_scene"] = True
            job.params = job_params
            steps_map["edit_frame"] = {
                "status": "done",
                "provider": "runpod",
                "provider_mode": "runpod_direct",
            }
            job.steps = steps_map
            await db.commit()
            await _emit_job_event(
                redis,
                job,
                progress=25,
                stage_label="Enviando foto direto para GPU RunPod (0 créditos DeepStrip)...",
            )
        elif (steps_map.get("edit_frame") or {}).get("status") != "done":
            max_frame_tries = 3 if frame_checker is not None else 1
            for frame_try in range(max_frame_tries):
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

                if frame_checker is None or not job.result_frame_key:
                    break

                frame_bytes = await storage.get_object(key=job.result_frame_key)
                src_bytes = (
                    await storage.get_object(key=job.source_key)
                    if job.source_key
                    else b""
                )
                chk = await frame_checker(frame_bytes, src_bytes)
                job.face_distance = float(chk.face_distance)
                if chk.passed:
                    steps_chk = dict(job.steps or {})
                    steps_chk["frame_checklist"] = {
                        "status": "passed",
                        "attempt": frame_try + 1,
                        "face_distance": float(chk.face_distance),
                        "laplacian_var": float(chk.laplacian_var),
                        "min_side_px": int(chk.min_side_px),
                        "clip_margin": float(chk.clip_margin),
                    }
                    job.steps = steps_chk
                    await db.commit()
                    break

                if frame_try < max_frame_tries - 1:
                    # Regenerate with fresh attempt (up to 2x)
                    steps_retry = dict(job.steps or {})
                    steps_retry["edit_frame"] = {"status": "pending", "retry": frame_try + 1}
                    steps_retry["frame_checklist"] = {
                        "status": "retrying",
                        "attempt": frame_try + 1,
                        "reasons": list(chk.reasons),
                    }
                    job.steps = steps_retry
                    await db.commit()
                    continue

                # 3rd failure -> needs_review + refund held credits
                job.status = "needs_review"
                job.error_code = "frame_qc_failed"
                steps_fail = dict(job.steps or {})
                steps_fail["frame_checklist"] = {
                    "status": "failed",
                    "attempt": frame_try + 1,
                    "face_distance": float(chk.face_distance),
                    "reasons": list(chk.reasons),
                }
                job.steps = steps_fail
                await _refund_held_credits(db, job, reason="refund:frame_qc_failed")
                await db.commit()
                await _emit_job_event(redis, job)
                return {
                    "job_id": str(job.id),
                    "status": "needs_review",
                    "error_code": "frame_qc_failed",
                    "face_distance": float(chk.face_distance),
                }

        steps_map = dict(job.steps or {})
        require_approval = bool((job.params or {}).get("require_frame_approval", False))
        approval_done = (steps_map.get("frame_approval") or {}).get("status") == "approved"
        if require_approval and not approval_done:
            job.status = "awaiting_frame_approval"
            job.current_step = "edit_frame"
            steps_map["frame_approval"] = {"status": "waiting"}
            job.steps = steps_map
            await db.commit()
            await _emit_job_event(
                redis,
                job,
                progress=50,
                stage_label="Frame pronto! Aprove para gerar o vídeo ou peça outro grátis.",
            )
            return {
                "job_id": str(job.id),
                "status": "awaiting_frame_approval",
                "current_step": job.current_step,
                "result_frame_key": job.result_frame_key,
            }

        if video_provider is None:
            return {
                "job_id": str(job.id),
                "status": job.status,
                "current_step": job.current_step,
                "result_frame_key": job.result_frame_key,
            }

        # Framing validation / base-frame expansion (IP-Adapter + full-body 3:4) before `animated`
        force_rebuild_base = bool((job.params or {}).get("force_rebuild_base_frame", False))
        tpl_for_fit: Template | None = None
        if job.template_id is not None:
            tpl_for_fit = (
                await db.execute(select(Template).where(Template.id == job.template_id))
            ).scalar_one_or_none()
        tpl_frame_fit = tpl_for_fit.frame_fit if tpl_for_fit is not None else "medium"
        effective_source_fit = job.source_fit or str((job.params or {}).get("source_fit") or "")
        should_build_base = force_rebuild_base or (
            tpl_for_fit is not None
            and bool(effective_source_fit)
            and needs_base_frame(effective_source_fit, tpl_frame_fit)
        )
        if (
            should_build_base
            and (steps_map.get("base_frame") or {}).get("status") != "done"
            and (base_frame_builder is not None or force_rebuild_base)
        ):
            src_bytes = (
                await storage.get_object(key=job.source_key) if job.source_key else b""
            )

            async def _default_pass_chk(_cand: bytes, _ref: bytes) -> Any:
                return type("_Ok", (), {"passed": True})()

            try:
                base_bytes, base_attempts = await ensure_base_frame_for_fit(
                    source_bytes=src_bytes,
                    source_fit=effective_source_fit or "close",
                    template_frame_fit=tpl_frame_fit,
                    body_desc=job.body_desc or "",
                    base_frame_builder=base_frame_builder or build_base_frame,
                    checklist_fn=frame_checker or _default_pass_chk,
                    max_attempts=2,
                    force_rebuild=force_rebuild_base,
                )
            except FramingTooCloseError as exc:
                job.status = "failed"
                job.error_code = "framing_too_close"
                steps_fit = dict(job.steps or {})
                steps_fit["base_frame"] = {
                    "status": "failed",
                    "attempts": exc.attempts,
                    "source_fit": effective_source_fit,
                    "frame_fit": tpl_frame_fit,
                    "detail": exc.message,
                }
                job.steps = steps_fit
                await _refund_held_credits(db, job, reason="refund:framing_too_close")
                await db.commit()
                await _emit_job_event(redis, job, stage_label=exc.message)
                return {
                    "job_id": str(job.id),
                    "status": "failed",
                    "http_status": 422,
                    "error_code": "framing_too_close",
                    "detail": exc.message,
                }

            if base_bytes is not None:
                out_base_key = build_output_frame_key(
                    user_id=job.user_id,
                    job_id=job.id,
                    ext="jpg",
                )
                await storage.put_object(
                    key=out_base_key,
                    data=base_bytes,
                    content_type="image/jpeg",
                )
                job.result_frame_key = out_base_key
                steps_fit = dict(job.steps or {})
                steps_fit["base_frame"] = {
                    "status": "done",
                    "attempts": base_attempts,
                    "source_fit": effective_source_fit or "close",
                    "frame_fit": tpl_frame_fit,
                }
                job.steps = steps_fit
                await db.commit()

        if (steps_map.get("animated") or {}).get("status") != "done":
            return await _execute_animated_step(
                db=db,
                job=job,
                storage=storage,
                redis=redis,
                video_provider=video_provider,
                read_ttl=read_ttl,
                sleep_fn=sleep_fn,
                video_qc=video_qc,
                audio_mix_runner=audio_mix_runner,
                seed_count=seed_count,
                interpolate=interpolate,
                interpolate_runner=interpolate_runner,
            )

        return {
            "job_id": str(job.id),
            "status": job.status,
            "current_step": job.current_step,
            "result_frame_key": job.result_frame_key,
            "result_video_key": job.result_video_key,
        }
