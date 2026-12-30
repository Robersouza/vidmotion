from __future__ import annotations

import subprocess
from typing import Any

from httpx import AsyncClient
import pytest

from app.config import Settings
from app.image_validation import ImageValidationError
from app.video_probe import (
    FFPROBE_TIMEOUT_S,
    MAX_VIDEO_BYTES,
    _run_ffprobe_sync,
)
from tests.conftest import register_and_get_csrf

WEBM_45S = b"\x1a\x45\xdf\xa3" + b"WEBM_45S_PAYLOAD" + b"\x00" * 64
WEBM_10S = b"\x1a\x45\xdf\xa3" + b"WEBM_10S_PAYLOAD" + b"\x00" * 64
WEBM_AUDIO_ONLY = b"\x1a\x45\xdf\xa3" + b"WEBM_AUDIO_ONLY!" + b"\x00" * 64
WEBM_4K = b"\x1a\x45\xdf\xa3" + b"WEBM_4K_PAYLOAD!" + b"\x00" * 64


def test_video_upload_limit_defaults_50mb_30s_10s() -> None:
    s = Settings(app_env="test", secret_key="a" * 32)
    assert s.upload_video_max_bytes == 50 * 1024 * 1024
    assert MAX_VIDEO_BYTES == 50 * 1024 * 1024
    assert s.upload_video_max_duration_s == 30.0
    assert s.upload_video_probe_timeout_s == 10.0
    assert FFPROBE_TIMEOUT_S == 10.0


def test_ffprobe_timeout_raises_pt_br_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.video_probe.shutil.which", lambda _: "/usr/bin/ffprobe")

    def fake_run(*args: Any, **kwargs: Any) -> Any:
        assert kwargs.get("timeout") == 10.0
        raise subprocess.TimeoutExpired(cmd="ffprobe", timeout=10.0)

    monkeypatch.setattr("app.video_probe.subprocess.run", fake_run)
    with pytest.raises(ImageValidationError, match="Tempo limite excedido"):
        _run_ffprobe_sync(WEBM_10S, ext="webm", timeout_s=10.0)


async def test_acceptance_fase_d_ffprobe_video_limits(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase D:
    - webm de 45s -> 422 (pt-BR)
    - webm de 10s -> 201
    - arquivo apenas de áudio -> 422 (pt-BR)
    - vídeo 4K (>1080p) -> 422 (pt-BR)
    - arquivo > limite de bytes -> 422
    """
    _, csrf = await register_and_get_csrf(client, email="videolimits@example.com")
    headers = {"X-CSRF-Token": csrf}

    def fake_prober(raw: bytes, ext: str, timeout_s: float) -> dict[str, Any]:
        assert timeout_s == 10.0
        if raw == WEBM_45S:
            return {
                "streams": [
                    {"codec_type": "video", "codec_name": "vp9", "width": 1280, "height": 720, "duration": "45.0"}
                ],
                "format": {"duration": "45.0"},
            }
        if raw == WEBM_10S:
            return {
                "streams": [
                    {"codec_type": "video", "codec_name": "vp9", "width": 1920, "height": 1080, "duration": "10.0"},
                    {"codec_type": "audio", "codec_name": "opus"},
                ],
                "format": {"duration": "10.0"},
            }
        if raw == WEBM_AUDIO_ONLY:
            return {
                "streams": [
                    {"codec_type": "audio", "codec_name": "opus", "duration": "10.0"}
                ],
                "format": {"duration": "10.0"},
            }
        if raw == WEBM_4K:
            return {
                "streams": [
                    {"codec_type": "video", "codec_name": "vp9", "width": 3840, "height": 2160, "duration": "8.0"}
                ],
                "format": {"duration": "8.0"},
            }
        raise AssertionError("Unexpected payload in fake_prober")

    app_env["app"].state.video_prober = fake_prober
    try:
        # 1) webm 45s -> 422
        r45 = await client.post(
            "/v1/uploads/video",
            headers=headers,
            files={"file": ("long.webm", WEBM_45S, "video/webm")},
        )
        assert r45.status_code == 422, r45.text
        assert "30 segundos" in r45.json()["detail"]

        # 2) webm 10s (1080p) -> 201
        r10 = await client.post(
            "/v1/uploads/video",
            headers=headers,
            files={"file": ("ok.webm", WEBM_10S, "video/webm")},
        )
        assert r10.status_code == 201, r10.text
        assert r10.json()["key"].endswith(".webm")

        # 3) audio-only webm -> 422
        r_aud = await client.post(
            "/v1/uploads/video",
            headers=headers,
            files={"file": ("audio.webm", WEBM_AUDIO_ONLY, "audio/webm")},
        )
        assert r_aud.status_code == 422, r_aud.text
        assert "trilha de vídeo" in r_aud.json()["detail"]

        # 4) 4K video (> 1080p) -> 422
        r_4k = await client.post(
            "/v1/uploads/video",
            headers=headers,
            files={"file": ("uhd.webm", WEBM_4K, "video/webm")},
        )
        assert r_4k.status_code == 422, r_4k.text
        assert "1080p" in r_4k.json()["detail"]

        # 5) Exceeds max bytes -> 422
        app_env["settings"].upload_video_max_bytes = 1024
        r_big = await client.post(
            "/v1/uploads/video",
            headers=headers,
            files={"file": ("big.webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 2048, "video/webm")},
        )
        assert r_big.status_code == 422, r_big.text
    finally:
        app_env["app"].state.video_prober = None
