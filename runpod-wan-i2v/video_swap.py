from __future__ import annotations

import base64
import gc
import io
import os
import shutil
import subprocess
import tempfile
from typing import Any

import cv2
import httpx
from huggingface_hub import hf_hub_download
import insightface
from insightface.app import FaceAnalysis
import numpy as np
import onnxruntime as ort
from PIL import Image
import torch
from diffusers import DPMSolverMultistepScheduler, StableDiffusionXLInpaintPipeline
from transformers import CLIPVisionModelWithProjection

CACHE_DIR = os.environ.get("HF_HOME", "/runpod-volume/hf-cache")
SWAP_CACHE_DIR = os.path.join(CACHE_DIR, "video_swap")
SCENE_MODEL_ID = os.environ.get("SCENE_MODEL_ID", "SG161222/RealVisXL_V5.0")
IP_ADAPTER_REPO = os.environ.get("IP_ADAPTER_REPO", "h94/IP-Adapter")
IP_ADAPTER_WEIGHT = os.environ.get(
    "IP_ADAPTER_WEIGHT", "ip-adapter-plus-face_sdxl_vit-h.safetensors"
)

# Official FaceFusion 3.3.0 arcface_128 5-point template (normalized to [0, 1])
ARCFACE_128_TEMPLATE = np.array(
    [
        [0.36167656, 0.40387734],
        [0.63696719, 0.40235469],
        [0.50019687, 0.56044219],
        [0.38710391, 0.72160547],
        [0.61507734, 0.72034453],
    ],
    dtype=np.float32,
)

DEFAULT_HEAD_SWAP_PROMPT = (
    "exact real facial identity preserved, zero alteration to eyes nose mouth or face shape, "
    "photorealistic raw photo, seamless natural hair and neck integration, "
    "matching scene lighting and shadows, natural skin texture, sharp focus"
)
DEFAULT_HEAD_SWAP_NEGATIVE = (
    "altered face, different person, beautified face, plastic skin, airbrushed, "
    "pasted head, visible seam, harsh edge, blurry, deformed face, distorted eyes, watermark"
)

_FACE_APP: FaceAnalysis | None = None
_HYPERSWAP_SESSION: ort.InferenceSession | None = None
_HYPERSWAP_TRIED = False
_FALLBACK_INSWAPPER: Any = None
_XSEG_SESSION: ort.InferenceSession | None = None
_XSEG_TRIED = False
_ENHANCER_SESSION: ort.InferenceSession | None = None
_ENHANCER_TRIED = False
_INPAINT_PIPE: StableDiffusionXLInpaintPipeline | None = None


def _ort_providers() -> list[str]:
    avail = ort.get_available_providers()
    if "CUDAExecutionProvider" in avail:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    return ["CPUExecutionProvider"]


def _get_face_app() -> FaceAnalysis:
    global _FACE_APP
    if _FACE_APP is not None:
        return _FACE_APP
    os.makedirs(SWAP_CACHE_DIR, exist_ok=True)
    app = FaceAnalysis(
        name="buffalo_l",
        root=SWAP_CACHE_DIR,
        providers=_ort_providers(),
    )
    app.prepare(ctx_id=0, det_size=(640, 640))
    _FACE_APP = app
    return app


def _get_hyperswap_session() -> ort.InferenceSession | None:
    """Load FaceFusion 3.3.0 flagship HyperSwap 256x256 ONNX model (4x resolution of inswapper_128)."""
    global _HYPERSWAP_SESSION, _HYPERSWAP_TRIED
    if _HYPERSWAP_TRIED:
        return _HYPERSWAP_SESSION
    _HYPERSWAP_TRIED = True
    os.makedirs(SWAP_CACHE_DIR, exist_ok=True)
    try:
        model_path = hf_hub_download(
            repo_id="facefusion/models-3.3.0",
            filename="hyperswap_1a_256.onnx",
            cache_dir=SWAP_CACHE_DIR,
        )
        _HYPERSWAP_SESSION = ort.InferenceSession(model_path, providers=_ort_providers())
        return _HYPERSWAP_SESSION
    except Exception:
        return None


