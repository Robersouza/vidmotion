from __future__ import annotations

import re
from typing import Any

POSITIVE_MAX_CHARS = 2500
NEGATIVE_MAX_CHARS = 1000
SLUG_RE = re.compile(r"^[a-z0-9-]+$")
_MULTI_SPACE_RE = re.compile(r"\s+")
_LEADING_GENDER_RE = re.compile(r"^(mulher|homem|woman|man)\b", re.IGNORECASE)
_PRECEDING_MULHER_PLACEHOLDER_RE = re.compile(
    r"\b(?:mulher|woman)\s+\{body_desc\}",
    re.IGNORECASE,
)
BLOCK_FIELDS: tuple[str, ...] = ("block_1", "block_2", "block_3", "block_4", "block_5")


def interpolate_body_desc(raw: str, body_desc: str) -> str:
    """Interpolate `{body_desc}` and remove redundant leading 'mulher'/'woman' when
    `body_desc` already starts with a gender word.
    """
    desc = (body_desc or "").strip()
    if desc and _LEADING_GENDER_RE.match(desc):
        raw = _PRECEDING_MULHER_PLACEHOLDER_RE.sub("{body_desc}", raw)
    return raw.replace("{body_desc}", desc)


class SeedError(ValueError):
    """Validation error for template blocks and metadata, carrying field-level detail."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


def _get_attr_or_key(obj: Any, key: str, default: Any = "") -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _clean_text(text: str) -> str:
    return _MULTI_SPACE_RE.sub(" ", text).strip()


def _join_within_cap(parts: list[str], *, sep: str, max_chars: int) -> str:
    """Join parts in order, dropping whole trailing parts that would exceed max_chars (never mid-block)."""
    kept: list[str] = []
    cur_len = 0
    for part in parts:
        if not part:
            continue
        add_len = len(part) if not kept else len(sep) + len(part)
        if cur_len + add_len > max_chars:
            break
        kept.append(part)
        cur_len += add_len
    return sep.join(kept)


def validate_blocks(t: dict[str, Any]) -> None:
    """Validate 5-block template payload; raises SeedError on the first invalid field."""
    slug = str(t.get("slug") or "").strip()
    if not slug or not SLUG_RE.match(slug):
        raise SeedError("slug", "slug deve conter apenas letras minúsculas, números e hífen (^[a-z0-9-]+$).")

    for field in BLOCK_FIELDS:
        val = t.get(field)
        if not isinstance(val, str) or not val.strip():
            raise SeedError(field, f"{field} é obrigatório e não pode ser vazio.")

    raw_dur = t.get("duration_s", 5)
    if isinstance(raw_dur, bool) or not isinstance(raw_dur, int) or not (3 <= raw_dur <= 10):
        raise SeedError("duration_s", "duration_s deve ser um inteiro entre 3 e 10.")

    raw_cost = t.get("credit_cost", 10)
    if isinstance(raw_cost, bool) or not isinstance(raw_cost, int) or raw_cost < 1:
        raise SeedError("credit_cost", "credit_cost deve ser um inteiro >= 1.")


def compile_prompt(t: Any, body_desc: str = "") -> tuple[str, str]:
    """Compile a 5-block Template (ORM or dict) into (positive, negative).

    - Joins block_1..block_5 with '. ' in order, interpolating `{body_desc}` in any block.
    - Truncates positive at 2500 chars by whole block (never mid-block).
    - Combines negative + negative_extra, truncated at 1000 chars by whole segment (never mid-block).
    """
    desc = (body_desc or "").strip()
    rendered_blocks: list[str] = []
    for field in BLOCK_FIELDS:
        raw = str(_get_attr_or_key(t, field, "") or "")
        interpolated = _clean_text(interpolate_body_desc(raw, desc))
        if interpolated:
            rendered_blocks.append(interpolated)

    positive = _join_within_cap(rendered_blocks, sep=". ", max_chars=POSITIVE_MAX_CHARS)

    neg_base = _clean_text(str(_get_attr_or_key(t, "negative", "") or ""))
    neg_extra = _clean_text(str(_get_attr_or_key(t, "negative_extra", "") or ""))
    neg_parts = [p for p in (neg_base, neg_extra) if p]
    negative = _join_within_cap(neg_parts, sep=", ", max_chars=NEGATIVE_MAX_CHARS)

    return (positive, negative)
