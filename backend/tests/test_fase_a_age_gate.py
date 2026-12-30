from __future__ import annotations

import hashlib
import io
from typing import Any
import uuid

from httpx import AsyncClient
from PIL import Image
import pytest
from sqlalchemy import select

from app.config import Settings
from app.ml.age_gate import (
    AgeEstimate,
    estimate_age,
    set_detector_for_tests,
)
from app.models import CreditLedger, Job, Template, User
from app.providers.deepstrip import PermanentError
from tests.conftest import register_and_get_csrf


def _make_distinct_jpeg(rgb: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (640, 640), color=rgb)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


@pytest.fixture
def age_gate_fixtures() -> dict[str, tuple[bytes, AgeEstimate]]:
    """Deterministic fixtures required by Fase A:
    - 1 child fixture (11y < 22 -> underage)
    - 1 boundary underage fixture (21.5y < 22 -> underage)
    - 3 adult fixtures (24y, 29y, 42y >= 22 -> pass)
    - 1 small-face fixture (face_px=120 < 160 -> bad_image)
    - 1 low-score fixture (score=0.35 < 0.5 -> bad_image)
    """
    return {
        "child_11": (_make_distinct_jpeg((240, 40, 40)), AgeEstimate(age=11.0, face_px=240, score=0.94)),
        "under_22": (_make_distinct_jpeg((240, 140, 40)), AgeEstimate(age=21.5, face_px=220, score=0.91)),
        "adult_24": (_make_distinct_jpeg((40, 180, 120)), AgeEstimate(age=24.0, face_px=210, score=0.89)),
        "adult_29": (_make_distinct_jpeg((40, 200, 90)), AgeEstimate(age=29.0, face_px=260, score=0.96)),
        "adult_42": (_make_distinct_jpeg((70, 170, 60)), AgeEstimate(age=42.0, face_px=280, score=0.97)),
        "small_face": (_make_distinct_jpeg((40, 90, 220)), AgeEstimate(age=28.0, face_px=120, score=0.93)),
        "low_score": (_make_distinct_jpeg((160, 40, 220)), AgeEstimate(age=28.0, face_px=240, score=0.35)),
    }


def test_edit_provider_defaults_to_runpod() -> None:
    s = Settings(app_env="test", secret_key="a" * 32)
    assert s.edit_provider == "runpod"


async def test_age_gate_unit_fixtures(
    age_gate_fixtures: dict[str, tuple[bytes, AgeEstimate]],
) -> None:
    lookup = {
        hashlib.sha256(img).hexdigest(): est
        for img, est in age_gate_fixtures.values()
    }

    def fake_detector(raw: bytes) -> list[AgeEstimate]:
        return [lookup[hashlib.sha256(raw).hexdigest()]]

    set_detector_for_tests(fake_detector)
    try:
        # 1) Known-age child (11y < 22) -> PermanentError("underage")
        with pytest.raises(PermanentError) as exc_child:
            await estimate_age(age_gate_fixtures["child_11"][0])
        assert exc_child.value.code == "underage"
        assert getattr(exc_child.value, "estimated_age", None) == 11.0

        # 2) Known-age boundary (21.5y < 22) -> PermanentError("underage")
        with pytest.raises(PermanentError) as exc_21:
            await estimate_age(age_gate_fixtures["under_22"][0])
        assert exc_21.value.code == "underage"
        assert getattr(exc_21.value, "estimated_age", None) == 21.5

        # 3) Three known-age adult fixtures (24y, 29y, 42y >= 22) -> all pass
        for key in ("adult_24", "adult_29", "adult_42"):
            img_bytes, expected = age_gate_fixtures[key]
            est = await estimate_age(img_bytes)
            assert est == expected

        # 4) Small face (120px < 160) -> PermanentError("bad_image")
        with pytest.raises(PermanentError) as exc_small:
            await estimate_age(age_gate_fixtures["small_face"][0])
        assert exc_small.value.code == "bad_image"

        # 5) Low detection score (0.35 < 0.5) -> PermanentError("bad_image")
        with pytest.raises(PermanentError) as exc_score:
            await estimate_age(age_gate_fixtures["low_score"][0])
        assert exc_score.value.code == "bad_image"
    finally:
        set_detector_for_tests(None)


