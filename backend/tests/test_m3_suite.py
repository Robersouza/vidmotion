from __future__ import annotations

from typing import Any
import uuid

import httpx
from httpx import AsyncClient
from sqlalchemy import select

from app.models import Job, User
from app.pipeline import advance
from app.providers.deepstrip import DeepStripClient
from tests.conftest import make_jpeg_bytes, register_and_get_csrf
from tests.test_m2b import FakeVideoProvider


def make_mp4_bytes() -> bytes:
    return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64


class FakeFullDeepStrip:
    """In-memory double implementing every DeepStripProtocol method."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.balance = 420
        self.head_swap_states: list[dict[str, Any]] = [
            {"status": "completed", "result_url": "https://cdn.ds.test/headswap.mp4"}
        ]

    async def get_balance(self) -> int:
        self.calls.append("get_balance")
        return self.balance

    async def analyze_persons(self, image_url: str) -> list[dict[str, Any]]:
        self.calls.append("analyze_persons")
        return [{"id": "p-1", "bbox": [1.0, 2.0, 100.0, 200.0], "age": 26.0, "gender": "female"}]

    async def submit_undress_standard(self, *, source_image_b64: str) -> str:
        self.calls.append("submit_undress_standard")
        return "std-1"

    async def submit_undress_v3(
        self,
        *,
        image_url: str,
        person_id: str,
        person_gender: str | None = None,
        body_shape: str | None = None,
        boobs: str | None = None,
    ) -> str:
        self.calls.append("submit_undress_v3")
        return "v3-1"

    async def poll_undress_v3(self, undress_id: str) -> str:
        return f"https://cdn.ds.test/{undress_id}.jpg"

    async def regenerate_v3(self, undress_id: str) -> str | None:
        self.calls.append("regenerate_v3")
        return f"{undress_id}-regen"

    async def submit_undress_v2(
        self,
        *,
        source_image_b64: str,
        mask_b64: str | None = None,
        automask: bool = True,
        body_shape: str | None = None,
        boobs: str | None = None,
        hair: str | None = None,
    ) -> str:
        self.calls.append("submit_undress_v2")
        return "v2-1"

    async def submit_undress_video(
        self,
        *,
        source_image_b64: str | None = None,
        parent: str | None = None,
    ) -> str:
        self.calls.append("submit_undress_video")
        return "uvid-1"

    async def poll_undress_v1(self, undress_id: str, *, timeout: float | None = None) -> str:
        ext = "mp4" if undress_id.startswith("uvid") else "jpg"
        return f"https://cdn.ds.test/{undress_id}.{ext}"

    async def submit_undress_video_face_swap(self, *, undress_id: str) -> str:
        self.calls.append("submit_undress_video_face_swap")
        return "uvid-swap-1"

    async def poll_undress_video_face_swap(self, swap_id: str) -> str:
        return "https://cdn.ds.test/uvid-swapped.mp4"

    async def submit_face_swap_photo(
        self, *, image_b64: str, face_b64: str, mode: str = "face_swap"
    ) -> str:
        self.calls.append(f"submit_face_swap_photo:{mode}")
        return "fsp-1"

    async def poll_face_swap_photo(self, swap_id: str) -> str:
        return "https://cdn.ds.test/fsp-1.jpg"

    async def analyze_face_swap_video(
        self, *, video_url: str, preview: bool = False, version: str | None = None
    ) -> dict[str, Any]:
        self.calls.append("analyze_face_swap_video")
        return {"price": 4.0, "duration": 20.0}

    async def submit_face_swap_video(
        self, *, video_url: str, face_url: str, preview: bool = False, version: str | None = None
    ) -> str:
        self.calls.append("submit_face_swap_video")
        return "fsv-1"

    async def poll_face_swap_video(self, swap_id: str) -> str:
        return "https://cdn.ds.test/fsv-1.mp4"

    async def submit_head_swap_video(
        self, *, video_url: str, face_url: str, trim_start: float, trim_end: float, auto_start: bool = True
    ) -> dict[str, Any]:
        self.calls.append("submit_head_swap_video")
        return {"id": "hsv-1", "status": "analyzing"}

    async def get_head_swap_video(self, job_id: str) -> dict[str, Any]:
        return self.head_swap_states[0]

    async def select_head_swap_video_person(self, *, job_id: str, person_id: str) -> dict[str, Any]:
        self.calls.append(f"select_head_swap_video_person:{person_id}")
        return {"ok": True}

    async def start_head_swap_video(self, *, job_id: str) -> dict[str, Any]:
        self.calls.append("start_head_swap_video")
        return {"ok": True}

    async def retry_head_swap_video_analysis(self, *, job_id: str) -> dict[str, Any]:
        return {"ok": True}

    async def poll_head_swap_video(self, job_id: str) -> dict[str, Any]:
        if len(self.head_swap_states) > 1:
            return self.head_swap_states.pop(0)
        return self.head_swap_states[0]

    async def list_animation_templates(self) -> list[dict[str, Any]]:
        self.calls.append("list_animation_templates")
        return [
            {"id": 121, "name": "Missionary POV", "price": 7, "price_hd": 14, "undress_before_animation": True}
        ]

    async def submit_animation(
        self,
        *,
        source_image_data_uri: str | None = None,
        template_id: int,
        quality: str = "sd",
        parent_id: str | None = None,
        undress_before_animation: bool = False,
        image_url: str | None = None,
        person_id: str | None = None,
    ) -> str:
        self.calls.append(f"submit_animation:{template_id}:{quality}:{undress_before_animation}")
        return "anim-1"

    async def poll_animation(self, anim_id: str) -> str:
        return "https://cdn.ds.test/anim-1.mp4"

    async def download_image(self, url: str) -> bytes:
        return make_jpeg_bytes(600, 600)

    async def download_media(self, url: str) -> tuple[bytes, str]:
        if url.endswith(".mp4"):
            return make_mp4_bytes(), "video/mp4"
        return make_jpeg_bytes(600, 600), "image/jpeg"


async def test_video_upload_and_provider_endpoints(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    fake_ds = FakeFullDeepStrip()
    app_env["app"].state.deepstrip = fake_ds

    user_data, csrf = await register_and_get_csrf(client, email="m3admin@example.com")
    headers = {"X-CSRF-Token": csrf}

    # Non-admin blocked from DeepStrip balance
    forbidden = await client.get("/v1/providers/deepstrip/balance")
    assert forbidden.status_code == 403

    # Promote to admin -> balance succeeds
    async with app_env["session_factory"]() as db:
        u = (await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))).scalar_one()
        u.role = "admin"
        await db.commit()

    bal = await client.get("/v1/providers/deepstrip/balance")
    assert bal.status_code == 200
    assert bal.json() == {"credits": 420}

    # Animation templates endpoint
    anim_tpls = await client.get("/v1/providers/deepstrip/animation-templates")
    assert anim_tpls.status_code == 200
    assert anim_tpls.json()[0]["id"] == 121

    # Video upload rejects invalid bytes, accepts valid MP4
    bad_vid = await client.post(
        "/v1/uploads/video",
        headers=headers,
        files={"file": ("bad.mp4", b"not-a-video", "video/mp4")},
    )
    assert bad_vid.status_code == 422

    ok_vid = await client.post(
        "/v1/uploads/video",
        headers=headers,
        files={"file": ("ref.mp4", make_mp4_bytes(), "video/mp4")},
    )
    assert ok_vid.status_code == 201
    vid_key = ok_vid.json()["key"]
    assert vid_key.endswith(".mp4")

    # Face swap video analyze
    analyze = await client.post(
        "/v1/providers/deepstrip/face-swap-video/analyze",
        headers=headers,
        json={"video_key": vid_key},
    )
    assert analyze.status_code == 200
    assert analyze.json() == {"price": 4.0, "duration": 20.0}


async def test_all_deepstrip_modes_and_manual_fal_720p_pipeline(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    fake_ds = FakeFullDeepStrip()
    fake_vid = FakeVideoProvider()
    app_env["app"].state.deepstrip = fake_ds

    _, csrf = await register_and_get_csrf(client, email="m3modes@example.com")
    headers = {"X-CSRF-Token": csrf}

    # Allow enough jobs in this single test
    app_env["settings"].rate_limit_jobs_per_hour = 20

    img1 = (
        await client.post(
            "/v1/uploads",
            headers=headers,
            files={"file": ("a.jpg", make_jpeg_bytes(600, 600), "image/jpeg")},
        )
    ).json()["key"]
    face = (
        await client.post(
            "/v1/uploads",
            headers=headers,
            files={"file": ("face.jpg", make_jpeg_bytes(600, 600), "image/jpeg")},
        )
    ).json()["key"]
    vid = (
        await client.post(
            "/v1/uploads/video",
            headers=headers,
            files={"file": ("ref.mp4", make_mp4_bytes(), "video/mp4")},
        )
    ).json()["key"]

    # 1. Manual fal.ai I2V with 720p & 10s
    r_man = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": img1,
            "mode": "manual",
            "user_prompt": "movimento suave de câmera",
            "params": {"resolution": "720p", "duration_s": 10},
            "consent": True,
        },
    )
    assert r_man.status_code == 201
    res_man = await advance(
        r_man.json()["job_id"],
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
    )
    assert res_man["status"] == "ready"
    assert fake_vid.calls[-1]["resolution"] == "720p"
    assert fake_vid.calls[-1]["duration"] == 10

    # 2. Undress still v3 + free regenerate endpoint
    r_u3 = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": img1,
            "mode": "undress_still",
            "params": {"style": "premium_v3", "body_shape": "athletic", "boobs": "large"},
            "consent": True,
        },
    )
    assert r_u3.status_code == 201
    u3_id = r_u3.json()["job_id"]
    res_u3 = await advance(
        u3_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert res_u3["status"] == "ready"
    regen = await client.post(f"/v1/jobs/{u3_id}/regenerate", headers=headers)
    assert regen.status_code == 200
    assert regen.json()["result_frame_url"] is not None

    # 3. Undress video + free video face swap
    r_uvid = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": img1,
            "mode": "undress_video",
            "params": {"face_swap_after": True},
            "consent": True,
        },
    )
    assert r_uvid.status_code == 201
    res_uvid = await advance(
        r_uvid.json()["job_id"],
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert res_uvid["status"] == "ready"
    assert "submit_undress_video_face_swap" in fake_ds.calls

    # 4. Face/Head swap photo
    r_fsp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": img1,
            "mode": "face_swap_photo",
            "params": {"face_key": face, "swap_mode": "head_swap"},
            "consent": True,
        },
    )
    assert r_fsp.status_code == 201
    res_fsp = await advance(
        r_fsp.json()["job_id"],
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert res_fsp["status"] == "ready"
    assert "submit_face_swap_photo:head_swap" in fake_ds.calls

    # 5. Face swap video
    r_fsv = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": vid,
            "mode": "face_swap_video",
            "params": {"video_key": vid, "face_key": face},
            "consent": True,
        },
    )
    assert r_fsv.status_code == 201
    res_fsv = await advance(
        r_fsv.json()["job_id"],
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert res_fsv["status"] == "ready"
    assert res_fsv["result_video_key"].endswith("/video.mp4")

    # 6. Head swap video (including choosing_person -> POST /person -> completed)
    fake_ds.head_swap_states = [
        {
            "status": "choosing_person",
            "persons": [
                {"id": "hp-1", "bbox": [0, 0, 50, 50], "age": 25, "gender": "female"},
                {"id": "hp-2", "bbox": [60, 0, 110, 50], "age": 30, "gender": "male"},
            ],
        },
        {"status": "completed", "result_url": "https://cdn.ds.test/headswap.mp4"},
    ]
    r_hsv = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": vid,
            "mode": "head_swap_video",
            "params": {"video_key": vid, "face_key": face, "trim_start": 0, "trim_end": 5},
            "consent": True,
        },
    )
    assert r_hsv.status_code == 201
    hsv_id = r_hsv.json()["job_id"]
    first_hsv = await advance(
        hsv_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert first_hsv["status"] == "needs_person_choice"

    pick = await client.post(
        f"/v1/jobs/{hsv_id}/person",
        headers=headers,
        json={"person_id": "hp-2"},
    )
    assert pick.status_code == 200
    second_hsv = await advance(
        hsv_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert second_hsv["status"] == "ready"
    assert "select_head_swap_video_person:hp-2" in fake_ds.calls

    # 7. Animate photo (HD + undress_before_animation)
    r_anim = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": img1,
            "mode": "animate_photo",
            "params": {
                "animation_template_id": 121,
                "quality": "hd",
                "undress_before_animation": True,
            },
            "consent": True,
        },
    )
    assert r_anim.status_code == 201
    res_anim = await advance(
        r_anim.json()["job_id"],
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert res_anim["status"] == "ready"
    assert "submit_animation:121:hd:True" in fake_ds.calls


async def test_deepstrip_client_balance_and_animation_templates_http() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/balance":
            return httpx.Response(200, json={"credits": 120})
        if request.url.path == "/api/v1/animation_templates":
            return httpx.Response(
                200,
                json=[{"id": 100, "name": "Reverse Cowgirl", "price": 7, "price_hd": 14, "undress_before_animation": True}],
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        ds = DeepStripClient(api_key="k", base_url="https://ds.test", http_client=hc)
        assert await ds.get_balance() == 120
        tpls = await ds.list_animation_templates()
        assert tpls[0]["id"] == 100


async def test_public_templates_likes_favorites_and_reusable_gallery(
    client: AsyncClient,
) -> None:
    # Public catalog works without login
    pub = await client.get("/v1/templates/public")
    assert pub.status_code == 200
    assert len(pub.json()) == 5
    first_id = pub.json()[0]["id"]

    _, csrf = await register_and_get_csrf(client, email="gal@example.com")
    headers = {"X-CSRF-Token": csrf}

    # Toggle like & favorite
    like1 = await client.post(f"/v1/templates/{first_id}/like", headers=headers)
    assert like1.status_code == 200
    assert like1.json()["liked"] is True
    assert like1.json()["likes_count"] == 1

    fav1 = await client.post(f"/v1/templates/{first_id}/favorite", headers=headers)
    assert fav1.status_code == 200
    assert fav1.json()["favorited"] is True

    # Upload photo -> appears in GET /v1/gallery -> delete removes it
    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("selfie.jpg", make_jpeg_bytes(600, 600), "image/jpeg")},
    )
    assert up.status_code == 201

    gal = await client.get("/v1/gallery?media_type=image")
    assert gal.status_code == 200
    items = gal.json()
    assert len(items) == 1
    assert items[0]["media_type"] == "image"
    assert items[0]["filename"] == "selfie.jpg"

    del_resp = await client.delete(f"/v1/gallery/{items[0]['id']}", headers=headers)
    assert del_resp.status_code == 204
    assert (await client.get("/v1/gallery")).json() == []


async def test_admin_template_crud_and_media_upload(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    user_data, csrf = await register_and_get_csrf(client, email="catadmin@example.com")
    headers = {"X-CSRF-Token": csrf}

    # Non-admin rejected with 403
    denied = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json={
            "slug": "vip-scene",
            "name_pt": "Cena VIP",
            "prompt_base": "POV mulher {body_desc} cena vip",
        },
    )
    assert denied.status_code == 403

    # Promote to admin
    async with app_env["session_factory"]() as db:
        u = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        u.role = "admin"
        await db.commit()

    # Upload preview image & reference video to B2
    up_img = await client.post(
        "/v1/admin/templates/upload-media",
        headers=headers,
        files={"file": ("cover.jpg", make_jpeg_bytes(600, 600), "image/jpeg")},
    )
    assert up_img.status_code == 201
    assert up_img.json()["media_type"] == "image"
    preview_key = up_img.json()["key"]

    up_vid = await client.post(
        "/v1/admin/templates/upload-media",
        headers=headers,
        files={"file": ("ref.mp4", make_mp4_bytes(), "video/mp4")},
    )
    assert up_vid.status_code == 201
    assert up_vid.json()["media_type"] == "video"
    ref_key = up_vid.json()["key"]

    # Create template
    created = await client.post(
        "/v1/admin/templates",
        headers=headers,
        json={
            "slug": "vip-scene",
            "name_pt": "Cena VIP",
            "prompt_base": "POV mulher {body_desc} cena vip",
            "duration_s": 5,
            "credit_cost": 15,
            "tags": ["vip", "pov"],
            "badge": "hot",
            "preview_key": preview_key,
            "reference_video_key": ref_key,
        },
    )
    assert created.status_code == 201
    tpl_id = created.json()["id"]
    assert created.json()["preview_url"] is not None
    assert created.json()["reference_video_key"] == ref_key

    # Update template
    upd = await client.put(
        f"/v1/admin/templates/{tpl_id}",
        headers=headers,
        json={"name_pt": "Cena VIP Atualizada", "credit_cost": 12},
    )
    assert upd.status_code == 200
    assert upd.json()["name_pt"] == "Cena VIP Atualizada"
    assert upd.json()["credit_cost"] == 12

    # Delete template
    rm = await client.delete(f"/v1/admin/templates/{tpl_id}", headers=headers)
    assert rm.status_code == 204


async def test_webm_video_upload_accepted(client: AsyncClient) -> None:
    _, csrf = await register_and_get_csrf(client, email="webm@example.com")
    headers = {"X-CSRF-Token": csrf}
    webm_bytes = b"\x1a\x45\xdf\xa3" + b"\x00" * 64
    resp = await client.post(
        "/v1/uploads/video",
        headers=headers,
        files={"file": ("clip.webm", webm_bytes, "video/webm")},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["key"].endswith(".webm")


async def test_admin_animation_template_preview_upload_persists_in_list(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    fake_ds = FakeFullDeepStrip()
    app_env["app"].state.deepstrip = fake_ds

    user_data, csrf = await register_and_get_csrf(client, email="animprev@example.com")
    headers = {"X-CSRF-Token": csrf}

    # Non-admin rejected
    denied = await client.post(
        "/v1/providers/deepstrip/animation-templates/121/preview",
        headers=headers,
        files={"file": ("p.webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 64, "video/webm")},
    )
    assert denied.status_code == 403

    # Promote to admin and upload preview
    async with app_env["session_factory"]() as db:
        u = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        u.role = "admin"
        await db.commit()

    up = await client.post(
        "/v1/providers/deepstrip/animation-templates/121/preview",
        headers=headers,
        files={"file": ("p.webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 64, "video/webm")},
    )
    assert up.status_code == 201, up.text
    assert up.json()["preview_key"].endswith(".webm")

    # Listing animation templates now includes the persisted preview_url
    listed = await client.get("/v1/providers/deepstrip/animation-templates")
    assert listed.status_code == 200
    assert listed.json()[0]["preview_url"] is not None
