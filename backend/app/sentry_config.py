from __future__ import annotations

import logging

import sentry_sdk
from sentry_sdk.integrations.arq import ArqIntegration
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration

from app.config import Settings

logger = logging.getLogger(__name__)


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
        integrations=integrations,
    )
    logger.info(
        "Sentry initialized",
        extra={"environment": settings.app_env, "enable_arq": enable_arq},
    )
