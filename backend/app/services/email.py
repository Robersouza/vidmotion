from __future__ import annotations

import asyncio
from datetime import datetime
from email.message import EmailMessage
import logging
import smtplib

from app.config import Settings

logger = logging.getLogger(__name__)


def format_brl_from_cents(amount_cents: int) -> str:
    reais = amount_cents // 100
    centavos = amount_cents % 100
    return f"R$ {reais},{centavos:02d}"


def _send_smtp_sync(settings: Settings, msg: EmailMessage) -> None:
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
        server.starttls()
        if settings.smtp_user and settings.smtp_password:
            server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(msg)


async def send_payment_receipt_email(
    settings: Settings,
    *,
    to_email: str,
    payment_id: str,
    amount_cents: int,
    credits: int,
    approved_at: datetime,
) -> bool:
    """Send a payment receipt email on approved purchase. Never raises to callers."""
    if not settings.smtp_host:
        logger.info(
            "SMTP not configured; skipping payment receipt email",
            extra={"payment_id": payment_id, "credits": credits},
        )
        return False

    msg = EmailMessage()
    msg["Subject"] = f"Recibo VidMotion — {credits} créditos aprovados"
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    msg.set_content(
        (
            f"Seu pagamento foi aprovado!\n\n"
            f"ID do pagamento: {payment_id}\n"
            f"Valor pago: {format_brl_from_cents(amount_cents)}\n"
            f"Créditos adicionados: {credits}\n"
            f"Aprovado em: {approved_at.isoformat()}\n\n"
            f"Obrigado por usar o VidMotion."
        )
    )
    try:
        await asyncio.to_thread(_send_smtp_sync, settings, msg)
        logger.info(
            "Payment receipt email sent",
            extra={"payment_id": payment_id},
        )
        return True
    except Exception as exc:
        logger.warning(
            "Failed to send payment receipt email",
            extra={"payment_id": payment_id, "error": str(exc)},
        )
        return False


async def send_failure_alert_email(
    settings: Settings,
    *,
    to_email: str,
    failure_rate: float,
    failed_count: int,
    total_count: int,
    window_minutes: int = 15,
) -> bool:
    """Send operational alert email when job failure rate exceeds 25% in 15 min."""
    if not to_email:
        return False
    if not settings.smtp_host:
        logger.warning(
            "SMTP not configured; failure rate alert logged only",
            extra={
                "failure_rate": round(failure_rate, 4),
                "failed_count": failed_count,
                "total_count": total_count,
            },
        )
        return False

    msg = EmailMessage()
    msg["Subject"] = (
        f"[ALERTA VidMotion] Taxa de falha {failure_rate * 100:.1f}% nos últimos {window_minutes} min"
    )
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    msg.set_content(
        (
            f"Alerta automático de observabilidade VidMotion:\n\n"
            f"Janela: últimos {window_minutes} minutos\n"
            f"Taxa de falha: {failure_rate * 100:.1f}% ({failed_count}/{total_count} execuções)\n"
            f"Limite configurado: 25%\n\n"
            f"Verifique /v1/admin/metrics e os logs do worker/RunPod."
        )
    )
    try:
        await asyncio.to_thread(_send_smtp_sync, settings, msg)
        logger.info(
            "Failure rate alert email sent",
            extra={"failure_rate": round(failure_rate, 4)},
        )
        return True
    except Exception as exc:
        logger.warning(
            "Failed to send failure rate alert email",
            extra={"error": str(exc)},
        )
        return False
