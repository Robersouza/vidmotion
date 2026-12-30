from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

JobStatus = Literal[
    "queued",
    "running",
    "needs_person_choice",
    "awaiting_frame_approval",
    "needs_review",
    "ready",
    "failed",
    "expired",
    "cancelled",
]
JobMode = Literal[
    "template",
    "manual",
    "undress_still",
    "undress_video",
    "face_swap_photo",
    "face_swap_video",
    "head_swap_video",
    "animate_photo",
]

SOURCE_KEY_PATTERN = re.compile(
    r"^(uploads/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
    r"|templates/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})"
    r"\.(jpg|png|webp|mp4|mov|webm)$"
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
    role: str = "user"
    plan: str = "free"


class LogoutResponse(BaseModel):
    status: Literal["logged_out"] = "logged_out"


class UploadResponse(BaseModel):
    key: str


class TemplateItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    name_pt: str
    category: str = "geral"
    frame_fit: Literal["full_body", "medium", "close"] = "medium"
    duration_s: int
    credit_cost: int
    tags: list[str] = Field(default_factory=list)
    badge: str | None = None
    likes_count: int = 0
    liked: bool = False
    favorited: bool = False
    preview_key: str | None = None
    preview_url: str | None = None
    reference_video_key: str | None = None
    prompt_base: str | None = None
    verified: bool = False
    generation_count: int = 0
    success_rate: float | None = None


class TemplateAdminCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=2, max_length=80, pattern=r"^[a-z0-9-]+$")
    name_pt: str = Field(min_length=2, max_length=120)
    prompt_base: str = Field(min_length=5, max_length=1200)
    negative_prompt: str | None = Field(default=None, max_length=1000)
    duration_s: int = Field(default=5, ge=3, le=10)
    credit_cost: int = Field(default=10, ge=0, le=1000)
    tags: list[str] = Field(default_factory=list)
    badge: str | None = Field(default=None, max_length=24)
    preview_key: str | None = Field(default=None, max_length=512)
    reference_video_key: str | None = Field(default=None, max_length=512)
    is_active: bool = True


class TemplateAdminUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name_pt: str | None = Field(default=None, min_length=2, max_length=120)
    prompt_base: str | None = Field(default=None, min_length=5, max_length=1200)
    negative_prompt: str | None = Field(default=None, max_length=1000)
    duration_s: int | None = Field(default=None, ge=3, le=10)
    credit_cost: int | None = Field(default=None, ge=0, le=1000)
    tags: list[str] | None = None
    badge: str | None = Field(default=None, max_length=24)
    preview_key: str | None = Field(default=None, max_length=512)
    reference_video_key: str | None = Field(default=None, max_length=512)
    is_active: bool | None = None


class AdminMediaUploadResponse(BaseModel):
    key: str
    url: str
    media_type: Literal["image", "video"]


class TemplateInteractionResponse(BaseModel):
    template_id: int
    liked: bool
    favorited: bool
    likes_count: int


class GalleryItem(BaseModel):
    id: UUID
    key: str
    url: str
    media_type: Literal["image", "video"]
    filename: str | None = None
    created_at: datetime


class AnimationTemplateItem(BaseModel):
    id: int
    name: str
    name_pt: str | None = None
    duration_seconds: int = 5
    price: int = 7
    price_hd: int = 14
    undress_before_animation: bool = False
    preview_key: str | None = None
    preview_url: str | None = None
    thumbnail_url: str | None = None


class AnimationTemplatePreviewResponse(BaseModel):
    template_id: int
    preview_key: str
    preview_url: str


class DeepStripBalanceResponse(BaseModel):
    credits: int


class FaceSwapVideoAnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    video_key: str = Field(min_length=1, max_length=512)
    preview: bool = False
    version: str | None = None

    @field_validator("video_key", mode="after")
    @classmethod
    def _validate_video_key(cls, value: str) -> str:
        cleaned = value.strip()
        if not SOURCE_KEY_PATTERN.match(cleaned):
            raise ValueError("Invalid video_key format")
        return cleaned


class FaceSwapVideoAnalyzeResponse(BaseModel):
    price: float
    duration: float


class DetectedPerson(BaseModel):
    id: str
    bbox: list[float] = Field(default_factory=list)
    age: float | None = None
    gender: str = ""


class JobCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_key: str = Field(min_length=1, max_length=512)
    mode: JobMode = "template"
    template_id: int | None = None
    user_prompt: str | None = Field(default=None, max_length=2500)
    params: dict[str, Any] = Field(default_factory=dict)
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


class JobRegenerateResponse(BaseModel):
    job_id: UUID
    status: JobStatus
    result_frame_url: str | None = None


class JobReanimateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str | None = Field(default=None, max_length=2500)
    negative_prompt: str | None = Field(default=None, max_length=1000)
    resolution: Literal["480p", "720p"] = "480p"
    duration_s: int = Field(default=5, ge=3, le=10)
    recreate_scene: bool = False
    scene_prompt: str | None = Field(default=None, max_length=2500)
    identity_strength: float = Field(default=0.75, ge=0.3, le=1.0)
    raw_prompt: bool = True
    rebuild_base_frame: bool = False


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
    source_fit: Literal["full_body", "medium", "close"] | None = None
    estimated_age: float | None = None
    face_distance: float | None = None
    consent_at: datetime | None = None
    credits_held: int = 0
    frame_reject_count: int = 0
    video_seed: int | None = None
    compiled_prompt: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    steps: dict[str, Any] = Field(default_factory=dict)
    result_frame_url: str | None = None
    result_video_url: str | None = None
    discarded_key: str | None = None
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


PaymentMethodKind = Literal["pix", "card"]
PaymentStatusKind = Literal["pending", "approved", "rejected", "refunded"]


class PackageItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name_pt: str
    credits: int
    price_cents: int


class PaymentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    package_id: int = Field(ge=1)
    payment_method: PaymentMethodKind = "pix"
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    # Required only when payment_method == "card"
    card_token: str | None = Field(default=None, min_length=4, max_length=256)
    payment_method_id: str | None = Field(default=None, min_length=2, max_length=64)
    installments: int = Field(default=1, ge=1, le=12)


class PaymentCreateResponse(BaseModel):
    payment_id: UUID
    provider: str
    provider_payment_id: str | None
    status: PaymentStatusKind
    amount_cents: int
    credits: int
    idempotency_key: str
    qr_code: str | None = None
    qr_code_base64: str | None = None
    ticket_url: str | None = None


class PaymentItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    package_id: int | None
    provider: str
    provider_payment_id: str | None
    amount_cents: int
    credits: int
    status: PaymentStatusKind
    idempotency_key: str
    created_at: datetime
    approved_at: datetime | None


class PaymentListResponse(BaseModel):
    items: list[PaymentItem]
    total: int
