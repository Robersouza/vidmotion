from __future__ import annotations

import base64
import gc
import io
import os
import tempfile
from typing import Any

import httpx
import numpy as np
from PIL import Image
import runpod
import torch
from diffusers import (
    AutoencoderKLWan,
    DPMSolverMultistepScheduler,
    StableDiffusionXLPipeline,
    WanImageToVideoPipeline,
)
from diffusers.utils import export_to_video
from transformers import CLIPVisionModelWithProjection

# Stage 2: Open-weights Wan 2.2 5B I2V (fast, ~24GB VRAM, no safety filter).
MODEL_ID = os.environ.get("WAN_MODEL_ID", "Wan-AI/Wan2.2-TI2V-5B-Diffusers")
# Stage 1 (optional recreate_scene=True): Open-weights photorealistic SDXL + IP-Adapter Face.
SCENE_MODEL_ID = os.environ.get("SCENE_MODEL_ID", "SG161222/RealVisXL_V5.0")
IP_ADAPTER_REPO = os.environ.get("IP_ADAPTER_REPO", "h94/IP-Adapter")
IP_ADAPTER_WEIGHT = os.environ.get(
    "IP_ADAPTER_WEIGHT", "ip-adapter-plus-face_sdxl_vit-h.safetensors"
)
CACHE_DIR = os.environ.get("HF_HOME", "/runpod-volume/hf-cache")

_WAN_PIPE: WanImageToVideoPipeline | None = None
_SCENE_PIPE: StableDiffusionXLPipeline | None = None


def _free_cuda() -> None:
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _get_wan_pipeline() -> WanImageToVideoPipeline:
    global _WAN_PIPE, _SCENE_PIPE
    if _SCENE_PIPE is not None:
        _SCENE_PIPE.to("cpu")
        _free_cuda()

    if _WAN_PIPE is None:
        os.makedirs(CACHE_DIR, exist_ok=True)
        vae = AutoencoderKLWan.from_pretrained(
            MODEL_ID,
            subfolder="vae",
            torch_dtype=torch.float32,
            cache_dir=CACHE_DIR,
        )
        _WAN_PIPE = WanImageToVideoPipeline.from_pretrained(
            MODEL_ID,
            vae=vae,
            torch_dtype=torch.bfloat16,
            cache_dir=CACHE_DIR,
        )
    _WAN_PIPE.to("cuda")
    return _WAN_PIPE


def _get_scene_pipeline() -> StableDiffusionXLPipeline:
    global _SCENE_PIPE, _WAN_PIPE
    if _WAN_PIPE is not None:
        _WAN_PIPE.to("cpu")
        _free_cuda()

    if _SCENE_PIPE is None:
        os.makedirs(CACHE_DIR, exist_ok=True)
        image_encoder = CLIPVisionModelWithProjection.from_pretrained(
            IP_ADAPTER_REPO,
            subfolder="models/image_encoder",
            torch_dtype=torch.float16,
            cache_dir=CACHE_DIR,
        )
        pipe = StableDiffusionXLPipeline.from_pretrained(
            SCENE_MODEL_ID,
            image_encoder=image_encoder,
            torch_dtype=torch.float16,
            variant="fp16",
            use_safetensors=True,
            cache_dir=CACHE_DIR,
        )
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(
            pipe.scheduler.config,
            use_karras_sigmas=True,
        )
        pipe.load_ip_adapter(
            IP_ADAPTER_REPO,
            subfolder="sdxl_models",
            weight_name=IP_ADAPTER_WEIGHT,
            cache_dir=CACHE_DIR,
        )
        pipe.safety_checker = None
        _SCENE_PIPE = pipe

    _SCENE_PIPE.to("cuda")
    return _SCENE_PIPE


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


def _compute_sdxl_size(width: int, height: int) -> tuple[int, int]:
    aspect = width / max(1, height)
    if aspect >= 1.2:
        return 1024, 640
    if aspect <= 0.85:
        return 768, 1024
    return 1024, 1024


