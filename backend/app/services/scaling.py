from __future__ import annotations

from datetime import datetime, time as dt_time, timezone
import logging
from typing import Any
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)

HIGH_PRIORITY_PLANS = frozenset({"pro", "high", "enterprise"})
HIGH_PRIORITY_QUEUE = "arq:queue:high"
DEFAULT_QUEUE = "arq:queue"


def queue_for_user_plan(plan: str | None, role: str | None = None) -> str:
    """Route high-plan/admin users to the priority arq queue."""
    if (role or "").lower() == "admin" or (plan or "").lower() in HIGH_PRIORITY_PLANS:
        return HIGH_PRIORITY_QUEUE
    return DEFAULT_QUEUE


def _parse_hhmm(value: str) -> dt_time:
    hh, mm = value.strip().split(":", 1)
    return dt_time(hour=int(hh), minute=int(mm))


def desired_warm_workers(
    *,
    window: str = "09:00-23:00",
    now: datetime | None = None,
    tz_name: str = "America/Sao_Paulo",
) -> int:
    """Return 1 warm worker inside KEEP_WARM_WINDOW (e.g. 09:00-23:00), 0 outside."""
    cleaned = (window or "").strip()
    if not cleaned or "-" not in cleaned:
        return 0
    start_s, end_s = cleaned.split("-", 1)
    start_t = _parse_hhmm(start_s)
    end_t = _parse_hhmm(end_s)

    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    try:
        local_dt = ref.astimezone(ZoneInfo(tz_name))
    except Exception:
        local_dt = ref
    current_t = local_dt.time()

    if start_t <= end_t:
        in_window = start_t <= current_t < end_t
    else:
        in_window = current_t >= start_t or current_t < end_t
    return 1 if in_window else 0


async def sync_runpod_keep_warm(
    *,
    api_key: str,
    endpoint_id: str,
    window: str = "09:00-23:00",
    tz_name: str = "America/Sao_Paulo",
    now: datetime | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Adjust RunPod Serverless `workersMin` between 1 (inside window) and 0 (outside)."""
    target_min = desired_warm_workers(window=window, now=now, tz_name=tz_name)
    if not api_key or not endpoint_id:
        return {"updated": False, "workers_min": target_min}

    url = f"https://rest.runpod.io/v1/endpoints/{endpoint_id}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {"workersMin": target_min}
    try:
        if http_client is not None:
            resp = await http_client.patch(url, headers=headers, json=payload, timeout=15.0)
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.patch(url, headers=headers, json=payload)
        ok = resp.status_code in (200, 204)
        logger.info(
            "Synced RunPod keep-warm workersMin",
            extra={"endpoint_id": endpoint_id, "workers_min": target_min, "ok": ok},
        )
        return {"updated": ok, "workers_min": target_min, "status_code": resp.status_code}
    except Exception as exc:
        logger.warning(
            "Failed to sync RunPod keep-warm",
            extra={"endpoint_id": endpoint_id, "error": str(exc)},
        )
        return {"updated": False, "workers_min": target_min}
