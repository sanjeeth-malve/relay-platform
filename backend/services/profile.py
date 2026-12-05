"""Service layer for validated avatar sanitization and private Supabase Storage access."""

from __future__ import annotations

import io
from dataclasses import dataclass
from uuid import UUID, uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from backend.core.config import Settings
from backend.core.errors import BadRequestError, RelayError
from backend.integrations.supabase_storage import (
    DEFAULT_SIGNED_URL_TTL_SECONDS,
    StorageConfigurationError,
    StorageError,
    SupabaseStorageClient,
    is_storage_configured,
    normalize_object_path,
)
from backend.services.document_validation import MAX_IMAGE_PIXELS, _normalize_content_type

MAX_AVATAR_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_AVATAR_DIMENSION_PX = 4096
AVATAR_SIGNED_URL_TTL_SECONDS = DEFAULT_SIGNED_URL_TTL_SECONDS

_ALLOWED_AVATAR_FORMATS: dict[str, tuple[str, str, str]] = {
    "PNG": ("image/png", "png", "PNG"),
    "JPEG": ("image/jpeg", "jpg", "JPEG"),
    "WEBP": ("image/webp", "webp", "WEBP"),
}
_DECLARED_MIME_TO_FORMAT: dict[str, str] = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/jpg": "JPEG",
    "image/webp": "WEBP",
}


class UnsupportedAvatarMediaError(RelayError):
    """Raised when uploaded avatar bytes or MIME types fail image verification."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            code="UNSUPPORTED_MEDIA_TYPE",
            status_code=415,
        )


@dataclass(frozen=True, slots=True)
class SanitizedAvatar:
    """Re-encoded EXIF-stripped avatar image ready for private Storage upload."""

    content: bytes
    content_type: str
    extension: str
    size_bytes: int


def _detect_avatar_signature(raw_bytes: bytes) -> str:
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "WEBP"
    raise UnsupportedAvatarMediaError("Profile photo must be a valid PNG, JPEG, or WebP image.")


def validate_and_sanitize_avatar(
    *,
    content: bytes,
    declared_content_type: str | None,
) -> SanitizedAvatar:
    """Strictly validate image signature/dimensions and re-encode to strip EXIF/metadata."""
    if not isinstance(content, bytes) or len(content) == 0:
        raise BadRequestError("Uploaded profile photo is empty.")
    if len(content) > MAX_AVATAR_BYTES:
        raise RelayError(
            f"Profile photo exceeds the {MAX_AVATAR_BYTES // (1024 * 1024)} MiB size limit.",
            code="FILE_TOO_LARGE",
            status_code=413,
        )

    expected_format = _detect_avatar_signature(content)
    cleaned_declared = _normalize_content_type(declared_content_type)
    if cleaned_declared and cleaned_declared != "application/octet-stream":
        declared_fmt = _DECLARED_MIME_TO_FORMAT.get(cleaned_declared)
        if declared_fmt != expected_format:
            raise UnsupportedAvatarMediaError(
                "Uploaded Content-Type does not match the image file signature."
            )

    try:
        with Image.open(io.BytesIO(content)) as probe_img:
            width, height = probe_img.size
            if (
                width <= 0
                or height <= 0
                or width > MAX_AVATAR_DIMENSION_PX
                or height > MAX_AVATAR_DIMENSION_PX
                or (width * height) > MAX_IMAGE_PIXELS
            ):
                raise BadRequestError("Profile photo dimensions exceed permitted limits.")
            if probe_img.format != expected_format:
                raise UnsupportedAvatarMediaError(
                    "Uploaded image payload does not match its file signature."
                )
            probe_img.verify()

        with Image.open(io.BytesIO(content)) as src_img:
            normalized = ImageOps.exif_transpose(src_img)
            out_buf = io.BytesIO()
            canonical_mime, ext, pillow_fmt = _ALLOWED_AVATAR_FORMATS[expected_format]
            if pillow_fmt == "JPEG" and normalized.mode not in ("RGB", "L"):
                normalized = normalized.convert("RGB")
            save_kwargs: dict[str, object] = {}
            if pillow_fmt in ("JPEG", "WEBP"):
                save_kwargs["quality"] = 88
            normalized.save(out_buf, format=pillow_fmt, **save_kwargs)
            clean_bytes = out_buf.getvalue()
    except (RelayError, BadRequestError):
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        raise UnsupportedAvatarMediaError(
            "Uploaded file could not be verified as a valid PNG, JPEG, or WebP image."
        ) from None

    if not clean_bytes:
        raise UnsupportedAvatarMediaError("Processed profile photo produced empty output.")

    return SanitizedAvatar(
        content=clean_bytes,
        content_type=canonical_mime,
        extension=ext,
        size_bytes=len(clean_bytes),
    )


def build_user_avatar_storage_path(
    *,
    db_schema: str,
    user_id: UUID,
    extension: str,
) -> str:
    """Return a strict private-bucket storage path scoped exclusively to `user_id`."""
    clean_schema = db_schema.strip().strip("/") or "public"
    clean_ext = extension.strip().lstrip(".").lower()
    raw_path = f"{clean_schema}/avatars/{user_id}/{uuid4()}.{clean_ext}"
    return normalize_object_path(raw_path)


def is_user_owned_avatar_path(storage_path: str | None, *, user_id: UUID) -> bool:
    """Verify a stored avatar path belongs strictly to this user's private avatar prefix."""
    if not storage_path:
        return False
    marker = f"/avatars/{user_id}/"
    return marker in storage_path


def get_profile_storage_client(settings: Settings) -> SupabaseStorageClient | None:
    """Return a configured Storage client or None when Storage credentials are absent."""
    if not is_storage_configured(settings):
        return None
    return SupabaseStorageClient(settings)


async def resolve_avatar_signed_url(
    *,
    storage_path: str | None,
    user_id: UUID,
    storage_client: SupabaseStorageClient | None,
    settings: Settings,
) -> str | None:
    """Generate a short-lived signed URL for an existing user-owned private avatar."""
    if not storage_path or not is_user_owned_avatar_path(storage_path, user_id=user_id):
        return None
    client = storage_client or get_profile_storage_client(settings)
    if client is None:
        return None
    try:
        return await client.create_signed_url(
            storage_path,
            expires_in=AVATAR_SIGNED_URL_TTL_SECONDS,
        )
    except (StorageConfigurationError, StorageError):
        return None
