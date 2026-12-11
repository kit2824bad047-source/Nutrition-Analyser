"""Secure in-memory image upload validation for food recognition."""

from __future__ import annotations

import io
from PIL import Image, UnidentifiedImageError

from backend.config import Config

SUPPORTED_IMAGE_FORMATS: dict[str, str] = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}

# Guard against decompression bombs
Image.MAX_IMAGE_PIXELS = 25_000_000


class ImageValidationError(ValueError):
    """Raised when an uploaded file fails image content or size validation."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def validate_uploaded_image(
    file_storage,
    max_bytes: int | None = None,
) -> tuple[bytes, str]:
    """
    Validate an uploaded Flask FileStorage image in memory without trusting filename/extension.
    Supports JPG/JPEG, PNG, and WEBP up to max_bytes (default 8 MB).
    Returns (image_bytes, canonical_mime_type).
    """
    if file_storage is None or not getattr(file_storage, "filename", ""):
        raise ImageValidationError("No image selected.", 400)

    limit = max_bytes if max_bytes is not None else Config.MAX_IMAGE_UPLOAD_BYTES
    stream = file_storage.stream
    if stream is not None and hasattr(stream, "seek"):
        stream.seek(0)

    raw_bytes = file_storage.read(limit + 1)
    if not raw_bytes:
        raise ImageValidationError("Uploaded image file is empty.", 400)

    if len(raw_bytes) > limit:
        max_mb = round(limit / (1024 * 1024), 1)
        raise ImageValidationError(
            f"Image exceeds the maximum upload size of {max_mb:g} MB.",
            413,
        )

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img_format = (img.format or "").upper()
            img.verify()
        with Image.open(io.BytesIO(raw_bytes)) as img_check:
            width, height = img_check.size
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise ImageValidationError(
            "Invalid or corrupted image file. Please upload a valid JPG, PNG, or WEBP image.",
            400,
        ) from exc

    if img_format not in SUPPORTED_IMAGE_FORMATS:
        raise ImageValidationError(
            "Unsupported image format. Please upload a JPG, PNG, or WEBP image.",
            400,
        )

    if width < 1 or height < 1:
        raise ImageValidationError("Image dimensions are invalid.", 400)

    return raw_bytes, SUPPORTED_IMAGE_FORMATS[img_format]
