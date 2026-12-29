from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Template

DEFAULT_NEGATIVE_PROMPT = (
    "clothing, fabric, text, watermark, extra fingers, extra limbs, "
    "duplicated body, deformed hands, blurry, low quality, logo"
)

TEMPLATE_SEEDS: tuple[dict[str, Any], ...] = (
    {
        "slug": "missionary-pov",
        "name_pt": "Missionário POV",
        "prompt_base": (
            "POV de cima, mulher {body_desc} deitada de costas, pernas abertas, "
            "genitália visível, penetração lenta e contínua, respiração ofegante"
        ),
        "negative_prompt": DEFAULT_NEGATIVE_PROMPT,
        "reference_video_url": None,
        "duration_s": 5,
        "credit_cost": 10,
        "audio_bed_url": None,
        "tags": ["pov", "missionary", "classic"],
        "badge": "hot",
        "is_active": True,
    },
    {
        "slug": "doggy-pov",
        "name_pt": "De quatro POV",
        "prompt_base": (
            "POV por trás, mulher {body_desc} de quatro, costas arqueadas, "
            "genitália visível por trás, movimento de vaivém, câmera na altura do quadril"
        ),
        "negative_prompt": DEFAULT_NEGATIVE_PROMPT,
        "reference_video_url": None,
        "duration_s": 5,
        "credit_cost": 10,
        "audio_bed_url": None,
        "tags": ["pov", "doggy", "intense"],
        "badge": "popular",
        "is_active": True,
    },
    {
        "slug": "lying-on-back",
        "name_pt": "Deitada de costas",
        "prompt_base": (
            "Plano médio de cima, mulher {body_desc} deitada de costas na cama, "
            "pernas afastadas e joelhos dobrados, seios e genitália totalmente visíveis, "
            "quadril se movendo devagar, respiração ofegante"
        ),
        "negative_prompt": DEFAULT_NEGATIVE_PROMPT,
        "reference_video_url": None,
        "duration_s": 5,
        "credit_cost": 10,
        "audio_bed_url": None,
        "tags": ["solo", "soft", "bed"],
        "badge": None,
        "is_active": True,
    },
    {
        "slug": "cowgirl",
        "name_pt": "Montada",
        "prompt_base": (
            "POV de baixo para cima, mulher {body_desc} montada por cima cavalgando "
            "devagar, seios balançando, genitália visível no encaixe, mãos apoiadas "
            "no abdômen, ritmo constante"
        ),
        "negative_prompt": DEFAULT_NEGATIVE_PROMPT,
        "reference_video_url": None,
        "duration_s": 5,
        "credit_cost": 10,
        "audio_bed_url": None,
        "tags": ["pov", "cowgirl", "riding"],
        "badge": "new",
        "is_active": True,
    },
    {
        "slug": "masturbation",
        "name_pt": "Masturbação",
        "prompt_base": (
            "Plano próximo frontal, mulher {body_desc} nua sentada com pernas abertas, "
            "dedos estimulando a genitália visível em movimentos circulares lentos, "
            "outra mão no seio, respiração ofegante"
        ),
        "negative_prompt": DEFAULT_NEGATIVE_PROMPT,
        "reference_video_url": None,
        "duration_s": 5,
        "credit_cost": 10,
        "audio_bed_url": None,
        "tags": ["solo", "closeup", "sensual"],
        "badge": None,
        "is_active": True,
    },
)


async def seed_templates(session: AsyncSession) -> list[Template]:
    """Insert missing default templates idempotently by slug."""
    existing_result = await session.execute(select(Template.slug))
    existing_slugs = set(existing_result.scalars().all())

    created: list[Template] = []
    for seed in TEMPLATE_SEEDS:
        if seed["slug"] in existing_slugs:
            continue
        tpl = Template(**seed)
        session.add(tpl)
        created.append(tpl)

    if created:
        await session.commit()
    return created
