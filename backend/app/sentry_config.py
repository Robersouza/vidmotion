from __future__ import annotations

import logging
import re
from typing import Any

import sentry_sdk
from sentry_sdk.integrations.arq import ArqIntegration
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration

from app.config import Settings

logger = logging.getLogger(__name__)

# Match any http/https URL containing a query string and strip `?query` completely
# so presigned S3/B2 signatures and tokens are never sent to Sentry.
_URL_WITH_QUERY_RE = re.compile(r"(https?://[^\s\"'<>?#]+)\?[^\s\"'<>#]+")


def scrub_signed_urls_in_value(value: Any) -> Any:
    if isinstance(value, str):
        return _URL_WITH_QUERY_RE.sub(r"\1", value)
    if isinstance(value, list):
        return [scrub_signed_urls_in_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(scrub_signed_urls_in_value(item) for item in value)
    if isinstance(value, dict):
        return {k: scrub_signed_urls_in_value(v) for k, v in value.items()}
    return value


def scrub_signed_urls_from_event(
    event: dict[str, Any],
    hint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sentry `before_send` hook stripping query strings from signed URLs."""
    _ = hint
    return scrub_signed_urls_in_value(event)


def init_sentry(settings: Settings, *, enable_arq: bool = False) -> None:
    if not settings.sentry_dsn:
        return

    integrations = [
        FastApiIntegration(),
        SqlalchemyIntegration(),
    ]
    if enable_arq:
        integrations.append(ArqIntegration())

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.app_env,
        traces_sample_rate=settings.sentry_traces_sample_rate,
        send_default_pii=False,
        before_send=scrub_signed_urls_from_event,
        integrations=integrations,
    )
    logger.info(
        "Sentry initialized",
        extra={"environment": settings.app_env, "enable_arq": enable_arq},
    )
