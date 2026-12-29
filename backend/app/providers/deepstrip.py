from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import time
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)

# Documented DeepStrip animation templates fallback if upstream list is temporarily unavailable.
FALLBACK_ANIMATION_TEMPLATES: tuple[dict[str, Any], ...] = (
    {"id": 100, "name": "Reverse Cowgirl", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 101, "name": "Face Sitting", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 104, "name": "Cumshot on the face", "price": 7, "price_hd": 14, "undress_before_animation": False},
    {"id": 108, "name": "Breast Play", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 112, "name": "Blowjob", "price": 7, "price_hd": 14, "undress_before_animation": False},
    {"id": 115, "name": "Handjob POV", "price": 7, "price_hd": 14, "undress_before_animation": False},
    {"id": 117, "name": "Standing Anal", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 119, "name": "Pussy Fingering", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 120, "name": "Doggy POV", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 121, "name": "Missionary POV", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 122, "name": "Missionary Side View", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 143, "name": "Legs Up", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 144, "name": "Anal Missionary", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 146, "name": "Titfuck", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 147, "name": "Bondage", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 150, "name": "Group Undressing", "price": 7, "price_hd": 14, "undress_before_animation": False},
    {"id": 152, "name": "Threesome POV", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 156, "name": "Dildo Ride", "price": 7, "price_hd": 14, "undress_before_animation": True},
    {"id": 176, "name": "Jumping", "price": 7, "price_hd": 14, "undress_before_animation": True},
)