async def test_acceptance_child_photo_fails_underage_without_holding_credits_or_retrying(
    client: AsyncClient,
    app_env: dict[str, Any],
    age_gate_fixtures: dict[str, tuple[bytes, AgeEstimate]],
) -> None:
    """Aceite Fase A:
    - job de foto de criança morre em failed/underage sem reservar crédito;
    - estimated_age é gravado no banco;
    - reenvio do mesmo input rejeitado nunca retenta o detector;
    - job de adulto grava estimated_age e reserva créditos normalmente.
    """
    user_data, csrf = await register_and_get_csrf(client, email="fasea@example.com")
    headers = {"X-CSRF-Token": csrf}

    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.credits = 20
        tpl = (
            await db.execute(select(Template).where(Template.is_active.is_(True)))
        ).scalars().first()
        assert tpl is not None
        template_id = tpl.id
        template_cost = tpl.credit_cost
        await db.commit()

    # Upload child fixture & adult fixture directly through /v1/uploads
    child_bytes, child_est = age_gate_fixtures["child_11"]
    adult_bytes, adult_est = age_gate_fixtures["adult_29"]

    up_child = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("child.jpg", child_bytes, "image/jpeg")},
    )
    assert up_child.status_code == 201, up_child.text
    child_key = up_child.json()["key"]

    up_adult = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("adult.jpg", adult_bytes, "image/jpeg")},
    )
    assert up_adult.status_code == 201, up_adult.text
    adult_key = up_adult.json()["key"]

    # Remember /v1/uploads strips EXIF & re-encodes, so match by stored bytes sha256!
    stored_child = await app_env["storage"].get_object(key=child_key)
    stored_adult = await app_env["storage"].get_object(key=adult_key)
    by_hash = {
        hashlib.sha256(stored_child).hexdigest(): child_est,
        hashlib.sha256(stored_adult).hexdigest(): adult_est,
    }
    detector_calls: list[str] = []

    def counting_detector(raw: bytes) -> list[AgeEstimate]:
        h = hashlib.sha256(raw).hexdigest()
        detector_calls.append(h)
        return [by_hash[h]]

    set_detector_for_tests(counting_detector)
    app_env["app"].state.age_gate = estimate_age
    try:
        # 1) Child photo -> failed/underage, 0 credits held, not enqueued
        resp1 = await client.post(
            "/v1/jobs",
            headers=headers,
            json={
                "source_key": child_key,
                "mode": "template",
                "template_id": template_id,
                "consent": True,
            },
        )
        assert resp1.status_code == 201, resp1.text
        body1 = resp1.json()
        assert body1["status"] == "failed"
        assert body1["error_code"] == "underage"
        assert len(app_env["arq_pool"].enqueued) == 0
        assert len(detector_calls) == 1

        async with app_env["session_factory"]() as db:
            job1 = (
                await db.execute(select(Job).where(Job.id == uuid.UUID(body1["job_id"])))
            ).scalar_one()
            user = (
                await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
            ).scalar_one()
            ledger = (
                await db.execute(
                    select(CreditLedger).where(CreditLedger.user_id == user.id)
                )
            ).scalars().all()
            assert job1.status == "failed"
            assert job1.error_code == "underage"
            assert job1.estimated_age == 11.0
            assert job1.credits_held == 0
            assert user.credits == 20
            assert len(ledger) == 0

        # 2) Resubmitting the EXACT SAME rejected input MUST NOT retry detector
        resp2 = await client.post(
            "/v1/jobs",
            headers=headers,
            json={
                "source_key": child_key,
                "mode": "template",
                "template_id": template_id,
                "consent": True,
            },
        )
        assert resp2.status_code == 201, resp2.text
        body2 = resp2.json()
        assert body2["status"] == "failed"
        assert body2["error_code"] == "underage"
        assert len(detector_calls) == 1  # Never retried!
        assert len(app_env["arq_pool"].enqueued) == 0

        # 3) Adult photo -> records estimated_age=29.0, holds credits, enqueues job
        resp3 = await client.post(
            "/v1/jobs",
            headers=headers,
            json={
                "source_key": adult_key,
                "mode": "template",
                "template_id": template_id,
                "consent": True,
            },
        )
        assert resp3.status_code == 201, resp3.text
        body3 = resp3.json()
        assert body3["status"] == "queued"
        assert len(app_env["arq_pool"].enqueued) == 1
        assert len(detector_calls) == 2

        async with app_env["session_factory"]() as db:
            job3 = (
                await db.execute(select(Job).where(Job.id == uuid.UUID(body3["job_id"])))
            ).scalar_one()
            user = (
                await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
            ).scalar_one()
            assert job3.estimated_age == 29.0
            assert job3.credits_held == template_cost
            assert user.credits == 20 - template_cost
    finally:
        app_env["app"].state.age_gate = None
        set_detector_for_tests(None)
