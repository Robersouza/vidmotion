from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import json
import os
import shutil
import subprocess
import tempfile
from typing import Any

from app.image_validation import ImageValidationError

MAX_VIDEO_DURATION_S = 30.0
MAX_VIDEO_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_VIDEO_LONG_SIDE = 1920
MAX_VIDEO_SHORT_SIDE = 1080
FFPROBE_TIMEOUT_S = 10.0


@dataclass(slots=True, frozen=True)
class VideoProbeResult:
    duration_s: float
    width: int
    height: int
    codec_name: str
    has_audio: bool


def _run_ffprobe_sync(raw_bytes: bytes, *, ext: str, timeout_s: float = FFPROBE_TIMEOUT_S) -> dict[str, Any]:
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        raise FileNotFoundError("ffprobe binary not found")

    with tempfile.TemporaryDirectory(prefix="vidmotion_probe_") as tmpdir:
        path = os.path.join(tmpdir, f"upload.{ext}")
        with open(path, "wb") as f:
            f.write(raw_bytes)
        try:
            proc = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    path,
                ],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ImageValidationError(
                f"Tempo limite excedido ({int(timeout_s)}s) ao analisar o vídeo."
            ) from exc

        if proc.returncode != 0 or not proc.stdout.strip():
            raise ImageValidationError(
                "Não foi possível ler o arquivo de vídeo. Verifique se o arquivo não está corrompido."
            )
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise ImageValidationError(
                "Metadados de vídeo inválidos ou corrompidos."
            ) from exc
        if not isinstance(parsed, dict):
            raise ImageValidationError("Metadados de vídeo inválidos.")
        return parsed


def validate_ffprobe_payload(
    probe_data: dict[str, Any],
    *,
    max_duration_s: float = MAX_VIDEO_DURATION_S,
    max_long_side: int = MAX_VIDEO_LONG_SIDE,
    max_short_side: int = MAX_VIDEO_SHORT_SIDE,
) -> VideoProbeResult:
    """Validate parsed ffprobe JSON output and raise ImageValidationError (pt-BR) on violation."""
    streams = probe_data.get("streams")
    if not isinstance(streams, list):
        streams = []
    fmt = probe_data.get("format")
    if not isinstance(fmt, dict):
        fmt = {}

    video_streams = [
        s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"
    ]
    if not video_streams:
        raise ImageValidationError(
            "O arquivo enviado não possui trilha de vídeo (arquivos apenas de áudio não são aceitos)."
        )

    v_stream = video_streams[0]
    has_audio = any(
        isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams
    )

    width = int(v_stream.get("width") or 0)
    height = int(v_stream.get("height") or 0)
    if width <= 0 or height <= 0:
        raise ImageValidationError("Não foi possível identificar a resolução do vídeo.")

    long_side = max(width, height)
    short_side = min(width, height)
    if long_side > max_long_side or short_side > max_short_side:
        raise ImageValidationError(
            f"Resolução do vídeo ({width}×{height}) excede o limite máximo de 1080p."
        )

    raw_dur = v_stream.get("duration") or fmt.get("duration")
    try:
        duration_s = float(raw_dur) if raw_dur is not None else 0.0
    except (TypeError, ValueError):
        duration_s = 0.0

    if duration_s <= 0.0:
        raise ImageValidationError("Não foi possível identificar a duração do vídeo.")

    if duration_s > max_duration_s:
        raise ImageValidationError(
            f"Duração do vídeo ({duration_s:.1f}s) excede o limite máximo de {int(max_duration_s)} segundos."
        )

    return VideoProbeResult(
        duration_s=duration_s,
        width=width,
        height=height,
        codec_name=str(v_stream.get("codec_name") or ""),
        has_audio=has_audio,
    )


async def probe_and_validate_video(
    raw_bytes: bytes,
    *,
    ext: str,
    max_bytes: int = MAX_VIDEO_BYTES,
    max_duration_s: float = MAX_VIDEO_DURATION_S,
    timeout_s: float = FFPROBE_TIMEOUT_S,
    runner: Callable[[bytes, str, float], dict[str, Any]] | None = None,
) -> VideoProbeResult:
    """Enforce size (<=50MB), video track, duration (<=30s), and resolution (<=1080p) via ffprobe."""
    if len(raw_bytes) > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise ImageValidationError(
            f"O vídeo excede o tamanho máximo permitido de {limit_mb} MB."
        )

    if runner is not None:
        probe_data = await asyncio.to_thread(runner, raw_bytes, ext, timeout_s)
    else:
        probe_data = await asyncio.to_thread(
            _run_ffprobe_sync,
            raw_bytes,
            ext=ext,
            timeout_s=timeout_s,
        )

    return validate_ffprobe_payload(probe_data, max_duration_s=max_duration_s)
