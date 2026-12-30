from __future__ import annotations

import json
from typing import Any
import uuid

import httpx
from httpx import AsyncClient
import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import CreditLedger, Job, Template, User
from app.pipeline import advance
from app.prompt_compiler import (
    MANUAL_PROMPT_MAX_CHARS,
    NEGATIVE_PROMPT,
    PROMPT_SUFFIX,
    compile_prompt,
)
from app.providers.deepstrip import (
    PermanentError,
    ProviderOutOfCreditsError,
    RetryableProviderError,
)
from app.providers.video import (
    FAL_VIDEO_MODEL_ID,
    FalVideoProvider,
    RunPodVideoProvider,
    VideoGenerationResult,
    create_video_provider,
)
from tests.conftest import make_jpeg_bytes, register_and_get_csrf
from tests.test_m2a import FakeDeepStrip


class FakeVideoProvider:
    """Deterministic VideoProviderProtocol double for pipeline tests."""

    def __init__(self, *, mp4_bytes: bytes = b"\x00\x00\x00\x18ftypmp42fakevideo") -> None:
        self.mp4_bytes = mp4_bytes
        self.calls: list[dict[str, Any]] = []
        self.side_effects: list[Exception | VideoGenerationResult] = []

    async def generate_video(
        self,
        *,
        image_url: str,
        prompt: str,
        negative_prompt: str,
        duration: int,
        resolution: str = "480p",
        seed: int,
    ) -> VideoGenerationResult:
        self.calls.append(
            {
                "image_url": image_url,
                "prompt": prompt,
                "negative_prompt": negative_prompt,
                "duration": duration,
                "resolution": resolution,
                "seed": seed,
            }
        )
        if self.side_effects:
            effect = self.side_effects.pop(0)
            if isinstance(effect, Exception):
                raise effect
            return effect
        return VideoGenerationResult(
            provider_id="fal-req-123",
            video_url="https://v3b.fal.media/files/out.mp4",
            video_bytes=self.mp4_bytes,
            content_type="video/mp4",
        )


async def _upload_sample(client: AsyncClient, csrf: str) -> str:
    resp = await client.post(
        "/v1/uploads",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("photo.jpg", make_jpeg_bytes(600, 600), "image/jpeg")},
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["key"])


def test_prompt_compiler_template_and_manual_truncation() -> None:
    compiled = compile_prompt(
        mode="template",
        prompt_base="POV de cima, mulher {body_desc} deitada de costas, pernas abertas",
        body_desc="female",
    )
    assert "mulher female deitada de costas" in compiled.prompt
    assert compiled.prompt.endswith(PROMPT_SUFFIX)
    assert compiled.negative_prompt == NEGATIVE_PROMPT

    # Empty body_desc does not leave double spaces
    compiled_empty = compile_prompt(
        mode="template",
        prompt_base="POV de cima, mulher {body_desc} deitada de costas",
        body_desc=None,
    )
    assert "  " not in compiled_empty.prompt
    assert "mulher deitada de costas" in compiled_empty.prompt

    # Manual mode truncates at MANUAL_PROMPT_MAX_CHARS
    long_prompt = "a" * (MANUAL_PROMPT_MAX_CHARS + 150)
    compiled_manual = compile_prompt(
        mode="manual",
        user_prompt=long_prompt,
    )
    prefix = compiled_manual.prompt.removesuffix(f", {PROMPT_SUFFIX}")
    assert len(prefix) == MANUAL_PROMPT_MAX_CHARS
    assert compiled_manual.negative_prompt == NEGATIVE_PROMPT


