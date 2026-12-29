from __future__ import annotations

from dataclasses import dataclass
import re

PROMPT_SUFFIX = "câmera fixa, movimento natural, luz suave, foco nítido no corpo"
NEGATIVE_PROMPT = (
    "clothing, fabric, text, watermark, extra fingers, extra limbs, "
    "duplicated body, deformed hands, blurry, low quality, logo"
)
MANUAL_PROMPT_MAX_CHARS = 600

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
) -> CompiledPrompt:
    """Compile template or manual prompt with `{body_desc}` interpolation + fixed suffix."""
    desc = (body_desc or "").strip()

    if mode == "manual":
        raw_base = (user_prompt or "").strip()[:MANUAL_PROMPT_MAX_CHARS]
    else:
        raw_base = (prompt_base or "").strip()

    interpolated = raw_base.replace("{body_desc}", desc)
    cleaned_base = _normalize_whitespace(interpolated).rstrip(", ")

    if cleaned_base:
        final_prompt = f"{cleaned_base}, {PROMPT_SUFFIX}"
    else:
        final_prompt = PROMPT_SUFFIX

    final_negative = (negative_prompt or "").strip() or NEGATIVE_PROMPT
    return CompiledPrompt(
        prompt=final_prompt,
        negative_prompt=final_negative,
    )
