from __future__ import annotations

from datetime import datetime
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

JobStatus = Literal[
    "queued",
    "running",
    "needs_person_choice",
    "needs_review",
    "ready",
    "failed",
]
JobMode = Literal["template", "manual"]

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


class TemplateItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    name_pt: str
    duration_s: int
    credit_cost: int


class DetectedPerson(BaseModel):
    id: str
    bbox: list[float]
    age: float | None = None
    gender: str = ""


class JobCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_key: str = Field(min_length=1, max_length=512)
    mode: JobMode = "template"
    template_id: int | None = None
    user_prompt: str | None = Field(default=None, max_length=600)
    consent: bool

    @field_validator("source_key", mode="after")
    @classmethod
    def _validate_source_key(cls, value: str) -> str:
        cleaned = value.strip()
        if not SOURCE_KEY_PATTERN.match(cleaned):
            raise ValueError("Invalid source_key format")
        return cleaned

    @field_validator("consent", mode="after")
    @classmethod
    def _require_consent_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("Consent must be explicitly confirmed (consent=true).")
        return value


class JobCreateResponse(BaseModel):
    job_id: UUID
    status: JobStatus = "queued"
    error_code: str | None = None
    persons: list[DetectedPerson] | None = None


class JobSelectPersonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    person_id: str = Field(min_length=1, max_length=128)

    @field_validator("person_id", mode="after")
    @classmethod
    def _strip_person_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("person_id cannot be blank")
        return cleaned


class JobSelectPersonResponse(BaseModel):
    job_id: UUID
    status: JobStatus
    person_id: str


class JobItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    source_key: str
    source_url: str
    mode: JobMode = "template"
    template_id: int | None = None
    current_step: str = "uploaded"
    source_faces: int = 1
    person_id: str | None = None
    estimated_age: float | None = None
    consent_at: datetime | None = None
    credits_held: int = 0
    video_seed: int | None = None
    compiled_prompt: str | None = None
    result_frame_url: str | None = None
    result_video_url: str | None = None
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
