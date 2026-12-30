from __future__ import annotations

import json
from typing import Any
import uuid

import httpx
from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.ml.compiler import compile_prompt as compile_5block
from app.ml.frame_checklist import ChecklistResult
from app.ml.frame_fit import (
    FramingTooCloseError,
    build_body_desc,
    compute_source_fit,
    compute_source_fit_from_bbox,
    describe_body_from_person,
    ensure_base_frame_for_fit,
    needs_base_frame,
)
from app.models import Job, Template, User
from app.pipeline import advance
from app.prompt_compiler import compile_prompt as compile_legacy
from app.providers.video import (
    FalVideoProvider,
    RunPodVideoProvider,
    VideoGenerationResult,
)
from tests.conftest import make_jpeg_bytes, register_and_get_csrf
from tests.test_m2a import FakeDeepStrip


def test_compute_source_fit_thresholds() -> None:
    # > 40% -> close
    assert compute_source_fit(410, 1000) == "close"
    assert compute_source_fit_from_bbox([100, 100, 500, 550], 1000) == "close"
    # < 15% -> full_body
    assert compute_source_fit(140, 1000) == "full_body"
    assert compute_source_fit_from_bbox([100, 100, 220, 240], 1000) == "full_body"
    # 15%..40% -> medium
    assert compute_source_fit(150, 1000) == "medium"
    assert compute_source_fit(400, 1000) == "medium"
    assert compute_source_fit_from_bbox([100, 100, 350, 350], 1000) == "medium"


@pytest.mark.parametrize(
    ("source_fit", "frame_fit", "expect_base_frame"),
    [
        # 6 casos principais da matriz source_fit × frame_fit
        ("close", "close", False),
        ("close", "medium", True),
        ("close", "full_body", True),
        ("medium", "close", False),
        ("medium", "medium", False),
        ("medium", "full_body", True),
        # Casos full_body (sempre mais aberto ou igual)
        ("full_body", "close", False),
        ("full_body", "medium", False),
        ("full_body", "full_body", False),
    ],
)
async def test_matrix_source_fit_x_frame_fit(
    source_fit: str,
    frame_fit: str,
    expect_base_frame: bool,
) -> None:
    assert needs_base_frame(source_fit, frame_fit) is expect_base_frame

    calls = {"builder": 0, "checklist": 0}

    async def fake_builder(**kwargs: Any) -> bytes:
        calls["builder"] += 1
        return b"SYNTH_3_4_BASE_FRAME"

    async def fake_checklist(cand: bytes, ref: bytes) -> ChecklistResult:
        calls["checklist"] += 1
        return ChecklistResult(
            passed=True,
            face_distance=0.22,
            laplacian_var=200.0,
            min_side_px=768,
            clip_margin=0.25,
            reasons=(),
        )

    out_bytes, attempts = await ensure_base_frame_for_fit(
        source_bytes=b"RAW_SRC",
        source_fit=source_fit,
        template_frame_fit=frame_fit,
        body_desc=build_body_desc(gender="mulher", build="porte médio", skin_tone="pele clara", hair="cabelo castanho"),
        base_frame_builder=fake_builder,
        checklist_fn=fake_checklist,
        max_attempts=2,
    )

    if expect_base_frame:
        assert out_bytes == b"SYNTH_3_4_BASE_FRAME"
        assert attempts == 1
        assert calls["builder"] == 1
        assert calls["checklist"] == 1
    else:
        assert out_bytes is None
        assert attempts == 0
        assert calls["builder"] == 0
        assert calls["checklist"] == 0


