from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
import uuid

import fakeredis.aioredis
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.main import create_app
from app.ml.qc import VideoQCResult
from app.models import Base, Job, Template, User
from app.pipeline import advance
from app.providers.video import VideoGenerationResult
from app.services.template_metrics import update_template_success_metrics
from tests.conftest import (
    FakeArqPool,
    InMemoryStorageService,
    make_jpeg_bytes,
    register_and_get_csrf,
)
from tests.test_m2a import FakeDeepStrip


def _neutral_payload(
    slug: str,
    *,
    name_pt: str = "Cena Neutra",
    category: str = "geral",
    tags: list[str] | None = None,
    duration_s: int = 5,
    credit_cost: int = 10,
) -> dict[str, Any]:
    return {
        "slug": slug,
        "name_pt": name_pt,
        "category": category,
        "tags": tags or ["t1"],
        "block_1": "bloco 1",
        "block_2": "bloco 2 {body_desc}",
        "block_3": "bloco 3",
        "block_4": "bloco 4",
        "block_5": "bloco 5",
        "negative": "negativo base",
        "negative_extra": "",
        "duration_s": duration_s,
        "credit_cost": credit_cost,
    }


@pytest.fixture
async def clean_env(test_settings: Any) -> Any:
    """Fresh database WITHOUT any template seeds (verifies Acceptance #1)."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    storage = InMemoryStorageService(
        presigned_ttl_seconds=test_settings.s3_presigned_url_ttl_seconds
    )
    arq_pool = FakeArqPool()

    app = create_app(
        settings=test_settings,
        session_factory=session_factory,
        redis=fake_redis,
        arq_pool=arq_pool,
        storage=storage,
    )

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield {
                "client": client,
                "session_factory": session_factory,
                "redis": fake_redis,
                "storage": storage,
            }

    await fake_redis.aclose()
    await engine.dispose()


async def test_public_catalog_empty_then_verify_unpublish_filters_sort_and_favorites(
    clean_env: dict[str, Any],
) -> None:
    client: AsyncClient = clean_env["client"]
    sf = clean_env["session_factory"]

    # Aceite 1: tabela vazia após migrar -> catálogo público responde []
    r_empty = await client.get("/v1/templates/public")
    assert r_empty.status_code == 200
    assert r_empty.json() == []

    # Promover usuário para admin
    user_data, csrf = await register_and_get_csrf(client, email="pub_admin@example.com")
    headers = {"X-CSRF-Token": csrf}
    async with sf() as db:
        u = (await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))).scalar_one()
        u.role = "admin"
        await db.commit()

    # Aceite 2: criar pelo admin deixa verified=false e invisível no público
    r1 = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json=_neutral_payload("cena-a", name_pt="Cena A", category="cat-1", tags=["alpha", "solo"]),
    )
    assert r1.status_code == 201
    id_a = r1.json()["id"]
    assert r1.json()["verified"] is False

    assert (await client.get("/v1/templates/public")).json() == []

    # Aceite 3: verificar torna visível; despublicar remove na hora
    r_ver = await client.post(f"/v1/admin/templates/{id_a}/verify", headers=headers)
    assert r_ver.status_code == 200
    pub_after_ver = (await client.get("/v1/templates/public")).json()
    assert len(pub_after_ver) == 1
    assert pub_after_ver[0]["slug"] == "cena-a"
    assert "success_rate" in pub_after_ver[0]
    assert "generation_count" in pub_after_ver[0]
    assert pub_after_ver[0]["duration_s"] == 5
    assert pub_after_ver[0]["credit_cost"] == 10

    r_unpub = await client.post(f"/v1/admin/templates/{id_a}/unpublish", headers=headers)
    assert r_unpub.status_code == 200
    assert (await client.get("/v1/templates/public")).json() == []

    # Criar e verificar mais templates para testar category, tag, sort e favorites
    await client.post(f"/v1/admin/templates/{id_a}/verify", headers=headers)
    r2 = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json=_neutral_payload("cena-b", name_pt="Cena B", category="cat-1", tags=["beta"], duration_s=6, credit_cost=12),
    )
    id_b = r2.json()["id"]
    await client.post(f"/v1/admin/templates/{id_b}/verify", headers=headers)

    r3 = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json=_neutral_payload("cena-c", name_pt="Cena C", category="cat-2", tags=["alpha"], duration_s=4, credit_cost=8),
    )
    id_c = r3.json()["id"]
    await client.post(f"/v1/admin/templates/{id_c}/verify", headers=headers)

    # Set distinct success_rate & created_at to test sorting
    now = datetime.now(UTC)
    async with sf() as db:
        ta = (await db.execute(select(Template).where(Template.id == id_a))).scalar_one()
        tb = (await db.execute(select(Template).where(Template.id == id_b))).scalar_one()
        tc = (await db.execute(select(Template).where(Template.id == id_c))).scalar_one()
        ta.success_rate = 0.70
        tb.success_rate = 0.95
        tc.success_rate = 0.80
        ta.created_at = now - timedelta(hours=3)
        tb.created_at = now - timedelta(hours=2)
        tc.created_at = now - timedelta(hours=1)
        await db.commit()

    # Default sort = success_rate DESC -> B (0.95), C (0.80), A (0.70)
    by_rate = (await client.get("/v1/templates/public")).json()
    assert [t["slug"] for t in by_rate] == ["cena-b", "cena-c", "cena-a"]

    # sort=recent -> C, B, A
    by_recent = (await client.get("/v1/templates/public?sort=recent")).json()
    assert [t["slug"] for t in by_recent] == ["cena-c", "cena-b", "cena-a"]

    # category filter
    by_cat = (await client.get("/v1/templates/public?category=cat-1")).json()
    assert [t["slug"] for t in by_cat] == ["cena-b", "cena-a"]

    # tag filter
    by_tag = (await client.get("/v1/templates/public?tag=alpha")).json()
    assert [t["slug"] for t in by_tag] == ["cena-c", "cena-a"]

    # favorites filter via template_interactions
    fav_resp = await client.post(f"/v1/templates/{id_c}/favorite", headers=headers)
    assert fav_resp.status_code == 200
    assert fav_resp.json()["favorited"] is True

    by_fav = (await client.get("/v1/templates/public?favorites=true")).json()
    assert [t["slug"] for t in by_fav] == ["cena-c"]
    assert by_fav[0]["favorited"] is True


async def test_sql_success_rate_window_50_and_pipeline_hook(
    clean_env: dict[str, Any],
) -> None:
    client: AsyncClient = clean_env["client"]
    sf = clean_env["session_factory"]

    user_data, csrf = await register_and_get_csrf(client, email="metrics_user@example.com")
    headers = {"X-CSRF-Token": csrf}
    user_id = uuid.UUID(user_data["id"])

    async with sf() as db:
        u = (await db.execute(select(User).where(User.id == user_id))).scalar_one()
        u.role = "admin"
        u.credits = 100
        await db.commit()

    r_tpl = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json=_neutral_payload("cena-metrica", name_pt="Cena Metrica"),
    )
    assert r_tpl.status_code == 201
    tpl_id = r_tpl.json()["id"]

    # Insert 5 closed jobs: 3 successes (ready & <=0.45), 1 ready with >0.45, 1 needs_review
    now = datetime.now(UTC)
    async with sf() as db:
        specs = [
            ("ready", 0.20),
            ("ready", 0.45),
            ("ready", 0.30),
            ("ready", 0.52),
            ("needs_review", 0.60),
        ]
        for i, (st, dist) in enumerate(specs):
            db.add(
                Job(
                    user_id=user_id,
                    mode="template",
                    template_id=tpl_id,
                    source_key="uploads/test/a.jpg",
                    status=st,
                    face_distance=dist,
                    created_at=now - timedelta(minutes=10 - i),
                )
            )
        await db.commit()
        await update_template_success_metrics(db, template_id=tpl_id)
        tpl = (await db.execute(select(Template).where(Template.id == tpl_id))).scalar_one()
        assert tpl.generation_count == 1
        assert tpl.success_rate == pytest.approx(0.6, abs=1e-4)

        # Now add 50 newer successful jobs -> window of last 50 should yield 1.0
        for i in range(50):
            db.add(
                Job(
                    user_id=user_id,
                    mode="template",
                    template_id=tpl_id,
                    source_key="uploads/test/a.jpg",
                    status="ready",
                    face_distance=0.25,
                    created_at=now + timedelta(seconds=i + 1),
                )
            )
        await db.commit()
        await update_template_success_metrics(db, template_id=tpl_id)
        tpl = (await db.execute(select(Template).where(Template.id == tpl_id))).scalar_one()
        assert tpl.generation_count == 2
        assert tpl.success_rate == pytest.approx(1.0, abs=1e-4)

    # End-to-end pipeline hook: closing a job via advance() increments generation_count & recomputes success_rate
    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("p.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    assert up.status_code == 201
    source_key = up.json()["key"]

    r_job = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": source_key,
            "mode": "template",
            "template_id": tpl_id,
            "consent": True,
        },
    )
    assert r_job.status_code == 201
    jid = uuid.UUID(r_job.json()["job_id"])

    class FakeVid:
        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            return VideoGenerationResult(
                provider_id="vid-m",
                video_url="runpod://inline",
                video_bytes=b"\x00\x00\x00\x18ftypmp42ok",
            )

    async def fake_qc(video_bytes: bytes, ref_bytes: bytes) -> VideoQCResult:
        return VideoQCResult(passed=True, face_distance=0.28, frame_distances={10: 0.25, 40: 0.28, 70: 0.22})

    out = await advance(
        jid,
        session_factory=sf,
        storage=clean_env["storage"],
        redis=clean_env["redis"],
        deepstrip=FakeDeepStrip(),
        video_provider=FakeVid(),
        video_qc=fake_qc,
    )
    assert out["status"] == "ready"

    async with sf() as db:
        tpl = (await db.execute(select(Template).where(Template.id == tpl_id))).scalar_one()
        job_done = (await db.execute(select(Job).where(Job.id == jid))).scalar_one()
        assert tpl.generation_count == 3
        assert tpl.success_rate == pytest.approx(1.0, abs=1e-4)
        assert job_done.compiled_prompt == "bloco 1. bloco 2 female. bloco 3. bloco 4. bloco 5"