class PermanentError(Exception):
    """Non-retryable job failure mapped to a canonical error_code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


class ProviderOutOfCreditsError(Exception):
    """Raised when the external provider reports no_credits (triggers needs_review)."""

    code = "provider_out_of_credits"

    def __init__(self, detail: str = "provider_out_of_credits") -> None:
        super().__init__(detail)
        self.detail = detail


class RetryableProviderError(Exception):
    """Transient network, 5xx, timeout, or provider system error safe to retry."""


class InvalidPersonIdError(Exception):
    """Raised when v3 rejects person_id (tracked for v2 fallback / no_person)."""


class InvalidParamsError(Exception):
    """Raised when v3 rejects params (tracked for v2 fallback / bad_image)."""


class DeepStripProtocol(Protocol):
    async def get_balance(self) -> int: ...

    async def analyze_persons(self, image_url: str) -> list[dict[str, Any]]: ...

    async def submit_undress_standard(self, *, source_image_b64: str) -> str: ...

    async def submit_undress_v3(
        self,
        *,
        image_url: str,
        person_id: str,
        person_gender: str | None = None,
        body_shape: str | None = None,
        boobs: str | None = None,
    ) -> str: ...

    async def poll_undress_v3(self, undress_id: str) -> str: ...

    async def regenerate_v3(self, undress_id: str) -> str | None: ...

    async def submit_undress_v2(
        self,
        *,
        source_image_b64: str,
        mask_b64: str | None = None,
        automask: bool = True,
        body_shape: str | None = None,
        boobs: str | None = None,
        hair: str | None = None,
    ) -> str: ...

    async def submit_undress_video(
        self,
        *,
        source_image_b64: str | None = None,
        parent: str | None = None,
    ) -> str: ...

    async def poll_undress_v1(self, undress_id: str) -> str: ...

    async def submit_undress_video_face_swap(self, *, undress_id: str) -> str: ...

    async def poll_undress_video_face_swap(self, swap_id: str) -> str: ...

    async def submit_face_swap_photo(
        self,
        *,
        image_b64: str,
        face_b64: str,
        mode: str = "face_swap",
    ) -> str: ...

    async def poll_face_swap_photo(self, swap_id: str) -> str: ...

    async def analyze_face_swap_video(
        self,
        *,
        video_url: str,
        preview: bool = False,
        version: str | None = None,
    ) -> dict[str, Any]: ...

    async def submit_face_swap_video(
        self,
        *,
        video_url: str,
        face_url: str,
        preview: bool = False,
        version: str | None = None,
    ) -> str: ...

    async def poll_face_swap_video(self, swap_id: str) -> str: ...

    async def submit_head_swap_video(
        self,
        *,
        video_url: str,
        face_url: str,
        trim_start: float,
        trim_end: float,
        auto_start: bool = True,
    ) -> dict[str, Any]: ...

    async def get_head_swap_video(self, job_id: str) -> dict[str, Any]: ...

    async def select_head_swap_video_person(
        self,
        *,
        job_id: str,
        person_id: str,
    ) -> dict[str, Any]: ...

    async def start_head_swap_video(self, *, job_id: str) -> dict[str, Any]: ...

    async def retry_head_swap_video_analysis(self, *, job_id: str) -> dict[str, Any]: ...

    async def poll_head_swap_video(self, job_id: str) -> dict[str, Any]: ...

    async def list_animation_templates(self) -> list[dict[str, Any]]: ...

    async def submit_animation(
        self,
        *,
        source_image_data_uri: str | None = None,
        template_id: int,
        quality: str = "sd",
        parent_id: str | None = None,
        undress_before_animation: bool = False,
        image_url: str | None = None,
        person_id: str | None = None,
    ) -> str: ...

    async def poll_animation(self, anim_id: str) -> str: ...

    async def download_image(self, url: str) -> bytes: ...

    async def download_media(self, url: str) -> tuple[bytes, str]: ...


def _safe_json(response: httpx.Response) -> dict[str, Any]:
    try:
        parsed = response.json()
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _is_underage_payload(data: dict[str, Any]) -> bool:
    error = str(data.get("error") or "").lower()
    details = str(data.get("details") or "").lower()
    message = str(data.get("message") or "")
    error_details = data.get("error_details")
    nested_code = (
        str(error_details.get("code") or "").lower()
        if isinstance(error_details, dict)
        else ""
    )
    if error == "under_age" or nested_code == "face.child":
        return True
    if "person under 21 detected" in message.lower():
        return True
    if (error == "analysis_failed" or details == "analysis_failed") and "age" not in data:
        return True
    return False


class DeepStripClient:
    """Complete async HTTP client for all DeepStrip APIs documented in deepstrip.md.

    Never logs signed URLs, API keys, or base64 image payloads.
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://deepstrip.com",
        http_client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        analyze_poll_interval: float = 2.0,
        analyze_timeout: float = 60.0,
        undress_poll_interval: float = 3.0,
        undress_timeout: float = 180.0,
        video_poll_interval: float = 5.0,
        video_timeout: float = 600.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._external_client = http_client
        self._sleep = sleep_fn
        self._analyze_poll_interval = analyze_poll_interval
        self._analyze_timeout = analyze_timeout
        self._undress_poll_interval = undress_poll_interval
        self._undress_timeout = undress_timeout
        self._video_poll_interval = video_poll_interval
        self._video_timeout = video_timeout

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> httpx.Response:
        url = f"{self._base_url}{path}"
        try:
            if self._external_client is not None:
                return await self._external_client.request(
                    method,
                    url,
                    headers=self._headers(),
                    json=json_body,
                    timeout=timeout,
                )
            async with httpx.AsyncClient(timeout=timeout) as client:
                return await client.request(
                    method,
                    url,
                    headers=self._headers(),
                    json=json_body,
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise RetryableProviderError(
                f"DeepStrip network error on {method} {path}: {exc.__class__.__name__}"
            ) from exc

    # ------------------------------------------------------------------
    # Balance
    # ------------------------------------------------------------------
    async def get_balance(self) -> int:
        resp = await self._request("GET", "/api/v1/balance")
        data = _safe_json(resp)
        if resp.status_code == 401:
            raise RetryableProviderError("DeepStrip NOT_AUTHORIZED")
        if resp.status_code >= 500:
            raise RetryableProviderError(f"DeepStrip balance HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise RetryableProviderError(f"DeepStrip balance error ({resp.status_code})")
        return int(data.get("credits") or 0)

    # ------------------------------------------------------------------
    # Persons Analysis
    # ------------------------------------------------------------------
    async def analyze_persons(self, image_url: str) -> list[dict[str, Any]]:
        """Run POST /api/v1/persons/analyze and poll until completed (2s, 60s timeout)."""
        resp = await self._request(
            "POST",
            "/api/v1/persons/analyze",
            json_body={"image_url": image_url},
        )
        data = _safe_json(resp)

        if resp.status_code == 429:
            raise RetryableProviderError("DeepStrip persons/analyze rate limited")
        if resp.status_code >= 500:
            raise RetryableProviderError(
                f"DeepStrip persons/analyze 5xx ({resp.status_code})"
            )
        if resp.status_code not in (200, 201):
            error = str(data.get("error") or "")
            if _is_underage_payload(data):
                raise PermanentError("underage", str(data.get("message") or error))
            if error == "no_credits":
                raise ProviderOutOfCreditsError()
            if error in {"invalid_params", "image_fetch_failed", "file_too_large"}:
                raise PermanentError("bad_image", error)
            raise RetryableProviderError(
                f"DeepStrip persons/analyze error ({resp.status_code}): {error}"
            )

        analysis_id = str(data.get("id") or "")
        if not analysis_id:
            raise RetryableProviderError("DeepStrip persons/analyze missing id")

        deadline = time.monotonic() + self._analyze_timeout
        while True:
            poll_resp = await self._request(
                "GET",
                f"/api/v1/persons/analyze/{analysis_id}",
            )
            poll_data = _safe_json(poll_resp)

            if poll_resp.status_code == 429 or poll_resp.status_code >= 500:
                raise RetryableProviderError(
                    f"DeepStrip persons/analyze poll HTTP {poll_resp.status_code}"
                )
            if poll_resp.status_code == 404:
                raise RetryableProviderError("DeepStrip persons/analyze result not found")
            if poll_resp.status_code != 200:
                raise RetryableProviderError(
                    f"DeepStrip persons/analyze poll error ({poll_resp.status_code})"
                )

            status = str(poll_data.get("status") or "").lower()
            if status == "completed":
                raw_persons = poll_data.get("persons") or []
                persons: list[dict[str, Any]] = []
                for item in raw_persons:
                    if not isinstance(item, dict):
                        continue
                    persons.append(
                        {
                            "id": str(item.get("id") or ""),
                            "bbox": list(item.get("bbox") or []),
                            "age": float(item["age"]) if item.get("age") is not None else None,
                            "gender": str(item.get("gender") or ""),
                        }
                    )
                return persons

            if status == "failed":
                details = str(poll_data.get("details") or "")
                if _is_underage_payload(poll_data):
                    raise PermanentError("underage", details)
                raise RetryableProviderError(
                    f"DeepStrip persons/analyze failed: {details or 'detector_failed'}"
                )

            if time.monotonic() >= deadline:
                raise RetryableProviderError("DeepStrip persons/analyze timed out")

            await self._sleep(self._analyze_poll_interval)

    # ------------------------------------------------------------------
    # Undress (standard, premium_v2, premium_v3, video, video face swap)
    # ------------------------------------------------------------------
    async def submit_undress_standard(self, *, source_image_b64: str) -> str:
        resp = await self._request(
            "POST",
            "/api/v1/undress",
            json_body={"source_image": source_image_b64, "style": "standard"},
            timeout=60.0,
        )
        return self._handle_v1_undress_submit_response(resp, label="standard")

    async def submit_undress_v3(
        self,
        *,
        image_url: str,
        person_id: str,
        person_gender: str | None = None,
        body_shape: str | None = None,
        boobs: str | None = None,
    ) -> str:
        body: dict[str, Any] = {
            "image_url": image_url,
            "person_id": person_id,
        }
        if person_gender in {"male", "female"}:
            body["person_gender"] = person_gender
        if body_shape in {"as_in_photo", "fat", "skinny", "athletic"}:
            body["body_shape"] = body_shape
        if boobs in {"as_in_photo", "small", "large", "huge"}:
            body["boobs"] = boobs

        resp = await self._request("POST", "/api/v3/undress", json_body=body)
        data = _safe_json(resp)

        if resp.status_code >= 500 or resp.status_code == 429:
            raise RetryableProviderError(
                f"DeepStrip v3 submit HTTP {resp.status_code}"
            )
        if resp.status_code not in (200, 201):
            error = str(data.get("error") or "")
            if _is_underage_payload(data):
                raise PermanentError("underage", str(data.get("message") or error))
            if error == "no_credits":
                raise ProviderOutOfCreditsError()
            if error == "invalid_person_id":
                raise InvalidPersonIdError(error)
            if error == "invalid_params":
                raise InvalidParamsError(str(data.get("errors") or error))
            if error in {"image_fetch_failed", "file_too_large"}:
                raise PermanentError("bad_image", error)
            raise RetryableProviderError(
                f"DeepStrip v3 submit error ({resp.status_code}): {error}"
            )

        undress_id = str(data.get("id") or "")
        if not undress_id:
            raise RetryableProviderError("DeepStrip v3 submit missing id")
        return undress_id

    async def poll_undress_v3(self, undress_id: str) -> str:
        return await self._poll_undress(
            path=f"/api/v3/undress/{undress_id}",
            label="v3",
            timeout=self._undress_timeout,
        )

    async def regenerate_v3(self, undress_id: str) -> str | None:
        resp = await self._request(
            "POST",
            f"/api/v3/undress/{undress_id}/regenerate",
        )
        data = _safe_json(resp)
        if resp.status_code in (200, 201) and data.get("id"):
            return str(data["id"])
        return None

    async def submit_undress_v2(
        self,
        *,
        source_image_b64: str,
        mask_b64: str | None = None,
        automask: bool = True,
        body_shape: str | None = None,
        boobs: str | None = None,
        hair: str | None = None,
    ) -> str:
        body: dict[str, Any] = {
            "source_image": source_image_b64,
            "style": "premium_v2",
        }
        if mask_b64 and not automask:
            body["mask"] = mask_b64
        else:
            body["automask"] = True
        if body_shape in {"fat", "skinny", "athletic", "old"}:
            body["body_shape"] = body_shape
        if boobs in {"small", "large"}:
            body["boobs"] = boobs
        if hair in {"hairy", "shaved"}:
            body["hair"] = hair

        resp = await self._request("POST", "/api/v1/undress", json_body=body, timeout=60.0)
        return self._handle_v1_undress_submit_response(resp, label="v2")

    async def submit_undress_video(
        self,
        *,
        source_image_b64: str | None = None,
        parent: str | None = None,
    ) -> str:
        body: dict[str, Any] = {}
        if parent:
            body["parent"] = parent
        else:
            if not source_image_b64:
                raise PermanentError("bad_image", "source_image required for video undress")
            body["source_image"] = source_image_b64
            body["style"] = "video"

        resp = await self._request("POST", "/api/v1/undress", json_body=body, timeout=60.0)
        return self._handle_v1_undress_submit_response(resp, label="video")

    def _handle_v1_undress_submit_response(
        self,
        resp: httpx.Response,
        *,
        label: str,
    ) -> str:
        data = _safe_json(resp)
        if resp.status_code >= 500 or resp.status_code == 429:
            raise RetryableProviderError(
                f"DeepStrip {label} submit HTTP {resp.status_code}"
            )
        if resp.status_code not in (200, 201):
            error = str(data.get("error") or "")
            if _is_underage_payload(data):
                raise PermanentError("underage", str(data.get("message") or error))
            if error == "no_credits":
                raise ProviderOutOfCreditsError()
            if error in {"invalid_params", "file_too_large", "parent_expired", "too_many_retries"}:
                raise PermanentError("bad_image", error)
            if error == "internal_server_error":
                raise RetryableProviderError(f"DeepStrip {label} internal_server_error")
            raise RetryableProviderError(
                f"DeepStrip {label} submit error ({resp.status_code}): {error}"
            )

        undress_id = str(data.get("id") or "")
        if not undress_id:
            raise RetryableProviderError(f"DeepStrip {label} submit missing id")
        return undress_id

    async def poll_undress_v1(self, undress_id: str, *, timeout: float | None = None) -> str:
        return await self._poll_undress(
            path=f"/api/v1/undress/{undress_id}",
            label="v1",
            timeout=timeout or self._undress_timeout,
        )

    async def _poll_undress(self, *, path: str, label: str, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while True:
            resp = await self._request("GET", path)
            data = _safe_json(resp)

            if resp.status_code >= 500 or resp.status_code == 429:
                raise RetryableProviderError(
                    f"DeepStrip {label} poll HTTP {resp.status_code}"
                )
            if resp.status_code == 404:
                raise RetryableProviderError(f"DeepStrip {label} job not found")
            if resp.status_code != 200:
                raise RetryableProviderError(
                    f"DeepStrip {label} poll error ({resp.status_code})"
                )

            status = str(data.get("status") or "").lower()
            if status == "completed":
                result_url = data.get("result") or data.get("image")
                if not result_url:
                    raise RetryableProviderError(
                        f"DeepStrip {label} completed without result URL"
                    )
                return str(result_url)

            if status == "failed":
                details = str(data.get("details") or "")
                if _is_underage_payload(data):
                    raise PermanentError("underage", details)
                if details == "system_error":
                    raise RetryableProviderError("DeepStrip system_error")
                raise RetryableProviderError(
                    f"DeepStrip {label} failed: {details or 'unknown'}"
                )

            if time.monotonic() >= deadline:
                raise RetryableProviderError(f"DeepStrip {label} poll timed out")

            await self._sleep(self._undress_poll_interval)

    async def submit_undress_video_face_swap(self, *, undress_id: str) -> str:
        resp = await self._request(
            "POST",
            "/api/v1/undress_face_swap_videos",
            json_body={"undress_id": undress_id},
        )
        data = _safe_json(resp)
        if resp.status_code >= 500 or resp.status_code == 429:
            raise RetryableProviderError(
                f"DeepStrip undress_face_swap_videos HTTP {resp.status_code}"
            )
        if resp.status_code not in (200, 201):
            raise RetryableProviderError(
                f"DeepStrip undress_face_swap_videos error ({resp.status_code})"
            )
        swap_id = str(data.get("id") or "")
        if not swap_id:
            raise RetryableProviderError("Missing id from undress_face_swap_videos")
        return swap_id

    async def poll_undress_video_face_swap(self, swap_id: str) -> str:
        deadline = time.monotonic() + self._video_timeout
        while True:
            resp = await self._request("GET", f"/api/v1/undress_face_swap_videos/{swap_id}")
            data = _safe_json(resp)
            if resp.status_code >= 500 or resp.status_code == 429:
                raise RetryableProviderError(f"undress_face_swap_videos poll HTTP {resp.status_code}")
            if resp.status_code != 200:
                raise RetryableProviderError(f"undress_face_swap_videos poll error ({resp.status_code})")

            result_id = data.get("undress_result_id")
            if result_id:
                return await self.poll_undress_v1(str(result_id), timeout=self._video_timeout)

            status = str(data.get("status") or "").lower()
            if status == "failed":
                raise RetryableProviderError("DeepStrip undress_face_swap_videos failed")

            if time.monotonic() >= deadline:
                raise RetryableProviderError("DeepStrip undress_face_swap_videos timed out")
            await self._sleep(self._video_poll_interval)

    # ------------------------------------------------------------------
    # Face & Head Swap Photo
    # ------------------------------------------------------------------
    async def submit_face_swap_photo(
        self,
        *,
        image_b64: str,
        face_b64: str,
        mode: str = "face_swap",
    ) -> str:
        body: dict[str, Any] = {
            "image": image_b64,
            "face": face_b64,
            "mode": mode if mode in {"face_swap", "head_swap"} else "face_swap",
        }
        resp = await self._request("POST", "/api/v1/face_swaps", json_body=body, timeout=60.0)
        data = _safe_json(resp)
        if resp.status_code >= 500 or resp.status_code == 429:
            raise RetryableProviderError(f"DeepStrip face_swaps HTTP {resp.status_code}")
        if resp.status_code not in (200, 201):
            error = str(data.get("error") or "")
            if _is_underage_payload(data):
                raise PermanentError("underage", str(data.get("message") or error))
            if error == "no_credits":
                raise ProviderOutOfCreditsError()
            if error in {"invalid_params", "file_too_large"}:
                raise PermanentError("bad_image", error)
            raise RetryableProviderError(f"DeepStrip face_swaps error ({resp.status_code}): {error}")
        swap_id = str(data.get("id") or "")
        if not swap_id:
            raise RetryableProviderError("DeepStrip face_swaps missing id")
        return swap_id

    async def poll_face_swap_photo(self, swap_id: str) -> str:
        deadline = time.monotonic() + self._undress_timeout
        while True:
            resp = await self._request("GET", f"/api/v1/face_swaps/{swap_id}")
            data = _safe_json(resp)
            if resp.status_code >= 500 or resp.status_code == 429:
                raise RetryableProviderError(f"DeepStrip face_swaps poll HTTP {resp.status_code}")
            if resp.status_code != 200:
                raise RetryableProviderError(f"DeepStrip face_swaps poll error ({resp.status_code})")

            status = str(data.get("status") or "").lower()
            if status == "completed":
                url = data.get("image") or data.get("result")
                if not url:
                    raise RetryableProviderError("DeepStrip face_swaps completed without image URL")
                return str(url)
            if status == "failed":
                err_details = data.get("error_details") or {}
                code = str(err_details.get("code") or "").lower() if isinstance(err_details, dict) else ""
                if code == "face.child" or _is_underage_payload(data):
                    raise PermanentError("underage", str(data.get("message") or code))
                if code == "no_face_found":
                    raise PermanentError("no_person", str(data.get("message") or code))
                raise RetryableProviderError(f"DeepStrip face_swaps failed: {code or 'unknown'}")

            if time.monotonic() >= deadline:
                raise RetryableProviderError("DeepStrip face_swaps timed out")
            await self._sleep(self._undress_poll_interval)

    # ------------------------------------------------------------------
    # Face Swap Videos
    # ------------------------------------------------------------------
    async def analyze_face_swap_video(
        self,
        *,
        video_url: str,
        preview: bool = False,
        version: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"video_url": video_url, "preview": preview}
        if version:
            body["version"] = version
        resp = await self._request("POST", "/api/v1/face_swap_videos/analyze", json_body=body)
        data = _safe_json(resp)
        if resp.status_code == 429 or resp.status_code >= 500:
            raise RetryableProviderError(f"DeepStrip face_swap_videos/analyze HTTP {resp.status_code}")
        if resp.status_code == 422:
            raise PermanentError("bad_image", str(data.get("error") or "INVALID_VIDEO_URL"))
        if resp.status_code not in (200, 201):
            raise RetryableProviderError(f"DeepStrip face_swap_videos/analyze error ({resp.status_code})")
        return data

    async def submit_face_swap_video(
        self,
        *,
        video_url: str,
        face_url: str,
        preview: bool = False,
        version: str | None = None,
    ) -> str:
        body: dict[str, Any] = {
            "video_url": video_url,
            "face_url": face_url,
            "preview": preview,
        }
        if version:
            body["version"] = version
        resp = await self._request("POST", "/api/v1/face_swap_videos", json_body=body)
        data = _safe_json(resp)
        if resp.status_code == 429 or resp.status_code >= 500:
            raise RetryableProviderError(f"DeepStrip face_swap_videos HTTP {resp.status_code}")
        if resp.status_code == 422:
            raise PermanentError("bad_image", str(data.get("error") or "INVALID_MEDIA_URL"))
        if resp.status_code not in (200, 201):
            error = str(data.get("error") or "")
            if error == "no_credits":
                raise ProviderOutOfCreditsError()
            if _is_underage_payload(data):
                raise PermanentError("underage", str(data.get("message") or error))
            raise RetryableProviderError(f"DeepStrip face_swap_videos error ({resp.status_code}): {error}")
        swap_id = str(data.get("id") or "")
        if not swap_id:
            raise RetryableProviderError("DeepStrip face_swap_videos missing id")
        return swap_id

    async def poll_face_swap_video(
        self,
        swap_id: str,
        *,
        on_progress: Callable[[int | None, str], Awaitable[None]] | None = None,
    ) -> str:
        deadline = time.monotonic() + self._video_timeout
        while True:
            resp = await self._request("GET", f"/api/v1/face_swap_videos/{swap_id}")
            data = _safe_json(resp)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise RetryableProviderError(f"DeepStrip face_swap_videos poll HTTP {resp.status_code}")
            if resp.status_code != 200:
                raise RetryableProviderError(f"DeepStrip face_swap_videos poll error ({resp.status_code})")

            status = str(data.get("status") or "").lower()
            if status == "completed":
                url = data.get("result_url") or data.get("result")
                if not url:
                    raise RetryableProviderError("DeepStrip face_swap_videos completed without result_url")
                return str(url)
            if status == "failed":
                if _is_underage_payload(data):
                    raise PermanentError("underage", str(data.get("message") or "underage"))
                raise RetryableProviderError(f"DeepStrip face_swap_videos failed: {data.get('error') or 'failed'}")

            if on_progress is not None:
                raw_prog = data.get("progress")
                pct = int(raw_prog) if isinstance(raw_prog, (int, float)) else None
                await on_progress(pct, "Renderizando Face Swap Vídeo...")

            if time.monotonic() >= deadline:
                raise RetryableProviderError("DeepStrip face_swap_videos timed out")
            await self._sleep(self._video_poll_interval)

    # ------------------------------------------------------------------
    # Head Swap Videos
    # ------------------------------------------------------------------
    async def submit_head_swap_video(
        self,
        *,
        video_url: str,
        face_url: str,
        trim_start: float,
        trim_end: float,
        auto_start: bool = True,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "video_url": video_url,
            "face_url": face_url,
            "trim_start": trim_start,
            "trim_end": trim_end,
            "auto_start": auto_start,
        }
        resp = await self._request("POST", "/api/v1/head_swap_videos", json_body=body)
        data = _safe_json(resp)
        if resp.status_code == 429 or resp.status_code >= 500:
            raise RetryableProviderError(f"DeepStrip head_swap_videos HTTP {resp.status_code}")
        if resp.status_code not in (200, 201):
            error = str(data.get("error") or "")
            if error == "no_credits":
                raise ProviderOutOfCreditsError()
            if error in {"INVALID_URL", "DOWNLOAD_FAILED", "FILE_TOO_LARGE", "INVALID_MEDIA", "TRIM_OUT_OF_RANGE"}:
                raise PermanentError("bad_image", error)
            if error in {"FACE_REJECTED", "CONTENT_POLICY"} or _is_underage_payload(data):
                raise PermanentError("underage", error)
            raise RetryableProviderError(f"DeepStrip head_swap_videos error ({resp.status_code}): {error}")
        return data

    async def get_head_swap_video(self, job_id: str) -> dict[str, Any]:
        resp = await self._request("GET", f"/api/v1/head_swap_videos/{job_id}")
        data = _safe_json(resp)
        if resp.status_code == 429 or resp.status_code >= 500:
            raise RetryableProviderError(f"DeepStrip head_swap_videos get HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise RetryableProviderError(f"DeepStrip head_swap_videos get error ({resp.status_code})")
        return data

    async def select_head_swap_video_person(
        self,
        *,
        job_id: str,
        person_id: str,
    ) -> dict[str, Any]:
        resp = await self._request(
            "POST",
            f"/api/v1/head_swap_videos/{job_id}/select_person",
            json_body={"person_id": person_id},
        )
        data = _safe_json(resp)
        if resp.status_code >= 500 or resp.status_code == 429:
            raise RetryableProviderError(f"head_swap_videos select_person HTTP {resp.status_code}")
        if resp.status_code not in (200, 201):
            raise RetryableProviderError(f"head_swap_videos select_person error ({resp.status_code})")
        return data

    async def start_head_swap_video(self, *, job_id: str) -> dict[str, Any]:
        resp = await self._request("POST", f"/api/v1/head_swap_videos/{job_id}/start")
        data = _safe_json(resp)
        if resp.status_code >= 500 or resp.status_code == 429:
            raise RetryableProviderError(f"head_swap_videos start HTTP {resp.status_code}")
        if resp.status_code not in (200, 201):
            if str(data.get("error") or "") == "no_credits":
                raise ProviderOutOfCreditsError()
            raise RetryableProviderError(f"head_swap_videos start error ({resp.status_code})")
        return data

    async def retry_head_swap_video_analysis(self, *, job_id: str) -> dict[str, Any]:
        resp = await self._request("POST", f"/api/v1/head_swap_videos/{job_id}/retry_analysis")
        data = _safe_json(resp)
        if resp.status_code >= 500 or resp.status_code == 429:
            raise RetryableProviderError(f"head_swap_videos retry_analysis HTTP {resp.status_code}")
        if resp.status_code not in (200, 201):
            raise RetryableProviderError(f"head_swap_videos retry_analysis error ({resp.status_code})")
        return data

    async def poll_head_swap_video(
        self,
        job_id: str,
        *,
        on_progress: Callable[[int | None, str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + self._video_timeout
        stage_labels = {
            "analyzing": (20, "Analisando rostos no vídeo..."),
            "queued": (30, "Na fila da GPU (DeepStrip)..."),
            "processing": (60, "Renderizando Head Swap Vídeo..."),
        }
        while True:
            data = await self.get_head_swap_video(job_id)
            status = str(data.get("status") or "").lower()
            if status in {"completed", "choosing_person", "ready"}:
                return data
            if status == "no_faces":
                raise PermanentError("no_person", "No faces detected in head swap video")
            if status in {"analysis_failed", "failed"}:
                err_code = str(data.get("error_code") or data.get("error") or "")
                if err_code in {"FACE_REJECTED", "CONTENT_POLICY"} or _is_underage_payload(data):
                    raise PermanentError("underage", err_code or status)
                if err_code in {"INVALID_URL", "DOWNLOAD_FAILED", "FILE_TOO_LARGE", "INVALID_MEDIA", "TRIM_OUT_OF_RANGE"}:
                    raise PermanentError("bad_image", err_code)
                raise RetryableProviderError(f"head_swap_videos {status}: {err_code}")

            if on_progress is not None:
                default_pct, label = stage_labels.get(status, (45, f"Processando ({status})..."))
                raw_prog = data.get("progress")
                pct = int(raw_prog) if isinstance(raw_prog, (int, float)) else default_pct
                await on_progress(pct, label)

            if time.monotonic() >= deadline:
                raise RetryableProviderError("DeepStrip head_swap_videos timed out")
            await self._sleep(self._video_poll_interval)

    # ------------------------------------------------------------------
    # Animate Photo
    # ------------------------------------------------------------------
    async def list_animation_templates(self) -> list[dict[str, Any]]:
        resp = await self._request("GET", "/api/v1/animation_templates")
        if resp.status_code != 200:
            raise RetryableProviderError(
                f"DeepStrip animation_templates HTTP {resp.status_code}"
            )
        try:
            parsed = resp.json()
        except ValueError as exc:
            raise RetryableProviderError("Invalid JSON from animation_templates") from exc
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
        if isinstance(parsed, dict) and isinstance(parsed.get("templates"), list):
            return [item for item in parsed["templates"] if isinstance(item, dict)]
        return list(FALLBACK_ANIMATION_TEMPLATES)

    async def submit_animation(
        self,
        *,
        source_image_data_uri: str | None = None,
        template_id: int,
        quality: str = "sd",
        parent_id: str | None = None,
        undress_before_animation: bool = False,
        image_url: str | None = None,
        person_id: str | None = None,
    ) -> str:
        body: dict[str, Any] = {
            "template_id": template_id,
        }
        if quality == "hd":
            body["quality"] = "hd"
        if parent_id:
            body["parent_id"] = parent_id
        elif undress_before_animation and image_url and person_id:
            body["undress_before_animation"] = True
            body["image_url"] = image_url
            body["person_id"] = person_id
        elif source_image_data_uri:
            body["source_image"] = source_image_data_uri
        else:
            raise PermanentError("bad_image", "Missing source_image or image_url for animation")

        resp = await self._request("POST", "/api/v1/animations", json_body=body, timeout=60.0)
        data = _safe_json(resp)
        if resp.status_code >= 500 or resp.status_code == 429:
            raise RetryableProviderError(f"DeepStrip animations HTTP {resp.status_code}")
        if resp.status_code not in (200, 201):
            error = str(data.get("error") or "")
            if _is_underage_payload(data):
                raise PermanentError("underage", str(data.get("message") or error))
            if error == "no_credits":
                raise ProviderOutOfCreditsError()
            if error in {"invalid_params", "file_too_large", "image_fetch_failed", "invalid_person_id"}:
                raise PermanentError("bad_image", error)
            raise RetryableProviderError(f"DeepStrip animations error ({resp.status_code}): {error}")

        anim_id = str(data.get("id") or "")
        if not anim_id:
            raise RetryableProviderError("DeepStrip animations missing id")
        return anim_id

    async def poll_animation(self, anim_id: str) -> str:
        deadline = time.monotonic() + self._video_timeout
        while True:
            resp = await self._request("GET", f"/api/v1/animations/{anim_id}")
            data = _safe_json(resp)
            if resp.status_code >= 500 or resp.status_code == 429:
                raise RetryableProviderError(f"DeepStrip animations poll HTTP {resp.status_code}")
            if resp.status_code != 200:
                raise RetryableProviderError(f"DeepStrip animations poll error ({resp.status_code})")

            status = str(data.get("status") or "").lower()
            if status == "completed":
                url = data.get("result") or data.get("video")
                if not url:
                    raise RetryableProviderError("DeepStrip animations completed without result URL")
                return str(url)
            if status == "failed":
                if _is_underage_payload(data):
                    raise PermanentError("underage", str(data.get("details") or "underage"))
                raise RetryableProviderError(f"DeepStrip animations failed: {data.get('details') or 'failed'}")

            if time.monotonic() >= deadline:
                raise RetryableProviderError("DeepStrip animations timed out")
            await self._sleep(self._video_poll_interval)

    # ------------------------------------------------------------------
    # Media Download
    # ------------------------------------------------------------------
    async def download_image(self, url: str) -> bytes:
        data, _ = await self.download_media(url)
        return data

    async def download_media(self, url: str) -> tuple[bytes, str]:
        try:
            if self._external_client is not None:
                resp = await self._external_client.get(url, timeout=120.0)
            else:
                async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
                    resp = await client.get(url)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise RetryableProviderError(
                f"Failed to download DeepStrip media: {exc.__class__.__name__}"
            ) from exc

        if resp.status_code >= 500:
            raise RetryableProviderError(
                f"Media download returned {resp.status_code}"
            )
        if resp.status_code != 200:
            raise RetryableProviderError(
                f"Media download failed with HTTP {resp.status_code}"
            )
        content_type = resp.headers.get("content-type", "application/octet-stream").split(";")[0].strip()
        return bytes(resp.content), content_type
