from __future__ import annotations

from collections.abc import Awaitable, Callable
import random
from typing import Any, Literal

FrameFit = Literal["close", "medium", "full_body"]

FRAME_FIT_VALUES: tuple[FrameFit, ...] = ("close", "medium", "full_body")
FRAME_FIT_OPENNESS: dict[str, int] = {
    "close": 0,
    "medium": 1,
    "full_body": 2,
}

GENERATION_ASPECT_RATIO = "3:4"
BASE_FRAME_WIDTH = 768
BASE_FRAME_HEIGHT = 1024

CLOSE_FACE_RATIO_MIN = 0.40
FULL_BODY_FACE_RATIO_MAX = 0.15


class FramingTooCloseError(ValueError):
    """Raised when the source photo is too tight for the template framing after retries."""

    status_code = 422

    def __init__(
        self,
        message: str = (
            "A foto enviada é fechada demais para o enquadramento deste template. "
            "Envie uma foto mais aberta."
        ),
        *,
        source_fit: str = "close",
        template_frame_fit: str = "full_body",
        attempts: int = 2,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.source_fit = source_fit
        self.template_frame_fit = template_frame_fit
        self.attempts = attempts


def compute_source_fit(face_height_px: float, image_height_px: float) -> FrameFit:
    """Classify framing from the ratio of face bbox height to total image height.

    - ratio > 0.40 -> 'close'
    - ratio < 0.15 -> 'full_body'
    - 0.15 <= ratio <= 0.40 -> 'medium'
    """
    if image_height_px <= 0 or face_height_px <= 0:
        return "medium"
    ratio = float(face_height_px) / float(image_height_px)
    if ratio > CLOSE_FACE_RATIO_MIN:
        return "close"
    if ratio < FULL_BODY_FACE_RATIO_MAX:
        return "full_body"
    return "medium"


def compute_source_fit_from_bbox(
    bbox: list[float] | tuple[float, ...],
    image_height_px: int,
) -> FrameFit:
    """Compute `source_fit` from `[x1, y1, x2, y2]` (pixel or normalized 0..1)."""
    if len(bbox) < 4 or image_height_px <= 0:
        return "medium"
    y1, y2 = float(bbox[1]), float(bbox[3])
    span = abs(y2 - y1)
    if span <= 1.0 and max(abs(y1), abs(y2)) <= 1.0:
        face_h = span * float(image_height_px)
    else:
        face_h = span
    return compute_source_fit(face_h, float(image_height_px))


def needs_base_frame(source_fit: str, template_frame_fit: str) -> bool:
    """Return True iff the template requires a MORE OPEN framing than the source photo."""
    src_level = FRAME_FIT_OPENNESS.get((source_fit or "medium").lower(), 1)
    tpl_level = FRAME_FIT_OPENNESS.get((template_frame_fit or "medium").lower(), 1)
    return tpl_level > src_level


def build_body_desc(
    *,
    gender: str | None = None,
    build: str | None = None,
    skin_tone: str | None = None,
    hair: str | None = None,
) -> str:
    """Build structured `body_desc` describing build (porte), skin tone (tom de pele) and hair (cabelo)."""
    raw_gender = (gender or "").strip().lower()
    gender_pt = ""
    if raw_gender in {"female", "woman", "mulher"}:
        gender_pt = "mulher"
    elif raw_gender in {"male", "man", "homem"}:
        gender_pt = "homem"
    elif raw_gender:
        gender_pt = raw_gender

    porte = (build or "").strip() or "porte médio"
    pele = (skin_tone or "").strip() or "tom de pele natural"
    cabelo = (hair or "").strip() or "cabelo natural"

    traits = f"{porte}, {pele}, {cabelo}"
    return f"{gender_pt} {traits}".strip() if gender_pt else traits


def describe_body_from_person(person: dict[str, Any] | None) -> str:
    """Extract porte, tom de pele and cabelo from a detected person dict."""
    if not isinstance(person, dict):
        return build_body_desc()
    return build_body_desc(
        gender=str(person.get("gender") or ""),
        build=str(person.get("build") or person.get("porte") or person.get("body_type") or ""),
        skin_tone=str(person.get("skin_tone") or person.get("tom_de_pele") or ""),
        hair=str(person.get("hair") or person.get("cabelo") or ""),
    )


def build_base_frame_prompt(
    *,
    body_desc: str,
    template_frame_fit: str = "full_body",
) -> str:
    """Construct the 3:4 framing expansion prompt for IP-Adapter base-frame generation."""
    framing = (
        "plano aberto de corpo inteiro, enquadramento vertical 3:4"
        if template_frame_fit == "full_body"
        else "plano médio enquadrado, proporção vertical 3:4"
    )
    desc = (body_desc or "").strip() or build_body_desc()
    return f"{framing}, {desc}, iluminação natural suave, foco nítido, proporção anatômica correta"


async def build_base_frame(
    source_bytes: bytes,
    *,
    body_desc: str,
    template_frame_fit: str = "full_body",
    seed: int | None = None,
    ip_adapter_runner: Callable[..., Awaitable[bytes]] | None = None,
) -> bytes:
    """Generate a 3:4 base frame (768x1024) via IP-Adapter + open-framing prompt."""
    effective_seed = seed if seed is not None else random.randint(1, 2**31 - 1)
    prompt = build_base_frame_prompt(
        body_desc=body_desc,
        template_frame_fit=template_frame_fit,
    )
    if ip_adapter_runner is not None:
        return await ip_adapter_runner(
            source_bytes=source_bytes,
            prompt=prompt,
            width=BASE_FRAME_WIDTH,
            height=BASE_FRAME_HEIGHT,
            aspect_ratio=GENERATION_ASPECT_RATIO,
            seed=effective_seed,
        )
    # Fallback when no external IP-Adapter runner is attached (keeps local/unit paths safe)
    return source_bytes


async def ensure_base_frame_for_fit(
    *,
    source_bytes: bytes,
    source_fit: str,
    template_frame_fit: str,
    body_desc: str,
    base_frame_builder: Callable[..., Awaitable[bytes]],
    checklist_fn: Callable[[bytes, bytes], Awaitable[Any]],
    max_attempts: int = 2,
    force_rebuild: bool = False,
) -> tuple[bytes | None, int]:
    """Run `build_base_frame` + `checklist_fn` when template framing is wider than `source_fit`
    (or when `force_rebuild=True`). Fails with `FramingTooCloseError` (422) after `max_attempts`
    consecutive checklist failures.
    """
    if not force_rebuild and not needs_base_frame(source_fit, template_frame_fit):
        return None, 0

    attempts = 0
    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        candidate = await base_frame_builder(
            source_bytes=source_bytes,
            body_desc=body_desc,
            template_frame_fit=template_frame_fit,
            seed=random.randint(1, 2**31 - 1),
        )
        chk = await checklist_fn(candidate, source_bytes)
        if getattr(chk, "passed", False):
            return candidate, attempts

    raise FramingTooCloseError(
        source_fit=source_fit,
        template_frame_fit=template_frame_fit,
        attempts=attempts,
    )