def _get_fallback_inswapper() -> Any:
    global _FALLBACK_INSWAPPER
    if _FALLBACK_INSWAPPER is not None:
        return _FALLBACK_INSWAPPER
    os.makedirs(SWAP_CACHE_DIR, exist_ok=True)
    model_path = hf_hub_download(
        repo_id="ezioruan/inswapper_128.onnx",
        filename="inswapper_128.onnx",
        cache_dir=SWAP_CACHE_DIR,
    )
    _FALLBACK_INSWAPPER = insightface.model_zoo.get_model(
        model_path,
        providers=_ort_providers(),
    )
    return _FALLBACK_INSWAPPER


def _get_xseg_session() -> ort.InferenceSession | None:
    """Load FaceFusion xseg_3 occlusion mask model for hair/hand/glass-aware compositing."""
    global _XSEG_SESSION, _XSEG_TRIED
    if _XSEG_TRIED:
        return _XSEG_SESSION
    _XSEG_TRIED = True
    os.makedirs(SWAP_CACHE_DIR, exist_ok=True)
    try:
        path = hf_hub_download(
            repo_id="facefusion/models-3.2.0",
            filename="xseg_3.onnx",
            cache_dir=SWAP_CACHE_DIR,
        )
        _XSEG_SESSION = ort.InferenceSession(path, providers=_ort_providers())
        return _XSEG_SESSION
    except Exception:
        return None


def _get_enhancer_session() -> ort.InferenceSession | None:
    """Load GPEN-BFR-512 ONNX (identity-faithful 512px restoration), falling back to GFPGAN 1.4."""
    global _ENHANCER_SESSION, _ENHANCER_TRIED
    if _ENHANCER_TRIED:
        return _ENHANCER_SESSION
    _ENHANCER_TRIED = True
    os.makedirs(SWAP_CACHE_DIR, exist_ok=True)
    candidates = [
        ("facefusion/models-3.0.0", "gpen_bfr_512.onnx"),
        ("facefusion/models-3.0.0", "gfpgan_1.4.onnx"),
    ]
    for repo_id, filename in candidates:
        try:
            path = hf_hub_download(
                repo_id=repo_id,
                filename=filename,
                cache_dir=SWAP_CACHE_DIR,
            )
            _ENHANCER_SESSION = ort.InferenceSession(path, providers=_ort_providers())
            return _ENHANCER_SESSION
        except Exception:
            continue
    return None


