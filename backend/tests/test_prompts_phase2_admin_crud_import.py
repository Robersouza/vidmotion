from __future__ import annotations

from typing import Any
import uuid

from httpx import AsyncClient
from sqlalchemy import func, select

from app.models import Template, User
from tests.conftest import register_and_get_csrf


async def _make_admin(
    client: AsyncClient,
    app_env: dict[str, Any],
    email: str = "prompts_admin@example.com",
) -> dict[str, str]:
    user_data, csrf = await register_and_get_csrf(client, email=email)
    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.role = "admin"
        await db.commit()
    return {"X-CSRF-Token": csrf}


def _neutral_template_payload(slug: str = "cena-teste-1") -> dict[str, Any]:
    return {
        "slug": slug,
        "name_pt": "Cena Teste 1",
        "category": "categoria-a",
        "tags": ["tag1", "tag2"],
        "block_1": "bloco 1",
        "block_2": "bloco 2 {body_desc}",
        "block_3": "bloco 3",
        "block_4": "bloco 4",
        "block_5": "bloco 5",
        "negative": "negativo base",
        "negative_extra": "negativo extra",
        "duration_s": 5,
        "credit_cost": 10,
    }


async def test_non_admin_is_forbidden_on_admin_templates(
    client: AsyncClient,
) -> None:
    _, csrf = await register_and_get_csrf(client, email="normal_user@example.com")
    headers = {"X-CSRF-Token": csrf}

    r_list = await client.get("/v1/admin/templates")
    assert r_list.status_code == 403

    r_create = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json=_neutral_template_payload("nao-admin"),
    )
    assert r_create.status_code == 403

    r_import = await client.post(
        "/v1/admin/templates/import",
        headers=headers,
        json={"text": "### slug: teste\nname: Teste"},
    )
    assert r_import.status_code == 403


async def test_admin_crud_lifecycle_verify_unpublish_duplicate_soft_delete(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    headers = await _make_admin(client, app_env, email="crud_admin@example.com")

    # 1) Create -> starts verified=False
    r_create = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json=_neutral_template_payload("tpl-crud"),
    )
    assert r_create.status_code == 201, r_create.text
    created = r_create.json()
    tpl_id = created["id"]
    assert created["slug"] == "tpl-crud"
    assert created["verified"] is False
    assert created["is_active"] is True
    assert created["verified_at"] is None

    # Field-level 422 on invalid payload (empty block_3)
    bad = _neutral_template_payload("tpl-invalido")
    bad["block_3"] = "   "
    r_bad = await client.post("/v1/admin/templates", headers=headers, json=bad)
    assert r_bad.status_code == 422
    detail = r_bad.json()["detail"]
    assert any("block_3" in str(item.get("loc")) for item in detail)

    # 2) Filter ?verified=false / ?verified=true
    r_pending = await client.get("/v1/admin/templates?verified=false")
    assert r_pending.status_code == 200
    assert any(t["id"] == tpl_id for t in r_pending.json())

    r_verified = await client.get("/v1/admin/templates?verified=true")
    assert r_verified.status_code == 200
    assert all(t["id"] != tpl_id for t in r_verified.json())

    # 3) PATCH edits fields
    r_patch = await client.patch(
        f"/v1/admin/templates/{tpl_id}",
        headers=headers,
        json={"name_pt": "Cena Editada", "block_4": "bloco 4 editado", "duration_s": 7},
    )
    assert r_patch.status_code == 200, r_patch.text
    patched = r_patch.json()
    assert patched["name_pt"] == "Cena Editada"
    assert patched["block_4"] == "bloco 4 editado"
    assert patched["duration_s"] == 7

    # 4) Verify -> verified=True, verified_at set
    r_ver = await client.post(f"/v1/admin/templates/{tpl_id}/verify", headers=headers)
    assert r_ver.status_code == 200, r_ver.text
    assert r_ver.json()["verified"] is True
    assert r_ver.json()["verified_at"] is not None

    # 5) Duplicate -> slug -copia and verified=False
    r_dup = await client.post(f"/v1/admin/templates/{tpl_id}/duplicate", headers=headers)
    assert r_dup.status_code == 201, r_dup.text
    dup = r_dup.json()
    assert dup["slug"] == "tpl-crud-copia"
    assert dup["verified"] is False
    assert dup["verified_at"] is None
    assert dup["block_4"] == "bloco 4 editado"

    # 6) Unpublish -> verified=False
    r_unpub = await client.post(f"/v1/admin/templates/{tpl_id}/unpublish", headers=headers)
    assert r_unpub.status_code == 200, r_unpub.text
    assert r_unpub.json()["verified"] is False

    # 7) Soft delete -> is_active=False, hidden from default list, preserved in DB
    r_del = await client.delete(f"/v1/admin/templates/{tpl_id}", headers=headers)
    assert r_del.status_code == 204, r_del.text

    r_after = await client.get("/v1/admin/templates")
    assert all(t["id"] != tpl_id for t in r_after.json())

    async with app_env["session_factory"]() as db:
        row = (await db.execute(select(Template).where(Template.id == tpl_id))).scalar_one()
        assert row.is_active is False


