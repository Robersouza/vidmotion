from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_email_sender,
    get_mercadopago,
    require_csrf,
)
from app.models import CreditLedger, Package, Payment, User
from app.providers.mercadopago import (
    MercadoPagoError,
    MercadoPagoProtocol,
    normalize_mp_status,
    verify_mercadopago_signature,
)
from app.schemas import (
    PackageItem,
    PaymentCreateRequest,
    PaymentCreateResponse,
    PaymentItem,
    PaymentListResponse,
)
from app.services.email import send_payment_receipt_email

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["payments"])
HTTP_422_STATUS = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)


async def _apply_payment_status_transition(
    *,
    db: AsyncSession,
    payment: Payment,
    new_status: str,
    settings: Settings,
    email_sender: Any | None = None,
) -> tuple[bool, bool]:
    """Apply idempotent payment state transitions + credit_ledger updates.

    Returns (credited_now, refunded_now).
    - Only credits once on transition to `approved` (`reason='purchase'`).
    - On `approved -> refunded`, debits up to `user.credits` (never negative!).
    """
    prev_status = payment.status
    if new_status == prev_status:
        return (False, False)

    user_res = await db.execute(select(User).where(User.id == payment.user_id))
    user = user_res.scalar_one_or_none()
    if user is None:
        return (False, False)

    now = datetime.now(timezone.utc)

    if new_status == "approved" and prev_status != "approved":
        payment.status = "approved"
        payment.approved_at = now
        user.credits += int(payment.credits)
        db.add(
            CreditLedger(
                user_id=user.id,
                job_id=None,
                delta=int(payment.credits),
                reason="purchase",
            )
        )
        await db.commit()
        await db.refresh(payment)

        # Send receipt email (best-effort, never fails webhook)
        sender = email_sender or send_payment_receipt_email
        try:
            await sender(
                settings,
                to_email=user.email,
                payment_id=str(payment.id),
                amount_cents=int(payment.amount_cents),
                credits=int(payment.credits),
                approved_at=now,
            )
        except Exception as exc:
            logger.warning(
                "Receipt email dispatch failed",
                extra={"payment_id": str(payment.id), "error": str(exc)},
            )
        return (True, False)

    if new_status == "refunded" and prev_status == "approved":
        payment.status = "refunded"
        # Debit down to zero, NEVER negative
        debit = min(max(0, int(user.credits)), int(payment.credits))
        user.credits = max(0, int(user.credits) - debit)
        if debit > 0:
            db.add(
                CreditLedger(
                    user_id=user.id,
                    job_id=None,
                    delta=-debit,
                    reason="refund:payment",
                )
            )
        await db.commit()
        await db.refresh(payment)
        return (False, True)

    if new_status == "rejected" and prev_status == "pending":
        payment.status = "rejected"
        await db.commit()
        await db.refresh(payment)
        return (False, False)

    return (False, False)


@router.get("/packages", response_model=list[PackageItem])
async def list_packages(
    db: AsyncSession = Depends(get_db_session),
) -> list[PackageItem]:
    result = await db.execute(
        select(Package)
        .where(Package.is_active.is_(True))
        .order_by(Package.price_cents.asc(), Package.id.asc())
    )
    rows = list(result.scalars().all())
    return [PackageItem.model_validate(row) for row in rows]


