from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import io
import math
from typing import NamedTuple

from PIL import Image, ImageFilter

MAX_FRAME_FACE_DISTANCE = 0.40
MIN_LAPLACIAN_VAR = 120.0
MIN_FRAME_SIDE_PX = 768
MIN_CLIP_MARGIN = 0.08
MAX_FRAME_REGENERATIONS = 2


class ChecklistResult(NamedTuple):
    passed: bool
    face_distance: float
    laplacian_var: float
    min_side_px: int
    clip_margin: float
    reasons: list[str]


def cosine_distance(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine distance (1 - cosine_similarity) in [0.0, 2.0]."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 1.0
    dot = sum(float(a) * float(b) for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(float(a) * float(a) for a in vec_a))
    norm_b = math.sqrt(sum(float(b) * float(b) for b in vec_b))
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return 1.0
    sim = max(-1.0, min(1.0, dot / (norm_a * norm_b)))
    return float(1.0 - sim)


def compute_laplacian_variance(image_bytes: bytes) -> tuple[float, int]:
    """Compute sharpness (Laplacian variance) and shorter side in pixels."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        width, height = img.size
        min_side = min(width, height)
        gray = img.convert("L")
        # 3x3 discrete Laplacian kernel
        lap = gray.filter(
            ImageFilter.Kernel(
                size=(3, 3),
                kernel=(0, 1, 0, 1, -4, 1, 0, 1, 0),
                scale=1,
                offset=128,
            )
        )
        pixels = list(lap.getdata())
        if not pixels:
            return (0.0, min_side)
        n = len(pixels)
        mean = sum(pixels) / n
        var = sum((p - mean) ** 2 for p in pixels) / n
        return (float(var), int(min_side))


def evaluate_checklist_metrics(
    *,
    face_distance: float,
    laplacian_var: float,
    min_side_px: int,
    clip_margin: float,
) -> ChecklistResult:
    reasons: list[str] = []
    if not (face_distance < MAX_FRAME_FACE_DISTANCE):
        reasons.append(f"face_distance={face_distance:.3f} >= {MAX_FRAME_FACE_DISTANCE}")
    if not (laplacian_var > MIN_LAPLACIAN_VAR):
        reasons.append(f"laplacian_var={laplacian_var:.1f} <= {MIN_LAPLACIAN_VAR}")
    if not (min_side_px >= MIN_FRAME_SIDE_PX):
        reasons.append(f"min_side_px={min_side_px} < {MIN_FRAME_SIDE_PX}")
    if not (clip_margin > MIN_CLIP_MARGIN):
        reasons.append(f"clip_margin={clip_margin:.3f} <= {MIN_CLIP_MARGIN}")
    return ChecklistResult(
        passed=len(reasons) == 0,
        face_distance=float(face_distance),
        laplacian_var=float(laplacian_var),
        min_side_px=int(min_side_px),
        clip_margin=float(clip_margin),
        reasons=reasons,
    )


async def frame_checklist(
    frame_bytes: bytes,
    ref_embedding: Sequence[float],
    *,
    embedder: Callable[[bytes], Sequence[float]] | None = None,
    clip_scorer: Callable[[bytes], float] | None = None,
) -> ChecklistResult:
    """Validate a generated base frame against all 4 Fase H criteria:
    - cosine face distance < 0.40
    - Laplacian sharpness variance > 120
    - min side >= 768px
    - CLIP margin > 0.08
    """
    lap_var, min_side = await asyncio.to_thread(compute_laplacian_variance, frame_bytes)

    if embedder is not None:
        frame_emb = await asyncio.to_thread(embedder, frame_bytes)
        face_dist = cosine_distance(frame_emb, ref_embedding)
    else:
        face_dist = 1.0

    if clip_scorer is not None:
        clip_margin = float(await asyncio.to_thread(clip_scorer, frame_bytes))
    else:
        clip_margin = 0.0

    return evaluate_checklist_metrics(
        face_distance=face_dist,
        laplacian_var=lap_var,
        min_side_px=min_side,
        clip_margin=clip_margin,
    )
