from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import quote

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "test", "staging", "production"] = "production"
    service_name: str = "api"
    log_level: str = "INFO"

    # Security & cookies
    secret_key: str = Field(
        default="dev-only-change-me-at-least-32-chars",
        min_length=16,
    )
    session_ttl_seconds: int = Field(default=604800, ge=300, le=2592000)
    cookie_secure: bool = True
    cookie_domain: str | None = None
    session_cookie_name: str = "vidmotion_session"
    csrf_cookie_name: str = "vidmotion_csrf"
    csrf_header_name: str = "X-CSRF-Token"

    # CORS
    cors_origins: str = "http://localhost:3000"

    # Rate limits
    rate_limit_uploads_per_hour: int = Field(default=10, ge=1, le=10000)
    rate_limit_jobs_per_hour: int = Field(default=5, ge=1, le=10000)

    # Database (accepts explicit DATABASE_URL or split POSTGRES_* vars from Coolify)
    database_url: str = ""
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "vidmotion"
    postgres_user: str = "vidmotion"
    postgres_password: str = "changeme_dev_only"

    # Redis (accepts explicit REDIS_URL or split REDIS_* vars from Coolify)
    redis_url: str = ""
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: str = ""

    # S3-compatible storage (Backblaze B2)
    s3_endpoint_url: str = ""
    s3_public_endpoint_url: str | None = None
    s3_region: str = "us-west-004"
    s3_bucket: str = "vidmotion-media"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_presigned_url_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    s3_provider_read_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    s3_addressing_style: Literal["auto", "path", "virtual"] = "path"

    # External inference providers (M2/M3/Fase A)
    deepstrip_key: str = ""
    deepstrip_base_url: str = "https://deepstrip.com"
    fal_key: str = ""
    runpod_api_key: str = ""
    runpod_endpoint_id: str = ""
    edit_provider: str = "runpod"
    video_provider: str = "fal"
    video_provider_fallback: str = ""
    age_gate_enabled: bool = True
    age_gate_timeout_seconds: float = Field(default=30.0, ge=1.0, le=120.0)
    frame_approval_required: bool = False
    qc_enabled: bool = False
    seed_count: int = Field(default=1, ge=1, le=2)
    interpolate: bool = False
    keep_warm_window: str = "09:00-23:00"
    keep_warm_tz: str = "America/Sao_Paulo"
    max_concurrent_gpu: int = Field(default=2, ge=1, le=16)

    # Payments (Fase B — Mercado Pago) & SMTP receipts
    mercadopago_access_token: str = ""
    mercadopago_webhook_secret: str = ""
    mercadopago_base_url: str = "https://api.mercadopago.com"
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "noreply@vidmotion.app"

    # Upload limits
    upload_max_bytes: int = Field(default=12 * 1024 * 1024, ge=1024)
    upload_video_max_bytes: int = Field(default=50 * 1024 * 1024, ge=1024)
    upload_video_max_duration_s: float = Field(default=30.0, ge=1.0, le=300.0)
    upload_video_probe_timeout_s: float = Field(default=10.0, ge=1.0, le=60.0)
    upload_min_dimension_px: int = Field(default=512, ge=1)
    upload_cache_ttl_seconds: int = Field(default=86400, ge=60)

    # SSE
    sse_heartbeat_seconds: float = Field(default=15.0, ge=0.5, le=60.0)

    # Observability
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = Field(default=0.1, ge=0.0, le=1.0)
    alert_email: str = ""

    @field_validator(
        "s3_endpoint_url",
        "s3_region",
        "s3_bucket",
        "s3_access_key_id",
        "s3_secret_access_key",
        "deepstrip_key",
        "deepstrip_base_url",
        "fal_key",
        "runpod_api_key",
        "runpod_endpoint_id",
        "edit_provider",
        "video_provider",
        "video_provider_fallback",
        "keep_warm_window",
        "keep_warm_tz",
        "mercadopago_access_token",
        "mercadopago_webhook_secret",
        "mercadopago_base_url",
        "smtp_host",
        "smtp_user",
        "smtp_password",
        "smtp_from",
        "alert_email",
        mode="before",
    )
    @classmethod
    def _strip_s3_strings(cls, value: str | None) -> str:
        return str(value).strip() if value is not None else ""

    @field_validator("cookie_domain", "s3_public_endpoint_url", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = str(value).strip()
        return stripped or None

    @model_validator(mode="after")
    def _resolve_connection_urls(self) -> Settings:
        if not self.database_url.strip():
            user = quote(self.postgres_user, safe="")
            password = quote(self.postgres_password, safe="")
            auth = f"{user}:{password}" if self.postgres_password else user
            self.database_url = (
                f"postgresql+asyncpg://{auth}@{self.postgres_host}:"
                f"{self.postgres_port}/{self.postgres_db}"
            )

        if not self.redis_url.strip():
            if self.redis_password:
                password = quote(self.redis_password, safe="")
                self.redis_url = (
                    f"redis://:{password}@{self.redis_host}:"
                    f"{self.redis_port}/{self.redis_db}"
                )
            else:
                self.redis_url = (
                    f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"
                )

        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [
            origin.strip().rstrip("/")
            for origin in self.cors_origins.split(",")
            if origin.strip()
        ]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