async def test_bulk_import_atomic_rollback_on_one_invalid_item_then_succeeds_when_all_valid(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite: 3 itens válidos e 1 inválido -> nada gravado, 1 erro listado.
    Depois 3 itens válidos -> 3 criados, 0 erros, todos verified=False.
    """
    headers = await _make_admin(client, app_env, email="import_admin@example.com")

    async with app_env["session_factory"]() as db:
        count_before = (await db.execute(select(func.count(Template.id)))).scalar_one()

    batch_with_one_invalid = """
### slug: lote-item-1
name: Item Um
category: cat-a
tags: alpha, beta
duration: 5
credit: 10
bloco1: bloco 1 do item 1
bloco2: bloco 2 do item 1
bloco3: bloco 3 do item 1
bloco4: bloco 4 do item 1
bloco5: bloco 5 do item 1
negativo: negativo 1

### slug: lote-item-2
name: Item Dois
category: cat-a
tags: gamma
duration: 6
credit: 12
bloco1: bloco 1 do item 2
bloco2: bloco 2 do item 2
bloco3: bloco 3 do item 2
bloco4: bloco 4 do item 2
bloco5: bloco 5 do item 2
negativo: negativo 2

### slug: lote-item-3
name: Item Tres
category: cat-b
tags: delta
duration: 4
credit: 8
bloco1: bloco 1 do item 3
bloco2: bloco 2 do item 3
bloco3: bloco 3 do item 3
bloco4: bloco 4 do item 3
bloco5: bloco 5 do item 3
negativo: negativo 3

### slug: lote-item-4-invalido
name: Item Quatro Invalido
category: cat-b
duration: 5
credit: 10
bloco1: bloco 1
bloco2: bloco 2
bloco3: bloco 3
bloco4: bloco 4
negativo: negativo 4
"""

    r_fail = await client.post(
        "/v1/admin/templates/import",
        headers=headers,
        json={"text": batch_with_one_invalid},
    )
    assert r_fail.status_code == 422, r_fail.text
    body_fail = r_fail.json()
    assert body_fail["created"] == 0
    assert len(body_fail["errors"]) == 1
    assert body_fail["errors"][0]["slug"] == "lote-item-4-invalido"
    assert body_fail["errors"][0]["field"] == "block_5"

    # Nothing persisted
    async with app_env["session_factory"]() as db:
        count_after_fail = (await db.execute(select(func.count(Template.id)))).scalar_one()
    assert count_after_fail == count_before

    # Now submit only the 3 valid items
    valid_batch = batch_with_one_invalid.split("### slug: lote-item-4-invalido")[0]
    r_ok = await client.post(
        "/v1/admin/templates/import",
        headers=headers,
        json={"text": valid_batch},
    )
    assert r_ok.status_code == 201, r_ok.text
    body_ok = r_ok.json()
    assert body_ok["created"] == 3
    assert body_ok["errors"] == []

    # Re-importing existing slug without overwrite returns 422 with conflicts
    r_conflict = await client.post(
        "/v1/admin/templates/import",
        headers=headers,
        json={"text": valid_batch},
    )
    assert r_conflict.status_code == 422
    assert set(r_conflict.json()["conflicts"]) == {"lote-item-1", "lote-item-2", "lote-item-3"}

    # Re-importing with overwrite=True updates existing templates in-place
    updated_batch = valid_batch.replace("Item Um", "Item Um Substituido")
    r_overwrite = await client.post(
        "/v1/admin/templates/import",
        headers=headers,
        json={"text": updated_batch, "overwrite": True},
    )
    assert r_overwrite.status_code == 201, r_overwrite.text
    assert r_overwrite.json()["created"] == 0
    assert r_overwrite.json()["updated"] == 3
    assert r_overwrite.json()["errors"] == []

    async with app_env["session_factory"]() as db:
        rows = list(
            (
                await db.execute(
                    select(Template).where(
                        Template.slug.in_(["lote-item-1", "lote-item-2", "lote-item-3"])
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 3
    by_slug = {r.slug: r for r in rows}
    assert by_slug["lote-item-1"].name_pt == "Item Um Substituido"
    assert all(r.verified is False for r in rows)
    assert all(r.is_active is True for r in rows)
