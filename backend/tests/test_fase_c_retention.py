from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
import uuid

from httpx import AsyncClient
from sqlalchemy import select

from app.models import Job, UserUpload
from app.retention import purge_expired_media
from tests.conftest import make_jpeg_bytes, register_and_get_csrf


async def test_acceptance_fase_c_cron_purges_expired_and_delete_upload_removes_immediately(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase C:
    - Upload com expires_at no passado e job com retention_at no passado são apagados pelo cron:
      objetos removidos do storage B2, chaves zeradas, status marcado como 'expired'.
    - Job com retention_at no futuro é preservado.
    - DELETE /v1/uploads/{id} apaga src no B2 imediatamente e retorna 204.
    """
    _, csrf = await register_and_get_csrf(client, email="retention@example.com")
    headers = {"X-CSRF-Token": csrf}

    # 1) Upload photo #1 -> will be deleted immediately via DELETE /v1/uploads/{id}
    up1 = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("immediate.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    assert up1.status_code == 201, up1.text
    key1 = up1.json()["key"]
    assert await app_env["storage"].head_object(key=key1) is True

    async with app_env["session_factory"]() as db:
        row1 = (
            await db.execute(select(UserUpload).where(UserUpload.object_key == key1))
        ).scalar_one()
        assert row1.expires_at is not None
        upload1_id = row1.id

    del_resp = await client.delete(f"/v1/uploads/{upload1_id}", headers=headers)
    assert del_resp.status_code == 204
    assert await app_env["storage"].head_object(key=key1) is False

    # 2) Upload photo #2 (will expire via cron) + create job #1 (expired) & job #2 (active)
    up2 = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("old.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    assert up2.status_code == 201
    key2 = up2.json()["key"]

    up3 = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("fresh.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    assert up3.status_code == 201
    key3 = up3.json()["key"]

    job1_resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key2, "mode": "manual", "user_prompt": "test", "consent": True},
    )
    assert job1_resp.status_code == 201
    job1_id = uuid.UUID(job1_resp.json()["job_id"])

    job2_resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key3, "mode": "manual", "user_prompt": "test2", "consent": True},
    )
    assert job2_resp.status_code == 201
    job2_id = uuid.UUID(job2_resp.json()["job_id"])

    # Put synthetic out/ frame + video for job1 and move expires_at / retention_at into the past
    past = datetime.now(timezone.utc) - timedelta(days=1)
    frame_key = f"out/test/{job1_id}/frame.jpg"
    video_key = f"out/test/{job1_id}/video.mp4"
    await app_env["storage"].put_object(key=frame_key, data=b"frame", content_type="image/jpeg")
    await app_env["storage"].put_object(key=video_key, data=b"video", content_type="video/mp4")

    async with app_env["session_factory"]() as db:
        u2 = (
            await db.execute(select(UserUpload).where(UserUpload.object_key == key2))
        ).scalar_one()
        u2.expires_at = past

        j1 = (await db.execute(select(Job).where(Job.id == job1_id))).scalar_one()
        assert j1.retention_at is not None
        j1.result_frame_key = frame_key
        j1.result_video_key = video_key
        j1.status = "ready"
        j1.retention_at = past
        await db.commit()

    # Run daily purge cron
    stats = await purge_expired_media(
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
    )
    assert stats["uploads_purged"] == 1
    assert stats["jobs_purged"] == 1
    assert stats["objects_deleted"] >= 3

    # Expired objects are deleted from B2; fresh object is untouched
    assert await app_env["storage"].head_object(key=key2) is False
    assert await app_env["storage"].head_object(key=frame_key) is False
    assert await app_env["storage"].head_object(key=video_key) is False
    assert await app_env["storage"].head_object(key=key3) is True

    async with app_env["session_factory"]() as db:
        j1_after = (await db.execute(select(Job).where(Job.id == job1_id))).scalar_one()
        j2_after = (await db.execute(select(Job).where(Job.id == job2_id))).scalar_one()
        u2_after = (await db.execute(select(UserUpload).where(UserUpload.id == u2.id))).scalar_one()

        assert j1_after.status == "expired"
        assert j1_after.source_key is None
        assert j1_after.result_frame_key is None
        assert j1_after.result_video_key is None
        assert u2_after.object_key is None
        assert u2_after.expired_at is not None
        assert j2_after.status == "queued"
        assert j2_after.source_key == key3
