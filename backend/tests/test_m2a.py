from __future__ import annotations

import io
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
import uuid

import httpx
from httpx import ASGITransport, AsyncClient
from PIL import Image
import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import CreditLedger, Job, Template, User
from app.pipeline import advance
from app.providers.deepstrip import (
    DeepStripClient,
    InvalidParamsError,
    InvalidPersonIdError,
    PermanentError,
    ProviderOutOfCreditsError,
    RetryableProviderError,
)
from app.seeds import TEMPLATE_SEEDS, seed_templates
from app.storage import S3StorageService
from tests.conftest import make_jpeg_bytes, register_and_get_csrf


class FakeDeepStrip:
    """Configurable in-memory DeepStrip double for deterministic pipeline tests."""

    def __init__(
        self,
        *,
        persons: list[dict[str, Any]] | None = None,
        result_bytes: bytes | None = None,
    ) -> None:
        self.persons = persons if persons is not None else [
            {"id": "person-1", "bbox": [10.0, 20.0, 200.0, 500.0], "age": 27.5, "gender": "female"}
        ]
        self.result_bytes = result_bytes or make_jpeg_bytes(600, 800, with_exif=True)
        self.analyze_calls: list[str] = []
        self.v3_submit_calls: list[dict[str, Any]] = []
        self.v3_regen_calls: list[str] = []
        self.v2_submit_calls: list[dict[str, Any]] = []
        self.v3_submit_side_effects: list[Exception | str] = []
        self.v3_poll_side_effects: list[Exception | str] = []
        self.regen_result: str | None = None

    async def analyze_persons(self, image_url: str) -> list[dict[str, Any]]:
        self.analyze_calls.append(image_url)
        return list(self.persons)

    async def submit_undress_v3(
        self,
        *,
        image_url: str,
        person_id: str,
        person_gender: str | None = None,
    ) -> str:
        self.v3_submit_calls.append(
            {
                "image_url": image_url,
                "person_id": person_id,
                "person_gender": person_gender,
            }
        )
        if self.v3_submit_side_effects:
            effect = self.v3_submit_side_effects.pop(0)
            if isinstance(effect, Exception):
                raise effect
            return effect
        return "v3-job-1"

    async def poll_undress_v3(self, undress_id: str) -> str:
        if self.v3_poll_side_effects:
            effect = self.v3_poll_side_effects.pop(0)
            if isinstance(effect, Exception):
                raise effect
            return effect
        return f"https://cdn.deepstrip.test/results/{undress_id}.jpg"

    async def regenerate_v3(self, undress_id: str) -> str | None:
        self.v3_regen_calls.append(undress_id)
        return self.regen_result

    async def submit_undress_v2(
        self,
        *,
        source_image_b64: str,
        body_shape: str | None = None,
        boobs: str | None = None,
        hair: str | None = None,
    ) -> str:
        self.v2_submit_calls.append(
            {
                "b64_len": len(source_image_b64),
                "body_shape": body_shape,
                "boobs": boobs,
                "hair": hair,
            }
        )
        return "v2-job-1"

    async def poll_undress_v1(self, undress_id: str) -> str:
        return f"https://cdn.deepstrip.test/results/{undress_id}.jpg"

    async def download_image(self, url: str) -> bytes:
        return self.result_bytes


async def _upload_sample(client: AsyncClient, csrf: str) -> str:
    resp = await client.post(
        "/v1/uploads",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("photo.jpg", make_jpeg_bytes(600, 600), "image/jpeg")},
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["key"])


