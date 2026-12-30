from __future__ import annotations

import json
from typing import Any
import uuid

import httpx
from httpx import AsyncClient
from sqlalchemy import select

from app.models import CreditLedger, Payment, User
from app.providers.mercadopago import (
    MercadoPagoChargeResult,
    MercadoPagoClient,
    build_mercadopago_signature,
    cents_to_decimal_str,
)
from tests.conftest import register_and_get_csrf


class FakeMercadoPagoSandbox:
    """In-memory Mercado Pago sandbox double supporting Pix, Card, and status lookup."""

    def __init__(self) -> None:
        self.charges: dict[str, MercadoPagoChargeResult] = {}
        self.next_id = 1000001
        self.pix_calls: list[dict[str, Any]] = []
        self.card_calls: list[dict[str, Any]] = []

    async def create_pix_payment(
        self,
        *,
        amount_cents: int,
        description: str,
        payer_email: str,
        idempotency_key: str,
        external_reference: str,
    ) -> MercadoPagoChargeResult:
        assert isinstance(amount_cents, int)
        pid = str(self.next_id)
        self.next_id += 1
        self.pix_calls.append(
            {
                "amount_cents": amount_cents,
                "description": description,
                "payer_email": payer_email,
                "idempotency_key": idempotency_key,
                "external_reference": external_reference,
            }
        )
        res = MercadoPagoChargeResult(
            provider_payment_id=pid,
            status="pending",
            qr_code=f"00020126580014BR.GOV.BCB.PIX0136vidmotion-{pid}5204000053039865802BR",
            qr_code_base64="iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
            ticket_url=f"https://www.mercadopago.com.br/payments/{pid}/ticket",
        )
        self.charges[pid] = res
        return res

    async def create_card_payment(
        self,
        *,
        amount_cents: int,
        description: str,
        payer_email: str,
        card_token: str,
        payment_method_id: str,
        installments: int,
        idempotency_key: str,
        external_reference: str,
    ) -> MercadoPagoChargeResult:
        assert isinstance(amount_cents, int)
        pid = str(self.next_id)
        self.next_id += 1
        self.card_calls.append(
            {
                "amount_cents": amount_cents,
                "card_token": card_token,
                "payment_method_id": payment_method_id,
                "installments": installments,
            }
        )
        res = MercadoPagoChargeResult(
            provider_payment_id=pid,
            status="approved",
        )
        self.charges[pid] = res
        return res

    def set_status(self, provider_payment_id: str, status: str) -> None:
        old = self.charges[provider_payment_id]
        self.charges[provider_payment_id] = MercadoPagoChargeResult(
            provider_payment_id=old.provider_payment_id,
            status=status,
            qr_code=old.qr_code,
            qr_code_base64=old.qr_code_base64,
            ticket_url=old.ticket_url,
        )

    async def get_payment(
        self,
        *,
        provider_payment_id: str,
    ) -> MercadoPagoChargeResult:
        return self.charges[provider_payment_id]


def test_cents_to_decimal_str_never_uses_float() -> None:
    assert cents_to_decimal_str(1990) == "19.90"
    assert cents_to_decimal_str(100) == "1.00"
    assert cents_to_decimal_str(5) == "0.05"