async def test_framing_too_close_fails_twice_and_blocks_with_422(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """Caso de bloqueio: foto close-up + template full_body, checklist falha 2x -> HTTP 422."""
    user_data, csrf = await register_and_get_csrf(client, email="fit_block@example.com")
    headers = {"X-CSRF-Token": csrf}

    # DeepStrip returns a single person with close-up bbox (height 500/1000 = 50% > 40% -> close)
    class CloseUpDeepStrip(FakeDeepStrip):
        async def analyze_image_v3(self, image_url: str) -> list[dict[str, Any]]:
            return [
                {
                    "id": "p-close",
                    "bbox": [200, 100, 700, 600],
                    "age": 27,
                    "gender": "female",
                    "build": "porte médio",
                    "skin_tone": "pele clara",
                    "hair": "cabelo castanho",
                }
            ]

    builder_calls = 0

    async def fake_builder(**kwargs: Any) -> bytes:
        nonlocal builder_calls
        builder_calls += 1
        return b"BAD_BASE_FRAME"

    async def always_fail_checklist(cand: bytes, ref: bytes) -> ChecklistResult:
        return ChecklistResult(
            passed=False,
            face_distance=0.62,
            laplacian_var=80.0,
            min_side_px=512,
            clip_margin=0.01,
            reasons=("face_distance",),
        )

    app_env["app"].state.deepstrip = CloseUpDeepStrip()
    app_env["app"].state.base_frame_builder = fake_builder
    app_env["app"].state.frame_checker = always_fail_checklist

    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("close.jpg", make_jpeg_bytes(600, 1000), "image/jpeg")},
    )
    assert up.status_code == 201
    source_key = up.json()["key"]

    async with app_env["session_factory"]() as db:
        tpl = (
            await db.execute(select(Template).where(Template.slug == "doggy-pov"))
        ).scalar_one()
        assert tpl.frame_fit == "full_body"
        tpl_id = tpl.id
        u = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        credits_before = u.credits

    resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": source_key,
            "mode": "template",
            "template_id": tpl_id,
            "consent": True,
        },
    )
    assert resp.status_code == 422, resp.text
    assert "fechada demais" in resp.json()["detail"].lower()
    assert builder_calls == 2

    # Zero credits charged on 422 block
    async with app_env["session_factory"]() as db:
        u = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        assert u.credits == credits_before


def test_body_desc_traits_and_compiler_deduplicates_leading_gender() -> None:
    desc = describe_body_from_person(
        {
            "gender": "female",
            "build": "porte atlético",
            "skin_tone": "pele morena",
            "hair": "cabelo cacheado escuro",
        }
    )
    assert desc == "mulher porte atlético, pele morena, cabelo cacheado escuro"

    # 5-block compiler strips redundant 'mulher' before {body_desc}
    pos, _ = compile_5block(
        {
            "block_1": "bloco 1",
            "block_2": "mulher {body_desc}",
            "block_3": "bloco 3",
            "block_4": "bloco 4",
            "block_5": "bloco 5",
        },
        desc,
    )
    assert "mulher mulher" not in pos.lower()
    assert "mulher porte atlético, pele morena, cabelo cacheado escuro" in pos

    # Legacy compiler also strips redundant 'mulher'
    legacy = compile_legacy(
        mode="template",
        prompt_base="plano médio, mulher {body_desc} sorrindo",
        body_desc=desc,
        append_suffix=False,
    )
    assert "mulher mulher" not in legacy.prompt.lower()
    assert "plano médio, mulher porte atlético, pele morena, cabelo cacheado escuro sorrindo" == legacy.prompt


