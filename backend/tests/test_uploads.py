from __future__ import annotations

import io
import re

from httpx import AsyncClient
from PIL import Image

from tests.conftest import (
    make_gif_bytes,
    make_jpeg_bytes,
    make_png_bytes,
    make_webp_bytes,
    register_and_get_csrf,
)


async def test_upload_jpeg_strips_exif_and_transposes_orientation(
    client: AsyncClient,
    app_env: dict,
) -> None:
    user, csrf = await register_and_get_csrf(client, email="exif@example.com")

    # 800x600 with EXIF Orientation=6 (rotate 90 CW -> should become 600x800)
    raw = make_jpeg_bytes(800, 600, with_exif=True, orientation=6)
    resp = await client.post(
        "/v1/uploads",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("original-camera-name.jpg", raw, "image/jpeg")},
    )
    assert resp.status_code == 201, resp.text
    key = resp.json()["key"]

    pattern = re.compile(
        rf"^uploads/{re.escape(user['id'])}/"
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.jpg$"
    )
    assert pattern.match(key), f"Unexpected key format: {key}"

    stored_bytes, content_type = app_env["storage"].objects[key]
    assert content_type == "image/jpeg"

    with Image.open(io.BytesIO(stored_bytes)) as cleaned:
        assert cleaned.format == "JPEG"
        assert cleaned.size == (600, 800)
        assert len(cleaned.getexif()) == 0


async def test_upload_png_and_webp_succeed_and_strip_metadata(
    client: AsyncClient,
    app_env: dict,
) -> None:
    _, csrf = await register_and_get_csrf(client, email="formats@example.com")

    png_raw = make_png_bytes(512, 600, with_text_metadata=True)
    png_resp = await client.post(
        "/v1/uploads",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("sample.png", png_raw, "image/png")},
    )
    assert png_resp.status_code == 201
    png_key = png_resp.json()["key"]
    assert png_key.endswith(".png")
    stored_png, _ = app_env["storage"].objects[png_key]
    with Image.open(io.BytesIO(stored_png)) as img:
        assert "Author" not in img.info
        assert "Comment" not in img.info

    webp_raw = make_webp_bytes(600, 512)
    webp_resp = await client.post(
        "/v1/uploads",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("sample.webp", webp_raw, "image/webp")},
    )
    assert webp_resp.status_code == 201
    assert webp_resp.json()["key"].endswith(".webp")


async def test_upload_rejects_invalid_files_with_422(
    client: AsyncClient,
    app_env: dict,
) -> None:
    _, csrf = await register_and_get_csrf(client, email="invalid@example.com")
    headers = {"X-CSRF-Token": csrf}

    # 1. GIF format (unsupported)
    gif_resp = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("anim.gif", make_gif_bytes(), "image/gif")},
    )
    assert gif_resp.status_code == 422

    # 2. Disguised plain text
    txt_resp = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("fake.jpg", b"not an image at all", "image/jpeg")},
    )
    assert txt_resp.status_code == 422

    # 3. Shorter side < 512px
    small_resp = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("small.jpg", make_jpeg_bytes(1024, 511), "image/jpeg")},
    )
    assert small_resp.status_code == 422

    # 4. Empty file
    empty_resp = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("empty.jpg", b"", "image/jpeg")},
    )
    assert empty_resp.status_code == 422

    # 5. Oversized (> 12 MB)
    oversized = b"\xff\xd8\xff" + (b"\x00" * (12 * 1024 * 1024 + 10))
    big_resp = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("huge.jpg", oversized, "image/jpeg")},
    )
    assert big_resp.status_code == 422

    # Nothing should have been stored in S3
    assert len(app_env["storage"].objects) == 0


async def test_upload_requires_csrf_and_enforces_rate_limit_10_per_hour(
    client: AsyncClient,
) -> None:
    _, csrf = await register_and_get_csrf(client, email="ratelimit@example.com")
    img_bytes = make_jpeg_bytes(512, 512)

    # Missing CSRF -> 403
    no_csrf = await client.post(
        "/v1/uploads",
        files={"file": ("ok.jpg", img_bytes, "image/jpeg")},
    )
    assert no_csrf.status_code == 403

    # 10 uploads allowed
    for i in range(10):
        resp = await client.post(
            "/v1/uploads",
            headers={"X-CSRF-Token": csrf},
            files={"file": (f"img-{i}.jpg", img_bytes, "image/jpeg")},
        )
        assert resp.status_code == 201, f"Upload {i+1} failed: {resp.text}"

    # 11th upload blocked with 429
    blocked = await client.post(
        "/v1/uploads",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("img-11.jpg", img_bytes, "image/jpeg")},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1
