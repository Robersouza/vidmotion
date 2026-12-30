from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
import uuid

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.models import Job, ShareLink
from tests.conftest import make_jpeg_bytes, register_and_get_csrf


async def test_acceptance_fase_l_public_share_link_og_and_404_when_expired(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase L:
    - POST /v1/jobs/{id}/share gera token com validade de 30 dias;
    - GET /s/{token} abre SEM login (200), renderiza og:image da thumb e CTA;
    - Link expirado retorna 404.
    """
    _, csrf = await register_and_get_csrf(client, email="sharer@example.com")
    headers = {"X-CSRF-Token": csrf}

    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("p.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    assert up.status_code == 201
    source_key = up.json()["key"]

    c = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": source_key, "mode": "manual", "user_prompt": "share test", "consent": True},
    )
    assert c.status_code == 201
    job_id = uuid.UUID(c.json()["job_id"])

    # Mark job ready with thumb + video
    frame_key = f"out/sharer/{job_id}/frame.jpg"
    video_key = f"out/sharer/{job_id}/video.mp4"
    await app_env["storage"].put_object(key=frame_key, data=b"thumb", content_type="image/jpeg")
    await app_env["storage"].put_object(key=video_key, data=b"mp4", content_type="video/mp4")
    async with app_env["session_factory"]() as db:
        j = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        j.status = "ready"
        j.result_frame_key = frame_key
        j.result_video_key = video_key
        await db.commit()

    # 1) Create share link
    sh = await client.post(f"/v1/jobs/{job_id}/share", headers=headers)
    assert sh.status_code == 201, sh.text
    sh_body = sh.json()
    token = sh_body["token"]
    assert sh_body["share_path"] == f"/s/{token}"

    # 2) Open /s/{token} with a fresh ANONYMOUS client (NO cookies / NO login!)
    async with AsyncClient(
        transport=ASGITransport(app=app_env["app"]),
        base_url="http://testserver",
    ) as anon_client:
        pub = await anon_client.get(f"/s/{token}")
        assert pub.status_code == 200
        html_text = pub.text
        assert 'property="og:image"' in html_text
        assert frame_key in html_text
        assert video_key in html_text
        assert "/register" in html_text

        meta = await anon_client.get(f"/v1/share/{token}")
        assert meta.status_code == 200
        assert frame_key in meta.json()["thumb_url"]

        # 3) Expire the link -> MUST return 404
        async with app_env["session_factory"]() as db:
            link = (
                await db.execute(select(ShareLink).where(ShareLink.token == token))
            ).scalar_one()
            link.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            await db.commit()

        pub_exp = await anon_client.get(f"/s/{token}")
        assert pub_exp.status_code == 404

        meta_exp = await anon_client.get(f"/v1/share/{token}")
        assert meta_exp.status_code == 404