async def test_mercadopago_http_client_serializes_exact_cents_and_parses_pix() -> None:
    seen_bodies: list[str] = []

    def mp_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/payments":
            seen_bodies.append(request.content.decode("utf-8"))
            return httpx.Response(
                201,
                json={
                    "id": 99887766,
                    "status": "pending",
                    "point_of_interaction": {
                        "transaction_data": {
                            "qr_code": "000201pix-copia-cola",
                            "qr_code_base64": "BASE64QR",
                            "ticket_url": "https://mp.test/ticket",
                        }
                    },
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(mp_handler)) as hc:
        mp = MercadoPagoClient(
            access_token="TEST-token",
            base_url="https://api.mp.test",
            http_client=hc,
        )
        res = await mp.create_pix_payment(
            amount_cents=4990,
            description="Pacote Popular",
            payer_email="buyer@example.com",
            idempotency_key="idem-pix-1",
            external_reference="ext-1",
        )
        assert res.provider_payment_id == "99887766"
        assert res.status == "pending"
        assert res.qr_code == "000201pix-copia-cola"
        assert res.qr_code_base64 == "BASE64QR"
        assert '"transaction_amount": 49.90' in seen_bodies[0]


async def test_acceptance_fase_b_pix_webhook_idempotency_hmac_and_refund_floor_zero(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Aceite Fase B (sandbox):
    1) POST /v1/payments cria cobrança Pix com QR e copia-e-cola em centavos;
    2) Webhook com assinatura HMAC inválida retorna 401;
    3) Webhook aprovado credita créditos, grava credit_ledger(reason='purchase') e envia recibo;
    4) Webhook duplicado NÃO credita duas vezes (idempotente por provider_payment_id);
    5) Estorno (refunded) debita o saldo até zero, nunca negativo;
    6) GET /v1/payments lista histórico; compra via cartão também funciona.
    """
    user_data, csrf = await register_and_get_csrf(client, email="buyer@example.com")
    headers = {"X-CSRF-Token": csrf}

    mp_sandbox = FakeMercadoPagoSandbox()
    sent_receipts: list[dict[str, Any]] = []

    async def fake_email_sender(settings: Any, **kwargs: Any) -> bool:
        sent_receipts.append(kwargs)
        return True

    webhook_secret = "mp-sandbox-hmac-secret-123456"
    app_env["settings"].mercadopago_webhook_secret = webhook_secret
    app_env["app"].state.mercadopago = mp_sandbox
    app_env["app"].state.email_sender = fake_email_sender

    # 1) Fetch seeded packages
    pkgs_resp = await client.get("/v1/packages")
    assert pkgs_resp.status_code == 200
    pkgs = pkgs_resp.json()
    assert len(pkgs) >= 3
    starter = pkgs[0]  # Pacote Inicial: 50 credits, 1990 cents
    assert starter["credits"] == 50
    assert starter["price_cents"] == 1990

    # 2) Create Pix payment
    pay_resp = await client.post(
        "/v1/payments",
        headers=headers,
        json={
            "package_id": starter["id"],
            "payment_method": "pix",
            "idempotency_key": "idem-pix-acceptance-001",
        },
    )
    assert pay_resp.status_code == 201, pay_resp.text
    pay_body = pay_resp.json()
    assert pay_body["status"] == "pending"
    assert pay_body["amount_cents"] == 1990
    assert pay_body["credits"] == 50
    assert pay_body["qr_code"].startswith("000201")
    assert pay_body["qr_code_base64"]
    provider_pid = pay_body["provider_payment_id"]

    # 3) Invalid HMAC signature -> 401
    bad_wh = await client.post(
        f"/v1/webhooks/mercadopago?data.id={provider_pid}",
        headers={
            "x-request-id": "req-bad-1",
            "x-signature": "ts=1735560000,v1=deadbeef",
        },
        json={"type": "payment", "data": {"id": provider_pid}},
    )
    assert bad_wh.status_code == 401

    # 4) Valid HMAC webhook for approved payment -> credits user + ledger(reason='purchase') + email receipt
    mp_sandbox.set_status(provider_pid, "approved")
    ts = "1735560001"
    req_id = "req-ok-1"
    sig = build_mercadopago_signature(
        secret=webhook_secret,
        data_id=provider_pid,
        request_id=req_id,
        ts=ts,
    )
    wh_ok = await client.post(
        f"/v1/webhooks/mercadopago?data.id={provider_pid}",
        headers={"x-request-id": req_id, "x-signature": f"ts={ts},v1={sig}"},
        json={"type": "payment", "data": {"id": provider_pid}},
    )
    assert wh_ok.status_code == 200, wh_ok.text
    assert wh_ok.json()["credited"] is True
    assert wh_ok.json()["payment_status"] == "approved"
    assert len(sent_receipts) == 1
    assert sent_receipts[0]["to_email"] == "buyer@example.com"
    assert sent_receipts[0]["amount_cents"] == 1990
    assert sent_receipts[0]["credits"] == 50

    me = await client.get("/v1/me")
    assert me.json()["credits"] == 50

    # 5) Duplicate webhook -> idempotent, MUST NOT credit twice or send duplicate receipt
    wh_dup = await client.post(
        f"/v1/webhooks/mercadopago?data.id={provider_pid}",
        headers={"x-request-id": req_id, "x-signature": f"ts={ts},v1={sig}"},
        json={"type": "payment", "data": {"id": provider_pid}},
    )
    assert wh_dup.status_code == 200
    assert wh_dup.json()["credited"] is False
    assert len(sent_receipts) == 1
    me_dup = await client.get("/v1/me")
    assert me_dup.json()["credits"] == 50

    # Verify credit_ledger has exactly 1 purchase entry
    async with app_env["session_factory"]() as db:
        entries = (
            await db.execute(
                select(CreditLedger).where(
                    CreditLedger.user_id == uuid.UUID(user_data["id"])
                )
            )
        ).scalars().all()
        assert len(entries) == 1
        assert entries[0].delta == 50
        assert entries[0].reason == "purchase"

        # Simulate user spent 30 credits (balance now 20 < 50) before refund arrives
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.credits = 20
        await db.commit()

    # 6) Refund webhook -> debits balance down to 0, NEVER negative
    mp_sandbox.set_status(provider_pid, "refunded")
    ts_ref = "1735560002"
    req_ref = "req-refund-1"
    sig_ref = build_mercadopago_signature(
        secret=webhook_secret,
        data_id=provider_pid,
        request_id=req_ref,
        ts=ts_ref,
    )
    wh_ref = await client.post(
        f"/v1/webhooks/mercadopago?data.id={provider_pid}",
        headers={"x-request-id": req_ref, "x-signature": f"ts={ts_ref},v1={sig_ref}"},
        json={"type": "payment", "data": {"id": provider_pid}},
    )
    assert wh_ref.status_code == 200, wh_ref.text
    assert wh_ref.json()["refunded"] is True
    assert wh_ref.json()["payment_status"] == "refunded"

    me_after_refund = await client.get("/v1/me")
    assert me_after_refund.json()["credits"] == 0  # Clamped at 0, never -30!

    # 7) Card payment (immediately approved) + GET /v1/payments history
    card_resp = await client.post(
        "/v1/payments",
        headers=headers,
        json={
            "package_id": starter["id"],
            "payment_method": "card",
            "card_token": "tok_sandbox_visa_1234",
            "payment_method_id": "visa",
            "installments": 1,
            "idempotency_key": "idem-card-acceptance-002",
        },
    )
    assert card_resp.status_code == 201, card_resp.text
    assert card_resp.json()["status"] == "approved"
    assert (await client.get("/v1/me")).json()["credits"] == 50

    hist_resp = await client.get("/v1/payments")
    assert hist_resp.status_code == 200
    hist = hist_resp.json()
    assert hist["total"] == 2
    assert {item["status"] for item in hist["items"]} == {"refunded", "approved"}
