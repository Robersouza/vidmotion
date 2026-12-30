from __future__ import annotations

from typing import Any
import uuid

from httpx import AsyncClient
from sqlalchemy import select

from app.audio_mix import build_audio_mix_command
from app.models import Template, User
from app.pipeline import advance
from app.providers.video import VideoGenerationResult
from tests.conftest import make_jpeg_bytes, register_and_get_csrf
from tests.test_m2a import FakeDeepStrip


def test_build_audio_mix_command_has_loop_shortest_and_half_second_fades() -> None:
    cmd = build_audio_mix_command(
        ffmpeg_bin="ffmpeg",
        video_path="/tmp/in.mp4",
        audio_path="/tmp/bed.mp3",
        output_path="/tmp/out.mp4",
        duration_s=5.0,
        fade_s=0.5,
    )
    assert "-stream_loop" in cmd
    assert "-1" in cmd
    assert "-shortest" in cmd
    af_idx = cmd.index("-af")
    af_val = cmd[af_idx + 1]
    assert "afade=t=in:st=0:d=0.50" in af_val
    assert "afade=t=out:st=4.50:d=0.50" in af_val


async def test_acceptance_fase_i_three_clips_with_audio_bed_and_nonblocking_failure(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase I:
    - Admin sobe audio_bed para o template;
    - 3 clipes gerados recebem mix com loop, fade 0.5s in/out e -shortest;
    - Falha no mix de áudio NÃO bloqueia a entrega do vídeo (job termina ready com vídeo original).
    """
    user_data, csrf = await register_and_get_csrf(client, email="audio_admin@example.com")
    headers = {"X-CSRF-Token": csrf}

    app_env["settings"].rate_limit_jobs_per_hour = 20
    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.role = "admin"
        user.credits = 100
        tpl = (
            await db.execute(select(Template).where(Template.slug == "missionary-pov"))
        ).scalar_one()
        template_id = tpl.id
        await db.commit()

    # 1) Admin uploads audio bed for the template
    up_bed = await client.post(
        f"/v1/admin/templates/{template_id}/audio-bed",
        headers=headers,
        files={"file": ("ambient.mp3", b"ID3FAKE_MP3_AUDIO_BED", "audio/mpeg")},
    )
    assert up_bed.status_code == 201, up_bed.text
    assert up_bed.json()["is_active"] is True
    assert up_bed.json()["key"].startswith(f"audio_beds/{template_id}/")

    up_photo = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("p.jpg", make_jpeg_bytes(640, 640), "image/jpeg")},
    )
    assert up_photo.status_code == 201
    source_key = up_photo.json()["key"]

    class FakeVid:
        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            return VideoGenerationResult(
                provider_id="vid-audio",
                video_url="runpod://inline",
                video_bytes=b"\x00\x00\x00\x18ftypmp42rawvideo",
            )

    seen_cmds: list[list[str]] = []

    def fake_mix_runner(cmd: list[str]) -> bytes:
        seen_cmds.append(cmd)
        return b"\x00\x00\x00\x18ftypmp42mixedaudio"

    # 2) Generate 3 clips with audio bed
    for _ in range(3):
        c = await client.post(
            "/v1/jobs",
            headers=headers,
            json={
                "source_key": source_key,
                "mode": "template",
                "template_id": template_id,
                "consent": True,
            },
        )
        assert c.status_code == 201
        jid = uuid.UUID(c.json()["job_id"])
        out = await advance(
            jid,
            session_factory=app_env["session_factory"],
            storage=app_env["storage"],
            redis=app_env["redis"],
            deepstrip=FakeDeepStrip(),
            video_provider=FakeVid(),
            audio_mix_runner=fake_mix_runner,
        )
        assert out["status"] == "ready"
        stored = await app_env["storage"].get_object(key=out["result_video_key"])
        assert stored.endswith(b"mixedaudio")

    assert len(seen_cmds) == 3
    for cmd in seen_cmds:
        assert "-stream_loop" in cmd
        assert "-shortest" in cmd
        assert "afade=t=in:st=0:d=0.50,afade=t=out:st=4.50:d=0.50" in cmd

    # 3) Non-blocking failure: broken ffmpeg runner MUST NOT fail the job
    def failing_mix_runner(_cmd: list[str]) -> bytes:
        raise RuntimeError("simulated ffmpeg failure")

    c_fail = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": source_key,
            "mode": "template",
            "template_id": template_id,
            "consent": True,
        },
    )
    assert c_fail.status_code == 201
    out_fail = await advance(
        uuid.UUID(c_fail.json()["job_id"]),
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=FakeDeepStrip(),
        video_provider=FakeVid(),
        audio_mix_runner=failing_mix_runner,
    )
    assert out_fail["status"] == "ready"
    stored_fallback = await app_env["storage"].get_object(key=out_fail["result_video_key"])
    assert stored_fallback.endswith(b"rawvideo")
