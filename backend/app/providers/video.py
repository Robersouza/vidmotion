from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
import time
from typing import Any, Protocol

import httpx

from app.config import Settings
from app.providers.deepstrip import (
    PermanentError,
    ProviderOutOfCreditsError,
    RetryableProviderError,
)

# Isolated model identifier for the fal.ai Wan Image-to-Video provider.
FAL_VIDEO_MODEL_ID = "fal-ai/wan/v2.2-a14b/image-to-video"
FAL_QUEUE_BASE_URL = "https://queue.fal.run"
RUNPOD_API_BASE_URL = "https://api.runpod.ai/v2"

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class VideoGenerationResult:
    provider_id: str
    video_url: str
    video_bytes: bytes
    content_type: str = "video/mp4"
    scene_frame_bytes: bytes | None = None
    cold_start_ms: int = 0
    gpu_ms: int = 0


class VideoProviderProtocol(Protocol):
    async def generate_video(
        self,
        *,
        image_url: str,
        prompt: str,
        negative_prompt: str,
        duration: int,
        resolution: str = "480p",
        seed: int,
        recreate_scene: bool = False,
        scene_prompt: str | None = None,
        identity_strength: float = 0.75,
    ) -> VideoGenerationResult: ...


def _safe_json(response: httpx.Response) -> dict[str, Any]:
    try:
        parsed = response.json()
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _extract_fal_422_error(data: dict[str, Any]) -> tuple[str, str]:
    detail = data.get("detail")
    if isinstance(detail, list) and detail:
        first = detail[0] if isinstance(detail[0], dict) else {}
        err_type = str(first.get("type") or "")
        msg = str(first.get("msg") or "")
        if err_type == "content_policy_violation" or "content checker" in msg.lower():
            return ("content_policy_violation", msg or err_type)
        return ("bad_image", msg or err_type or "fal.ai 422")
    text = str(detail or data.get("error") or "fal.ai 422")
    if "content_policy" in text.lower() or "content checker" in text.lower():
        return ("content_policy_violation", text)
    return ("bad_image", text)


