from __future__ import annotations

import math
from pathlib import Path
import re
import time

from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.storage import S3StorageService
from app.worker import WorkerSettings, process_job
from tests.conftest import make_jpeg_bytes, register_and_get_csrf


def test_worker_settings_max_jobs_and_phase1_handler() -> None:
    assert WorkerSettings.max_jobs == 4
    assert process_job in WorkerSettings.functions


async def test_phase1_worker_keeps_job_queued(app_env: dict) -> None:
    result = await process_job({"app_redis": app_env["redis"]}, "demo-job-id")
    assert result == {"job_id": "demo-job-id", "status": "queued", "phase": 1}


def test_boto3_presigned_url_uses_15_minute_expiry() -> None:
    settings = Settings(
        s3_endpoint_url="https://s3.us-west-004.backblazeb2.com",
        s3_region="us-west-004",
        s3_bucket="vidmotion-media",
        s3_access_key_id="testkeyid000000000000000",
        s3_secret_access_key="testsecret000000000000000000000",
        s3_presigned_url_ttl_seconds=900,
    )
    service = S3StorageService(settings)
    assert service._client._client_config.request_checksum_calculation == "when_required"
    assert service._client._client_config.response_checksum_validation == "when_required"
    # Verify Expect: 100-continue handler is unregistered for Backblaze B2 compatibility
    from botocore.handlers import add_expect_header
    registered = service._client.meta.events._emitter._handlers.prefix_search("before-call.s3")
    assert add_expect_header not in registered
    url = service.generate_presigned_get_url(
        key="uploads/11111111-1111-1111-1111-111111111111/22222222-2222-4222-8222-222222222222.jpg"
    )
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url
    assert "X-Amz-Expires=900" in url
    assert "vidmotion-media" in url


async def test_enqueue_p95_under_300ms_for_20_jobs(app_env: dict) -> None:
    """Acceptance #7: p95 enqueue latency < 300 ms across 20 jobs (5 users x 4 jobs)."""
    transport = ASGITransport(app=app_env["app"])
    sample_jpg = make_jpeg_bytes(512, 512)
    latencies_ms: list[float] = []

    for user_idx in range(5):
        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            _, csrf = await register_and_get_csrf(
                client,
                email=f"perf{user_idx}@example.com",
            )
            upload_resp = await client.post(
                "/v1/uploads",
                headers={"X-CSRF-Token": csrf},
                files={"file": ("bench.jpg", sample_jpg, "image/jpeg")},
            )
            assert upload_resp.status_code == 201
            source_key = upload_resp.json()["key"]

            for _ in range(4):
                started = time.perf_counter()
                job_resp = await client.post(
                    "/v1/jobs",
                    headers={"X-CSRF-Token": csrf},
                    json={"source_key": source_key, "consent": True},
                )
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                assert job_resp.status_code == 201, job_resp.text
                latencies_ms.append(elapsed_ms)

    assert len(latencies_ms) == 20
    assert len(app_env["arq_pool"].enqueued) == 20
    sorted_ms = sorted(latencies_ms)
    p95_idx = max(0, math.ceil(0.95 * len(sorted_ms)) - 1)
    p95_ms = sorted_ms[p95_idx]
    assert p95_ms < 300.0, f"p95 enqueue latency {p95_ms:.2f}ms exceeded 300ms"


def test_repository_contains_no_secret_key_prefix() -> None:
    """Acceptance #6: no leaked secret key prefixes anywhere in repository."""
    forbidden = "s" + "k-"
    token_boundary_re = re.compile(rf"(?<![A-Za-z0-9]){re.escape(forbidden)}")
    repo_root = Path(__file__).resolve().parents[2]
    ignored_dirs = {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        ".next",
        "__pycache__",
        ".pytest_cache",
    }
    lockfiles = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml"}

    hits: list[str] = []
    for path in repo_root.rglob("*"):
        if any(part in ignored_dirs for part in path.parts):
            continue
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if path.name in lockfiles:
            if token_boundary_re.search(text):
                hits.append(str(path.relative_to(repo_root)))
        elif forbidden in text:
            hits.append(str(path.relative_to(repo_root)))

    assert hits == [], f"Found forbidden prefix in files: {hits}"
