from __future__ import annotations

from typing import Any
import uuid

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import Job, Template, User
from app.pipeline import advance
from app.providers.video import VideoGenerationResult
from app.video_interpolate import (
    TARGET_FPS,
    build_interpolate_command,
    validate_target_fps,
)
from tests.conftest import make_jpeg_bytes, register_and_get_csrf
from tests.test_m2a import FakeDeepStrip


def test_interpolate_flag_and_32fps_cap_never_60() -> None:
    s_default = Settings(app_env="test", secret_key="a" * 32)
    assert s_default.interpolate is False

    s_on = Settings(app_env="test", secret_key="a" * 32, interpolate=True)
    assert s_on.interpolate is True

    assert TARGET_FPS == 32
    assert validate_target_fps(32) == 32
    with pytest.raises(ValueError, match="nunca 60fps"):
        validate_target_fps(60)

    cmd = build_interpolate_command(
        ffmpeg_bin="ffmpeg",
        input_path="/tmp/in.mp4",
        output_path="/tmp/out.mp4",
        target_fps=32,
    )
    assert "-r" in cmd and cmd[cmd.index("-r") + 1] == "32"
    vf_val = cmd[cmd.index("-vf") + 1]
    assert "minterpolate=fps=32" in vf_val
    assert "60" not in vf_val


async def test_acceptance_fase_k_interpolate_flag_produces_32fps_final_mp4(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase K:
    - Com INTERPOLATE=1, interpola somente a saída final para 32fps (nunca 60),
      preservando duração e gravando `interpolated_fps=32` em `steps['animated']`.
    """
    user_data, csrf = await register_and_get_csrf(client, email="rife32@example.com")
    headers = {"X-CSRF-Token": csrf}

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
    job_id = uuid.UUID(c.json()["job_id"])

    class FakeVid:
        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            return VideoGenerationResult(
                provider_id="vid-16fps",
                video_url="runpod://inline",
                video_bytes=b"\x00\x00\x00\x18ftypmp42_16fps",
            )

    seen_cmds: list[list[str]] = []

    def fake_interp_runner(cmd: list[str]) -> bytes:
        seen_cmds.append(cmd)
        return b"\x00\x00\x00\x18ftypmp42_32fps"

    out = await advance(
        job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=FakeDeepStrip(),
        video_provider=FakeVid(),
        interpolate=True,
        interpolate_runner=fake_interp_runner,
    )
    assert out["status"] == "ready"
    assert len(seen_cmds) == 1
    assert "32" in seen_cmds[0]

    stored = await app_env["storage"].get_object(key=out["result_video_key"])
    assert stored.endswith(b"_32fps")

    async with app_env["session_factory"]() as db:
        j = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        assert j.steps["animated"]["interpolated_fps"] == 32
