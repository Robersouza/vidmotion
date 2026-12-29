from __future__ import annotations

import base64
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

CACHE_DIR = os.environ.get("HF_HOME", "/runpod-volume/hf-cache")
SWAP_CACHE_DIR = os.path.join(CACHE_DIR, "video_swap")

_FACE_APP: FaceAnalysis | None = None
_SWAPPER: Any = None
_GFPGAN_SESSION: ort.InferenceSession | None = None
_GFPGAN_TRIED = False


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


def _get_swapper() -> Any:
    global _SWAPPER
    if _SWAPPER is not None:
        return _SWAPPER
    os.makedirs(SWAP_CACHE_DIR, exist_ok=True)
    model_path = hf_hub_download(
        repo_id="ezioruan/inswapper_128.onnx",
        filename="inswapper_128.onnx",
        cache_dir=SWAP_CACHE_DIR,
    )
    _SWAPPER = insightface.model_zoo.get_model(
        model_path,
        providers=_ort_providers(),
    )
    return _SWAPPER


def _get_gfpgan_session() -> ort.InferenceSession | None:
    global _GFPGAN_SESSION, _GFPGAN_TRIED
    if _GFPGAN_TRIED:
        return _GFPGAN_SESSION
    _GFPGAN_TRIED = True
    os.makedirs(SWAP_CACHE_DIR, exist_ok=True)
    candidates = [
        ("facefusion/models-3.0.0", "gfpgan_1.4.onnx"),
        ("bluefoxcreation/GFPGAN-ONNX", "GFPGANv1.4.onnx"),
    ]
    for repo_id, filename in candidates:
        try:
            path = hf_hub_download(
                repo_id=repo_id,
                filename=filename,
                cache_dir=SWAP_CACHE_DIR,
            )
            _GFPGAN_SESSION = ort.InferenceSession(path, providers=_ort_providers())
            return _GFPGAN_SESSION
        except Exception:
            continue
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
        # Blend 65% toward target lighting so source skin stays natural
        scale = 0.65 * (r_std / s_std) + 0.35
        target_mean = 0.65 * r_mean + 0.35 * s_mean
        out_lab[:, :, ch] = np.clip((src_lab[:, :, ch] - s_mean) * scale + target_mean, 0, 255)
    return cv2.cvtColor(out_lab.astype(np.uint8), cv2.COLOR_LAB2BGR)


def _restore_face_gfpgan(
    frame_bgr: np.ndarray,
    bbox: np.ndarray,
    session: ort.InferenceSession,
    blend_weight: float = 0.80,
) -> np.ndarray:
    """Run pure-ONNX GFPGANv1.4 512x512 face restoration on the swapped bbox."""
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

    # Smooth elliptical feather mask so edges never show seams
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


def _blend_expanded_head(
    frame_bgr: np.ndarray,
    src_bgr: np.ndarray,
    src_kps: np.ndarray,
    tgt_kps: np.ndarray,
    tgt_bbox: np.ndarray,
) -> np.ndarray:
    """Warp source portrait's expanded head & hair onto target head before face-swap refinement."""
    M, _ = cv2.estimateAffinePartial2D(
        src_kps.astype(np.float32),
        tgt_kps.astype(np.float32),
        method=cv2.LMEDS,
    )
    if M is None:
        return frame_bgr

    h, w = frame_bgr.shape[:2]
    warped = cv2.warpAffine(
        src_bgr,
        M,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REFLECT_101,
    )

    x1, y1, x2, y2 = [float(v) for v in tgt_bbox[:4]]
    bw, bh = max(1.0, x2 - x1), max(1.0, y2 - y1)
    cx = (x1 + x2) * 0.5
    # Shift center upward slightly to include forehead & hair volume
    cy = (y1 + y2) * 0.5 - bh * 0.14
    rx = int(max(12, bw * 0.82))
    ry = int(max(12, bh * 0.96))

    mask = np.zeros((h, w), dtype=np.float32)
    cv2.ellipse(mask, (int(round(cx)), int(round(cy))), (rx, ry), 0, 0, 360, 1.0, -1)
    k = max(21, (int(min(bw, bh) * 0.28) | 1))
    mask = cv2.GaussianBlur(mask, (k, k), 0)

    # Color-match warped head to video lighting
    warped_matched = _color_transfer_lab(warped, frame_bgr, mask)
    mask3 = (mask * 0.92)[:, :, None]
    out = (
        warped_matched.astype(np.float32) * mask3
        + frame_bgr.astype(np.float32) * (1.0 - mask3)
    )
    return np.clip(out, 0, 255).astype(np.uint8)


