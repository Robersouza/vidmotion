from __future__ import annotations

import re
from typing import Any

from app.ml.compiler import SeedError, validate_blocks

_HEADER_RE = re.compile(r"^\s*###\s*slug\s*:\s*(.*?)\s*$", re.IGNORECASE)
_KV_RE = re.compile(
    r"^\s*(name|category|tags|duration|credit|bloco1|bloco2|bloco3|bloco4|bloco5|negativo|negativo_extra)\s*:\s*(.*)$",
    re.IGNORECASE,
)

_KEY_MAP = {
    "name": "name_pt",
    "category": "category",
    "tags": "tags",
    "duration": "duration_s",
    "credit": "credit_cost",
    "bloco1": "block_1",
    "bloco2": "block_2",
    "bloco3": "block_3",
    "bloco4": "block_4",
    "bloco5": "block_5",
    "negativo": "negative",
    "negativo_extra": "negative_extra",
}


def parse_bulk_templates(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministically parse `### slug: <slug>` template blocks.

    Returns (parsed_items, errors). If `errors` is non-empty, caller must abort
    the whole batch without persisting anything.
    """
    raw_sections: list[tuple[str, list[str]]] = []
    current_slug: str | None = None
    current_lines: list[str] = []

    for line in (text or "").splitlines():
        m_hdr = _HEADER_RE.match(line)
        if m_hdr:
            if current_slug is not None:
                raw_sections.append((current_slug, current_lines))
            current_slug = m_hdr.group(1).strip()
            current_lines = []
        elif current_slug is not None:
            current_lines.append(line)

    if current_slug is not None:
        raw_sections.append((current_slug, current_lines))

    if not raw_sections:
        return [], [
            {
                "index": 0,
                "slug": "",
                "field": "text",
                "message": "Nenhum bloco '### slug: <slug>' encontrado.",
            }
        ]

    items: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()

    for idx, (slug, lines) in enumerate(raw_sections, start=1):
        raw_fields: dict[str, str] = {}
        active_key: str | None = None

        for line in lines:
            m_kv = _KV_RE.match(line)
            if m_kv:
                k = m_kv.group(1).lower()
                v = m_kv.group(2).strip()
                raw_fields[k] = v
                active_key = k
            elif active_key is not None and line.strip():
                # Multi-line continuation for the active key
                prev = raw_fields.get(active_key, "")
                raw_fields[active_key] = f"{prev}\n{line.strip()}" if prev else line.strip()

        item_errors: list[dict[str, Any]] = []

        # Parse duration_s
        duration_s: Any = 5
        if "duration" in raw_fields and raw_fields["duration"] != "":
            try:
                duration_s = int(raw_fields["duration"])
            except ValueError:
                item_errors.append(
                    {
                        "index": idx,
                        "slug": slug,
                        "field": "duration_s",
                        "message": "duration deve ser um número inteiro entre 3 e 10.",
                    }
                )
                duration_s = -1

        # Parse credit_cost
        credit_cost: Any = 10
        if "credit" in raw_fields and raw_fields["credit"] != "":
            try:
                credit_cost = int(raw_fields["credit"])
            except ValueError:
                item_errors.append(
                    {
                        "index": idx,
                        "slug": slug,
                        "field": "credit_cost",
                        "message": "credit deve ser um número inteiro >= 1.",
                    }
                )
                credit_cost = 0

        # Parse tags
        tags_raw = raw_fields.get("tags", "")
        tags = [t.strip() for t in tags_raw.split(",") if t.strip()]

        payload: dict[str, Any] = {
            "slug": slug,
            "name_pt": raw_fields.get("name", "").strip(),
            "category": raw_fields.get("category", "").strip() or "geral",
            "tags": tags,
            "block_1": raw_fields.get("bloco1", "").strip(),
            "block_2": raw_fields.get("bloco2", "").strip(),
            "block_3": raw_fields.get("bloco3", "").strip(),
            "block_4": raw_fields.get("bloco4", "").strip(),
            "block_5": raw_fields.get("bloco5", "").strip(),
            "negative": raw_fields.get("negativo", "").strip(),
            "negative_extra": raw_fields.get("negativo_extra", "").strip(),
            "duration_s": duration_s,
            "credit_cost": credit_cost,
        }

        if not payload["name_pt"]:
            item_errors.append(
                {
                    "index": idx,
                    "slug": slug,
                    "field": "name_pt",
                    "message": "name é obrigatório e não pode ser vazio.",
                }
            )

        if not item_errors:
            try:
                validate_blocks(payload)
            except SeedError as exc:
                item_errors.append(
                    {
                        "index": idx,
                        "slug": slug,
                        "field": exc.field,
                        "message": exc.message,
                    }
                )

        if slug and slug in seen_slugs:
            item_errors.append(
                {
                    "index": idx,
                    "slug": slug,
                    "field": "slug",
                    "message": f"slug '{slug}' duplicado no lote.",
                }
            )
        elif slug:
            seen_slugs.add(slug)

        if item_errors:
            errors.extend(item_errors)
        else:
            items.append(payload)

    return items, errors