def _get_inpaint_pipeline() -> StableDiffusionXLInpaintPipeline:
    global _INPAINT_PIPE
    if _INPAINT_PIPE is None:
        os.makedirs(CACHE_DIR, exist_ok=True)
        image_encoder = CLIPVisionModelWithProjection.from_pretrained(
            IP_ADAPTER_REPO,
            subfolder="models/image_encoder",
            torch_dtype=torch.float16,
            cache_dir=CACHE_DIR,
        )
        pipe = StableDiffusionXLInpaintPipeline.from_pretrained(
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
        _INPAINT_PIPE = pipe

    _INPAINT_PIPE.to("cuda")
    return _INPAINT_PIPE


def _build_compel_embeds(
    pipe: StableDiffusionXLInpaintPipeline,
    prompt: str,
    negative_prompt: str,
) -> dict[str, Any] | None:
    try:
        from compel import Compel, ReturnedEmbeddingsType

        compel = Compel(
            tokenizer=[pipe.tokenizer, pipe.tokenizer_2],
            text_encoder=[pipe.text_encoder, pipe.text_encoder_2],
            returned_embeddings_type=ReturnedEmbeddingsType.PENULTIMATE_HIDDEN_STATES_NON_NORMALIZED,
            requires_pooled=[False, True],
            truncate_long_prompts=False,
        )
        cond, pooled = compel(prompt)
        neg_cond, neg_pooled = compel(negative_prompt or "")
        cond, neg_cond = compel.pad_conditioning_tensors_to_same_length([cond, neg_cond])
        return {
            "prompt_embeds": cond,
            "pooled_prompt_embeds": pooled,
            "negative_prompt_embeds": neg_cond,
            "negative_pooled_prompt_embeds": neg_pooled,
        }
    except Exception:
        return None


def _pick_primary_face(faces: list[Any], prev_center: np.ndarray | None = None) -> Any | None:
    if not faces:
        return None
    if prev_center is not None and len(faces) > 1:
        def _dist(f: Any) -> float:
            b = f.bbox
            c = np.array([(b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5])
            return float(np.linalg.norm(c - prev_center))

        return min(faces, key=_dist)
    return max(
        faces,
        key=lambda f: float((f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1])),
    )


def _color_transfer_lab(src_bgr: np.ndarray, ref_bgr: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Match LAB luminance/color statistics of src_bgr to ref_bgr inside mask."""
    valid = mask > 0.25
    if int(valid.sum()) < 64:
        return src_bgr
    src_lab = cv2.cvtColor(src_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    ref_lab = cv2.cvtColor(ref_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    out_lab = src_lab.copy()
    for ch in range(3):
        s_vals = src_lab[:, :, ch][valid]
        r_vals = ref_lab[:, :, ch][valid]
        s_mean, s_std = float(s_vals.mean()), max(1e-3, float(s_vals.std()))
        r_mean, r_std = float(r_vals.mean()), max(1e-3, float(r_vals.std()))
        scale = 0.50 * (r_std / s_std) + 0.50
        target_mean = 0.50 * r_mean + 0.50 * s_mean
        out_lab[:, :, ch] = np.clip((src_lab[:, :, ch] - s_mean) * scale + target_mean, 0, 255)
    return cv2.cvtColor(out_lab.astype(np.uint8), cv2.COLOR_LAB2BGR)


def _compute_occlusion_mask(crop_bgr: np.ndarray, xseg_session: ort.InferenceSession | None) -> np.ndarray:
    """Build a 256x256 soft mask combining box-feathering + xseg_3 occlusion segmentation."""
    h, w = crop_bgr.shape[:2]
    # Base smooth inner box mask (avoids hard square border artifacts)
    base = np.zeros((h, w), dtype=np.float32)
    pad = int(round(min(h, w) * 0.08))
    base[pad : h - pad, pad : w - pad] = 1.0
    k = max(15, (min(h, w) // 10) | 1)
    base = cv2.GaussianBlur(base, (k, k), 0)

    if xseg_session is None:
        return base

    try:
        inp_meta = xseg_session.get_inputs()[0]
        inp_shape = inp_meta.shape
        rgb = cv2.cvtColor(
            cv2.resize(crop_bgr, (256, 256), interpolation=cv2.INTER_LINEAR),
            cv2.COLOR_BGR2RGB,
        ).astype(np.float32) / 255.0
        # Handle both NHWC (1, 256, 256, 3) and NCHW (1, 3, 256, 256) xseg exports
        if len(inp_shape) == 4 and inp_shape[1] == 3:
            tensor = np.transpose(rgb, (2, 0, 1))[None, ...]
        else:
            tensor = rgb[None, ...]
        raw_mask = xseg_session.run(None, {inp_meta.name: tensor.astype(np.float32)})[0][0]
        raw_mask = np.squeeze(raw_mask).astype(np.float32)
        if raw_mask.ndim == 3:
            raw_mask = raw_mask[0] if raw_mask.shape[0] == 1 else raw_mask[:, :, 0]
        raw_mask = np.clip(raw_mask, 0.0, 1.0)
        if raw_mask.shape[:2] != (h, w):
            raw_mask = cv2.resize(raw_mask, (w, h), interpolation=cv2.INTER_LINEAR)
        raw_mask = cv2.GaussianBlur(raw_mask, (9, 9), 0)
        return np.clip(base * raw_mask, 0.0, 1.0)
    except Exception:
        return base


def _swap_face_hyperswap_256(
    *,
    frame_bgr: np.ndarray,
    tgt_face: Any,
    src_face: Any,
    session: ort.InferenceSession,
    xseg_session: ort.InferenceSession | None,
) -> np.ndarray:
    """Run FaceFusion 3.3.0 HyperSwap 256x256 ONNX inference + occlusion-aware paste-back."""
    dst_pts = ARCFACE_128_TEMPLATE * 256.0
    src_pts = np.array(tgt_face.kps, dtype=np.float32)
    M, _ = cv2.estimateAffinePartial2D(
        src_pts,
        dst_pts,
        method=cv2.RANSAC,
        ransacReprojThreshold=100.0,
    )
    if M is None:
        return frame_bgr

    crop_bgr = cv2.warpAffine(
        frame_bgr,
        M,
        (256, 256),
        borderMode=cv2.BORDER_REPLICATE,
        flags=cv2.INTER_AREA,
    )

    # Official FaceFusion HyperSwap normalization: RGB, mean=0.5, std=0.5 -> [-1, 1]
    crop_rgb = crop_bgr[:, :, ::-1].astype(np.float32) / 255.0
    crop_norm = (crop_rgb - 0.5) / 0.5
    target_tensor = np.transpose(crop_norm, (2, 0, 1))[None, ...].astype(np.float32)

    # L2-normalized ArcFace 512-d embedding (direct, no emap)
    emb = getattr(src_face, "normed_embedding", None)
    if emb is None:
        raw_emb = np.array(src_face.embedding, dtype=np.float32)
        emb = raw_emb / max(1e-6, float(np.linalg.norm(raw_emb)))
    source_tensor = np.array(emb, dtype=np.float32).reshape((1, -1))

    inputs: dict[str, np.ndarray] = {}
    for inp in session.get_inputs():
        if inp.name == "source":
            inputs[inp.name] = source_tensor
        elif inp.name == "target":
            inputs[inp.name] = target_tensor

    out = session.run(None, inputs)[0][0]
    out = np.transpose(out, (1, 2, 0))
    out = np.clip(out * 0.5 + 0.5, 0.0, 1.0)
    swapped_crop_bgr = (out[:, :, ::-1] * 255.0).astype(np.uint8)

    mask_256 = _compute_occlusion_mask(crop_bgr, xseg_session)
    swapped_crop_bgr = _color_transfer_lab(swapped_crop_bgr, crop_bgr, mask_256)

    inv_M = cv2.invertAffineTransform(M)
    h, w = frame_bgr.shape[:2]
    warped_face = cv2.warpAffine(
        swapped_crop_bgr,
        inv_M,
        (w, h),
        flags=cv2.INTER_LANCZOS4,
        borderMode=cv2.BORDER_TRANSPARENT,
    )
    warped_mask = cv2.warpAffine(
        mask_256,
        inv_M,
        (w, h),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0.0,
    )
    mask3 = np.clip(warped_mask, 0.0, 1.0)[:, :, None]
    composited = (
        warped_face.astype(np.float32) * mask3
        + frame_bgr.astype(np.float32) * (1.0 - mask3)
    )
    return np.clip(composited, 0, 255).astype(np.uint8)


def _restore_face_512(
    frame_bgr: np.ndarray,
    bbox: np.ndarray,
    session: ort.InferenceSession,
    blend_weight: float = 0.42,
) -> np.ndarray:
    """Run GPEN-BFR-512 (or GFPGAN 1.4) 512x512 restoration with identity-preserving blend."""
    h, w = frame_bgr.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in bbox[:4]]
    bw, bh = x2 - x1, y2 - y1
    cx, cy = (x1 + x2) * 0.5, (y1 + y2) * 0.5
    side = max(bw, bh) * 1.45
    rx1 = max(0, int(round(cx - side * 0.5)))
    ry1 = max(0, int(round(cy - side * 0.5)))
    rx2 = min(w, int(round(cx + side * 0.5)))
    ry2 = min(h, int(round(cy + side * 0.5)))
    if rx2 - rx1 < 32 or ry2 - ry1 < 32:
        return frame_bgr

    crop = frame_bgr[ry1:ry2, rx1:rx2]
    crop_h, crop_w = crop.shape[:2]
    inp = cv2.resize(crop, (512, 512), interpolation=cv2.INTER_CUBIC)
    inp_rgb = cv2.cvtColor(inp, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    inp_rgb = (inp_rgb - 0.5) / 0.5
    inp_tensor = np.transpose(inp_rgb, (2, 0, 1))[None, ...].astype(np.float32)

    input_name = session.get_inputs()[0].name
    out = session.run(None, {input_name: inp_tensor})[0][0]
    out = np.clip((np.transpose(out, (1, 2, 0)) * 0.5 + 0.5) * 255.0, 0, 255).astype(np.uint8)
    restored_bgr = cv2.cvtColor(out, cv2.COLOR_RGB2BGR)
    restored_bgr = cv2.resize(restored_bgr, (crop_w, crop_h), interpolation=cv2.INTER_LANCZOS4)

    mask = np.zeros((crop_h, crop_w), dtype=np.float32)
    cv2.ellipse(
        mask,
        (crop_w // 2, crop_h // 2),
        (int(crop_w * 0.44), int(crop_h * 0.46)),
        0,
        0,
        360,
        1.0,
        -1,
    )
    k = max(15, (min(crop_h, crop_w) // 8) | 1)
    mask = cv2.GaussianBlur(mask, (k, k), 0) * float(blend_weight)
    mask3 = mask[:, :, None]

    blended = (
        restored_bgr.astype(np.float32) * mask3
        + crop.astype(np.float32) * (1.0 - mask3)
    ).astype(np.uint8)
    result = frame_bgr.copy()
    result[ry1:ry2, rx1:rx2] = blended
    return result


def _diffusion_repaint_head_roi(
    *,
    frame_bgr: np.ndarray,
    ref_face_pil: Image.Image,
    bbox: np.ndarray,
    pipe: StableDiffusionXLInpaintPipeline,
    prompt: str,
    negative_prompt: str,
    compel_embeds: dict[str, Any] | None,
    denoise_strength: float,
    seed: int,
) -> np.ndarray:
    """Face-protected RING mask RealVisXL + IP-Adapter Face inpainting for hair/head/neck."""
    h, w = frame_bgr.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in bbox[:4]]
    bw, bh = max(16.0, x2 - x1), max(16.0, y2 - y1)
    cx = (x1 + x2) * 0.5
    cy = (y1 + y2) * 0.5 - bh * 0.14
    roi_side = max(bw, bh) * 2.85

    rx1 = max(0, int(round(cx - roi_side * 0.5)))
    ry1 = max(0, int(round(cy - roi_side * 0.5)))
    rx2 = min(w, int(round(cx + roi_side * 0.5)))
    ry2 = min(h, int(round(cy + roi_side * 0.5)))
    crop_w, crop_h = rx2 - rx1, ry2 - ry1
    if crop_w < 64 or crop_h < 64:
        return frame_bgr

    roi_bgr = frame_bgr[ry1:ry2, rx1:rx2]
    inpaint_size = 768
    roi_rgb_768 = cv2.cvtColor(
        cv2.resize(roi_bgr, (inpaint_size, inpaint_size), interpolation=cv2.INTER_CUBIC),
        cv2.COLOR_BGR2RGB,
    )
    roi_pil = Image.fromarray(roi_rgb_768)

    # Face-protected RING mask: outer ellipse = hair/head/neck, inner ellipse = protected face
    mask_np = np.zeros((crop_h, crop_w), dtype=np.float32)
    rel_cx = int(round(cx - rx1))
    rel_cy = int(round(cy - ry1))
    rad_x = int(max(12, bw * 0.92))
    rad_y = int(max(12, bh * 1.08))
    cv2.ellipse(mask_np, (rel_cx, rel_cy), (rad_x, rad_y), 0, 0, 360, 1.0, -1)

    face_rel_cy = int(round(((y1 + y2) * 0.5) - ry1))
    inner_rx = int(max(8, bw * 0.46))
    inner_ry = int(max(8, bh * 0.52))
    cv2.ellipse(mask_np, (rel_cx, face_rel_cy), (inner_rx, inner_ry), 0, 0, 360, 0.0, -1)

    k = max(19, (int(min(crop_w, crop_h) * 0.11) | 1))
    soft_mask = cv2.GaussianBlur(mask_np, (k, k), 0)

    mask_768 = cv2.resize(soft_mask, (inpaint_size, inpaint_size), interpolation=cv2.INTER_LINEAR)
    mask_pil = Image.fromarray((np.clip(mask_768, 0.0, 1.0) * 255).astype(np.uint8), mode="L")

    generator = torch.Generator(device="cuda").manual_seed(seed)
    call_kwargs: dict[str, Any] = {
        "image": roi_pil,
        "mask_image": mask_pil,
        "ip_adapter_image": ref_face_pil,
        "height": inpaint_size,
        "width": inpaint_size,
        "strength": max(0.25, min(0.75, float(denoise_strength))),
        "num_inference_steps": 18,
        "guidance_scale": 5.0,
        "generator": generator,
    }
    if compel_embeds is not None:
        call_kwargs.update(compel_embeds)
    else:
        call_kwargs["prompt"] = prompt
        if negative_prompt:
            call_kwargs["negative_prompt"] = negative_prompt

    out_pil = pipe(**call_kwargs).images[0].convert("RGB")
    out_bgr = cv2.cvtColor(np.array(out_pil), cv2.COLOR_RGB2BGR)
    out_bgr = cv2.resize(out_bgr, (crop_w, crop_h), interpolation=cv2.INTER_LANCZOS4)

    out_bgr = _color_transfer_lab(out_bgr, roi_bgr, soft_mask)
    mask3 = soft_mask[:, :, None]
    composited = (
        out_bgr.astype(np.float32) * mask3
        + roi_bgr.astype(np.float32) * (1.0 - mask3)
    ).astype(np.uint8)

    result = frame_bgr.copy()
    result[ry1:ry2, rx1:rx2] = composited
    return result


def run_video_swap(job_input: dict[str, Any]) -> dict[str, Any]:
    video_url = str(job_input.get("video_url") or "").strip()
    face_url = str(job_input.get("face_url") or "").strip()
    swap_mode = str(job_input.get("swap_mode") or "face_swap").strip().lower()
    if swap_mode not in {"face_swap", "head_swap"}:
        swap_mode = "face_swap"
    trim_start = float(job_input.get("trim_start") or 0.0)
    trim_end = float(job_input.get("trim_end") or 0.0)
    enhance_face = bool(job_input.get("enhance_face", True))
    prompt = str(job_input.get("prompt") or "").strip() or DEFAULT_HEAD_SWAP_PROMPT
    negative_prompt = (
        str(job_input.get("negative_prompt") or "").strip() or DEFAULT_HEAD_SWAP_NEGATIVE
    )
    denoise_strength = float(job_input.get("denoise_strength") or 0.45)
    seed = int(job_input.get("seed") or 424242)

    if not video_url:
        return {"error": "video_url is required"}
    if not face_url:
        return {"error": "face_url is required"}

    with tempfile.TemporaryDirectory(prefix="vid_swap_") as tmpdir:
        in_video = os.path.join(tmpdir, "input_raw.mp4")
        work_video = os.path.join(tmpdir, "input_work.mp4")
        raw_out_video = os.path.join(tmpdir, "swapped_noaudio.mp4")
        final_video = os.path.join(tmpdir, "output.mp4")

        with httpx.Client(timeout=120.0, follow_redirects=True) as client:
            f_resp = client.get(face_url)
            f_resp.raise_for_status()
            src_pil = Image.open(io.BytesIO(f_resp.content)).convert("RGB")
            src_bgr = cv2.cvtColor(np.array(src_pil), cv2.COLOR_RGB2BGR)

            v_resp = client.get(video_url)
            v_resp.raise_for_status()
            with open(in_video, "wb") as f_v:
                f_v.write(v_resp.content)

        ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
        vf_filters = ["scale='min(1280,trunc(iw/2)*2)':'-2'"]
        if swap_mode == "head_swap":
            vf_filters.append("fps=15")

        trim_cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
        if trim_start > 0:
            trim_cmd += ["-ss", f"{trim_start:.2f}"]
        trim_cmd += ["-i", in_video]
        if trim_end > trim_start and trim_end > 0:
            max_dur = 15.0 if swap_mode == "head_swap" else 30.0
            duration = min(max_dur, max(1.0, trim_end - trim_start))
            trim_cmd += ["-t", f"{duration:.2f}"]
        else:
            trim_cmd += ["-t", "10.0" if swap_mode == "head_swap" else "30.0"]
        trim_cmd += [
            "-vf",
            ",".join(vf_filters),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            work_video,
        ]
        subprocess.run(trim_cmd, check=True)

        face_app = _get_face_app()
        hyperswap = _get_hyperswap_session()
        fallback_swapper = None if hyperswap is not None else _get_fallback_inswapper()
        xseg = _get_xseg_session()
        enhancer = _get_enhancer_session() if enhance_face else None

        src_faces = face_app.get(src_bgr)
        src_face = _pick_primary_face(src_faces)
        if src_face is None:
            return {"error": "No face detected in source face image"}

        inpaint_pipe: StableDiffusionXLInpaintPipeline | None = None
        compel_embeds: dict[str, Any] | None = None
        if swap_mode == "head_swap":
            inpaint_pipe = _get_inpaint_pipeline()
            inpaint_pipe.set_ip_adapter_scale(0.85)
            compel_embeds = _build_compel_embeds(inpaint_pipe, prompt, negative_prompt)

        cap = cv2.VideoCapture(work_video)
        if not cap.isOpened():
            return {"error": "Failed to open input video"}

        fps = float(cap.get(cv2.CAP_PROP_FPS) or 15.0)
        if fps <= 1.0 or fps > 120.0:
            fps = 15.0
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(raw_out_video, fourcc, fps, (width, height))

        prev_center: np.ndarray | None = None
        ema_bbox: np.ndarray | None = None
        frames_processed = 0
        faces_swapped = 0

        def _apply_swap(img_bgr: np.ndarray, t_face: Any) -> np.ndarray:
            if hyperswap is not None:
                return _swap_face_hyperswap_256(
                    frame_bgr=img_bgr,
                    tgt_face=t_face,
                    src_face=src_face,
                    session=hyperswap,
                    xseg_session=xseg,
                )
            return fallback_swapper.get(img_bgr, t_face, src_face, paste_back=True)

        try:
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                frames_processed += 1
                tgt_faces = face_app.get(frame)
                tgt_face = _pick_primary_face(tgt_faces, prev_center=prev_center)
                if tgt_face is not None:
                    b = np.array(tgt_face.bbox, dtype=np.float32)
                    prev_center = np.array([(b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5])
                    ema_bbox = b.copy() if ema_bbox is None else (0.72 * b + 0.28 * ema_bbox)

                    # Step 1: Flagship HyperSwap 256x256 + XSeg-3 occlusion mask
                    swapped = _apply_swap(frame, tgt_face)

                    # Step 2 (Head Swap): Face-protected Ring Mask RealVisXL + IP-Adapter Face
                    if swap_mode == "head_swap" and inpaint_pipe is not None:
                        swapped = _diffusion_repaint_head_roi(
                            frame_bgr=swapped,
                            ref_face_pil=src_pil,
                            bbox=ema_bbox,
                            pipe=inpaint_pipe,
                            prompt=prompt,
                            negative_prompt=negative_prompt,
                            compel_embeds=compel_embeds,
                            denoise_strength=denoise_strength,
                            seed=seed,
                        )
                        ref_faces_post = face_app.get(swapped)
                        post_face = _pick_primary_face(ref_faces_post, prev_center=prev_center)
                        if post_face is not None:
                            swapped = _apply_swap(swapped, post_face)

                    # Step 3: Identity-faithful GPEN-BFR-512 restoration (42% blend)
                    if enhancer is not None:
                        swapped = _restore_face_512(
                            swapped,
                            ema_bbox,
                            enhancer,
                            blend_weight=0.42,
                        )

                    writer.write(swapped)
                    faces_swapped += 1
                else:
                    writer.write(frame)
        finally:
            cap.release()
            writer.release()
            if inpaint_pipe is not None:
                inpaint_pipe.to("cpu")
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

        mux_cmd = [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            raw_out_video,
            "-i",
            work_video,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0?",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            "-movflags",
            "+faststart",
            final_video,
        ]
        subprocess.run(mux_cmd, check=True)

        with open(final_video, "rb") as f_out:
            video_b64 = base64.b64encode(f_out.read()).decode("ascii")

    return {
        "video_base64": video_b64,
        "width": width,
        "height": height,
        "fps": fps,
        "frames_processed": frames_processed,
        "faces_swapped": faces_swapped,
        "swap_mode": swap_mode,
        "swapper_model": "hyperswap_1a_256" if hyperswap is not None else "inswapper_128",
        "xseg_enabled": xseg is not None,
        "diffusion_head_swap": swap_mode == "head_swap",
        "enhanced": enhancer is not None,
    }
