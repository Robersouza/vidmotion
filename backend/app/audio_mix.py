from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import os
import shutil
import subprocess
import tempfile

logger = logging.getLogger(__name__)

AUDIO_FADE_SECONDS = 0.5


def build_audio_mix_command(
    *,
    ffmpeg_bin: str,
    video_path: str,
    audio_path: str,
    output_path: str,
    duration_s: float = 5.0,
    fade_s: float = AUDIO_FADE_SECONDS,
) -> list[str]:
    """Build ffmpeg command that loops audio bed, applies 0.5s fade in/out, and cuts with -shortest."""
    fade_out_start = max(0.0, round(float(duration_s) - float(fade_s), 3))
    af_filter = (
        f"afade=t=in:st=0:d={fade_s:.2f},"
        f"afade=t=out:st={fade_out_start:.2f}:d={fade_s:.2f}"
    )
    return [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-threads",
        "1",
        "-i",
        video_path,
        "-stream_loop",
        "-1",
        "-i",
        audio_path,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-af",
        af_filter,
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-shortest",
        "-movflags",
        "+faststart",
        output_path,
    ]


def _mix_audio_sync(
    video_bytes: bytes,
    audio_bytes: bytes,
    *,
    duration_s: float,
    fade_s: float,
    runner: Callable[[list[str]], bytes] | None = None,
) -> bytes:
    ffmpeg_bin = shutil.which("ffmpeg") or ("ffmpeg" if runner is not None else None)
    if not ffmpeg_bin:
        raise FileNotFoundError("ffmpeg not found")

    with tempfile.TemporaryDirectory(prefix="vidmotion_amix_") as tmpdir:
        v_path = os.path.join(tmpdir, "in.mp4")
        a_path = os.path.join(tmpdir, "bed.audio")
        out_path = os.path.join(tmpdir, "out.mp4")
        with open(v_path, "wb") as fv:
            fv.write(video_bytes)
        with open(a_path, "wb") as fa:
            fa.write(audio_bytes)

        cmd = build_audio_mix_command(
            ffmpeg_bin=ffmpeg_bin,
            video_path=v_path,
            audio_path=a_path,
            output_path=out_path,
            duration_s=duration_s,
            fade_s=fade_s,
        )
        if runner is not None:
            return runner(cmd)

        proc = subprocess.run(cmd, capture_output=True, timeout=60, check=False)
        if proc.returncode != 0 or not os.path.exists(out_path):
            raise RuntimeError(f"ffmpeg audio mix failed (rc={proc.returncode})")
        with open(out_path, "rb") as fo:
            return fo.read()


async def mix_audio_bed_nonblocking(
    video_bytes: bytes,
    audio_bytes: bytes,
    *,
    duration_s: float = 5.0,
    fade_s: float = AUDIO_FADE_SECONDS,
    runner: Callable[[list[str]], bytes] | None = None,
) -> tuple[bytes, bool]:
    """Mix audio bed into video. On any failure, logs warning and returns original video (never blocks)."""
    try:
        mixed = await asyncio.to_thread(
            _mix_audio_sync,
            video_bytes,
            audio_bytes,
            duration_s=duration_s,
            fade_s=fade_s,
            runner=runner,
        )
        if mixed:
            return (mixed, True)
    except Exception as exc:
        logger.warning(
            "Audio bed mix failed; delivering original video without audio",
            extra={"error": str(exc)},
        )
    return (video_bytes, False)