async def test_video_providers_always_request_3_4_aspect_ratio() -> None:
    seen_fal: list[dict[str, Any]] = []
    seen_rp: list[dict[str, Any]] = []

    def fal_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            seen_fal.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, json={"request_id": "req-1"})
        if req.url.path.endswith("/status"):
            return httpx.Response(200, json={"status": "COMPLETED"})
        return httpx.Response(200, json={"video": {"url": "https://cdn.test/v.mp4"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(fal_handler)) as hc:
        fal = FalVideoProvider(api_key="k", http_client=hc)
        await fal.generate_video(
            image_url="https://img.test/a.jpg",
            prompt="p",
            negative_prompt="n",
            duration=5,
            resolution="480p",
            seed=42,
        )
    assert seen_fal[0]["aspect_ratio"] == "3:4"

    def rp_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            seen_rp.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, json={"id": "rp-1"})
        return httpx.Response(
            200,
            json={"status": "COMPLETED", "output": {"video_url": "https://cdn.test/v.mp4"}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(rp_handler)) as hc:
        rp = RunPodVideoProvider(api_key="k", endpoint_id="ep", http_client=hc)
        await rp.generate_video(
            image_url="https://img.test/a.jpg",
            prompt="p",
            negative_prompt="n",
            duration=5,
            resolution="480p",
            seed=42,
        )
    assert seen_rp[0]["input"]["aspect_ratio"] == "3:4"


async def test_reanimate_rebuild_base_frame_runs_build_base_frame_again(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    user_data, csrf = await register_and_get_csrf(client, email="reanimate_fit@example.com")
    headers = {"X-CSRF-Token": csrf}

    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("p.jpg", make_jpeg_bytes(600, 800), "image/jpeg")},
    )
    source_key = up.json()["key"]

    # Create parent job with an existing result_frame_key
    async with app_env["session_factory"]() as db:
        tpl = (await db.execute(select(Template).where(Template.slug == "doggy-pov"))).scalar_one()
        parent = Job(
            user_id=uuid.UUID(user_data["id"]),
            mode="template",
            template_id=tpl.id,
            source_key=source_key,
            source_fit="close",
            body_desc="mulher porte médio, pele clara, cabelo castanho",
            result_frame_key=source_key,
            status="ready",
            current_step="ready",
        )
        db.add(parent)
        await db.commit()
        parent_id = parent.id

    r_rean = await client.post(
        f"/v1/jobs/{parent_id}/reanimate",
        headers=headers,
        json={"rebuild_base_frame": True, "duration_s": 5, "resolution": "480p"},
    )
    assert r_rean.status_code == 201, r_rean.text
    new_jid = uuid.UUID(r_rean.json()["job_id"])

    rebuild_calls = 0

    async def fake_builder(**kwargs: Any) -> bytes:
        nonlocal rebuild_calls
        rebuild_calls += 1
        return make_jpeg_bytes(768, 1024)

    class FakeVid:
        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            return VideoGenerationResult(
                provider_id="vid-re",
                video_url="runpod://inline",
                video_bytes=b"\x00\x00\x00\x18ftypmp42rebuilt",
            )

    out = await advance(
        new_jid,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=FakeDeepStrip(),
        video_provider=FakeVid(),
        base_frame_builder=fake_builder,
    )
    assert out["status"] == "ready"
    assert rebuild_calls == 1


async def test_edit_provider_runpod_skips_deepstrip_completely(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    """When edit_provider='runpod', template jobs skip DeepStrip (0 DeepStrip credits)
    and run directly on RunPod GPU even if DeepStrip is out of credits."""
    from app.providers.deepstrip import ProviderOutOfCreditsError

    user_data, csrf = await register_and_get_csrf(client, email="rp_direct@example.com")
    headers = {"X-CSRF-Token": csrf}

    class OutOfCreditsDeepStrip(FakeDeepStrip):
        async def analyze_persons(self, image_url: str) -> list[dict[str, Any]]:
            raise ProviderOutOfCreditsError("DeepStrip 402")

        async def submit_undress_v3(self, **kwargs: Any) -> str:
            raise ProviderOutOfCreditsError("DeepStrip 402")

    up = await client.post(
        "/v1/uploads",
        headers=headers,
        files={"file": ("p.jpg", make_jpeg_bytes(600, 800), "image/jpeg")},
    )
    source_key = up.json()["key"]

    async with app_env["session_factory"]() as db:
        u = (await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))).scalar_one()
        u.credits = 50
        tpl = (await db.execute(select(Template).where(Template.slug == "doggy-pov"))).scalar_one()
        tpl_id = tpl.id
        await db.commit()

    # Simulate production settings with edit_provider='runpod'
    app_env["settings"].app_env = "production"
    app_env["settings"].edit_provider = "runpod"
    app_env["app"].state.deepstrip = OutOfCreditsDeepStrip()

    r_job = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": source_key,
            "mode": "template",
            "template_id": tpl_id,
            "consent": True,
        },
    )
    assert r_job.status_code == 201, r_job.text
    jid = uuid.UUID(r_job.json()["job_id"])

    seen_recreate: list[bool] = []

    class FakeRunPodVid:
        async def generate_video(self, **kwargs: Any) -> VideoGenerationResult:
            seen_recreate.append(bool(kwargs.get("recreate_scene", False)))
            return VideoGenerationResult(
                provider_id="rp-direct-1",
                video_url="runpod://inline",
                video_bytes=b"\x00\x00\x00\x18ftypmp42runpod",
            )

    out = await advance(
        jid,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=OutOfCreditsDeepStrip(),
        video_provider=FakeRunPodVid(),
        edit_provider="runpod",
    )
    assert out["status"] == "ready"
    assert seen_recreate == [True]
