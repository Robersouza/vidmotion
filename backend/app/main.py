from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import importlib.util
import logging
import time
from typing import Any
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.db import create_engine_and_sessionmaker
from app.logging_config import configure_logging, request_id_ctx
from app.ml.age_gate import estimate_age
from app.providers.deepstrip import DeepStripClient, DeepStripProtocol
from app.providers.mercadopago import MercadoPagoClient, MercadoPagoProtocol
from app.redis_client import create_arq_pool, create_redis_client
from app.routers import admin, auth, health, jobs, payments, providers, share, templates, uploads
from app.sentry_config import init_sentry
from app.storage import S3StorageService, StorageProtocol

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    redis: Redis | None = None,
    arq_pool: Any | None = None,
    storage: StorageProtocol | None = None,
    deepstrip: DeepStripProtocol | None = None,
    age_gate: Any | None = None,
    mercadopago: MercadoPagoProtocol | None = None,
    email_sender: Any | None = None,
) -> FastAPI:
    app_settings = settings or get_settings()
    configure_logging(
        level=app_settings.log_level,
        service_name=app_settings.service_name,
    )
    init_sentry(app_settings, enable_arq=False)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        owned_engine = None
        owned_redis = None
        owned_arq = None

        application.state.settings = app_settings

        if session_factory is not None:
            application.state.session_factory = session_factory
        else:
            owned_engine, sf = create_engine_and_sessionmaker(app_settings)
            application.state.session_factory = sf

        if redis is not None:
            application.state.redis = redis
        else:
            owned_redis = create_redis_client(app_settings)
            application.state.redis = owned_redis

        if arq_pool is not None:
            application.state.arq_pool = arq_pool
        else:
            owned_arq = await create_arq_pool(app_settings)
            application.state.arq_pool = owned_arq

        if storage is not None:
            application.state.storage = storage
        else:
            application.state.storage = S3StorageService(app_settings)

        if deepstrip is not None:
            application.state.deepstrip = deepstrip
        elif app_settings.deepstrip_key:
            application.state.deepstrip = DeepStripClient(
                api_key=app_settings.deepstrip_key,
                base_url=app_settings.deepstrip_base_url,
            )
        else:
            application.state.deepstrip = None

        if age_gate is not None:
            application.state.age_gate = age_gate
        elif app_settings.age_gate_enabled:
            has_ml = (
                importlib.util.find_spec("numpy") is not None
                and importlib.util.find_spec("insightface") is not None
            )
            if has_ml:
                application.state.age_gate = estimate_age
            else:
                logger.warning(
                    "Local age gate skipped: numpy/insightface not installed in API runtime"
                )
                application.state.age_gate = None
        else:
            application.state.age_gate = None

        if mercadopago is not None:
            application.state.mercadopago = mercadopago
        elif app_settings.mercadopago_access_token:
            application.state.mercadopago = MercadoPagoClient(
                access_token=app_settings.mercadopago_access_token,
                base_url=app_settings.mercadopago_base_url,
            )
        else:
            application.state.mercadopago = None

        application.state.email_sender = email_sender

        logger.info(
            "API application ready",
            extra={"environment": app_settings.app_env},
        )
        try:
            yield
        finally:
            if owned_arq is not None:
                await owned_arq.aclose()
            if owned_redis is not None:
                await owned_redis.aclose()
            if owned_engine is not None:
                await owned_engine.dispose()
            logger.info("API application shut down")

    application = FastAPI(
        title="VidMotion API",
        version="0.1.0",
        docs_url="/docs" if app_settings.app_env != "production" else None,
        redoc_url="/redoc" if app_settings.app_env != "production" else None,
        openapi_url="/openapi.json" if app_settings.app_env != "production" else None,
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def request_context_and_security_headers(
        request: Request,
        call_next: Any,
    ) -> Any:
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_ctx.set(req_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.exception(
                "Unhandled request exception",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": duration_ms,
                },
            )
            request_id_ctx.reset(token)
            return JSONResponse(
                status_code=500,
                content={"detail": "Internal server error."},
                headers={"X-Request-ID": req_id},
            )

        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

        logger.info(
            "HTTP request completed",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        request_id_ctx.reset(token)
        return response

    application.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", app_settings.csrf_header_name],
    )

    application.include_router(health.router)
    application.include_router(auth.router)
    application.include_router(uploads.router)
    application.include_router(templates.router)
    application.include_router(providers.router)
    application.include_router(jobs.router)
    application.include_router(payments.router)
    application.include_router(admin.router)
    application.include_router(share.router)

    return application


app = create_app()
