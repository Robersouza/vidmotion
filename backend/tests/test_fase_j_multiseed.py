from __future__ import annotations

from typing import Any
import uuid

from httpx import AsyncClient
from sqlalchemy import select

from app.config import Settings
from app.ml.qc import VideoQCResult
from app.models import Job, Template, User
from app.pipeline import advance
from app.providers.video import VideoGenerationResult
from tests.conftest import make_jpeg_bytes, register_and_get_csrf
from tests.test_m2a import FakeDeepStrip


def test_seed_count_defaults_to_1() -> None:
    s = Settings(app_env="test", secret_key="a" * 32)
    assert s.seed_count == 1


async def test_acceptance_fase_j_multiseed_high_plan_picks_best_qc_and_records_discarded_key(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase J:
    - Usuário plano `free` com SEED_COUNT=2 gera apenas 1 saída (não habilitado fora do plano alto);
    - Usuário plano alto (`pro`) com SEED_COUNT=2 gera 2 saídas, QC escolhe a de menor distância,
      salva apenas 1 resultado final e grava `discarded_key`.
    """
    user_data, csrf = await register_and_get_csrf(client, email="multiseed@example.com")
    headers = {"X-CSRF-Token": csrf}

    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.credits = 50
        user.plan = "free"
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

    class MultiSeedFakeVideo:
        def __init__(self) -> None:
            self.seeds_seen: list[int] = []

        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            seed = int(kwargs["seed"])
            self.seeds_seen.append(seed)
            tag = b"cand1" if len(self.seeds_seen) == 1 else b"cand2"
            return VideoGenerationResult(
                provider_id=f"rp-seed-{seed}",
                video_url="runpod://inline",
                video_bytes=b"\x00\x00\x00\x18ftypmp42" + tag,
            )

    async def fake_qc(vid: bytes, _src: bytes) -> VideoQCResult:
        # Candidate 2 has much better (smaller) face_distance than Candidate 1
        if vid.endswith(b"cand2"):
            return VideoQCResult(passed=True, face_distance=0.14, frame_distances={10: 0.14})
        return VideoQCResult(passed=True, face_distance=0.39, frame_distances={10: 0.39})

    # 1) Free plan + SEED_COUNT=2 -> clamped to 1 seed
    c_free = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": source_key,
            "mode": "template",
            "template_id": template_id,
            "consent": True,
        },
    )
    assert c_free.status_code == 201
    vid_free = MultiSeedFakeVideo()
    out_free = await advance(
        uuid.UUID(c_free.json()["job_id"]),
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=FakeDeepStrip(),
        video_provider=vid_free,
        video_qc=fake_qc,
        seed_count=2,
    )
    assert out_free["status"] == "ready"
    assert len(vid_free.seeds_seen) == 1

    # 2) Upgrade user to high plan (`pro`) + SEED_COUNT=2 -> 2 seeds generated, cand2 wins, discarded_key saved
    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.plan = "pro"
        await db.commit()

    c_pro = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": source_key,
            "mode": "template",
            "template_id": template_id,
            "consent": True,
        },
    )
    assert c_pro.status_code == 201
    pro_job_id = uuid.UUID(c_pro.json()["job_id"])

    vid_pro = MultiSeedFakeVideo()
    out_pro = await advance(
        pro_job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=FakeDeepStrip(),
        video_provider=vid_pro,
        video_qc=fake_qc,
        seed_count=2,
    )
    assert out_pro["status"] == "ready"
    assert len(vid_pro.seeds_seen) == 2
    assert vid_pro.seeds_seen[0] != vid_pro.seeds_seen[1]

    final_bytes = await app_env["storage"].get_object(key=out_pro["result_video_key"])
    assert final_bytes.endswith(b"cand2")

    async with app_env["session_factory"]() as db:
        j = (await db.execute(select(Job).where(Job.id == pro_job_id))).scalar_one()
        assert j.face_distance == 0.14
        assert j.video_seed == vid_pro.seeds_seen[1]
        assert j.discarded_key is not None
        assert f"discarded_{vid_pro.seeds_seen[0]}.mp4" in j.discarded_key
        assert await app_env["storage"].head_object(key=j.discarded_key) is False
