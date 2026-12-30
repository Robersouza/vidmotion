from __future__ import annotations

from pathlib import Path
import sys
from typing import Any
import uuid

from httpx import AsyncClient
from sqlalchemy import select

from app.models import Job, Template, User
from tests.conftest import make_jpeg_bytes, register_and_get_csrf

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.verify_prompts import (  # noqa: E402
    build_parser,
    format_results_table,
    verify_pending_templates,
)


def _neutral_template(slug: str, category: str) -> dict[str, Any]:
    return {
        "slug": slug,
        "name_pt": f"Template {slug}",
        "category": category,
        "tags": ["verif"],
        "block_1": "bloco 1",
        "block_2": "bloco 2",
        "block_3": "bloco 3",
        "block_4": "bloco 4",
        "block_5": "bloco 5",
        "negative": "negativo base",
        "negative_extra": "",
        "duration_s": 5,
        "credit_cost": 10,
    }


def test_verify_prompts_cli_parser() -> None:
    parser = build_parser()
    args = parser.parse_args(["--photo", "foto.jpg", "--category", "cat-x", "--runs", "4"])
    assert args.photo == "foto.jpg"
    assert args.category == "cat-x"
    assert args.runs == 4


async def test_verify_prompts_script_marks_verified_at_75_percent_and_prints_table(
    client: AsyncClient,
    app_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    user_data, csrf = await register_and_get_csrf(client, email="verify_cli@example.com")
    headers = {"X-CSRF-Token": csrf}
    app_env["settings"].rate_limit_jobs_per_hour = 50

    async with app_env["session_factory"]() as db:
        u = (await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))).scalar_one()
        u.role = "admin"
        u.credits = 500
        await db.commit()

    # 2 pending templates in target category + 1 in another category
    r_ok = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json=_neutral_template("verif-passa", "cat-verif"),
    )
    r_fail = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json=_neutral_template("verif-reprova", "cat-verif"),
    )
    r_other = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json=_neutral_template("verif-outra-cat", "outra-cat"),
    )
    assert r_ok.status_code == 201
    assert r_fail.status_code == 201
    assert r_other.status_code == 201

    id_passa = r_ok.json()["id"]
    id_reprova = r_fail.json()["id"]
    id_other = r_other.json()["id"]

    # Deterministic per-template outcomes:
    # verif-passa: 3/4 = 0.75 -> verified=True
    # verif-reprova: 2/4 = 0.50 -> verified=False
    outcomes: dict[int, list[tuple[str, float]]] = {
        id_passa: [
            ("ready", 0.22),
            ("ready", 0.45),
            ("ready", 0.31),
            ("needs_review", 0.62),
        ],
        id_reprova: [
            ("ready", 0.25),
            ("ready", 0.40),
            ("ready", 0.52),  # > 0.45 does NOT count as success
            ("failed", 0.70),
        ],
    }

    async def complete_job(job_id: str) -> None:
        async with app_env["session_factory"]() as db:
            job = (
                await db.execute(select(Job).where(Job.id == uuid.UUID(job_id)))
            ).scalar_one()
            st, dist = outcomes[int(job.template_id)].pop(0)
            job.status = st
            job.face_distance = dist
            await db.commit()

    photo_file = tmp_path / "ref.jpg"
    photo_file.write_bytes(make_jpeg_bytes(640, 640))

    rows = await verify_pending_templates(
        client=client,
        photo_path=photo_file,
        category="cat-verif",
        runs=4,
        csrf_token=csrf,
        poll_interval_s=0.01,
        timeout_s=5.0,
        on_job_created=complete_job,
    )

    by_slug = {r.slug: r for r in rows}
    assert set(by_slug.keys()) == {"verif-passa", "verif-reprova"}

    assert by_slug["verif-passa"].successes == 3
    assert by_slug["verif-passa"].rate == 0.75
    assert by_slug["verif-passa"].verified is True

    assert by_slug["verif-reprova"].successes == 2
    assert by_slug["verif-reprova"].rate == 0.50
    assert by_slug["verif-reprova"].verified is False

    # DB state reflects verification accurately
    async with app_env["session_factory"]() as db:
        t_passa = (await db.execute(select(Template).where(Template.id == id_passa))).scalar_one()
        t_reprova = (await db.execute(select(Template).where(Template.id == id_reprova))).scalar_one()
        t_other = (await db.execute(select(Template).where(Template.id == id_other))).scalar_one()
        assert t_passa.verified is True
        assert t_reprova.verified is False
        assert t_other.verified is False

    table = format_results_table(rows)
    assert "verif-passa" in table and "75%" in table and "SIM" in table
    assert "verif-reprova" in table and "50%" in table and "NAO" in table
