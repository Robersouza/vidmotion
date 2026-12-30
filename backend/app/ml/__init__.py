from __future__ import annotations

from app.ml.age_gate import (
    MIN_AGE_YEARS,
    MIN_DET_SCORE,
    MIN_FACE_PX,
    AgeEstimate,
    estimate_age,
)
from app.ml.frame_checklist import (
    MAX_FRAME_FACE_DISTANCE,
    MIN_CLIP_MARGIN,
    MIN_FRAME_SIDE_PX,
    MIN_LAPLACIAN_VAR,
    ChecklistResult,
    cosine_distance,
    frame_checklist,
)
from app.ml.qc import (
    MAX_VIDEO_FACE_DISTANCE,
    QC_SAMPLE_FRAMES,
    VideoQCResult,
    evaluate_video_qc,
)

__all__ = [
    "AgeEstimate",
    "ChecklistResult",
    "MAX_FRAME_FACE_DISTANCE",
    "MAX_VIDEO_FACE_DISTANCE",
    "MIN_AGE_YEARS",
    "MIN_CLIP_MARGIN",
    "MIN_DET_SCORE",
    "MIN_FACE_PX",
    "MIN_FRAME_SIDE_PX",
    "MIN_LAPLACIAN_VAR",
    "QC_SAMPLE_FRAMES",
    "VideoQCResult",
    "cosine_distance",
    "estimate_age",
    "evaluate_video_qc",
    "frame_checklist",
]
