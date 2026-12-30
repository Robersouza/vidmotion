#!/usr/bin/env python3
"""Dispara N jobs por template pendente de uma categoria, mede taxa de sucesso
(status='ready' e face_distance <= 0.45), marca verified=true se >= 0.75 e imprime tabela.

Uso:
    python scripts/verify_prompts.py --photo caminho/foto.jpg --category geral --runs 4
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import mimetypes
import os
from pathlib import Path
import time
from typing import Any

import httpx

TERMINAL_STATUSES = frozenset({"ready", "failed", "needs_review", "cancelled", "expired"})
SUCCESS_FACE_DISTANCE_MAX = 0.45
VERIFY_THRESHOLD = 0.75


@dataclass
class VerifyRow:
    template_id: int
    slug: str
    category: str
    runs: int
    successes: int
    rate: float
    verified: bool


def is_job_success(job_payload: dict[str, Any]) -> bool:
    status_val = str(job_payload.get("status") or "")
    dist = job_payload.get("face_distance")
    return (
        status_val == "ready"
        and dist is not None
        and float(dist) <= SUCCESS_FACE_DISTANCE_MAX
    )


def format_results_table(rows: list[VerifyRow]) -> str:
    headers = ("SLUG", "CATEGORIA", "RUNS", "OK", "TAXA", "VERIFICADO")
    data = [
        (
            r.slug,
            r.category,
            str(r.runs),
            str(r.successes),
            f"{r.rate * 100:.0f}%",
            "SIM" if r.verified else "NAO",
        )
        for r in rows
    ]
    widths = [
        max(len(headers[i]), *(len(row[i]) for row in data)) if data else len(headers[i])
        for i in range(len(headers))
    ]
    sep = "-+-".join("-" * w for w in widths)
    lines = [
        " | ".join(headers[i].ljust(widths[i]) for i in range(len(headers))),
        sep,
    ]
    for row in data:
        lines.append(" | ".join(row[i].ljust(widths[i]) for i in range(len(headers))))
    if not data:
        lines.append("(nenhum template pendente encontrado para a categoria)")
    return "\n".join(lines)


async def verify_pending_templates(
    *,
    client: httpx.AsyncClient,
    photo_path: Path,
    category: str,
    runs: int = 4,
    csrf_token: str,
    poll_interval_s: float = 2.0,
    timeout_s: float = 300.0,
    on_job_created: Callable[[str], Awaitable[None]] | None = None,
) -> list[VerifyRow]:
    if runs < 1:
        raise ValueError("--runs deve ser >= 1.")

    headers = {"X-CSRF-Token": csrf_token}

    # 1) Upload photo once
    photo_bytes = photo_path.read_bytes()
    content_type = mimetypes.guess_type(photo_path.name)[0] or "image/jpeg"
    up_resp = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": (photo_path.name, photo_bytes, content_type)},
    )
    up_resp.raise_for_status()
    source_key = up_resp.json()["key"]

    # 2) List pending templates and filter by category
    list_resp = await client.get("/v1/admin/templates", params={"verified": "false"})
    list_resp.raise_for_status()
    pending = [
        t
        for t in list_resp.json()
        if str(t.get("category") or "") == category and bool(t.get("is_active", True))
    ]

    results: list[VerifyRow] = []

    for tpl in pending:
        tpl_id = int(tpl["id"])
        slug = str(tpl["slug"])
        successes = 0

        for _ in range(runs):
            c_resp = await client.post(
                "/v1/jobs",
                headers=headers,
                json={
                    "source_key": source_key,
                    "mode": "template",
                    "template_id": tpl_id,
                    "consent": True,
                },
            )
            c_resp.raise_for_status()
            job_id = str(c_resp.json()["job_id"])

            if on_job_created is not None:
                await on_job_created(job_id)

            deadline = time.monotonic() + timeout_s
            job_data: dict[str, Any] = {}
            while True:
                g_resp = await client.get(f"/v1/jobs/{job_id}")
                g_resp.raise_for_status()
                job_data = g_resp.json()
                if str(job_data.get("status") or "") in TERMINAL_STATUSES:
                    break
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(poll_interval_s)

            if is_job_success(job_data):
                successes += 1

        rate = successes / runs
        verified = False
        if rate >= VERIFY_THRESHOLD:
            v_resp = await client.post(
                f"/v1/admin/templates/{tpl_id}/verify",
                headers=headers,
            )
            v_resp.raise_for_status()
            verified = bool(v_resp.json().get("verified", True))

        results.append(
            VerifyRow(
                template_id=tpl_id,
                slug=slug,
                category=category,
                runs=runs,
                successes=successes,
                rate=rate,
                verified=verified,
            )
        )

    return results


async def _run_cli(args: argparse.Namespace) -> int:
    photo = Path(args.photo)
    if not photo.is_file():
        raise SystemExit(f"Arquivo de foto não encontrado: {photo}")

    email = args.email or os.environ.get("VIDMOTION_ADMIN_EMAIL", "")
    password = args.password or os.environ.get("VIDMOTION_ADMIN_PASSWORD", "")
    if not email or not password:
        raise SystemExit(
            "Informe --email/--password ou configure VIDMOTION_ADMIN_EMAIL e VIDMOTION_ADMIN_PASSWORD."
        )

    async with httpx.AsyncClient(base_url=args.api_url.rstrip("/"), timeout=60.0) as client:
        login_resp = await client.post(
            "/v1/auth/login",
            json={"email": email, "password": password},
        )
        login_resp.raise_for_status()
        csrf_token = client.cookies.get("vidmotion_csrf", "")

        rows = await verify_pending_templates(
            client=client,
            photo_path=photo,
            category=args.category,
            runs=args.runs,
            csrf_token=csrf_token,
            poll_interval_s=args.poll_interval,
            timeout_s=args.timeout,
        )
        print(format_results_table(rows))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verifica templates pendentes de uma categoria disparando N jobs por template."
    )
    parser.add_argument("--photo", required=True, help="Caminho local da foto de referência.")
    parser.add_argument("--category", required=True, help="Categoria de templates pendentes.")
    parser.add_argument("--runs", type=int, default=4, help="Número de jobs por template (default: 4).")
    parser.add_argument(
        "--api-url",
        default=os.environ.get("VIDMOTION_API_URL", "http://localhost:8000"),
        help="Base URL da API VidMotion.",
    )
    parser.add_argument("--email", default=None, help="E-mail do admin (ou env VIDMOTION_ADMIN_EMAIL).")
    parser.add_argument("--password", default=None, help="Senha do admin (ou env VIDMOTION_ADMIN_PASSWORD).")
    parser.add_argument("--poll-interval", type=float, default=2.0, help="Intervalo de polling em segundos.")
    parser.add_argument("--timeout", type=float, default=300.0, help="Timeout por job em segundos.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    raise SystemExit(main())
