from __future__ import annotations

from collections.abc import AsyncIterator
import io
from typing import Any

import fakeredis.aioredis
from httpx import ASGITransport, AsyncClient
from PIL import Image
from PIL.PngImagePlugin import PngInfo
import pytest
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings
from app.main import create_app
from app.models import Base
from app.seeds import seed_packages, seed_templates


class InMemoryStorageService:
    """In-memory S3 double implementing StorageProtocol for fast deterministic tests."""

    def __init__(self, *, presigned_ttl_seconds: int = 900) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.presigned_ttl_seconds = presigned_ttl_seconds

    async def put_object(
        self,
        *,
        key: str,
        data: bytes,
        content_type: str,
    ) -> None:
        self.objects[key] = (data, content_type)

    async def get_object(self, *, key: str) -> bytes:
        return self.objects[key][0]

    async def head_object(self, *, key: str) -> bool:
        return key in self.objects

    async def delete_object(self, *, key: str) -> None:
        self.objects.pop(key, None)

    def generate_presigned_get_url(self, *, key: str) -> str:
        return (
            f"https://s3.test.local/vidmotion-media/{key}"
            f"?X-Amz-Algorithm=AWS4-HMAC-SHA256"
            f"&X-Amz-Expires={self.presigned_ttl_seconds}"
            f"&X-Amz-Signature=testsig"
        )

    def presign_read(self, key: str, ttl: int = 3600) -> str:
        url = (
            f"https://s3.test.local/vidmotion-media/{key}"
            f"?X-Amz-Algorithm=AWS4-HMAC-SHA256"
            f"&X-Amz-Expires={ttl}"
            f"&X-Amz-Signature=providerreadsig"
        )
        if len(url) >= 4096:
            raise ValueError("Presigned read URL exceeds 4096 characters")
        return url


class FakeArqPool:
    """Records enqueued arq jobs without requiring an external Redis worker."""

    def __init__(self) -> None:
        self.enqueued: list[dict[str, Any]] = []

    async def enqueue_job(
        self,
        function_name: str,
        *args: Any,
        _job_id: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        entry = {
            "function": function_name,
            "args": args,
            "job_id": _job_id,
            "kwargs": kwargs,
        }
        self.enqueued.append(entry)
        return entry

    async def aclose(self) -> None:
        return None


def make_jpeg_bytes(
    width: int = 640,
    height: int = 512,
    *,
    with_exif: bool = False,
    orientation: int | None = None,
) -> bytes:
    img = Image.new("RGB", (width, height), color=(32, 128, 220))
    buf = io.BytesIO()
    save_kwargs: dict[str, Any] = {"format": "JPEG", "quality": 90}
    if with_exif:
        exif = img.getexif()
        exif[271] = "TestCameraCorp"  # Make
        exif[272] = "ModelX"  # Model
        exif[305] = "SecretSoftware"  # Software
        if orientation is not None:
            exif[274] = orientation  # Orientation
        save_kwargs["exif"] = exif.tobytes()
    img.save(buf, **save_kwargs)
    return buf.getvalue()


def make_png_bytes(
    width: int = 512,
    height: int = 512,
    *,
    with_text_metadata: bool = False,
) -> bytes:
    img = Image.new("RGBA", (width, height), color=(15, 200, 120, 255))
    buf = io.BytesIO()
    if with_text_metadata:
        info = PngInfo()
        info.add_text("Author", "PrivateAuthor")
        info.add_text("Comment", "SensitiveComment")
        img.save(buf, format="PNG", pnginfo=info)
    else:
        img.save(buf, format="PNG")
    return buf.getvalue()


def make_webp_bytes(width: int = 512, height: int = 600) -> bytes:
    img = Image.new("RGB", (width, height), color=(210, 60, 90))
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=85)
    return buf.getvalue()


def make_gif_bytes(width: int = 512, height: int = 512) -> bytes:
    img = Image.new("RGB", (width, height), color=(100, 100, 100))
    buf = io.BytesIO()
    img.save(buf, format="GIF")
    return buf.getvalue()


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        app_env="test",
        service_name="api-test",
        log_level="WARNING",
        secret_key="test-secret-key-with-plenty-of-entropy-123456",
        cookie_secure=False,
        cookie_domain=None,
        cors_origins="http://localhost:3000",
        database_url="sqlite+aiosqlite:///:memory:",
        redis_url="redis://localhost:6379/0",
        rate_limit_uploads_per_hour=10,
        rate_limit_jobs_per_hour=5,
        s3_presigned_url_ttl_seconds=900,
        sse_heartbeat_seconds=0.5,
        age_gate_enabled=False,
    )


@pytest.fixture
async def app_env(test_settings: Settings) -> AsyncIterator[dict[str, Any]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    async with session_factory() as seed_session:
        await seed_templates(seed_session)
        await seed_packages(seed_session)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    storage = InMemoryStorageService(
        presigned_ttl_seconds=test_settings.s3_presigned_url_ttl_seconds
    )
    arq_pool = FakeArqPool()

    app = create_app(
        settings=test_settings,
        session_factory=session_factory,
        redis=fake_redis,
        arq_pool=arq_pool,
        storage=storage,
    )

    async with app.router.lifespan_context(app):
        yield {
            "app": app,
            "settings": test_settings,
            "session_factory": session_factory,
            "redis": fake_redis,
            "storage": storage,
            "arq_pool": arq_pool,
        }

    await fake_redis.aclose()
    await engine.dispose()


@pytest.fixture
async def client(app_env: dict[str, Any]) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app_env["app"])
    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as async_client:
        yield async_client


async def register_and_get_csrf(
    client: AsyncClient,
    *,
    email: str = "alice@example.com",
    password: str = "StrongPassword123!",
) -> tuple[dict[str, Any], str]:
    resp = await client.post(
        "/v1/auth/register",
        json={"email": email, "password": password},
    )
    assert resp.status_code == 201, resp.text
    csrf_token = client.cookies.get("vidmotion_csrf")
    assert csrf_token
    return resp.json(), csrf_token