class FalVideoProvider:
    """Async fal.ai queue REST client for Wan Image-to-Video (`fal-ai/wan/v2.2-a14b/image-to-video`).

    Never logs signed URLs or API keys.
    """

    def __init__(
        self,
        *,
        api_key: str,
        model_id: str = FAL_VIDEO_MODEL_ID,
        queue_base_url: str = FAL_QUEUE_BASE_URL,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        poll_interval: float = 3.0,
        poll_timeout: float = 600.0,
    ) -> None:
        self._api_key = api_key
        self._model_id = model_id.strip("/")
        self._queue_base_url = queue_base_url.rstrip("/")
        self._external_client = http_client
        self._sleep = sleep_fn
        self._poll_interval = poll_interval
        self._poll_timeout = poll_timeout

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Key {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float = 30.0,
        include_auth: bool = True,
    ) -> httpx.Response:
        headers = self._headers() if include_auth else {"Accept": "*/*"}
        try:
            if self._external_client is not None:
                return await self._external_client.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    timeout=timeout,
                )
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                return await client.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise RetryableProviderError(
                f"fal.ai network error on {method}: {exc.__class__.__name__}"
            ) from exc

    async def generate_video(
        self,
        *,
        image_url: str,
        prompt: str,
        negative_prompt: str,
        duration: int,
        resolution: str = "480p",
        seed: int,
        recreate_scene: bool = False,
        scene_prompt: str | None = None,
        identity_strength: float = 0.75,
    ) -> VideoGenerationResult:
        _ = (recreate_scene, scene_prompt, identity_strength)
        submit_url = f"{self._queue_base_url}/{self._model_id}"
        fps = 16
        num_frames = min(161, max(17, duration * fps + 1))
        payload: dict[str, Any] = {
            "image_url": image_url,
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "num_frames": num_frames,
            "frames_per_second": fps,
            "resolution": resolution,
            "aspect_ratio": "3:4",
            "seed": seed,
            "enable_safety_checker": False,
            "enable_output_safety_checker": False,
        }

        submit_resp = await self._request("POST", submit_url, json_body=payload)
        submit_data = _safe_json(submit_resp)

        if submit_resp.status_code == 402:
            raise ProviderOutOfCreditsError("fal.ai insufficient credits")
        if submit_resp.status_code in (429,) or submit_resp.status_code >= 500:
            raise RetryableProviderError(
                f"fal.ai submit HTTP {submit_resp.status_code}"
            )
        if submit_resp.status_code == 422:
            code, detail = _extract_fal_422_error(submit_data)
            raise PermanentError(code, detail)
        if submit_resp.status_code not in (200, 201, 202):
            detail = str(submit_data.get("detail") or submit_data.get("error") or "")
            raise RetryableProviderError(
                f"fal.ai submit error ({submit_resp.status_code}): {detail}"
            )

        request_id = str(submit_data.get("request_id") or "")
        if not request_id:
            raise RetryableProviderError("fal.ai submit response missing request_id")

        status_url = str(
            submit_data.get("status_url")
            or f"{submit_url}/requests/{request_id}/status"
        )
        response_url = str(
            submit_data.get("response_url")
            or f"{submit_url}/requests/{request_id}"
        )

        deadline = time.monotonic() + self._poll_timeout
        while True:
            status_resp = await self._request("GET", status_url)
            status_data = _safe_json(status_resp)

            if status_resp.status_code == 429 or status_resp.status_code >= 500:
                raise RetryableProviderError(
                    f"fal.ai status HTTP {status_resp.status_code}"
                )
            if status_resp.status_code not in (200, 202):
                raise RetryableProviderError(
                    f"fal.ai status error ({status_resp.status_code})"
                )

            queue_status = str(status_data.get("status") or "").upper()
            if queue_status == "COMPLETED":
                break
            if queue_status in {"FAILED", "CANCELLED", "ERROR"}:
                raise RetryableProviderError(
                    f"fal.ai video generation ended with status {queue_status}"
                )

            if time.monotonic() >= deadline:
                raise RetryableProviderError("fal.ai video generation timed out")

            await self._sleep(self._poll_interval)

        result_resp = await self._request("GET", response_url)
        result_data = _safe_json(result_resp)
        if result_resp.status_code == 429 or result_resp.status_code >= 500:
            raise RetryableProviderError(
                f"fal.ai result HTTP {result_resp.status_code}"
            )
        if result_resp.status_code == 422:
            code, detail = _extract_fal_422_error(result_data)
            raise PermanentError(code, detail)
        if result_resp.status_code != 200:
            detail = str(result_data.get("detail") or result_data.get("error") or "")
            raise RetryableProviderError(
                f"fal.ai result error ({result_resp.status_code}): {detail}"
            )

        video_obj = result_data.get("video")
        video_url = (
            str(video_obj.get("url") or "")
            if isinstance(video_obj, dict)
            else str(result_data.get("video_url") or "")
        )
        if not video_url:
            raise RetryableProviderError("fal.ai completed response missing video.url")

        content_type = (
            str(video_obj.get("content_type") or "video/mp4")
            if isinstance(video_obj, dict)
            else "video/mp4"
        )

        dl_resp = await self._request(
            "GET",
            video_url,
            timeout=120.0,
            include_auth=False,
        )
        if dl_resp.status_code >= 500:
            raise RetryableProviderError(
                f"fal.ai video download HTTP {dl_resp.status_code}"
            )
        if dl_resp.status_code != 200 or not dl_resp.content:
            raise RetryableProviderError(
                f"fal.ai video download failed ({dl_resp.status_code})"
            )

        return VideoGenerationResult(
            provider_id=request_id,
            video_url=video_url,
            video_bytes=bytes(dl_resp.content),
            content_type=content_type,
        )


