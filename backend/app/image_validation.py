from __future__ import annotations

import asyncio
from dataclasses import dataclass
import io
import uuid

from fastapi import UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError
from PIL.PngImagePlugin import PngInfo

# Protect 512 MB API containers from decompression bombs.
Image.MAX_IMAGE_PIXELS = 40_000_000

ALLOWED_FORMATS: dict[str, tuple[str, str]] = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}

_CHUNK_SIZE = 64 * 1024  # 64 KiB


class ImageValidationError(ValueError):
    """Raised when an uploaded file fails image constraints."""


@dataclass(slots=True)
class ValidatedImage:
    data: bytes
    ext: str
    content_type: str
    width: int
    height: int


async def read_upload_bounded(upload: UploadFile, *, max_bytes: int) -> bytes:
    """Read an UploadFile strictly in memory without writing to local storage."""
    buffer = bytearray()
    while True:
        chunk = await upload.read(_CHUNK_SIZE)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > max_bytes:
            raise ImageValidationError(
                f"File exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB."
            )

    if not buffer:
        raise ImageValidationError("Uploaded file is empty.")
    return bytes(buffer)


def _validate_and_strip_sync(
    raw_bytes: bytes,
    *,
    max_bytes: int,
    min_dimension_px: int,
) -> ValidatedImage:
    src_stream = io.BytesIO(raw_bytes)
    out_stream = io.BytesIO()
    try:
        try:
            with Image.open(src_stream) as img:
                fmt = (img.format or "").upper()
                if fmt not in ALLOWED_FORMATS:
                    raise ImageValidationError(
                        "Unsupported image format. Allowed formats: JPEG, PNG, WEBP."
                    )

                # Decode full pixel data so corrupt/truncated files fail immediately.
                img.load()

                # Bake EXIF orientation into pixels before stripping all metadata.
                normalized = ImageOps.exif_transpose(img)
                width, height = normalized.size

                if min(width, height) < min_dimension_px:
                    raise ImageValidationError(
                        f"Image dimensions too small ({width}x{height}). "
                        f"Minimum {min_dimension_px}px on the shorter side is required."
                    )

                ext, content_type = ALLOWED_FORMATS[fmt]

                if fmt == "JPEG":
                    clean = (
                        normalized.convert("RGB")
                        if normalized.mode != "RGB"
                        else normalized.copy()
                    )
                    clean.info.clear()
                    clean.save(out_stream, format="JPEG", quality=92, optimize=True)
                elif fmt == "PNG":
                    if normalized.mode in {"RGBA", "RGB", "L", "LA"}:
                        clean = normalized.copy()
                    else:
                        clean = normalized.convert("RGBA")
                    clean.info.clear()
                    clean.save(
                        out_stream,
                        format="PNG",
                        optimize=True,
                        pnginfo=PngInfo(),
                    )
                else:  # WEBP
                    if normalized.mode in {"RGB", "RGBA"}:
                        clean = normalized.copy()
                    else:
                        clean = normalized.convert("RGBA")
                    clean.info.clear()
                    clean.save(out_stream, format="WEBP", quality=90)

                clean_bytes = out_stream.getvalue()
                if len(clean_bytes) > max_bytes:
                    raise ImageValidationError(
                        f"Processed image exceeds maximum size of {max_bytes // (1024 * 1024)} MB."
                    )

                return ValidatedImage(
                    data=clean_bytes,
                    ext=ext,
                    content_type=content_type,
                    width=width,
                    height=height,
                )
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
            raise ImageValidationError("Invalid or corrupted image file.") from exc
    finally:
        src_stream.close()
        out_stream.close()


async def validate_and_strip_image(
    upload: UploadFile,
    *,
    max_bytes: int,
    min_dimension_px: int,
) -> ValidatedImage:
    raw_bytes = await read_upload_bounded(upload, max_bytes=max_bytes)
    return await asyncio.to_thread(
        _validate_and_strip_sync,
        raw_bytes,
        max_bytes=max_bytes,
        min_dimension_px=min_dimension_px,
    )


async def strip_exif_from_bytes(
    raw_bytes: bytes,
    *,
    max_bytes: int = 20 * 1024 * 1024,
) -> ValidatedImage:
    """Validate and strip EXIF/metadata from provider-returned image bytes in memory."""
    return await asyncio.to_thread(
        _validate_and_strip_sync,
        raw_bytes,
        max_bytes=max_bytes,
        min_dimension_px=1,
    )


def build_object_key(*, user_id: uuid.UUID, ext: str) -> str:
    return f"uploads/{user_id}/{uuid.uuid4()}.{ext}"


def build_output_frame_key(*, user_id: uuid.UUID, job_id: uuid.UUID, ext: str) -> str:
    return f"out/{user_id}/{job_id}/frame.{ext}"


def build_output_video_key(*, user_id: uuid.UUID, job_id: uuid.UUID) -> str:
    return f"out/{user_id}/{job_id}/video.mp4"


def validate_video_bytes(raw_bytes: bytes) -> tuple[str, str]:
    """Validate MP4/MOV/WEBM magic bytes and return (ext, content_type)."""
    if len(raw_bytes) < 12:
        raise ImageValidationError("Arquivo de vídeo inválido ou vazio.")
    # ISO Base Media (MP4 / QuickTime MOV): bytes 4..8 == b"ftyp"
    if raw_bytes[4:8] == b"ftyp":
        brand = raw_bytes[8:12]
        if brand == b"qt  ":
            return ("mov", "video/quicktime")
        return ("mp4", "video/mp4")
    # Matroska / WebM: EBML header 0x1A45DFA3
    if raw_bytes[:4] == b"\x1a\x45\xdf\xa3":
        return ("webm", "video/webm")
    raise ImageValidationError(
        "Formato de vídeo não suportado. Envie MP4, MOV ou WEBM."
    )
