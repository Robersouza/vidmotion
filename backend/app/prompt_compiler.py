from __future__ import annotations

from dataclasses import dataclass
import re

from app.ml.compiler import interpolate_body_desc

PROMPT_SUFFIX = "câmera fixa, movimento natural, luz suave, foco nítido no corpo"
NEGATIVE_PROMPT = (
    "clothing, fabric, text, watermark, extra fingers, extra limbs, "
    "duplicated body, deformed hands, blurry, low quality, logo"
)
GENERAL_NEGATIVE_PROMPT = (
    "text, watermark, extra fingers, extra limbs, "
    "duplicated body, deformed hands, blurry, low quality, logo, distorted face"
)
MANUAL_PROMPT_MAX_CHARS = 2500

_MULTI_SPACE_RE = re.compile(r"\s+")
_SPACE_BEFORE_COMMA_RE = re.compile(r"\s+,")


@dataclass(slots=True, frozen=True)
class CompiledPrompt:
    prompt: str
    negative_prompt: str


def _normalize_whitespace(text: str) -> str:
    collapsed = _MULTI_SPACE_RE.sub(" ", text).strip()
    return _SPACE_BEFORE_COMMA_RE.sub(",", collapsed)


def compile_prompt(
    *,
    mode: str,
    prompt_base: str | None = None,
    user_prompt: str | None = None,
    body_desc: str | None = None,
    negative_prompt: str | None = None,
    append_suffix: bool = True,
    general_negative: bool = False,
) -> CompiledPrompt:
    """Compile template or manual prompt with `{body_desc}` interpolation + optional suffix."""
    desc = (body_desc or "").strip()

    if mode == "manual":
        raw_base = (user_prompt or "").strip()[:MANUAL_PROMPT_MAX_CHARS]
    else:
        raw_base = (prompt_base or "").strip()[:MANUAL_PROMPT_MAX_CHARS]

    interpolated = interpolate_body_desc(raw_base, desc)
    cleaned_base = _normalize_whitespace(interpolated).rstrip(", ")

    if cleaned_base:
        final_prompt = f"{cleaned_base}, {PROMPT_SUFFIX}" if append_suffix else cleaned_base
    else:
        final_prompt = PROMPT_SUFFIX

    default_neg = GENERAL_NEGATIVE_PROMPT if general_negative else NEGATIVE_PROMPT
    final_negative = (negative_prompt or "").strip()[:1000] or default_neg
    return CompiledPrompt(
        prompt=final_prompt,
        negative_prompt=final_negative,
    )