async def test_fal_video_provider_http_queue_flow_and_error_mapping() -> None:
    assert FAL_VIDEO_MODEL_ID == "fal-ai/wan/v2.2-a14b/image-to-video"

    captured_submit: dict[str, Any] = {}
    poll_states = ["IN_QUEUE", "IN_PROGRESS", "COMPLETED"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == f"/{FAL_VIDEO_MODEL_ID}":
            assert request.headers["Authorization"] == "Key test-fal-key"
            captured_submit.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "request_id": "req-abc-1",
                    "status": "IN_QUEUE",
                    "status_url": f"https://queue.fal.test/{FAL_VIDEO_MODEL_ID}/requests/req-abc-1/status",
                    "response_url": f"https://queue.fal.test/{FAL_VIDEO_MODEL_ID}/requests/req-abc-1",
                },
            )
        if request.url.path.endswith("/status"):
            assert request.headers["Authorization"] == "Key test-fal-key"
            return httpx.Response(200, json={"status": poll_states.pop(0)})
        if request.url.path.endswith("/requests/req-abc-1"):
            assert request.headers["Authorization"] == "Key test-fal-key"
            return httpx.Response(
                200,
                json={
                    "video": {
                        "url": "https://cdn.fal.test/video.mp4",
                        "content_type": "video/mp4",
                    }
                },
            )
        if request.url.host == "cdn.fal.test":
            assert "Authorization" not in request.headers
            return httpx.Response(200, content=b"\x00\x00\x00\x18ftypmp42data")
        return httpx.Response(404)

    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        provider = FalVideoProvider(
            api_key="test-fal-key",
            queue_base_url="https://queue.fal.test",
            http_client=http_client,
            sleep_fn=no_sleep,
        )
        res = await provider.generate_video(
            image_url="https://b2.test/out/frame.jpg?sig=1",
            prompt="compiled prompt text",
            negative_prompt=NEGATIVE_PROMPT,
            duration=5,
            resolution="480p",
            seed=424242,
        )

    assert res.provider_id == "req-abc-1"
    assert res.video_bytes.startswith(b"\x00\x00\x00\x18ftypmp42")
    assert captured_submit == {
        "image_url": "https://b2.test/out/frame.jpg?sig=1",
        "prompt": "compiled prompt text",
        "negative_prompt": NEGATIVE_PROMPT,
        "num_frames": 81,
        "frames_per_second": 16,
        "resolution": "480p",
        "aspect_ratio": "3:4",
        "seed": 424242,
        "enable_safety_checker": False,
        "enable_output_safety_checker": False,
    }

    # Verify error mappings
    def err_handler(request: httpx.Request) -> httpx.Response:
        code = int(request.url.path.split("/")[-1]) if request.url.path.split("/")[-1].isdigit() else 500
        return httpx.Response(code, json={"detail": "error"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as http_client:
        p500 = FalVideoProvider(
            api_key="k",
            model_id="500",
            queue_base_url="https://queue.fal.test",
            http_client=http_client,
            sleep_fn=no_sleep,
        )
        with pytest.raises(RetryableProviderError):
            await p500.generate_video(
                image_url="https://b2.test/f.jpg",
                prompt="p",
                negative_prompt="n",
                duration=5,
                seed=1,
            )

        p402 = FalVideoProvider(
            api_key="k",
            model_id="402",
            queue_base_url="https://queue.fal.test",
            http_client=http_client,
            sleep_fn=no_sleep,
        )
        with pytest.raises(ProviderOutOfCreditsError):
            await p402.generate_video(
                image_url="https://b2.test/f.jpg",
                prompt="p",
                negative_prompt="n",
                duration=5,
                seed=1,
            )

        p422 = FalVideoProvider(
            api_key="k",
            model_id="422",
            queue_base_url="https://queue.fal.test",
            http_client=http_client,
            sleep_fn=no_sleep,
        )
        with pytest.raises(PermanentError) as perm:
            await p422.generate_video(
                image_url="https://b2.test/f.jpg",
                prompt="p",
                negative_prompt="n",
                duration=5,
                seed=1,
            )
        assert perm.value.code == "bad_image"


def test_create_video_provider_factory() -> None:
    s_empty = Settings(fal_key="", video_provider="fal")
    assert create_video_provider(s_empty) is None

    s_fal = Settings(fal_key="test-key", video_provider="fal")
    provider = create_video_provider(s_fal)
    assert isinstance(provider, FalVideoProvider)

    s_rp = Settings(
        runpod_api_key="rp-key",
        runpod_endpoint_id="ep-123",
        video_provider="runpod",
    )
    rp_provider = create_video_provider(s_rp)
    assert isinstance(rp_provider, RunPodVideoProvider)

    s_bad = Settings(fal_key="test-key", video_provider="unknown")
    with pytest.raises(ValueError):
        create_video_provider(s_bad)


async def test_runpod_video_provider_and_reanimate_skips_deepstrip(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    poll_states = ["IN_QUEUE", "COMPLETED"]

    def rp_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/ep-xyz/run":
            assert request.headers["Authorization"] == "Bearer rp-secret"
            return httpx.Response(200, json={"id": "rp-job-1", "status": "IN_QUEUE"})
        if request.url.path == "/ep-xyz/status/rp-job-1":
            st = poll_states.pop(0)
            if st == "COMPLETED":
                return httpx.Response(
                    200,
                    json={"status": "COMPLETED", "output": {"video_url": "https://cdn.rp.test/v.mp4"}},
                )
            return httpx.Response(200, json={"status": st})
        if request.url.host == "cdn.rp.test":
            return httpx.Response(200, content=b"\x00\x00\x00\x18ftypmp42rp")
        return httpx.Response(404)

    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(rp_handler)) as hc:
        rp = RunPodVideoProvider(
            api_key="rp-secret",
            endpoint_id="ep-xyz",
            api_base_url="https://api.runpod.test",
            http_client=hc,
            sleep_fn=no_sleep,
        )
        res = await rp.generate_video(
            image_url="https://b2.test/frame.jpg",
            prompt="explicit uncensored prompt",
            negative_prompt="blurry",
            duration=5,
            resolution="480p",
            seed=7,
        )
        assert res.provider_id == "rp-job-1"
        assert res.video_bytes.endswith(b"rp")

    # Test /v1/jobs/{id}/reanimate skips DeepStrip completely (0 DeepStrip calls)
    _, csrf = await register_and_get_csrf(client, email="reanim@example.com")
    headers = {"X-CSRF-Token": csrf}
    key = await _upload_sample(client, csrf)
    create_resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={"source_key": key, "consent": True},
    )
    parent_id = uuid.UUID(create_resp.json()["job_id"])

    fake_ds = FakeDeepStrip()
    await advance(
        parent_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
    )
    assert len(fake_ds.v3_submit_calls) == 1

    reanim = await client.post(
        f"/v1/jobs/{parent_id}/reanimate",
        headers=headers,
        json={"prompt": "slow push-in camera, warm lighting", "resolution": "480p", "duration_s": 5},
    )
    assert reanim.status_code == 201, reanim.text
    child_id = uuid.UUID(reanim.json()["job_id"])

    fake_vid = FakeVideoProvider()
    outcome = await advance(
        child_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
    )
    assert outcome["status"] == "ready"
    # DeepStrip was NOT called again!
    assert len(fake_ds.v3_submit_calls) == 1
    assert len(fake_vid.calls) == 1


async def test_full_m2_pipeline_template_reaches_ready_with_seed_prompt_and_video(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    user_data, csrf = await register_and_get_csrf(client, email="fullm2@example.com")
    headers = {"X-CSRF-Token": csrf}

    # Grant 20 credits to the user and fetch the first template
    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.credits = 20
        tpl = (
            await db.execute(select(Template).where(Template.slug == "missionary-pov"))
        ).scalar_one()
        template_id = tpl.id
        await db.commit()

    key = await _upload_sample(client, csrf)
    create_resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": key,
            "mode": "template",
            "template_id": template_id,
            "consent": True,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    job_id = uuid.UUID(create_resp.json()["job_id"])

    fake_ds = FakeDeepStrip()
    fake_vid = FakeVideoProvider()

    outcome = await advance(
        job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
    )
    assert outcome["status"] == "ready"
    assert outcome["current_step"] == "ready"
    assert outcome["result_frame_key"].startswith("out/")
    assert outcome["result_video_key"].startswith("out/")
    assert outcome["result_video_key"].endswith("/video.mp4")

    # Video provider received presign_read (TTL 3600) of the output frame
    assert len(fake_vid.calls) == 1
    assert "X-Amz-Expires=3600" in fake_vid.calls[0]["image_url"]
    assert fake_vid.calls[0]["resolution"] == "480p"
    assert fake_vid.calls[0]["duration"] == 5
    assert PROMPT_SUFFIX in fake_vid.calls[0]["prompt"]
    assert 0 <= fake_vid.calls[0]["seed"] <= 2**31 - 1

    # Verify DB fields + API retrieval (Acceptance #1 & #6)
    detail = await client.get(f"/v1/jobs/{job_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "ready"
    assert body["video_seed"] == fake_vid.calls[0]["seed"]
    assert body["compiled_prompt"] == fake_vid.calls[0]["prompt"]
    assert "X-Amz-Expires=900" in body["result_video_url"]
    assert "X-Amz-Expires=900" in body["result_frame_url"]
    assert body["credits_held"] == 10

    # User credits were debited by 10
    me = await client.get("/v1/me")
    assert me.json()["credits"] == 10

    # Idempotency: second advance() does nothing
    second = await advance(
        job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
    )
    assert second["status"] == "ready"
    assert len(fake_vid.calls) == 1


async def test_video_provider_down_retries_twice_moves_to_needs_review_and_refunds(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    user_data, csrf = await register_and_get_csrf(client, email="vidfail@example.com")
    headers = {"X-CSRF-Token": csrf}

    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        user.credits = 10
        tpl = (
            await db.execute(select(Template).where(Template.slug == "doggy-pov"))
        ).scalar_one()
        template_id = tpl.id
        await db.commit()

    key = await _upload_sample(client, csrf)
    create_resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": key,
            "mode": "template",
            "template_id": template_id,
            "consent": True,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    job_id = uuid.UUID(create_resp.json()["job_id"])

    fake_ds = FakeDeepStrip()
    fake_vid = FakeVideoProvider()
    fake_vid.side_effects = [
        RetryableProviderError("fal 503"),
        RetryableProviderError("fal 503"),
        RetryableProviderError("fal 503"),
    ]
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    outcome = await advance(
        job_id,
        session_factory=app_env["session_factory"],
        storage=app_env["storage"],
        redis=app_env["redis"],
        deepstrip=fake_ds,
        video_provider=fake_vid,
        sleep_fn=fake_sleep,
    )
    assert outcome["status"] == "needs_review"
    assert outcome["error_code"] == "video_provider_error"
    assert len(fake_vid.calls) == 3  # 1 initial + 2 retries
    assert sleeps == [5, 20]

    # Credit must be refunded back to 10 with hold (-10) and refund (+10) in ledger
    async with app_env["session_factory"]() as db:
        user = (
            await db.execute(select(User).where(User.id == uuid.UUID(user_data["id"])))
        ).scalar_one()
        job = (await db.execute(select(Job).where(Job.id == job_id))).scalar_one()
        ledger = list(
            (
                await db.execute(
                    select(CreditLedger)
                    .where(CreditLedger.job_id == job_id)
                    .order_by(CreditLedger.id.asc())
                )
            )
            .scalars()
            .all()
        )
        assert user.credits == 10
        assert job.credits_held == 0
        assert [entry.delta for entry in ledger] == [-10, 10]


async def test_create_job_with_template_rejects_insufficient_credits_with_402(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    _, csrf = await register_and_get_csrf(client, email="nocredits@example.com")
    headers = {"X-CSRF-Token": csrf}

    async with app_env["session_factory"]() as db:
        tpl = (
            await db.execute(select(Template).where(Template.slug == "cowgirl"))
        ).scalar_one()
        template_id = tpl.id

    key = await _upload_sample(client, csrf)
    resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": key,
            "mode": "template",
            "template_id": template_id,
            "consent": True,
        },
    )
    assert resp.status_code == 402
    assert len(app_env["arq_pool"].enqueued) == 0


async def test_recreate_scene_long_raw_prompt_skips_deepstrip_and_persists_scene_frame(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    import base64

    _, csrf = await register_and_get_csrf(client, email="scene2stage@example.com")
    headers = {"X-CSRF-Token": csrf}
    key = await _upload_sample(client, csrf)

    long_prompt = (
        "Cinematic wide shot on a tropical beach at sunset, golden hour warm rim lighting, "
        "gentle ocean breeze moving hair, slow dolly forward camera tracking the person walking "
        "along the shoreline, photorealistic 35mm film look, shallow depth of field. "
        + ("Detailed background palm trees and waves. " * 25)
    )
    assert 900 < len(long_prompt) <= 2500

    resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": key,
            "mode": "manual",
            "user_prompt": long_prompt,
            "params": {
                "resolution": "480p",
                "duration_s": 5,
                "raw_prompt": True,
                "recreate_scene": True,
                "identity_strength": 0.8,
                "negative_prompt": "blurry, watermark",
            },
            "consent": True,
        },
    )
    assert resp.status_code == 201, resp.text
    job_id = uuid.UUID(resp.json()["job_id"])

    scene_png_b64 = base64.b64encode(make_jpeg_bytes(600, 600)).decode("ascii")
    captured_inputs: list[dict[str, Any]] = []

    def rp_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/run"):
            import json as _json

            captured_inputs.append(_json.loads(request.content.decode("utf-8"))["input"])
            return httpx.Response(200, json={"id": "rp-scene-1", "status": "IN_QUEUE"})
        if request.method == "GET" and "/status/rp-scene-1" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "id": "rp-scene-1",
                    "status": "COMPLETED",
                    "output": {
                        "video_base64": base64.b64encode(b"\x00\x00\x00\x18ftypmp42scene").decode("ascii"),
                        "scene_frame_base64": scene_png_b64,
                    },
                },
            )
        return httpx.Response(404)

    async def no_sleep(_: float) -> None:
        return None

    fake_ds = FakeDeepStrip()
    async with httpx.AsyncClient(transport=httpx.MockTransport(rp_handler)) as hc:
        rp = RunPodVideoProvider(
            api_key="rp-secret",
            endpoint_id="ep-scene",
            api_base_url="https://api.runpod.test",
            http_client=hc,
            sleep_fn=no_sleep,
        )
        outcome = await advance(
            job_id,
            session_factory=app_env["session_factory"],
            storage=app_env["storage"],
            redis=app_env["redis"],
            deepstrip=fake_ds,
            video_provider=rp,
        )

    assert outcome["status"] == "ready"
    # DeepStrip was completely skipped (0 calls)
    assert len(fake_ds.v3_submit_calls) == 0
    assert len(captured_inputs) == 1
    sent = captured_inputs[0]
    assert sent["recreate_scene"] is True
    assert sent["identity_strength"] == 0.8
    assert sent["negative_prompt"] == "blurry, watermark"
    # Raw prompt sent verbatim without PROMPT_SUFFIX
    assert PROMPT_SUFFIX not in sent["prompt"]
    assert "tropical beach at sunset" in sent["prompt"]
    # New generated scene frame was saved to B2 under out/
    assert outcome["result_frame_key"].startswith("out/")
    assert outcome["result_video_key"].endswith("/video.mp4")


