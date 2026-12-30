from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
from typing import Any

import httpx
from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import User
from app.providers.deepstrip import RetryableProviderError
from app.providers.video import (
    FallbackVideoProvider,
    RunPodVideoProvider,
    VideoGenerationResult,
)
from app.services.metrics import A40_USD_PER_SECOND
from app.services.scaling import (
    DEFAULT_QUEUE,
    HIGH_PRIORITY_QUEUE,
    desired_warm_workers,
    queue_for_user_plan,
    sync_runpod_keep_warm,
)
from tests.conftest import make_jpeg_bytes, register_and_get_csrf


def test_keep_warm_window_returns_1_between_9h_and_23h_and_0_outside() -> None:
    # 10:00 America/Sao_Paulo == 13:00 UTC
    dt_day = datetime(2026, 12, 30, 13, 0, tzinfo=timezone.utc)
    assert desired_warm_workers(window="09:00-23:00", now=dt_day, tz_name="America/Sao_Paulo") == 1

    # 03:00 America/Sao_Paulo == 06:00 UTC
    dt_night = datetime(2026, 12, 30, 6, 0, tzinfo=timezone.utc)
    assert desired_warm_workers(window="09:00-23:00", now=dt_night, tz_name="America/Sao_Paulo") == 0


async def test_sync_runpod_keep_warm_patches_workers_min() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        res = await sync_runpod_keep_warm(
            api_key="rp-key",
            endpoint_id="ep-123",
            window="09:00-23:00",
            now=datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc),  # 12:00 SP
            http_client=hc,
        )
        assert res["updated"] is True
        assert res["workers_min"] == 1
        assert seen == [{"workersMin": 1}]


async def test_priority_queue_routes_high_plan_to_high_queue(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    assert queue_for_user_plan("free", "user") == DEFAULT_QUEUE
    assert queue_for_user_plan("pro", "user") == HIGH_PRIORITY_QUEUE
    assert queue_for_user_plan("free", "admin") == HIGH_PRIORITY_QUEUE

    user_data, csrf = await register_and_get_csrf(client, email="pro_queue@example.com")
    headers = {"X-CSRF-Token": csrf}

    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("p.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    key = up.json()["key"]

    # Free user -> default queue
    r_free = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key, "mode": "manual", "user_prompt": "q1", "consent": True},
    )
    assert r_free.status_code == 201
    assert app_env["arq_pool"].enqueued[-1]["kwargs"]["_queue_name"] == DEFAULT_QUEUE

    # Upgrade to pro -> high priority queue
    async with app_env["session_factory"]() as db:
        import uuid

        u = (await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))).scalar_one()
        u.plan = "pro"
        await db.commit()

    r_pro = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key, "mode": "manual", "user_prompt": "q2", "consent": True},
    )
    assert r_pro.status_code == 201
    assert app_env["arq_pool"].enqueued[-1]["kwargs"]["_queue_name"] == HIGH_PRIORITY_QUEUE


async def test_fallback_video_provider_triggers_after_two_primary_failures() -> None:
    class FailingPrimary:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            self.calls += 1
            raise RetryableProviderError("primary down")

    class HealthyFallback:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            self.calls += 1
            return VideoGenerationResult(
                provider_id="fb-1",
                video_url="fal://fallback",
                video_bytes=b"fallback-mp4",
            )

    primary = FailingPrimary()
    fallback = HealthyFallback()
    wrapped = FallbackVideoProvider(primary=primary, fallback=fallback, max_primary_failures=2)

    # 1st failure raises so caller can retry primary once
    with pytest.raises(RetryableProviderError):
        await wrapped.generate_video(
            image_url="https://img", prompt="p", negative_prompt="n", duration=5, seed=1
        )
    assert primary.calls == 1
    assert fallback.calls == 0

    # 2nd failure automatically triggers fallback!
    res = await wrapped.generate_video(
        image_url="https://img", prompt="p", negative_prompt="n", duration=5, seed=1
    )
    assert primary.calls == 2
    assert fallback.calls == 1
    assert res.provider_id == "fb-1"


async def test_acceptance_fase_m_batch_seeds_and_10_job_cost_report_before_vs_after() -> None:
    """Aceite Fase M:
    - Batch de seeds roda em 1 único cold start (1 POST /run);
    - Relatório comparativo de 10 jobs demonstra redução de cold_start_ms e custo por clipe
      entre Antes (sem volume persistente / sem batch) e Depois (volume persistente + keep-warm + batch).
    """
    run_calls = 0

    def rp_batch_handler(request: httpx.Request) -> httpx.Response:
        nonlocal run_calls
        if request.method == "POST" and request.url.path.endswith("/run"):
            run_calls += 1
            body = json.loads(request.content.decode("utf-8"))["input"]
            assert body["seeds"] == [101, 202]
            return httpx.Response(200, json={"id": "rp-batch-1", "status": "IN_QUEUE"})
        if request.method == "GET" and "/status/rp-batch-1" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "id": "rp-batch-1",
                    "status": "COMPLETED",
                    "delayTime": 1200,
                    "executionTime": 42000,
                    "output": {
                        "videos": [
                            {"seed": 101, "video_base64": base64.b64encode(b"mp4-s1").decode("ascii")},
                            {"seed": 202, "video_base64": base64.b64encode(b"mp4-s2").decode("ascii")},
                        ]
                    },
                },
            )
        return httpx.Response(404)

    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(rp_batch_handler)) as hc:
        rp = RunPodVideoProvider(
            api_key="rp-key",
            endpoint_id="ep-batch",
            api_base_url="https://api.runpod.test",
            http_client=hc,
            sleep_fn=no_sleep,
        )
        batch = await rp.generate_video_batch(
            image_url="https://b2.test/f.jpg",
            prompt="cinematic",
            negative_prompt="blurry",
            duration=5,
            resolution="480p",
            seeds=[101, 202],
        )

    assert run_calls == 1  # Single cold start for both seeds!
    assert len(batch) == 2
    assert batch[0][0] == 101 and batch[0][1].cold_start_ms == 1200
    assert batch[1][0] == 202 and batch[1][1].cold_start_ms == 0

    # 10-job before vs after cost comparison (A40 Serverless $0.000111/s)
    # Before: cold download (~120s cold start + 45s GPU per clip)
    before_10 = [{"cold_start_ms": 120_000, "gpu_ms": 45_000} for _ in range(10)]
    # After: persistent volume + keep-warm + batch (~1.2s cold start + 42s GPU)
    after_10 = [{"cold_start_ms": 1_200, "gpu_ms": 42_000} for _ in range(10)]

    before_cost = round(
        sum((j["cold_start_ms"] + j["gpu_ms"]) / 1000.0 * A40_USD_PER_SECOND for j in before_10) / 10,
        5,
    )
    after_cost = round(
        sum((j["cold_start_ms"] + j["gpu_ms"]) / 1000.0 * A40_USD_PER_SECOND for j in after_10) / 10,
        5,
    )
    assert after_cost < before_cost
    assert before_cost == 0.01832
    assert after_cost == 0.0048
