from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import os
import shutil
import subprocess
import tempfile

logger = logging.getLogger(__name__)

TARGET_FPS = 32
MAX_ALLOWED_FPS = 32


def validate_target_fps(target_fps: int) -> int:
    fps = int(target_fps)
    if fps <= 0 or fps > MAX_ALLOWED_FPS:
        raise ValueError(
            f"target_fps={fps} fora do limite permitido (1..{MAX_ALLOWED_FPS}; nunca 60fps)."
        )
    return fps


def build_interpolate_command(
    *,
    ffmpeg_bin: str,
    input_path: str,
    output_path: str,
    target_fps: int = TARGET_FPS,
) -> list[str]:
    """Build motion-compensated 32fps interpolation command preserving duration and audio."""
    fps = validate_target_fps(target_fps)
    return [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        "1",
        "-i",
        input_path,
        "-vf",
        f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1",
        "-r",
        str(fps),
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "19",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        output_path,
    ]


def _interpolate_sync(
    video_bytes: bytes,
    *,
    target_fps: int = TARGET_FPS,
    runner: Callable[[list[str]], bytes] | None = None,
) -> bytes:
    fps = validate_target_fps(target_fps)
    ffmpeg_bin = shutil.which("ffmpeg") or ("ffmpeg" if runner is not None else None)
    if not ffmpeg_bin:
        raise FileNotFoundError("ffmpeg not found")

    with tempfile.TemporaryDirectory(prefix="vidmotion_rife32_") as tmpdir:
        in_path = os.path.join(tmpdir, "in.mp4")
        out_path = os.path.join(tmpdir, "out_32fps.mp4")
        with open(in_path, "wb") as fi:
            fi.write(video_bytes)

        cmd = build_interpolate_command(
            ffmpeg_bin=ffmpeg_bin,
            input_path=in_path,
            output_path=out_path,
            target_fps=fps,
        )
        if runner is not None:
            return runner(cmd)

        proc = subprocess.run(cmd, capture_output=True, timeout=180, check=False)
        if proc.returncode != 0 or not os.path.exists(out_path):
            raise RuntimeError(f"32fps interpolation failed (rc={proc.returncode})")
        with open(out_path, "rb") as fo:
            return fo.read()


async def interpolate_video_32fps(
    video_bytes: bytes,
    *,
    target_fps: int = TARGET_FPS,
    runner: Callable[[list[str]], bytes] | None = None,
) -> tuple[bytes, bool]:
    """Interpolate ONLY final output video to 32fps (never 60), preserving duration."""
    fps = validate_target_fps(target_fps)
    try:
        out_bytes = await asyncio.to_thread(
            _interpolate_sync,
            video_bytes,
            target_fps=fps,
            runner=runner,
        )
        if out_bytes:
            return (out_bytes, True)
    except Exception as exc:
        logger.warning(
            "32fps interpolation failed; keeping original fps",
            extra={"target_fps": fps, "error": str(exc)},
        )
    return (video_bytes, False)