def _generate_identity_scene_frame(
    *,
    ref_image: Image.Image,
    scene_prompt: str,
    negative_prompt: str,
    identity_strength: float,
    seed: int | None,
) -> Image.Image:
    pipe = _get_scene_pipeline()
    pipe.set_ip_adapter_scale(max(0.3, min(1.0, float(identity_strength))))
    sdxl_w, sdxl_h = _compute_sdxl_size(ref_image.width, ref_image.height)

    generator = torch.Generator(device="cuda")
    if seed is not None:
        generator = generator.manual_seed(int(seed))

    call_kwargs: dict[str, Any] = {
        "ip_adapter_image": ref_image,
        "height": sdxl_h,
        "width": sdxl_w,
        "num_inference_steps": 28,
        "guidance_scale": 5.5,
        "generator": generator,
    }

    # Use Compel so full prompts (>77 tokens, up to 2500 chars) are never truncated.
    used_compel = False
    try:
        from compel import Compel, ReturnedEmbeddingsType

        compel = Compel(
            tokenizer=[pipe.tokenizer, pipe.tokenizer_2],
            text_encoder=[pipe.text_encoder, pipe.text_encoder_2],
            returned_embeddings_type=ReturnedEmbeddingsType.PENULTIMATE_HIDDEN_STATES_NON_NORMALIZED,
            requires_pooled=[False, True],
            truncate_long_prompts=False,
        )
        conditioning, pooled = compel(scene_prompt)
        neg_cond, neg_pooled = compel(negative_prompt or "")
        conditioning, neg_cond = compel.pad_conditioning_tensors_to_same_length(
            [conditioning, neg_cond]
        )
        call_kwargs["prompt_embeds"] = conditioning
        call_kwargs["pooled_prompt_embeds"] = pooled
        call_kwargs["negative_prompt_embeds"] = neg_cond
        call_kwargs["negative_pooled_prompt_embeds"] = neg_pooled
        used_compel = True
    except Exception:
        used_compel = False

    if not used_compel:
        call_kwargs["prompt"] = scene_prompt
        if negative_prompt:
            call_kwargs["negative_prompt"] = negative_prompt

    out = pipe(**call_kwargs)
    return out.images[0].convert("RGB")


def handler(event: dict[str, Any]) -> dict[str, Any]:
    job_input = event.get("input") or {}
    task = str(job_input.get("task") or "i2v").strip().lower()
    if task == "video_swap":
        from video_swap import run_video_swap

        return run_video_swap(job_input)

    image_url = str(job_input.get("image_url") or "").strip()
    prompt = str(job_input.get("prompt") or "").strip()
    negative_prompt = str(job_input.get("negative_prompt") or "").strip()
    duration = int(job_input.get("duration") or 5)
    resolution = str(job_input.get("resolution") or "480p")
    seed = job_input.get("seed")
    recreate_scene = bool(job_input.get("recreate_scene", False))
    scene_prompt = str(job_input.get("scene_prompt") or prompt).strip()
    identity_strength = float(job_input.get("identity_strength", 0.75))

    if not image_url:
        return {"error": "image_url is required"}
    if not prompt:
        return {"error": "prompt is required"}

    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        resp = client.get(image_url)
        resp.raise_for_status()
        image = Image.open(io.BytesIO(resp.content)).convert("RGB")

    scene_frame_b64: str | None = None
    if recreate_scene:
        scene_img = _generate_identity_scene_frame(
            ref_image=image,
            scene_prompt=scene_prompt,
            negative_prompt=negative_prompt,
            identity_strength=identity_strength,
            seed=int(seed) if seed is not None else None,
        )
        buf = io.BytesIO()
        scene_img.save(buf, format="JPEG", quality=92)
        scene_frame_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        image = scene_img

    target_w, target_h = _compute_target_size(image.width, image.height, resolution)
    image = image.resize((target_w, target_h), Image.Resampling.LANCZOS)

    fps = 16
    # Wan expects 4k + 1 frames (81 frames ~= 5s at 16fps)
    raw_frames = max(17, min(161, duration * fps + 1))
    num_frames = ((raw_frames - 1) // 4) * 4 + 1

    raw_seeds = job_input.get("seeds")
    if isinstance(raw_seeds, list) and len(raw_seeds) > 0:
        seeds_list = [int(s) for s in raw_seeds[:4]]
    else:
        seeds_list = [int(seed)] if seed is not None else [None]

    pipe = _get_wan_pipeline()
    videos_out: list[dict[str, Any]] = []
    for cur_seed in seeds_list:
        generator = torch.Generator(device="cuda")
        if cur_seed is not None:
            generator = generator.manual_seed(int(cur_seed))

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
                v_b64 = base64.b64encode(f.read()).decode("ascii")
        videos_out.append({"seed": cur_seed, "video_base64": v_b64})

    result: dict[str, Any] = {
        "video_base64": videos_out[0]["video_base64"],
        "width": target_w,
        "height": target_h,
        "num_frames": num_frames,
        "fps": fps,
        "recreated_scene": recreate_scene,
    }
    if len(videos_out) > 1:
        result["videos"] = videos_out
    if scene_frame_b64:
        result["scene_frame_base64"] = scene_frame_b64
    return result


if __name__ == "__main__":
    runpod.serverless.start({"handler": handler})