@router.post(
    "/payments",
    response_model=PaymentCreateResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_payment(
    payload: PaymentCreateRequest,
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_app_settings),
    db: AsyncSession = Depends(get_db_session),
    mp: MercadoPagoProtocol | None = Depends(get_mercadopago),
    email_sender: Any | None = Depends(get_email_sender),
) -> PaymentCreateResponse:
    if mp is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Provedor de pagamento Mercado Pago não configurado.",
        )

    pkg_res = await db.execute(
        select(Package).where(
            Package.id == payload.package_id,
            Package.is_active.is_(True),
        )
    )
    package = pkg_res.scalar_one_or_none()
    if package is None:
        raise HTTPException(
            status_code=HTTP_422_STATUS,
            detail="Pacote de créditos não encontrado ou inativo.",
        )

    if payload.payment_method == "card":
        if not payload.card_token or not payload.payment_method_id:
            raise HTTPException(
                status_code=HTTP_422_STATUS,
                detail="card_token e payment_method_id são obrigatórios para cartão.",
            )

    idem_key = payload.idempotency_key or f"pay-{current_user.id}-{uuid.uuid4()}"

    # Idempotency check: return existing payment if key already exists for this user
    existing_res = await db.execute(
        select(Payment).where(Payment.idempotency_key == idem_key)
    )
    existing = existing_res.scalar_one_or_none()
    if existing is not None:
        if existing.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Chave de idempotência já utilizada.",
            )
        return PaymentCreateResponse(
            payment_id=existing.id,
            provider=existing.provider,
            provider_payment_id=existing.provider_payment_id,
            status=existing.status,  # type: ignore[arg-type]
            amount_cents=existing.amount_cents,
            credits=existing.credits,
            idempotency_key=existing.idempotency_key,
        )

    payment = Payment(
        user_id=current_user.id,
        package_id=package.id,
        provider="mercadopago",
        amount_cents=int(package.price_cents),
        credits=int(package.credits),
        status="pending",
        idempotency_key=idem_key,
    )
    db.add(payment)
    await db.flush()

    description = f"VidMotion — {package.name_pt} ({package.credits} créditos)"
    try:
        if payload.payment_method == "pix":
            charge = await mp.create_pix_payment(
                amount_cents=int(package.price_cents),
                description=description,
                payer_email=current_user.email,
                idempotency_key=idem_key,
                external_reference=str(payment.id),
            )
        else:
            charge = await mp.create_card_payment(
                amount_cents=int(package.price_cents),
                description=description,
                payer_email=current_user.email,
                card_token=str(payload.card_token),
                payment_method_id=str(payload.payment_method_id),
                installments=payload.installments,
                idempotency_key=idem_key,
                external_reference=str(payment.id),
            )
    except MercadoPagoError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    payment.provider_payment_id = charge.provider_payment_id
    await db.commit()
    await db.refresh(payment)

    # If card charge was immediately approved/rejected, transition right away
    if charge.status != "pending":
        await _apply_payment_status_transition(
            db=db,
            payment=payment,
            new_status=charge.status,
            settings=settings,
            email_sender=email_sender,
        )

    return PaymentCreateResponse(
        payment_id=payment.id,
        provider=payment.provider,
        provider_payment_id=payment.provider_payment_id,
        status=payment.status,  # type: ignore[arg-type]
        amount_cents=payment.amount_cents,
        credits=payment.credits,
        idempotency_key=payment.idempotency_key,
        qr_code=charge.qr_code,
        qr_code_base64=charge.qr_code_base64,
        ticket_url=charge.ticket_url,
    )


@router.get("/payments", response_model=PaymentListResponse)
async def list_payments(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> PaymentListResponse:
    result = await db.execute(
        select(Payment)
        .where(Payment.user_id == current_user.id)
        .order_by(Payment.created_at.desc())
    )
    rows = list(result.scalars().all())
    return PaymentListResponse(
        items=[PaymentItem.model_validate(row) for row in rows],
        total=len(rows),
    )


@router.post("/webhooks/mercadopago")
async def mercadopago_webhook(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    db: AsyncSession = Depends(get_db_session),
    mp: MercadoPagoProtocol | None = Depends(get_mercadopago),
    email_sender: Any | None = Depends(get_email_sender),
) -> dict[str, Any]:
    try:
        body = await request.json()
        if not isinstance(body, dict):
            body = {}
    except ValueError:
        body = {}

    data_obj = body.get("data") if isinstance(body.get("data"), dict) else {}
    data_id = str(
        request.query_params.get("data.id")
        or request.query_params.get("id")
        or data_obj.get("id")
        or ""
    ).strip()

    x_signature = request.headers.get("x-signature")
    x_request_id = request.headers.get("x-request-id")

    if not verify_mercadopago_signature(
        secret=settings.mercadopago_webhook_secret,
        x_signature=x_signature,
        x_request_id=x_request_id,
        data_id=data_id,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Assinatura HMAC do webhook Mercado Pago inválida.",
        )

    if not data_id:
        return {"status": "ignored"}

    pay_res = await db.execute(
        select(Payment).where(Payment.provider_payment_id == data_id)
    )
    payment = pay_res.scalar_one_or_none()
    if payment is None:
        logger.info(
            "Mercado Pago webhook received for unknown provider_payment_id",
            extra={"provider_payment_id": data_id},
        )
        return {"status": "ignored", "provider_payment_id": data_id}

    if mp is not None:
        try:
            remote = await mp.get_payment(provider_payment_id=data_id)
            target_status = remote.status
        except MercadoPagoError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    else:
        target_status = normalize_mp_status(str(body.get("status") or ""))

    credited, refunded = await _apply_payment_status_transition(
        db=db,
        payment=payment,
        new_status=target_status,
        settings=settings,
        email_sender=email_sender,
    )

    return {
        "status": "processed",
        "payment_id": str(payment.id),
        "payment_status": payment.status,
        "credited": credited,
        "refunded": refunded,
    }
