from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import hashlib
import hmac
import logging
from typing import Any, Protocol

import httpx

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class MercadoPagoChargeResult:
    provider_payment_id: str
    status: str  # normalized: pending | approved | rejected | refunded
    qr_code: str | None = None
    qr_code_base64: str | None = None
    ticket_url: str | None = None


class MercadoPagoProtocol(Protocol):
    async def create_pix_payment(
        self,
        *,
        amount_cents: int,
        description: str,
        payer_email: str,
        idempotency_key: str,
        external_reference: str,
    ) -> MercadoPagoChargeResult: ...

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
    ) -> MercadoPagoChargeResult: ...

    async def get_payment(
        self,
        *,
        provider_payment_id: str,
    ) -> MercadoPagoChargeResult: ...


def normalize_mp_status(raw_status: str | None) -> str:
    """Map Mercado Pago status strings onto our 4 DB enum values."""
    s = (raw_status or "").strip().lower()
    if s == "approved":
        return "approved"
    if s in {"refunded", "charged_back"}:
        return "refunded"
    if s in {"rejected", "cancelled"}:
        return "rejected"
    return "pending"


def cents_to_decimal_str(amount_cents: int) -> str:
    """Convert integer cents to exact decimal string without float arithmetic."""
    if not isinstance(amount_cents, int) or isinstance(amount_cents, bool):
        raise ValueError("amount_cents must be an integer")
    if amount_cents <= 0:
        raise ValueError("amount_cents must be positive")
    val = Decimal(amount_cents) / Decimal(100)
    return f"{val:.2f}"


def build_mercadopago_signature(
    *,
    secret: str,
    data_id: str,
    request_id: str,
    ts: str,
) -> str:
    """Compute official Mercado Pago webhook HMAC-SHA256 hex digest."""
    manifest = f"id:{data_id};request-id:{request_id};ts:{ts};"
    return hmac.new(
        secret.encode("utf-8"),
        manifest.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_mercadopago_signature(
    *,
    secret: str,
    x_signature: str | None,
    x_request_id: str | None,
    data_id: str | None,
) -> bool:
    """Validate Mercado Pago `x-signature` (`ts=...,v1=...`) via constant-time HMAC compare."""
    if not secret or not x_signature or not x_request_id or not data_id:
        return False

    parts: dict[str, str] = {}
    for segment in x_signature.split(","):
        if "=" not in segment:
            continue
        k, v = segment.split("=", 1)
        parts[k.strip()] = v.strip()

    ts = parts.get("ts")
    v1 = parts.get("v1")
    if not ts or not v1:
        return False

    expected = build_mercadopago_signature(
        secret=secret,
        data_id=str(data_id).lower(),
        request_id=x_request_id,
        ts=ts,
    )
    return hmac.compare_digest(expected, v1.lower())


class MercadoPagoError(Exception):
    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


class MercadoPagoClient:
    """Async REST client for Mercado Pago Payments API v1 (Pix + Card)."""

    def __init__(
        self,
        *,
        access_token: str,
        base_url: str = "https://api.mercadopago.com",
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._access_token = access_token
        self._base_url = base_url.rstrip("/")
        self._external_client = http_client
        self._timeout = timeout

    def _headers(self, *, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if idempotency_key:
            headers["X-Idempotency-Key"] = idempotency_key
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        raw_content: bytes | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base_url}{path}"
        headers = self._headers(idempotency_key=idempotency_key)
        req_kwargs: dict[str, Any] = {"headers": headers, "timeout": self._timeout}
        if raw_content is not None:
            req_kwargs["content"] = raw_content
        elif json_body is not None:
            req_kwargs["json"] = json_body
        try:
            if self._external_client is not None:
                resp = await self._external_client.request(
                    method,
                    url,
                    **req_kwargs,
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.request(
                        method,
                        url,
                        **req_kwargs,
                    )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise MercadoPagoError(
                f"Mercado Pago network error: {exc.__class__.__name__}",
                status_code=502,
            ) from exc

        try:
            data = resp.json()
        except ValueError:
            data = {}

        if resp.status_code not in (200, 201):
            detail = str(
                data.get("message")
                or data.get("error")
                or f"HTTP {resp.status_code}"
            )
            raise MercadoPagoError(detail, status_code=502)

        return data if isinstance(data, dict) else {}

    def _parse_charge(self, data: dict[str, Any]) -> MercadoPagoChargeResult:
        provider_id = str(data.get("id") or "")
        if not provider_id:
            raise MercadoPagoError("Mercado Pago response missing payment id")
        poi = data.get("point_of_interaction") or {}
        tx_data = poi.get("transaction_data") if isinstance(poi, dict) else {}
        if not isinstance(tx_data, dict):
            tx_data = {}
        return MercadoPagoChargeResult(
            provider_payment_id=provider_id,
            status=normalize_mp_status(data.get("status")),
            qr_code=tx_data.get("qr_code"),
            qr_code_base64=tx_data.get("qr_code_base64"),
            ticket_url=tx_data.get("ticket_url"),
        )

    async def create_pix_payment(
        self,
        *,
        amount_cents: int,
        description: str,
        payer_email: str,
        idempotency_key: str,
        external_reference: str,
    ) -> MercadoPagoChargeResult:
        import json as _json

        amount_str = cents_to_decimal_str(amount_cents)
        body_str = _json.dumps(
            {
                "description": description,
                "payment_method_id": "pix",
                "payer": {"email": payer_email},
                "external_reference": external_reference,
            }
        )
        # Inject exact decimal literal without any float conversion
        raw_bytes = (f'{{"transaction_amount": {amount_str}, ' + body_str[1:]).encode("utf-8")
        data = await self._request(
            "POST",
            "/v1/payments",
            raw_content=raw_bytes,
            idempotency_key=idempotency_key,
        )
        return self._parse_charge(data)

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
        import json as _json

        amount_str = cents_to_decimal_str(amount_cents)
        body_str = _json.dumps(
            {
                "token": card_token,
                "description": description,
                "installments": max(1, int(installments)),
                "payment_method_id": payment_method_id,
                "payer": {"email": payer_email},
                "external_reference": external_reference,
            }
        )
        raw_bytes = (f'{{"transaction_amount": {amount_str}, ' + body_str[1:]).encode("utf-8")
        data = await self._request(
            "POST",
            "/v1/payments",
            raw_content=raw_bytes,
            idempotency_key=idempotency_key,
        )
        return self._parse_charge(data)

    async def get_payment(
        self,
        *,
        provider_payment_id: str,
    ) -> MercadoPagoChargeResult:
        data = await self._request("GET", f"/v1/payments/{provider_payment_id}")
        return self._parse_charge(data)
