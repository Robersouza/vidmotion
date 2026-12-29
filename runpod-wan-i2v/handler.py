from __future__ import annotations

import base64
import io
import os
import tempfile
from typing import Any

import httpx
import numpy as np
from PIL import Image
import runpod
import torch
from diffusers import AutoencoderKLWan, WanImageToVideoPipeline
from diffusers.utils import export_to_video

# Default to open-weights Wan 2.2 5B (fast, ~24GB VRAM, uncensored).
# Can be overridden via WAN_MODEL_ID env var (e.g. Wan-AI/Wan2.1-I2V-14B-480P-Diffusers).
MODEL_ID = os.environ.get("WAN_MODEL_ID", "Wan-AI/Wan2.2-TI2V-5B-Diffusers")
CACHE_DIR = os.environ.get("HF_HOME", "/runpod-volume/hf-cache")

_PIPE: WanImageToVideoPipeline | None = None


def _get_pipeline() -> WanImageToVideoPipeline:
    global _PIPE
    if _PIPE is not None:
        return _PIPE

    os.makedirs(CACHE_DIR, exist_ok=True)
    vae = AutoencoderKLWan.from_pretrained(
        MODEL_ID,
        subfolder="vae",
        torch_dtype=torch.float32,
        cache_dir=CACHE_DIR,
    )
    pipe = WanImageToVideoPipeline.from_pretrained(
        MODEL_ID,
        vae=vae,
        torch_dtype=torch.bfloat16,
        cache_dir=CACHE_DIR,
    )
    pipe.to("cuda")
    _PIPE = pipe
    return pipe


def _compute_target_size(
    width: int,
    height: int,
    resolution: str,
) -> tuple[int, int]:
    max_area = 720 * 1280 if resolution == "720p" else 480 * 832
    aspect = width / max(1, height)
    mod = 16
    target_h = int(round(np.sqrt(max_area / aspect) / mod) * mod)
    target_w = int(round(target_h * aspect / mod) * mod)
    return max(256, target_w), max(256, target_h)


def handler(event: dict[str, Any]) -> dict[str, Any]:
    job_input = event.get("input") or {}
    image_url = str(job_input.get("image_url") or "").strip()
    prompt = str(job_input.get("prompt") or "").strip()
    negative_prompt = str(job_input.get("negative_prompt") or "").strip()
    duration = int(job_input.get("duration") or 5)
    resolution = str(job_input.get("resolution") or "480p")
    seed = job_input.get("seed")

    if not image_url:
        return {"error": "image_url is required"}
    if not prompt:
        return {"error": "prompt is required"}

    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        resp = client.get(image_url)
        resp.raise_for_status()
        image = Image.open(io.BytesIO(resp.content)).convert("RGB")

    target_w, target_h = _compute_target_size(image.width, image.height, resolution)
    image = image.resize((target_w, target_h), Image.Resampling.LANCZOS)

    fps = 16
    # Wan expects 4k + 1 frames (81 frames ~= 5s at 16fps)
    raw_frames = max(17, min(161, duration * fps + 1))
    num_frames = ((raw_frames - 1) // 4) * 4 + 1

    generator = torch.Generator(device="cuda")
    if seed is not None:
        generator = generator.manual_seed(int(seed))

    pipe = _get_pipeline()
    output = pipe(
        image=image,
        prompt=prompt,
        negative_prompt=negative_prompt or None,
        height=target_h,
        width=target_w,
        num_frames=num_frames,
        guidance_scale=5.0,
        num_inference_steps=30,
        generator=generator,
    )
    frames = output.frames[0]

    with tempfile.TemporaryDirectory(prefix="wan_out_") as tmpdir:
        mp4_path = os.path.join(tmpdir, "output.mp4")
        export_to_video(frames, mp4_path, fps=fps)
        with open(mp4_path, "rb") as f:
            video_b64 = base64.b64encode(f.read()).decode("ascii")

    return {
        "video_base64": video_b64,
        "width": target_w,
        "height": target_h,
        "num_frames": num_frames,
        "fps": fps,
    }


if __name__ == "__main__":
    runpod.serverless.start({"handler": handler})
