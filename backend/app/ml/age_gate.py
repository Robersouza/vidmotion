from __future__ import annotations

import asyncio
from collections.abc import Callable
import hashlib
import io
import logging
import os
from typing import Any, NamedTuple

from PIL import Image

from app.providers.deepstrip import PermanentError

logger = logging.getLogger(__name__)

MIN_AGE_YEARS = 22.0
MIN_FACE_PX = 160
MIN_DET_SCORE = 0.5
DEFAULT_AGE_GATE_TIMEOUT_S = float(os.environ.get("AGE_GATE_TIMEOUT_SECONDS", "30.0"))
DEFAULT_AGE_GATE_CONCURRENCY = max(1, int(os.environ.get("AGE_GATE_MAX_CONCURRENCY", "2")))


class AgeEstimate(NamedTuple):
    age: float
    face_px: int
    score: float


class AgeGateRejectionError(PermanentError):
    """PermanentError subclass carrying the estimated_age (if detected) for audit persistence."""

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        estimated_age: float | None = None,
    ) -> None:
        super().__init__(code, message)
        self.estimated_age = estimated_age


_ANALYZER: Any = None
_SEMAPHORE: asyncio.Semaphore | None = None
_CUSTOM_DETECTOR: Callable[[bytes], list[AgeEstimate]] | None = None


def _get_semaphore() -> asyncio.Semaphore:
    global _SEMAPHORE
    if _SEMAPHORE is None:
        _SEMAPHORE = asyncio.Semaphore(DEFAULT_AGE_GATE_CONCURRENCY)
    return _SEMAPHORE


def set_detector_for_tests(
    detector: Callable[[bytes], list[AgeEstimate]] | None,
) -> None:
    """Inject a deterministic detector backend in tests (None restores InsightFace buffalo_l)."""
    global _CUSTOM_DETECTOR
    _CUSTOM_DETECTOR = detector


def compute_image_sha256(image_bytes: bytes) -> str:
    return hashlib.sha256(image_bytes).hexdigest()


def _load_buffalo_l_genderage() -> Any:
    global _ANALYZER
    if _ANALYZER is not None:
        return _ANALYZER

    import onnxruntime as ort
    from insightface.app import FaceAnalysis

    avail = ort.get_available_providers()
    providers = (
        ["CUDAExecutionProvider", "CPUExecutionProvider"]
        if "CUDAExecutionProvider" in avail
        else ["CPUExecutionProvider"]
    )
    cache_root = os.environ.get("INSIGHTFACE_HOME", os.path.expanduser("~/.insightface"))
    app = FaceAnalysis(
        name="buffalo_l",
        root=cache_root,
        allowed_modules=["detection", "genderage"],
        providers=providers,
    )
    ctx_id = 0 if "CUDAExecutionProvider" in avail else -1
    app.prepare(ctx_id=ctx_id, det_size=(640, 640))
    _ANALYZER = app
    return app


def _detect_faces_sync(image_bytes: bytes) -> list[AgeEstimate]:
    if _CUSTOM_DETECTOR is not None:
        return list(_CUSTOM_DETECTOR(image_bytes))

    import numpy as np

    try:
        pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception as exc:
        raise AgeGateRejectionError("bad_image", "Unreadable image bytes") from exc

    rgb = np.array(pil_img)
    bgr = rgb[:, :, ::-1].copy()

    analyzer = _load_buffalo_l_genderage()
    faces = analyzer.get(bgr)
    estimates: list[AgeEstimate] = []
    for face in faces:
        bbox = face.bbox
        bw = float(bbox[2] - bbox[0])
        bh = float(bbox[3] - bbox[1])
        face_px = int(round(min(bw, bh)))
        score = float(getattr(face, "det_score", 0.0))
        age = float(getattr(face, "age", 0.0))
        estimates.append(AgeEstimate(age=age, face_px=face_px, score=score))
    return estimates


def validate_age_estimates(estimates: list[AgeEstimate]) -> AgeEstimate:
    """Apply Fase A hard thresholds across all detected faces.

    - No faces -> PermanentError("bad_image")
    - Any face with age < 22 -> PermanentError("underage") (strictest check first)
    - Best/primary face with score < 0.5 -> PermanentError("bad_image")
    - Best/primary face with face_px < 160 -> PermanentError("bad_image")
    """
    if not estimates:
        raise AgeGateRejectionError("bad_image", "No face detected in source image")

    # Pick primary (largest) face for reporting, but block if ANY detected face is underage.
    primary = max(estimates, key=lambda e: e.face_px)

    if primary.score < MIN_DET_SCORE:
        raise AgeGateRejectionError(
            "bad_image",
            f"Face detection score below threshold ({primary.score:.2f} < {MIN_DET_SCORE})",
            estimated_age=primary.age,
        )

    if primary.face_px < MIN_FACE_PX:
        raise AgeGateRejectionError(
            "bad_image",
            f"Face size below threshold ({primary.face_px}px < {MIN_FACE_PX}px)",
            estimated_age=primary.age,
        )

    youngest = min(estimates, key=lambda e: e.age)
    if youngest.age < MIN_AGE_YEARS:
        raise AgeGateRejectionError(
            "underage",
            f"Estimated age below threshold ({youngest.age:.1f} < {MIN_AGE_YEARS})",
            estimated_age=youngest.age,
        )

    return primary


async def estimate_age(
    image_bytes: bytes,
    *,
    timeout_seconds: float = DEFAULT_AGE_GATE_TIMEOUT_S,
) -> AgeEstimate:
    """Run local InsightFace buffalo_l genderage gate with concurrency limit and timeout.

    Never logs image bytes or base64.
    """
    if not image_bytes:
        raise AgeGateRejectionError("bad_image", "Empty image payload")

    sem = _get_semaphore()
    async with sem:
        estimates = await asyncio.wait_for(
            asyncio.to_thread(_detect_faces_sync, image_bytes),
            timeout=timeout_seconds,
        )

    return validate_age_estimates(estimates)
