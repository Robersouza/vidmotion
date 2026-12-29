from __future__ import annotations

import asyncio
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

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class VideoGenerationResult:
    provider_id: str
    video_url: str
    video_bytes: bytes
    content_type: str = "video/mp4"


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
    ) -> VideoGenerationResult: ...


def _safe_json(response: httpx.Response) -> dict[str, Any]:
    try:
        parsed = response.json()
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


class FalVideoProvider:
    """Async fal.ai queue REST client for Wan Image-to-Video (`fal-ai/wan-i2v`).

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
    ) -> VideoGenerationResult:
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
        if submit_resp.status_code not in (200, 201, 202):
            detail = str(submit_data.get("detail") or submit_data.get("error") or "")
            if submit_resp.status_code == 422:
                raise PermanentError("bad_image", detail or "fal.ai invalid input")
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
        if result_resp.status_code != 200:
            raise RetryableProviderError(
                f"fal.ai result error ({result_resp.status_code})"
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


def create_video_provider(settings: Settings) -> VideoProviderProtocol | None:
    """Instantiate the configured VIDEO_PROVIDER adapter."""
    provider_name = (settings.video_provider or "fal").strip().lower()
    if provider_name == "fal":
        if not settings.fal_key:
            return None
        return FalVideoProvider(api_key=settings.fal_key)
    raise ValueError(f"Unsupported VIDEO_PROVIDER: {provider_name!r}")
