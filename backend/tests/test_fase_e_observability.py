from __future__ import annotations

from typing import Any
import uuid

from httpx import AsyncClient
from sqlalchemy import select

from app.models import JobMetric, User
from app.pipeline import advance
from app.providers.deepstrip import PermanentError
from app.providers.video import VideoGenerationResult
from app.sentry_config import scrub_signed_urls_from_event
from app.services.metrics import check_failure_rate_and_alert
from tests.conftest import make_jpeg_bytes, register_and_get_csrf
from tests.test_m2a import FakeDeepStrip


def test_sentry_before_send_scrubs_signed_url_query_strings() -> None:
    event = {
        "message": "Failed to fetch https://s3.us-west-004.backblazeb2.com/bucket/u/file.jpg?X-Amz-Signature=SECRET123&X-Amz-Expires=900",
        "request": {
            "url": "https://api.example.com/v1/jobs?token=abc",
        },
        "breadcrumbs": {
            "values": [
                {
                    "message": "GET https://s3.test/out/v.mp4?X-Amz-Credential=KEY&X-Amz-Signature=SIG",
                }
            ]
        },
    }
    scrubbed = scrub_signed_urls_from_event(event, None)
    assert "SECRET123" not in scrubbed["message"]
    assert "X-Amz-Signature" not in scrubbed["message"]
    assert "https://s3.us-west-004.backblazeb2.com/bucket/u/file.jpg" in scrubbed["message"]
    assert scrubbed["request"]["url"] == "https://api.example.com/v1/jobs"
    assert "X-Amz-Credential" not in scrubbed["breadcrumbs"]["values"][0]["message"]


async def test_acceptance_fase_e_ten_jobs_metrics_admin_endpoint_and_alert(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase E:
    - 10 jobs geram 10 linhas em `job_metrics`;
    - GET /v1/admin/metrics exige role=admin e retorna p50/p95 cold_start, taxa de falha por fase e custo estimado;
    - Alerta por e-mail dispara quando taxa de falha em 15 min passa de 25%.
    """
    user_data, csrf = await register_and_get_csrf(client, email="obs_admin@example.com")
    headers = {"X-CSRF-Token": csrf}

    # Non-admin gets 403
    r_forbid = await client.get("/v1/admin/metrics")
    assert r_forbid.status_code == 403

    # Promote user to admin and raise rate limits for 10 jobs
    app_env["settings"].rate_limit_jobs_per_hour = 50
    app_env["settings"].rate_limit_uploads_per_hour = 50
    app_env["settings"].alert_email = "ops@vidmotion.app"
    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.role = "admin"
        await db.commit()

    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("photo.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    assert up.status_code == 201
    source_key = up.json()["key"]

    class TimedFakeVideoProvider:
        def __init__(self, idx: int, *, fail: bool = False) -> None:
            self.idx = idx
            self.fail = fail

        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            if self.fail:
                raise PermanentError("bad_image", "forced failure")
            return VideoGenerationResult(
                provider_id=f"rp-{self.idx}",
                video_url="runpod://inline",
                video_bytes=b"\x00\x00\x00\x18ftypmp42ok",
                cold_start_ms=1000 * (self.idx + 1),
                gpu_ms=20000 + 1000 * self.idx,
            )

    fake_ds = FakeDeepStrip()

    # Run 10 jobs: 7 succeed, 3 fail -> 30% failure rate (> 25% alert threshold)
    for i in range(10):
        create = await client.post(
            "/v1/jobs",
            headers=headers,
            json={
                "source_key": source_key,
                "mode": "manual",
                "user_prompt": f"scene {i}",
                "params": {"recreate_scene": True, "raw_prompt": True},
                "consent": True,
            },
        )
        assert create.status_code == 201, create.text
        job_id = uuid.UUID(create.json()["job_id"])
        await advance(
            job_id,
            session_factory=app_env["session_factory"],
            storage=app_env["storage"],
            redis=app_env["redis"],
            deepstrip=fake_ds,
            video_provider=TimedFakeVideoProvider(i, fail=(i >= 7)),
        )

    # Verify 10 rows in job_metrics
    async with app_env["session_factory"]() as db:
        rows = list((await db.execute(select(JobMetric))).scalars().all())
        assert len(rows) == 10

    # Verify GET /v1/admin/metrics aggregates
    metrics_resp = await client.get("/v1/admin/metrics")
    assert metrics_resp.status_code == 200, metrics_resp.text
    m = metrics_resp.json()
    assert m["total_metrics"] == 10
    assert m["cold_start_p50_ms"] > 0
    assert m["cold_start_p95_ms"] >= m["cold_start_p50_ms"]
    assert m["gpu_ms_avg"] > 0
    assert m["estimated_cost_usd_per_clip"] > 0
    assert m["failure_rate_by_phase"]["animated"]["total"] == 10
    assert m["failure_rate_by_phase"]["animated"]["failed"] == 3
    assert m["failure_rate_by_phase"]["animated"]["failure_rate"] == 0.3
    assert m["alert_triggered"] is True

    # Verify 15-min failure alert email triggers (> 25%)
    alerts: list[dict[str, Any]] = []

    async def fake_alert_sender(settings: Any, **kwargs: Any) -> bool:
        alerts.append(kwargs)
        return True

    alert_res = await check_failure_rate_and_alert(
        session_factory=app_env["session_factory"],
        settings=app_env["settings"],
        alert_sender=fake_alert_sender,
    )
    assert alert_res["alert_triggered"] is True
    assert alert_res["alert_sent"] is True
    assert len(alerts) == 1
    assert alerts[0]["to_email"] == "ops@vidmotion.app"
    assert alerts[0]["failed_count"] == 3
    assert alerts[0]["total_count"] == 10