def test_presign_read_uses_1h_ttl_under_4096_chars_and_separate_from_user_ttl() -> None:
    settings = Settings(
        s3_endpoint_url="https://s3.us-west-004.backblazeb2.com",
        s3_region="us-west-004",
        s3_bucket="vidmotion-media",
        s3_access_key_id="testkeyid000000000000000",
        s3_secret_access_key="testsecret000000000000000000000",
        s3_presigned_url_ttl_seconds=900,
    )
    service = S3StorageService(settings)
    key = "uploads/11111111-1111-1111-1111-111111111111/22222222-2222-4222-8222-222222222222.jpg"

    user_url = service.generate_presigned_get_url(key=key)
    provider_url = service.presign_read(key)

    assert "X-Amz-Expires=900" in user_url
    assert "X-Amz-Expires=3600" in provider_url
    assert len(provider_url) < 4096
    parsed = urlparse(provider_url)
    assert parsed.scheme == "https"
    assert parsed.port is None  # implicit 443


def test_alembic_m2a_migration_chains_from_initial_without_editing_m1() -> None:
    versions_dir = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    m1_file = versions_dir / "20261224_0001_initial_schema.py"
    m2_file = versions_dir / "20261228_0002_m2a_schema_and_seeds.py"
    assert m1_file.exists()
    assert m2_file.exists()

    m2_src = m2_file.read_text(encoding="utf-8")
    assert 'down_revision: str | None = "20261224_0001"' in m2_src
    for required_col in (
        "mode",
        "template_id",
        "user_prompt",
        "source_faces",
        "person_id",
        "body_desc",
        "estimated_age",
        "consent_at",
        "credits_held",
        "result_frame_key",
        "result_video_key",
        "current_step",
        "steps",
        "video_seed",
        "compiled_prompt",
    ):
        assert f'"{required_col}"' in m2_src