class RunPodVideoProvider:
    """Async RunPod Serverless REST client for uncensored open-weights Wan I2V endpoints.

    Supports both `output.video_url` and `output.video_base64` responses.
    Never logs signed URLs or API keys.
    """

    def __init__(
        self,
        *,
        api_key: str,
        endpoint_id: str,
        api_base_url: str = RUNPOD_API_BASE_URL,
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        poll_interval: float = 3.0,
        poll_timeout: float = 600.0,
    ) -> None:
        self._api_key = api_key
        self._endpoint_id = endpoint_id.strip("/")
        self._api_base_url = api_base_url.rstrip("/")
        self._external_client = http_client
        self._sleep = sleep_fn
        self._poll_interval = poll_interval
        self._poll_timeout = poll_timeout

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float = 30.0,
        include_auth: bool = True,
    ) -> httpx.Response:
        headers = self._headers() if include_auth else {"Accept": "*/*"}
        try:
            if self._external_client is not None:
                return await self._external_client.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    timeout=timeout,
                )
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                return await client.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise RetryableProviderError(
                f"RunPod network error on {method}: {exc.__class__.__name__}"
            ) from exc

    async def generate_video(
        self,
        *,
        image_url: str,
        prompt: str,
        negative_prompt: str,
        duration: int,
        resolution: str = "480p",
        seed: int,
        recreate_scene: bool = False,
        scene_prompt: str | None = None,
        identity_strength: float = 0.75,
    ) -> VideoGenerationResult:
        run_url = f"{self._api_base_url}/{self._endpoint_id}/run"
        input_payload: dict[str, Any] = {
            "image_url": image_url,
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "duration": duration,
            "resolution": resolution,
            "aspect_ratio": "3:4",
            "seed": seed,
        }
        if recreate_scene:
            input_payload["recreate_scene"] = True
            if scene_prompt:
                input_payload["scene_prompt"] = scene_prompt
            input_payload["identity_strength"] = float(identity_strength)
        payload = {"input": input_payload}
        submit_resp = await self._request("POST", run_url, json_body=payload)
        submit_data = _safe_json(submit_resp)
        if submit_resp.status_code == 402:
            raise ProviderOutOfCreditsError("RunPod insufficient balance")
        if submit_resp.status_code == 429 or submit_resp.status_code >= 500:
            raise RetryableProviderError(f"RunPod submit HTTP {submit_resp.status_code}")
        if submit_resp.status_code not in (200, 201, 202):
            raise RetryableProviderError(
                f"RunPod submit error ({submit_resp.status_code}): {submit_data.get('error') or ''}"
            )

        job_id = str(submit_data.get("id") or "")
        if not job_id:
            raise RetryableProviderError("RunPod submit missing id")

        status_url = f"{self._api_base_url}/{self._endpoint_id}/status/{job_id}"
        deadline = time.monotonic() + self._poll_timeout
        output: dict[str, Any] = {}
        delay_ms = 0
        exec_ms = 0
        while True:
            st_resp = await self._request("GET", status_url)
            st_data = _safe_json(st_resp)
            if st_resp.status_code == 429 or st_resp.status_code >= 500:
                raise RetryableProviderError(f"RunPod status HTTP {st_resp.status_code}")
            if st_resp.status_code != 200:
                raise RetryableProviderError(f"RunPod status error ({st_resp.status_code})")

            st = str(st_data.get("status") or "").upper()
            if st == "COMPLETED":
                raw_out = st_data.get("output")
                output = raw_out if isinstance(raw_out, dict) else {}
                delay_ms = int(st_data.get("delayTime") or 0)
                exec_ms = int(st_data.get("executionTime") or 0)
                break
            if st in {"FAILED", "CANCELLED", "TIMED_OUT"}:
                raise RetryableProviderError(
                    f"RunPod job {st}: {st_data.get('error') or ''}"
                )
            if time.monotonic() >= deadline:
                raise RetryableProviderError("RunPod video generation timed out")
            await self._sleep(self._poll_interval)

        scene_frame_b64 = output.get("scene_frame_base64")
        scene_frame_bytes = (
            base64.b64decode(scene_frame_b64)
            if isinstance(scene_frame_b64, str) and scene_frame_b64
            else None
        )

        video_b64 = output.get("video_base64")
        if isinstance(video_b64, str) and video_b64:
            raw = base64.b64decode(video_b64)
            return VideoGenerationResult(
                provider_id=job_id,
                video_url="runpod://inline",
                video_bytes=raw,
                content_type="video/mp4",
                scene_frame_bytes=scene_frame_bytes,
                cold_start_ms=delay_ms,
                gpu_ms=exec_ms,
            )

        video_obj = output.get("video")
        video_url = (
            str(video_obj.get("url") or "")
            if isinstance(video_obj, dict)
            else str(output.get("video_url") or "")
        )
        if not video_url:
            raise RetryableProviderError("RunPod completed response missing video_url")

        dl_resp = await self._request("GET", video_url, timeout=120.0, include_auth=False)
        if dl_resp.status_code >= 500 or dl_resp.status_code != 200 or not dl_resp.content:
            raise RetryableProviderError(
                f"RunPod video download failed ({dl_resp.status_code})"
            )
        return VideoGenerationResult(
            provider_id=job_id,
            video_url=video_url,
            video_bytes=bytes(dl_resp.content),
            content_type="video/mp4",
            scene_frame_bytes=scene_frame_bytes,
        )

    async def swap_video(
        self,
        *,
        video_url: str,
        face_url: str,
        swap_mode: str = "face_swap",
        trim_start: float = 0.0,
        trim_end: float = 0.0,
        enhance_face: bool = True,
        prompt: str | None = None,
        negative_prompt: str | None = None,
        denoise_strength: float = 0.45,
        seed: int | None = None,
    ) -> VideoGenerationResult:
        """Run Face Swap or prompt-guided Diffusion Head Swap on a reference video via RunPod GPU."""
        run_url = f"{self._api_base_url}/{self._endpoint_id}/run"
        input_payload: dict[str, Any] = {
            "task": "video_swap",
            "video_url": video_url,
            "face_url": face_url,
            "swap_mode": swap_mode,
            "trim_start": float(trim_start),
            "trim_end": float(trim_end),
            "enhance_face": bool(enhance_face),
            "denoise_strength": float(denoise_strength),
        }
        if prompt and prompt.strip():
            input_payload["prompt"] = prompt.strip()
        if negative_prompt and negative_prompt.strip():
            input_payload["negative_prompt"] = negative_prompt.strip()
        if seed is not None:
            input_payload["seed"] = int(seed)
        payload = {"input": input_payload}
        submit_resp = await self._request("POST", run_url, json_body=payload)
        submit_data = _safe_json(submit_resp)
        if submit_resp.status_code == 402:
            raise ProviderOutOfCreditsError("RunPod insufficient balance")
        if submit_resp.status_code == 429 or submit_resp.status_code >= 500:
            raise RetryableProviderError(f"RunPod submit HTTP {submit_resp.status_code}")
        if submit_resp.status_code not in (200, 201, 202):
            raise RetryableProviderError(
                f"RunPod submit error ({submit_resp.status_code}): {submit_data.get('error') or ''}"
            )

        job_id = str(submit_data.get("id") or "")
        if not job_id:
            raise RetryableProviderError("RunPod submit missing id")

        status_url = f"{self._api_base_url}/{self._endpoint_id}/status/{job_id}"
        deadline = time.monotonic() + self._poll_timeout
        output: dict[str, Any] = {}
        delay_ms = 0
        exec_ms = 0
        while True:
            st_resp = await self._request("GET", status_url)
            st_data = _safe_json(st_resp)
            if st_resp.status_code == 429 or st_resp.status_code >= 500:
                raise RetryableProviderError(f"RunPod status HTTP {st_resp.status_code}")
            if st_resp.status_code != 200:
                raise RetryableProviderError(f"RunPod status error ({st_resp.status_code})")

            st = str(st_data.get("status") or "").upper()
            if st == "COMPLETED":
                raw_out = st_data.get("output")
                output = raw_out if isinstance(raw_out, dict) else {}
                delay_ms = int(st_data.get("delayTime") or 0)
                exec_ms = int(st_data.get("executionTime") or 0)
                break
            if st in {"FAILED", "CANCELLED", "TIMED_OUT"}:
                raise RetryableProviderError(
                    f"RunPod video_swap {st}: {st_data.get('error') or ''}"
                )
            if time.monotonic() >= deadline:
                raise RetryableProviderError("RunPod video_swap timed out")
            await self._sleep(self._poll_interval)

        if output.get("error"):
            err_msg = str(output["error"])
            if "no face detected" in err_msg.lower():
                raise PermanentError("no_person", err_msg)
            raise RetryableProviderError(f"RunPod video_swap error: {err_msg}")

        video_b64 = output.get("video_base64")
        if isinstance(video_b64, str) and video_b64:
            return VideoGenerationResult(
                provider_id=job_id,
                video_url="runpod://inline",
                video_bytes=base64.b64decode(video_b64),
                content_type="video/mp4",
            )
        raise RetryableProviderError("RunPod video_swap completed without video_base64")

    async def generate_video_batch(
        self,
        *,
        image_url: str,
        prompt: str,
        negative_prompt: str,
        duration: int,
        resolution: str = "480p",
        seeds: list[int],
    ) -> list[tuple[int, VideoGenerationResult]]:
        """Generate multiple seeds in a SINGLE RunPod request (1 cold start for the whole batch)."""
        run_url = f"{self._api_base_url}/{self._endpoint_id}/run"
        payload = {
            "input": {
                "image_url": image_url,
                "prompt": prompt,
                "negative_prompt": negative_prompt,
                "duration": duration,
                "resolution": resolution,
                "seed": int(seeds[0]),
                "seeds": [int(s) for s in seeds],
            }
        }
        submit_resp = await self._request("POST", run_url, json_body=payload)
        submit_data = _safe_json(submit_resp)
        if submit_resp.status_code == 402:
            raise ProviderOutOfCreditsError("RunPod insufficient balance")
        if submit_resp.status_code == 429 or submit_resp.status_code >= 500:
            raise RetryableProviderError(f"RunPod batch submit HTTP {submit_resp.status_code}")
        if submit_resp.status_code not in (200, 201, 202):
            raise RetryableProviderError(f"RunPod batch submit error ({submit_resp.status_code})")

        job_id = str(submit_data.get("id") or "")
        if not job_id:
            raise RetryableProviderError("RunPod batch submit missing id")

        status_url = f"{self._api_base_url}/{self._endpoint_id}/status/{job_id}"
        deadline = time.monotonic() + self._poll_timeout
        output: dict[str, Any] = {}
        delay_ms = 0
        exec_ms = 0
        while True:
            st_resp = await self._request("GET", status_url)
            st_data = _safe_json(st_resp)
            if st_resp.status_code == 429 or st_resp.status_code >= 500:
                raise RetryableProviderError(f"RunPod batch status HTTP {st_resp.status_code}")
            if st_resp.status_code != 200:
                raise RetryableProviderError(f"RunPod batch status error ({st_resp.status_code})")

            st = str(st_data.get("status") or "").upper()
            if st == "COMPLETED":
                raw_out = st_data.get("output")
                output = raw_out if isinstance(raw_out, dict) else {}
                delay_ms = int(st_data.get("delayTime") or 0)
                exec_ms = int(st_data.get("executionTime") or 0)
                break
            if st in {"FAILED", "CANCELLED", "TIMED_OUT"}:
                raise RetryableProviderError(f"RunPod batch {st}: {st_data.get('error') or ''}")
            if time.monotonic() >= deadline:
                raise RetryableProviderError("RunPod batch timed out")
            await self._sleep(self._poll_interval)

        raw_videos = output.get("videos")
        results: list[tuple[int, VideoGenerationResult]] = []
        if isinstance(raw_videos, list) and raw_videos:
            per_gpu_ms = exec_ms // max(1, len(raw_videos))
            for idx, item in enumerate(raw_videos):
                if not isinstance(item, dict) or not item.get("video_base64"):
                    continue
                s_val = int(item.get("seed") or seeds[min(idx, len(seeds) - 1)])
                results.append(
                    (
                        s_val,
                        VideoGenerationResult(
                            provider_id=f"{job_id}:{idx}",
                            video_url="runpod://inline",
                            video_bytes=base64.b64decode(str(item["video_base64"])),
                            content_type="video/mp4",
                            cold_start_ms=delay_ms if idx == 0 else 0,
                            gpu_ms=per_gpu_ms,
                        ),
                    )
                )
        if not results:
            raise RetryableProviderError("RunPod batch completed without videos")
        return results


