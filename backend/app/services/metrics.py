from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import JobMetric
from app.services.email import send_failure_alert_email

logger = logging.getLogger(__name__)

# RunPod A40 ServerlessFlex ~$0.40/hr => ~$0.000111/sec
A40_USD_PER_SECOND = 0.000111
FAILURE_RATE_ALERT_THRESHOLD = 0.25


def percentile(values: list[int], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return float(ordered[idx])


def record_job_metric(
    db: AsyncSession,
    *,
    job_id: uuid.UUID,
    phase: str,
    cold_start_ms: int,
    gpu_ms: int,
    provider: str,
    outcome: str,
) -> JobMetric:
    metric = JobMetric(
        job_id=job_id,
        phase=phase,
        cold_start_ms=max(0, int(cold_start_ms)),
        gpu_ms=max(0, int(gpu_ms)),
        provider=provider,
        outcome=outcome,
    )
    db.add(metric)
    return metric


async def compute_admin_metrics(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = now or datetime.now(timezone.utc)
    cutoff_15m = ref_now - timedelta(minutes=15)

    rows = list((await db.execute(select(JobMetric))).scalars().all())
    cold_starts = [int(r.cold_start_ms) for r in rows]
    gpu_times = [int(r.gpu_ms) for r in rows]

    by_phase: dict[str, dict[str, Any]] = {}
    for r in rows:
        bucket = by_phase.setdefault(
            r.phase,
            {"total": 0, "failed": 0, "failure_rate": 0.0},
        )
        bucket["total"] += 1
        if r.outcome != "ok":
            bucket["failed"] += 1
    for bucket in by_phase.values():
        total = bucket["total"]
        bucket["failure_rate"] = round(bucket["failed"] / total, 4) if total else 0.0

    gpu_ms_avg = round(sum(gpu_times) / len(gpu_times), 2) if gpu_times else 0.0
    estimated_cost_usd_per_clip = round((gpu_ms_avg / 1000.0) * A40_USD_PER_SECOND, 5)

    recent_15m = [
        r
        for r in rows
        if (
            r.created_at.replace(tzinfo=timezone.utc)
            if r.created_at.tzinfo is None
            else r.created_at
        )
        >= cutoff_15m
    ]
    recent_total = len(recent_15m)
    recent_failed = sum(1 for r in recent_15m if r.outcome != "ok")
    recent_rate = round(recent_failed / recent_total, 4) if recent_total else 0.0

    return {
        "total_metrics": len(rows),
        "cold_start_p50_ms": percentile(cold_starts, 50),
        "cold_start_p95_ms": percentile(cold_starts, 95),
        "gpu_ms_avg": gpu_ms_avg,
        "gpu_ms_p95": percentile(gpu_times, 95),
        "failure_rate_by_phase": by_phase,
        "estimated_cost_usd_per_clip": estimated_cost_usd_per_clip,
        "last_15m_total": recent_total,
        "last_15m_failed": recent_failed,
        "last_15m_failure_rate": recent_rate,
        "alert_triggered": recent_total > 0 and recent_rate > FAILURE_RATE_ALERT_THRESHOLD,
    }


async def check_failure_rate_and_alert(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    alert_sender: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    async with session_factory() as db:
        summary = await compute_admin_metrics(db, now=now)

    sent = False
    if summary["alert_triggered"] and settings.alert_email:
        sender = alert_sender or send_failure_alert_email
        sent = bool(
            await sender(
                settings,
                to_email=settings.alert_email,
                failure_rate=summary["last_15m_failure_rate"],
                failed_count=summary["last_15m_failed"],
                total_count=summary["last_15m_total"],
                window_minutes=15,
            )
        )
    return {
        "alert_triggered": summary["alert_triggered"],
        "alert_sent": sent,
        "last_15m_failure_rate": summary["last_15m_failure_rate"],
    }