async def test_seeds_and_get_templates_endpoint(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    # Unauthenticated request rejected
    unauth = await client.get("/v1/templates")
    assert unauth.status_code == 401

    await register_and_get_csrf(client, email="tpl@example.com")
    resp = await client.get("/v1/templates")
    assert resp.status_code == 200, resp.text
    items = resp.json()
    assert len(items) == 5

    slugs = [item["slug"] for item in items]
    assert slugs == [
        "missionary-pov",
        "doggy-pov",
        "lying-on-back",
        "cowgirl",
        "masturbation",
    ]
    for item in items:
        assert item["duration_s"] == 5
        assert item["credit_cost"] == 10

    # Verify DB prompt_base & idempotency of seed_templates
    async with app_env["session_factory"]() as db:
        inserted_again = await seed_templates(db)
        assert inserted_again == []
        rows = list((await db.execute(select(Template))).scalars().all())
        assert len(rows) == len(TEMPLATE_SEEDS) == 5
        for row in rows:
            assert "{body_desc}" in row.prompt_base
            assert row.reference_video_url is None


async def test_create_job_requires_consent_and_records_consent_at(
    client: AsyncClient,
) -> None:
    _, csrf = await register_and_get_csrf(client, email="consent@example.com")
    headers = {"X-CSRF-Token": csrf}
    key = await _upload_sample(client, csrf)

    # Missing consent -> 422
    no_consent = await client.post("/v1/jobs", headers=headers, json={"source_key": key})
    assert no_consent.status_code == 422

    # consent=false -> 422
    false_consent = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key, "consent": False},
    )
    assert false_consent.status_code == 422

    # consent=true -> 201 and consent_at recorded
    ok = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key, "consent": True},
    )
    assert ok.status_code == 201, ok.text
    job_id = ok.json()["job_id"]

    detail = await client.get(f"/v1/jobs/{job_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["consent_at"] is not None
    assert body["mode"] == "template"
    assert body["current_step"] == "uploaded"


async def test_multi_person_flow_202_person_choice_and_edit_frame(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    two_persons = [
        {"id": "p-left", "bbox": [10.0, 20.0, 200.0, 500.0], "age": 29.0, "gender": "female"},
        {"id": "p-right", "bbox": [250.0, 25.0, 460.0, 510.0], "age": 31.0, "gender": "female"},
    ]
    fake_ds = FakeDeepStrip(persons=two_persons)
    app_env["app"].state.deepstrip = fake_ds

    _, csrf = await register_and_get_csrf(client, email="multi@example.com")
    headers = {"X-CSRF-Token": csrf}
    key = await _upload_sample(client, csrf)

    resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key, "consent": True},
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "needs_person_choice"
    assert len(body["persons"]) == 2
    assert body["persons"][1]["id"] == "p-right"
    # Must NOT enqueue while waiting for person choice
    assert len(app_env["arq_pool"].enqueued) == 0

    job_id = body["job_id"]

    # Invalid person_id -> 422
    bad_pick = await client.post(
        f"/v1/jobs/{job_id}/person",
        headers=headers,
        json={"person_id": "non-existent"},
    )
    assert bad_pick.status_code == 422

    # Valid person_id -> 200, queues job
    pick = await client.post(
        f"/v1/jobs/{job_id}/person",
        headers=headers,
        json={"person_id": "p-right"},
    )
    assert pick.status_code == 200, pick.text
    assert pick.json()["status"] == "queued"
    assert pick.json()["person_id"] == "p-right"
    assert len(app_env["arq_pool"].enqueued) == 1

    # Worker advances edit_frame using the chosen person_id and byte-identical URL
    result = await advance(
        job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert result["current_step"] == "edit_frame"
    assert result["result_frame_key"].startswith("out/")
    assert len(fake_ds.v3_submit_calls) == 1
    assert fake_ds.v3_submit_calls[0]["person_id"] == "p-right"
    assert fake_ds.v3_submit_calls[0]["image_url"] == fake_ds.analyze_calls[0]

    # Verify result image in S3 has EXIF stripped
    stored_bytes = await app_env["storage"].get_object(key=result["result_frame_key"])
    with Image.open(io.BytesIO(stored_bytes)) as img:
        assert len(img.getexif()) == 0

    # Idempotency: calling advance() again does not re-run DeepStrip
    second = await advance(
        job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert second["current_step"] == "edit_frame"
    assert len(fake_ds.v3_submit_calls) == 1


async def test_edit_frame_underage_fails_without_retry_or_debit_and_records_age(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    _, csrf = await register_and_get_csrf(client, email="underage@example.com")
    headers = {"X-CSRF-Token": csrf}
    key = await _upload_sample(client, csrf)

    resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key, "consent": True},
    )
    assert resp.status_code == 201
    job_id = uuid.UUID(resp.json()["job_id"])

    fake_ds = FakeDeepStrip(
        persons=[{"id": "kid-1", "bbox": [0.0, 0.0, 100.0, 200.0], "age": 16.4, "gender": "female"}]
    )
    outcome = await advance(
        job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert outcome["status"] == "failed"
    assert outcome["error_code"] == "underage"
    assert len(fake_ds.analyze_calls) == 1
    assert len(fake_ds.v3_submit_calls) == 0

    async with app_env["session_factory"]() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.status == "failed"
        assert job.error_code == "underage"
        assert job.estimated_age == pytest.approx(16.4)
        assert job.finished_at is not None


async def test_edit_frame_v2_fallback_after_two_v3_invalid_person_id_and_no_base64_in_db(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    _, csrf = await register_and_get_csrf(client, email="fallback@example.com")
    headers = {"X-CSRF-Token": csrf}
    key = await _upload_sample(client, csrf)
    resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key, "consent": True},
    )
    job_id = uuid.UUID(resp.json()["job_id"])

    fake_ds = FakeDeepStrip()
    fake_ds.v3_submit_side_effects = [
        InvalidPersonIdError("invalid_person_id"),
        InvalidPersonIdError("invalid_person_id"),
    ]

    outcome = await advance(
        job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert outcome["current_step"] == "edit_frame"
    assert len(fake_ds.v3_submit_calls) == 2
    assert len(fake_ds.v2_submit_calls) == 1
    assert fake_ds.v2_submit_calls[0]["b64_len"] > 100

    async with app_env["session_factory"]() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert job.steps["edit_frame"]["provider_mode"] == "premium_v2"
        assert job.result_frame_key is not None
        # Ensure no base64 payload was ever persisted in Postgres JSON/text columns
        serialized = str(job.steps) + str(job.compiled_prompt or "") + str(job.user_prompt or "")
        assert "data:image" not in serialized
        assert "/9j/" not in serialized


async def test_edit_frame_retries_then_regenerate_then_needs_review_refunds_credits(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    user_data, csrf = await register_and_get_csrf(client, email="retry@example.com")
    headers = {"X-CSRF-Token": csrf}
    key = await _upload_sample(client, csrf)
    resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key, "consent": True},
    )
    job_id = uuid.UUID(resp.json()["job_id"])

    # Simulate 10 credits held on this job
    async with app_env["session_factory"]() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        job.credits_held = 10
        await db.commit()

    fake_ds = FakeDeepStrip()
    fake_ds.v3_poll_side_effects = [
        RetryableProviderError("system_error"),
        RetryableProviderError("system_error"),
        RetryableProviderError("system_error"),
    ]
    sleep_delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    outcome = await advance(
        job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        sleep_fn=fake_sleep,
    )
    assert outcome["status"] == "needs_review"
    assert sleep_delays == [5, 20]
    assert fake_ds.v3_regen_calls == ["v3-job-1"]

    async with app_env["session_factory"]() as db:
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        ledger = list(
            (await db.execute(select(CreditLedger).where(CreditLedger.job_id == job_id)))
            .scalars()
            .all()
        )
        assert job.credits_held == 0
        assert user.credits == 10
        assert len(ledger) == 1
        assert ledger[0].delta == 10


async def test_deepstrip_http_client_error_mappings() -> None:
    routes: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {
        ("POST", "/api/v3/undress"): (
            400,
            {"error": "under_age", "message": "Person under 21 detected."},
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-ds-key"
        status_code, payload = routes[(request.method, request.url.path)]
        return httpx.Response(status_code=status_code, json=payload)

    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        ds = DeepStripClient(
            api_key="test-ds-key",
            base_url="https://deepstrip.test",
            http_client=http_client,
            sleep_fn=no_sleep,
        )

        with pytest.raises(PermanentError) as exc_info:
            await ds.submit_undress_v3(
                image_url="https://b2.test/a.jpg",
                person_id="p1",
            )
        assert exc_info.value.code == "underage"

        routes[("POST", "/api/v3/undress")] = (400, {"error": "no_credits"})
        with pytest.raises(ProviderOutOfCreditsError):
            await ds.submit_undress_v3(
                image_url="https://b2.test/a.jpg",
                person_id="p1",
            )

        routes[("POST", "/api/v3/undress")] = (400, {"error": "invalid_person_id"})
        with pytest.raises(InvalidPersonIdError):
            await ds.submit_undress_v3(
                image_url="https://b2.test/a.jpg",
                person_id="p1",
            )

        routes[("POST", "/api/v3/undress")] = (400, {"error": "invalid_params"})
        with pytest.raises(InvalidParamsError):
            await ds.submit_undress_v3(
                image_url="https://b2.test/a.jpg",
                person_id="p1",
            )

        routes[("POST", "/api/v3/undress")] = (400, {"error": "image_fetch_failed"})
        with pytest.raises(PermanentError) as bad_img:
            await ds.submit_undress_v3(
                image_url="https://b2.test/a.jpg",
                person_id="p1",
            )
        assert bad_img.value.code == "bad_image"

        routes[("GET", "/api/v3/undress/u1")] = (
            200,
            {"status": "failed", "details": "analysis_failed"},
        )
        with pytest.raises(PermanentError) as analysis_err:
            await ds.poll_undress_v3("u1")
        assert analysis_err.value.code == "underage"
