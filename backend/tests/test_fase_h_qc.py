from __future__ import annotations

import io
from typing import Any
import uuid

from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select

from app.ml.frame_checklist import (
    ChecklistResult,
    evaluate_checklist_metrics,
    frame_checklist,
)
from app.ml.qc import QC_SAMPLE_FRAMES, VideoQCResult, evaluate_video_qc
from app.models import CreditLedger, Job, Template, User
from app.pipeline import advance
from app.providers.video import VideoGenerationResult
from tests.conftest import make_jpeg_bytes, register_and_get_csrf
from tests.test_m2a import FakeDeepStrip


def _make_sharp_highres_jpeg() -> bytes:
    """Create a 800x800 checkerboard image with high Laplacian variance (> 120)."""
    img = Image.new("RGB", (800, 800), color=(20, 20, 20))
    px = img.load()
    for y in range(0, 800, 4):
        for x in range(0, 800, 4):
            if ((x // 4) + (y // 4)) % 2 == 0:
                px[x, y] = (240, 240, 240)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


async def test_frame_checklist_thresholds() -> None:
    sharp_bytes = _make_sharp_highres_jpeg()
    ref_emb = [1.0, 0.0, 0.0]

    passed = await frame_checklist(
        sharp_bytes,
        ref_emb,
        embedder=lambda _: [0.95, 0.31, 0.0],  # cosine dist ~ 0.05 < 0.40
        clip_scorer=lambda _: 0.25,  # > 0.08
    )
    assert passed.passed is True
    assert passed.face_distance < 0.40
    assert passed.laplacian_var > 120.0
    assert passed.min_side_px >= 768
    assert passed.clip_margin > 0.08

    failed = evaluate_checklist_metrics(
        face_distance=0.52,
        laplacian_var=40.0,
        min_side_px=512,
        clip_margin=0.02,
    )
    assert failed.passed is False
    assert len(failed.reasons) == 4


async def test_video_qc_samples_frames_10_40_70() -> None:
    ref_emb = [1.0, 0.0, 0.0]
    seen_indices: list[tuple[int, ...]] = []

    def fake_extract(_: bytes, indices: tuple[int, ...]) -> dict[int, bytes]:
        seen_indices.append(indices)
        return {idx: f"frame-{idx}".encode() for idx in indices}

    ok_res = await evaluate_video_qc(
        b"fake-mp4",
        ref_emb,
        frame_extractor=fake_extract,
        embedder=lambda _: [0.9, 0.43, 0.0],  # dist ~ 0.10 <= 0.45
    )
    assert seen_indices[0] == QC_SAMPLE_FRAMES == (10, 40, 70)
    assert ok_res.passed is True
    assert ok_res.face_distance <= 0.45

    bad_res = await evaluate_video_qc(
        b"fake-mp4",
        ref_emb,
        frame_extractor=fake_extract,
        embedder=lambda b: [0.0, 1.0, 0.0] if b == b"frame-40" else [1.0, 0.0, 0.0],
    )
    assert bad_res.passed is False
    assert bad_res.face_distance > 0.45


async def test_acceptance_fase_h_three_qc_failing_jobs_end_in_needs_review_with_refund(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase H:
    3 jobs forçados a falhar no QC (2 no video QC após 1 retry de animated, 1 no frame checklist
    após 2 regenerações) -> todos terminam em `needs_review` com crédito devolvido e `face_distance` gravado.
    """
    user_data, csrf = await register_and_get_csrf(client, email="qc_accept@example.com")
    headers = {"X-CSRF-Token": csrf}

    app_env["settings"].rate_limit_jobs_per_hour = 20
    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.credits = 50
        tpl = (
            await db.execute(select(Template).where(Template.slug == "missionary-pov"))
        ).scalar_one()
        template_id = tpl.id
        await db.commit()

    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("p.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    assert up.status_code == 201
    source_key = up.json()["key"]

    class CountingVideo:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            self.calls += 1
            return VideoGenerationResult(
                provider_id=f"vid-{self.calls}",
                video_url="runpod://inline",
                video_bytes=b"\x00\x00\x00\x18ftypmp42badqc",
            )

    async def always_fail_video_qc(_vid: bytes, _src: bytes) -> VideoQCResult:
        return VideoQCResult(
            passed=False,
            face_distance=0.62,
            frame_distances={10: 0.58, 40: 0.62, 70: 0.60},
            reason="face_distance=0.620 > 0.45",
        )

    async def always_fail_frame_checklist(_frame: bytes, _src: bytes) -> ChecklistResult:
        return ChecklistResult(
            passed=False,
            face_distance=0.55,
            laplacian_var=80.0,
            min_side_px=768,
            clip_margin=0.03,
            reasons=["face_distance=0.550 >= 0.4"],
        )

    job_ids: list[uuid.UUID] = []
    # Job 1 & Job 2: fail video QC (each retries animated once -> 2 calls -> needs_review + refund)
    for idx in range(2):
        r = await client.post(
            "/v1/jobs",
            headers=headers,
            json={
                "source_key": source_key,
                "mode": "template",
                "template_id": template_id,
                "consent": True,
            },
        )
        assert r.status_code == 201
        jid = uuid.UUID(r.json()["job_id"])
        job_ids.append(jid)

        vid = CountingVideo()
        out = await advance(
            jid,
            session_factory=app_env["session_factory"],
            storage=app_env["storage"],
            redis=app_env["redis"],
            deepstrip=FakeDeepStrip(),
            video_provider=vid,
            video_qc=always_fail_video_qc,
        )
        assert out["status"] == "needs_review"
        assert out["error_code"] == "video_qc_failed"
        assert vid.calls == 2  # Initial attempt + 1 retry of animated

    # Job 3: fails frame_checklist 3 times (initial + 2 regens) -> needs_review + refund
    r3 = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": source_key,
            "mode": "template",
            "template_id": template_id,
            "consent": True,
        },
    )
    assert r3.status_code == 201
    jid3 = uuid.UUID(r3.json()["job_id"])
    job_ids.append(jid3)

    ds3 = FakeDeepStrip()
    out3 = await advance(
        jid3,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=ds3,
        video_provider=CountingVideo(),
        frame_checker=always_fail_frame_checklist,
    )
    assert out3["status"] == "needs_review"
    assert out3["error_code"] == "frame_qc_failed"
    assert len(ds3.v3_submit_calls) == 3  # Initial + 2 regens

    # All 3 jobs ended in needs_review with credits 100% refunded (balance back to 50) & face_distance persisted
    assert (await client.get("/v1/me")).json()["credits"] == 50
    async with app_env["session_factory"]() as db:
        for jid in job_ids:
            j = (await db.execute(select(Job).where(Job.id == jid))).scalar_one()
            assert j.status == "needs_review"
            assert j.credits_held == 0
            assert j.face_distance is not None and j.face_distance > 0.45
        ledger = (
            await db.execute(
                select(CreditLedger).where(
                    CreditLedger.user_id == uuid.UUID(user_data["id"])
                )
            )
        ).scalars().all()
        assert sum(e.delta for e in ledger) == 0
