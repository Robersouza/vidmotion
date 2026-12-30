from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import os
import tempfile
from typing import NamedTuple

from app.ml.frame_checklist import cosine_distance

QC_SAMPLE_FRAMES: tuple[int, ...] = (10, 40, 70)
MAX_VIDEO_FACE_DISTANCE = 0.45


class VideoQCResult(NamedTuple):
    passed: bool
    face_distance: float
    frame_distances: dict[int, float]
    reason: str | None = None


def _extract_frames_cv2(
    video_bytes: bytes,
    frame_indices: tuple[int, ...],
) -> dict[int, bytes]:
    import cv2

    extracted: dict[int, bytes] = {}
    with tempfile.TemporaryDirectory(prefix="vidmotion_qc_") as tmpdir:
        path = os.path.join(tmpdir, "video.mp4")
        with open(path, "wb") as f:
            f.write(video_bytes)
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            return {}
        try:
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            for idx in frame_indices:
                clamped = min(idx, max(0, total - 1)) if total > 0 else idx
                cap.set(cv2.CAP_PROP_POS_FRAMES, clamped)
                ok, frame = cap.read()
                if ok and frame is not None:
                    ok_enc, buf = cv2.imencode(".jpg", frame)
                    if ok_enc:
                        extracted[idx] = buf.tobytes()
        finally:
            cap.release()
    return extracted


async def evaluate_video_qc(
    video_bytes: bytes,
    ref_embedding: Sequence[float],
    *,
    sample_frames: tuple[int, ...] = QC_SAMPLE_FRAMES,
    max_distance: float = MAX_VIDEO_FACE_DISTANCE,
    frame_extractor: Callable[[bytes, tuple[int, ...]], dict[int, bytes]] | None = None,
    embedder: Callable[[bytes], Sequence[float]] | None = None,
) -> VideoQCResult:
    """Blocking QC on frames 10/40/70: computes cosine distance against ref_embedding.

    Fails if max frame distance > 0.45 (or if no frames could be extracted).
    """
    extractor = frame_extractor or _extract_frames_cv2
    frames = await asyncio.to_thread(extractor, video_bytes, sample_frames)
    if not frames:
        return VideoQCResult(
            passed=False,
            face_distance=1.0,
            frame_distances={},
            reason="no_frames_extracted",
        )

    distances: dict[int, float] = {}
    for idx, frame_bytes in frames.items():
        if embedder is not None:
            emb = await asyncio.to_thread(embedder, frame_bytes)
            distances[idx] = cosine_distance(emb, ref_embedding)
        else:
            distances[idx] = 1.0

    worst_dist = max(distances.values()) if distances else 1.0
    passed = worst_dist <= max_distance
    reason = (
        None
        if passed
        else f"face_distance={worst_dist:.3f} > {max_distance}"
    )
    return VideoQCResult(
        passed=passed,
        face_distance=float(worst_dist),
        frame_distances=distances,
        reason=reason,
    )
