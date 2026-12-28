from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import time
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)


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
    async def analyze_persons(self, image_url: str) -> list[dict[str, Any]]: ...

    async def submit_undress_v3(
        self,
        *,
        image_url: str,
        person_id: str,
        person_gender: str | None = None,
    ) -> str: ...

    async def poll_undress_v3(self, undress_id: str) -> str: ...

    async def regenerate_v3(self, undress_id: str) -> str | None: ...

    async def submit_undress_v2(
        self,
        *,
        source_image_b64: str,
        body_shape: str | None = None,
        boobs: str | None = None,
        hair: str | None = None,
    ) -> str: ...

    async def poll_undress_v1(self, undress_id: str) -> str: ...

    async def download_image(self, url: str) -> bytes: ...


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
    """Async HTTP client for DeepStrip Persons Analysis and Undress v3/v2 APIs.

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
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._external_client = http_client
        self._sleep = sleep_fn
        self._analyze_poll_interval = analyze_poll_interval
        self._analyze_timeout = analyze_timeout
        self._undress_poll_interval = undress_poll_interval
        self._undress_timeout = undress_timeout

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

    async def submit_undress_v3(
        self,
        *,
        image_url: str,
        person_id: str,
        person_gender: str | None = None,
    ) -> str:
        body: dict[str, Any] = {
            "image_url": image_url,
            "person_id": person_id,
        }
        if person_gender in {"male", "female"}:
            body["person_gender"] = person_gender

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
        body_shape: str | None = None,
        boobs: str | None = None,
        hair: str | None = None,
    ) -> str:
        body: dict[str, Any] = {
            "source_image": source_image_b64,
            "style": "premium_v2",
            "automask": True,
        }
        if body_shape:
            body["body_shape"] = body_shape
        if boobs:
            body["boobs"] = boobs
        if hair:
            body["hair"] = hair

        resp = await self._request("POST", "/api/v1/undress", json_body=body, timeout=60.0)
        data = _safe_json(resp)

        if resp.status_code >= 500 or resp.status_code == 429:
            raise RetryableProviderError(
                f"DeepStrip v2 submit HTTP {resp.status_code}"
            )
        if resp.status_code not in (200, 201):
            error = str(data.get("error") or "")
            if _is_underage_payload(data):
                raise PermanentError("underage", str(data.get("message") or error))
            if error == "no_credits":
                raise ProviderOutOfCreditsError()
            if error in {"invalid_params", "file_too_large"}:
                raise PermanentError("bad_image", error)
            if error == "internal_server_error":
                raise RetryableProviderError("DeepStrip v2 internal_server_error")
            raise RetryableProviderError(
                f"DeepStrip v2 submit error ({resp.status_code}): {error}"
            )

        undress_id = str(data.get("id") or "")
        if not undress_id:
            raise RetryableProviderError("DeepStrip v2 submit missing id")
        return undress_id

    async def poll_undress_v1(self, undress_id: str) -> str:
        return await self._poll_undress(
            path=f"/api/v1/undress/{undress_id}",
            label="v1",
        )

    async def _poll_undress(self, *, path: str, label: str) -> str:
        deadline = time.monotonic() + self._undress_timeout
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

    async def download_image(self, url: str) -> bytes:
        try:
            if self._external_client is not None:
                resp = await self._external_client.get(url, timeout=60.0)
            else:
                async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
                    resp = await client.get(url)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise RetryableProviderError(
                f"Failed to download DeepStrip result image: {exc.__class__.__name__}"
            ) from exc

        if resp.status_code >= 500:
            raise RetryableProviderError(
                f"Result image download returned {resp.status_code}"
            )
        if resp.status_code != 200:
            raise RetryableProviderError(
                f"Result image download failed with HTTP {resp.status_code}"
            )
        return bytes(resp.content)
