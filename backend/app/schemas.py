from __future__ import annotations

from datetime import datetime
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

JobStatus = Literal["queued", "running", "needs_review", "ready", "failed"]

SOURCE_KEY_PATTERN = re.compile(
    r"^uploads/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
    r"\.(jpg|png|webp)$"
)


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=10, max_length=128)

    @field_validator("email", mode="after")
    @classmethod
    def _normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email", mode="after")
    @classmethod
    def _normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    credits: int


class LogoutResponse(BaseModel):
    status: Literal["logged_out"] = "logged_out"


class UploadResponse(BaseModel):
    key: str


class JobCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_key: str = Field(min_length=1, max_length=512)

    @field_validator("source_key", mode="after")
    @classmethod
    def _validate_source_key(cls, value: str) -> str:
        cleaned = value.strip()
        if not SOURCE_KEY_PATTERN.match(cleaned):
            raise ValueError("Invalid source_key format")
        return cleaned


class JobCreateResponse(BaseModel):
    job_id: UUID


class JobItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    source_key: str
    source_url: str
    status: JobStatus
    error_code: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class JobListResponse(BaseModel):
    items: list[JobItem]
    total: int
    page: int
    limit: int
    has_next: bool
    next_cursor: str | None = None


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, str]
