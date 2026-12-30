from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.ml.compiler import (
    NEGATIVE_MAX_CHARS,
    POSITIVE_MAX_CHARS,
    SeedError,
    compile_prompt,
    validate_blocks,
)
from app.models import Base, Template


def _valid_dict() -> dict:
    return {
        "slug": "cena-teste-01",
        "name_pt": "Cena Teste 01",
        "category": "geral",
        "block_1": "bloco 1 camera",
        "block_2": "bloco 2 sujeito {body_desc}",
        "block_3": "bloco 3 detalhes",
        "block_4": "bloco 4 acao {body_desc}",
        "block_5": "bloco 5 tecnica",
        "negative": "negativo base",
        "negative_extra": "negativo extra",
        "duration_s": 5,
        "credit_cost": 10,
    }


def test_compile_prompt_preserves_order_and_interpolates_body_desc() -> None:
    tpl = Template(**_valid_dict())
    pos, neg = compile_prompt(tpl, "desc neutra")
    assert pos == (
        "bloco 1 camera. "
        "bloco 2 sujeito desc neutra. "
        "bloco 3 detalhes. "
        "bloco 4 acao desc neutra. "
        "bloco 5 tecnica"
    )
    assert neg == "negativo base, negativo extra"


def test_compile_prompt_caps_by_whole_block_never_mid_block() -> None:
    # Blocks 1..4 fit within 2500 chars; block 5 pushes over 2500 and MUST be dropped whole
    b = "x" * 600
    d = _valid_dict()
    d.update(
        {
            "block_1": f"B1-{b}",
            "block_2": f"B2-{b}",
            "block_3": f"B3-{b}",
            "block_4": f"B4-{b}",
            "block_5": f"B5-{b}",
            "negative": "N1-" + ("n" * 600),
            "negative_extra": "N2-" + ("m" * 600),
        }
    )
    pos, neg = compile_prompt(d, "")
    assert len(pos) <= POSITIVE_MAX_CHARS
    assert "B1-" in pos and "B4-" in pos
    assert "B5-" not in pos  # Whole block 5 omitted, never truncated mid-block!
    assert pos.endswith("x" * 600)

    assert len(neg) <= NEGATIVE_MAX_CHARS
    assert neg.startswith("N1-")
    assert "N2-" not in neg  # Whole negative_extra omitted, never truncated mid-block!


@pytest.mark.parametrize(
    "mutator, expected_field",
    [
        (lambda d: d.update({"block_1": "   "}), "block_1"),
        (lambda d: d.pop("block_5"), "block_5"),
        (lambda d: d.update({"slug": "Slug Invalido!"}), "slug"),
        (lambda d: d.update({"duration_s": 2}), "duration_s"),
        (lambda d: d.update({"duration_s": 11}), "duration_s"),
        (lambda d: d.update({"credit_cost": 0}), "credit_cost"),
    ],
)
def test_validate_blocks_rejects_six_invalid_cases(mutator, expected_field: str) -> None:
    payload = _valid_dict()
    mutator(payload)
    with pytest.raises(SeedError) as exc_info:
        validate_blocks(payload)
    assert exc_info.value.field == expected_field


async def test_fresh_templates_table_starts_empty_and_defaults_verified_false() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sf = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with sf() as db:
        rows = list((await db.execute(select(Template))).scalars().all())
        assert rows == []  # No seeds!

        t = Template(**_valid_dict())
        db.add(t)
        await db.commit()
        await db.refresh(t)
        assert t.verified is False
        assert t.verified_at is None
        assert t.generation_count == 0
        assert t.success_rate is None
        assert t.category == "geral"
    await engine.dispose()