async def test_runpod_video_swap_head_and_face_skips_deepstrip(
    client: AsyncClient,
    app_env: dict[str, Any],
) -> None:
    import base64

    _, csrf = await register_and_get_csrf(client, email="rpswap@example.com")
    headers = {"X-CSRF-Token": csrf}
    face_key = await _upload_sample(client, csrf)

    # Upload a tiny synthetic MP4 directly into storage
    vid_key = f"uploads/{face_key.split('/')[1]}/{uuid.uuid4()}.mp4"
    await app_env["storage"].put_object(
        key=vid_key,
        data=b"\x00\x00\x00\x18ftypmp42refvideo",
        content_type="video/mp4",
    )

    resp = await client.post(
        "/v1/jobs",
        headers=headers,
        json={
            "source_key": vid_key,
            "mode": "head_swap_video",
            "user_prompt": "seamless natural head and hair integration, warm lighting",
            "params": {
                "provider": "runpod",
                "video_key": vid_key,
                "face_key": face_key,
                "trim_start": 0,
                "trim_end": 5,
                "enhance_face": True,
                "negative_prompt": "pasted head, seam",
                "denoise_strength": 0.45,
            },
            "consent": True,
        },
    )
    assert resp.status_code == 201, resp.text
    job_id = uuid.UUID(resp.json()["job_id"])

    captured: list[dict[str, Any]] = []

    def rp_swap_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/run"):
            captured.append(json.loads(request.content.decode("utf-8"))["input"])
            return httpx.Response(200, json={"id": "rp-swap-1", "status": "IN_QUEUE"})
        if request.method == "GET" and "/status/rp-swap-1" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "id": "rp-swap-1",
                    "status": "COMPLETED",
                    "output": {
                        "video_base64": base64.b64encode(
                            b"\x00\x00\x00\x18ftypmp42swapped"
                        ).decode("ascii"),
                        "swap_mode": "head_swap",
                    },
                },
            )
        return httpx.Response(404)

    async def no_sleep(_: float) -> None:
        return None

    fake_ds = FakeDeepStrip()
    async with httpx.AsyncClient(transport=httpx.MockTransport(rp_swap_handler)) as hc:
        rp = RunPodVideoProvider(
            api_key="rp-secret",
            endpoint_id="ep-swap",
            api_base_url="https://api.runpod.test",
            http_client=hc,
            sleep_fn=no_sleep,
        )
        outcome = await advance(
            job_id,
            session_factory=app_env["session_factory"],
            storage=app_env["storage"],
            redis=app_env["redis"],
            deepstrip=fake_ds,
            video_provider=rp,
        )

    assert outcome["status"] == "ready"
    assert outcome["result_video_key"].endswith("/video.mp4")
    assert len(fake_ds.v3_submit_calls) == 0
    assert len(captured) == 1
    assert captured[0]["task"] == "video_swap"
    assert captured[0]["swap_mode"] == "head_swap"
    assert captured[0]["enhance_face"] is True
    assert captured[0]["prompt"] == "seamless natural head and hair integration, warm lighting"
    assert captured[0]["negative_prompt"] == "pasted head, seam"
    assert captured[0]["denoise_strength"] == 0.45