class FallbackVideoProvider:
    """Wraps a primary VideoProvider and automatically switches to fallback after 2 primary failures."""

    def __init__(
        self,
        *,
        primary: VideoProviderProtocol,
        fallback: VideoProviderProtocol,
        max_primary_failures: int = 2,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._max_primary_failures = max(1, int(max_primary_failures))
        self.primary_failures = 0
        self.fallback_used_count = 0

    async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
        if self.primary_failures < self._max_primary_failures:
            try:
                res = await self._primary.generate_video(**kwargs)
                self.primary_failures = 0
                return res
            except (RetryableProviderError, ProviderOutOfCreditsError):
                self.primary_failures += 1
                if self.primary_failures < self._max_primary_failures:
                    raise
                logger.warning(
                    "Primary video provider failed %d times; failing over to fallback",
                    self.primary_failures,
                )

        self.fallback_used_count += 1
        return await self._fallback.generate_video(**kwargs)


def _instantiate_single_provider(name: str, settings: Settings) -> VideoProviderProtocol | None:
    provider_name = (name or "").strip().lower()
    if not provider_name:
        return None
    if provider_name == "fal":
        if not settings.fal_key:
            return None
        return FalVideoProvider(api_key=settings.fal_key)
    if provider_name == "runpod":
        if not settings.runpod_api_key or not settings.runpod_endpoint_id:
            return None
        return RunPodVideoProvider(
            api_key=settings.runpod_api_key,
            endpoint_id=settings.runpod_endpoint_id,
        )
    raise ValueError(f"Unsupported VIDEO_PROVIDER: {provider_name!r}")


def create_video_provider(settings: Settings) -> VideoProviderProtocol | None:
    """Instantiate configured VIDEO_PROVIDER, wrapping VIDEO_PROVIDER_FALLBACK after 2 failures."""
    primary = _instantiate_single_provider(settings.video_provider or "fal", settings)
    if primary is None:
        return None
    fallback = _instantiate_single_provider(settings.video_provider_fallback, settings)
    if fallback is not None:
        return FallbackVideoProvider(
            primary=primary,
            fallback=fallback,
            max_primary_failures=2,
        )
    return primary