def run_video_swap(job_input: dict[str, Any]) -> dict[str, Any]:
    video_url = str(job_input.get("video_url") or "").strip()
    face_url = str(job_input.get("face_url") or "").strip()
    swap_mode = str(job_input.get("swap_mode") or "face_swap").strip().lower()
    if swap_mode not in {"face_swap", "head_swap"}:
        swap_mode = "face_swap"
    trim_start = float(job_input.get("trim_start") or 0.0)
    trim_end = float(job_input.get("trim_end") or 0.0)
    enhance_face = bool(job_input.get("enhance_face", True))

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
        # Normalize / optionally trim input video
        trim_cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
        if trim_start > 0:
            trim_cmd += ["-ss", f"{trim_start:.2f}"]
        trim_cmd += ["-i", in_video]
        if trim_end > trim_start and trim_end > 0:
            duration = min(30.0, max(1.0, trim_end - trim_start))
            trim_cmd += ["-t", f"{duration:.2f}"]
        else:
            trim_cmd += ["-t", "30.0"]
        trim_cmd += [
            "-vf",
            "scale='min(1280,trunc(iw/2)*2)':'-2'",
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
        swapper = _get_swapper()
        gfpgan = _get_gfpgan_session() if enhance_face else None

        src_faces = face_app.get(src_bgr)
        src_face = _pick_primary_face(src_faces)
        if src_face is None:
            return {"error": "No face detected in source face image"}

        cap = cv2.VideoCapture(work_video)
        if not cap.isOpened():
            return {"error": "Failed to open input video"}

        fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
        if fps <= 1.0 or fps > 120.0:
            fps = 24.0
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(raw_out_video, fourcc, fps, (width, height))

        prev_center: np.ndarray | None = None
        ema_kps: np.ndarray | None = None
        ema_bbox: np.ndarray | None = None
        frames_processed = 0
        faces_swapped = 0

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
                    kps = np.array(tgt_face.kps, dtype=np.float32)
                    prev_center = np.array([(b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5])

                    if ema_kps is None:
                        ema_kps = kps.copy()
                        ema_bbox = b.copy()
                    else:
                        ema_kps = 0.72 * kps + 0.28 * ema_kps
                        ema_bbox = 0.72 * b + 0.28 * ema_bbox

                    working = frame
                    if swap_mode == "head_swap" and src_face.kps is not None:
                        working = _blend_expanded_head(
                            working,
                            src_bgr,
                            np.array(src_face.kps, dtype=np.float32),
                            ema_kps,
                            ema_bbox,
                        )

                    swapped = swapper.get(working, tgt_face, src_face, paste_back=True)

                    if gfpgan is not None:
                        swapped = _restore_face_gfpgan(
                            swapped,
                            ema_bbox,
                            gfpgan,
                            blend_weight=0.82 if swap_mode == "head_swap" else 0.78,
                        )

                    writer.write(swapped)
                    faces_swapped += 1
                else:
                    writer.write(frame)
        finally:
            cap.release()
            writer.release()

        # Re-encode to browser-compatible H.264 MP4 + mux original audio if present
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
        "enhanced": gfpgan is not None,
    }
