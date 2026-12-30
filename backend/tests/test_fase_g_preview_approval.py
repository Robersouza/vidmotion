from __future__ import annotations

from typing import Any
import uuid

from httpx import AsyncClient
from sqlalchemy import select

from app.models import CreditLedger, Job, Template, User
from app.pipeline import advance
from app.providers.video import VideoGenerationResult
from tests.conftest import make_jpeg_bytes, register_and_get_csrf
from tests.test_m2a import FakeDeepStrip


class _SimpleFakeVideo:
    def __init__(self) -> None:
        self.calls: int = 0

    async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
        self.calls += 1
        return VideoGenerationResult(
            provider_id=f"vid-{self.calls}",
            video_url="runpod://inline",
            video_bytes=b"\x00\x00\x00\x18ftypmp42approved",
        )


async def test_acceptance_fase_g_preview_before_debit_approve_reject_and_cancel(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase G:
    - Job com frame_approval_required para em `awaiting_frame_approval` SEM debitar créditos;
    - `reject` regenera o frame grátis até 2x (0 débito); 3ª tentativa retorna 422;
    - `approve` debita créditos uma única vez e enfileira `animated` -> `ready`;
    - `cancel` libera sem débito (`status == 'cancelled'`).
    """
    user_data, csrf = await register_and_get_csrf(client, email="preview@example.com")
    headers = {"X-CSRF-Token": csrf}

    app_env["settings"].frame_approval_required = True
    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.credits = 20
        tpl = (
            await db.execute(select(Template).where(Template.slug == "missionary-pov"))
        ).scalar_one()
        template_id = tpl.id
        template_cost = tpl.credit_cost  # 10 credits
        await db.commit()

    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("photo.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    assert up.status_code == 201
    source_key = up.json()["key"]

    # 1) Create job -> NO debit on enqueue!
    create_resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": source_key,
            "mode": "template",
            "template_id": template_id,
            "consent": True,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    job1_id = uuid.UUID(create_resp.json()["job_id"])
    assert (await client.get("/v1/me")).json()["credits"] == 20

    # 2) Run worker -> stops at awaiting_frame_approval, video NOT called, 0 credits debited
    fake_ds = FakeDeepStrip()
    fake_vid = _SimpleFakeVideo()
    res_frame = await advance(
        job1_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
    )
    assert res_frame["status"] == "awaiting_frame_approval"
    assert res_frame["result_frame_key"]
    assert fake_vid.calls == 0
    assert (await client.get("/v1/me")).json()["credits"] == 20

    # 3) Reject 1st time (free) -> re-runs edit_frame -> awaiting_frame_approval, 0 debit
    rej1 = await client.post(f"/v1/jobs/{job1_id}/reject", headers=headers)
    assert rej1.status_code == 200, rej1.text
    assert (await client.get("/v1/me")).json()["credits"] == 20
    res_after_r1 = await advance(
        job1_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
    )
    assert res_after_r1["status"] == "awaiting_frame_approval"

    # 4) Reject 2nd time (free) -> re-runs edit_frame -> awaiting_frame_approval, 0 debit
    rej2 = await client.post(f"/v1/jobs/{job1_id}/reject", headers=headers)
    assert rej2.status_code == 200, rej2.text
    assert (await client.get("/v1/me")).json()["credits"] == 20
    res_after_r2 = await advance(
        job1_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
    )
    assert res_after_r2["status"] == "awaiting_frame_approval"

    # 5) 3rd reject -> 422 (must approve or cancel!)
    rej3 = await client.post(f"/v1/jobs/{job1_id}/reject", headers=headers)
    assert rej3.status_code == 422

    # 6) Approve -> debits ONCE (20 -> 10) and advances to animated -> ready
    appr = await client.post(f"/v1/jobs/{job1_id}/approve", headers=headers)
    assert appr.status_code == 200, appr.text
    assert (await client.get("/v1/me")).json()["credits"] == 20 - template_cost

    # Double approve returns 409 (already queued)
    appr_dup = await client.post(f"/v1/jobs/{job1_id}/approve", headers=headers)
    assert appr_dup.status_code == 409

    res_final = await advance(
        job1_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
    )
    assert res_final["status"] == "ready"
    assert fake_vid.calls == 1

    async with app_env["session_factory"]() as db:
        ledger = (
            await db.execute(
                select(CreditLedger).where(
                    CreditLedger.user_id == uuid.UUID(user_data["id"])
                )
            )
        ).scalars().all()
        assert len(ledger) == 1
        assert ledger[0].delta == -template_cost

    # 7) Second job -> cancel in awaiting_frame_approval -> releases with 0 debit!
    create2 = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": source_key,
            "mode": "template",
            "template_id": template_id,
            "consent": True,
        },
    )
    assert create2.status_code == 201
    job2_id = uuid.UUID(create2.json()["job_id"])
    res2 = await advance(
        job2_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
    )
    assert res2["status"] == "awaiting_frame_approval"

    cancel_resp = await client.post(f"/v1/jobs/{job2_id}/cancel", headers=headers)
    assert cancel_resp.status_code == 200, cancel_resp.text
    assert cancel_resp.json()["status"] == "cancelled"
    assert (await client.get("/v1/me")).json()["credits"] == 20 - template_cost
    async with app_env["session_factory"]() as db:
        j2 = (await db.execute(select(Job).where(Job.id == job2_id))).scalar_one()
        assert j2.status == "cancelled"
        assert j2.credits_held == 0
