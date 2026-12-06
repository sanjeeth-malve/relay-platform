"""Asynchronous private Supabase Storage REST client for document objects."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx

from backend.core.config import Settings, get_settings
from backend.core.errors import BadGatewayError, BadRequestError, ServiceUnavailableError
from backend.core.logging import redact_secrets
from backend.db.connection import collect_redaction_secrets

DEFAULT_SIGNED_URL_TTL_SECONDS = 300
MAX_SIGNED_URL_TTL_SECONDS = 86_400
DEFAULT_MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5.0
DEFAULT_REQUEST_TIMEOUT_SECONDS = 15.0

_CONTROL_OR_UNSAFE_PATH_RE = re.compile(r"[\x00-\x1f\x7f\\?#]")


class StorageConfigurationError(ServiceUnavailableError):
    """Raised when required Supabase Storage settings are missing or invalid."""


class StoragePathError(BadRequestError):
    """Raised when a Storage bucket name or object path fails traversal/safety checks."""


class StorageError(BadGatewayError):
    """Base error for Supabase Storage upstream/transport failures."""


class StorageUploadError(StorageError):
    """Raised when uploading a private object to Supabase Storage fails."""


class StorageSignedUrlError(StorageError):
    """Raised when generating or validating a private signed URL fails."""


class StorageDeleteError(StorageError):
    """Raised when deleting an object from Supabase Storage fails."""


class StorageDownloadError(StorageError):
    """Raised when downloading a private object from Supabase Storage fails."""


class StorageListError(StorageError):
    """Raised when listing private objects in Supabase Storage fails."""


@dataclass(frozen=True)
class StoredObject:
    """Metadata returned after successfully storing a private object."""

    bucket: str
    path: str
    content_type: str
    size_bytes: int


@dataclass(frozen=True)
class DownloadedObject:
    """Private object bytes and metadata returned from authenticated Storage download."""

    bucket: str
    path: str
    content_type: str | None
    size_bytes: int
    content: bytes


@dataclass(frozen=True)
class ListedStorageObject:
    """Object metadata returned from paginated Supabase Storage bucket listing."""

    bucket: str
    path: str
    size_bytes: int | None
    content_type: str | None
    updated_at: str | None = None


def build_storage_headers(
    secret_key: str,
    *,
    content_type: str | None = "application/json",
) -> dict[str, str]:
    """Build headers compatible with both sb_secret_ keys and legacy JWT service_role keys.

    Per Supabase API key documentation:
    - New `sb_secret_...` keys are NOT JWTs and must be sent in the `apikey` header only
      (passing them in `Authorization: Bearer` triggers Invalid JWT / 401 errors).
    - Legacy JWT `service_role` keys (`eyJ...`) can also be sent in `Authorization: Bearer`.
    """
    headers: dict[str, str] = {"apikey": secret_key}
    if content_type is not None:
        headers["Content-Type"] = content_type
    if not secret_key.startswith("sb_secret_") and secret_key.count(".") == 2:
        headers["Authorization"] = f"Bearer {secret_key}"
    return headers


def validate_bucket_name(bucket: str) -> str:
    """Validate and return a safe Supabase Storage bucket identifier."""
    cleaned = bucket.strip() if isinstance(bucket, str) else ""
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise StorageConfigurationError("STORAGE_BUCKET is missing or invalid.")
    if _CONTROL_OR_UNSAFE_PATH_RE.search(cleaned):
        raise StorageConfigurationError("STORAGE_BUCKET contains unsafe characters.")
    return cleaned


def normalize_object_path(path: str) -> str:
    """Validate a bucket-relative object path and reject traversal or scheme escapes."""
    if not isinstance(path, str):
        raise StoragePathError("Storage object path must be a string.")
    if not path or path != path.strip():
        raise StoragePathError("Storage object path must be non-empty without surrounding spaces.")
    if path.startswith("/") or _CONTROL_OR_UNSAFE_PATH_RE.search(path):
        raise StoragePathError("Storage object path must be a clean relative path.")
    if "://" in path or ".." in unquote(path):
        raise StoragePathError("Storage object path contains forbidden URL or traversal tokens.")

    segments = path.split("/")
    for seg in segments:
        decoded_seg = unquote(seg)
        if not seg or seg in (".", "..") or decoded_seg in (".", "..") or "\\" in decoded_seg:
            raise StoragePathError("Storage object path contains empty or traversal segments.")

    if "/".join(segments[:2]).lower() == "object/public" or segments[0].lower() == "public":
        raise StoragePathError("Storage object path cannot reference public object paths.")

    return "/".join(segments)


def _encode_object_path(clean_path: str) -> str:
    return "/".join(quote(segment, safe="") for segment in clean_path.split("/"))


def _extract_secret_key(settings: Settings) -> str:
    """Safely extract and trim SUPABASE_SECRET_KEY from Settings."""
    raw_secret = getattr(settings, "SUPABASE_SECRET_KEY", None)
    if raw_secret is None:
        return ""
    if hasattr(raw_secret, "get_secret_value"):
        return str(raw_secret.get_secret_value()).strip()
    return str(raw_secret).strip()


def _validate_base_url(
    raw_url: str,
    *,
    require_https: bool = False,
) -> tuple[str, str, str]:
    cleaned = raw_url.strip().rstrip("/") if isinstance(raw_url, str) else ""
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError:
        raise StorageConfigurationError("SUPABASE_URL is not a valid URL.") from None

    scheme = parsed.scheme.lower()
    if require_https:
        if scheme == "http":
            raise StorageConfigurationError("SUPABASE_URL must use https:// when AUTH_MODE=prod.")
        if (
            scheme != "https"
            or not parsed.netloc
            or not parsed.hostname
            or any(ch.isspace() for ch in parsed.netloc)
        ):
            raise StorageConfigurationError(
                "SUPABASE_URL must be configured as an https:// URL when AUTH_MODE=prod."
            )
    elif (
        scheme not in ("http", "https")
        or not parsed.netloc
        or not parsed.hostname
        or any(ch.isspace() for ch in parsed.netloc)
    ):
        raise StorageConfigurationError(
            "SUPABASE_URL must be configured as an http(s) URL before using Storage."
        )

    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise StorageConfigurationError(
            "SUPABASE_URL must not contain credentials, query parameters, or fragments."
        )
    normalized = f"{scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
    return normalized, scheme, parsed.netloc


def validate_production_storage_config(settings: Settings | None = None) -> list[str]:
    """Validate required Supabase Storage settings for AUTH_MODE=prod without network I/O."""
    cfg = settings or get_settings()
    if getattr(cfg, "AUTH_MODE", "dev") != "prod":
        return []

    issues: list[str] = []
    secrets = collect_redaction_secrets(cfg) if hasattr(cfg, "secret_values") else []
    secret = _extract_secret_key(cfg)
    if secret and secret not in secrets:
        secrets.append(secret)

    try:
        _validate_base_url(getattr(cfg, "SUPABASE_URL", ""), require_https=True)
    except StorageConfigurationError as exc:
        issues.append(redact_secrets(exc.message, secrets))

    if not secret:
        issues.append("SUPABASE_SECRET_KEY must be configured when AUTH_MODE=prod.")

    try:
        validate_bucket_name(getattr(cfg, "STORAGE_BUCKET", ""))
    except StorageConfigurationError as exc:
        issues.append(redact_secrets(exc.message, secrets))

    return issues


def is_storage_configured(settings: Settings | None = None) -> bool:
    """Return True when Supabase Storage settings satisfy current runtime requirements."""
    cfg = settings or get_settings()
    try:
        require_https = getattr(cfg, "AUTH_MODE", "dev") == "prod"
        _validate_base_url(getattr(cfg, "SUPABASE_URL", ""), require_https=require_https)
        if not _extract_secret_key(cfg):
            return False
        validate_bucket_name(getattr(cfg, "STORAGE_BUCKET", ""))
    except StorageConfigurationError:
        return False
    return True


class SupabaseStorageClient:
    """Async REST client for private Supabase Storage bucket operations."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> None:
        self._settings = settings
        self._injected_client = client
        self._transport = transport
        self._timeout = timeout or httpx.Timeout(
            timeout=DEFAULT_REQUEST_TIMEOUT_SECONDS,
            connect=DEFAULT_CONNECT_TIMEOUT_SECONDS,
        )
        self._owned_client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> SupabaseStorageClient:
        if self._injected_client is None and self._owned_client is None:
            self._owned_client = httpx.AsyncClient(
                transport=self._transport,
                timeout=self._timeout,
                follow_redirects=False,
            )
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close any client created and owned by this wrapper."""
        if self._owned_client is not None:
            client = self._owned_client
            self._owned_client = None
            await client.aclose()

    def _resolve_config(self) -> tuple[str, str, str, str, str, list[str]]:
        cfg = self._settings or get_settings()
        require_https = getattr(cfg, "AUTH_MODE", "dev") == "prod"
        base_url, scheme, netloc = _validate_base_url(
            getattr(cfg, "SUPABASE_URL", ""),
            require_https=require_https,
        )
        secret = _extract_secret_key(cfg)
        if not secret:
            raise StorageConfigurationError(
                "SUPABASE_SECRET_KEY must be configured before using Storage."
            )
        bucket = validate_bucket_name(getattr(cfg, "STORAGE_BUCKET", ""))
        secrets = collect_redaction_secrets(cfg) if hasattr(cfg, "secret_values") else []
        if secret not in secrets:
            secrets.append(secret)
        return base_url, scheme, netloc, secret, bucket, secrets

    def _sanitize(self, message: str, secrets: list[str]) -> str:
        return redact_secrets(message, secrets)

    @asynccontextmanager
    async def _acquire_client(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._injected_client is not None:
            yield self._injected_client
            return
        if self._owned_client is not None:
            yield self._owned_client
            return
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=self._timeout,
            follow_redirects=False,
        ) as temp_client:
            yield temp_client

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        secrets: list[str],
        error_cls: type[StorageError],
        content: bytes | None = None,
        json_body: dict[str, object] | None = None,
    ) -> httpx.Response:
        try:
            async with self._acquire_client() as client:
                return await client.request(
                    method,
                    url,
                    headers=headers,
                    content=content,
                    json=json_body,
                    timeout=self._timeout,
                    follow_redirects=False,
                )
        except httpx.TimeoutException as exc:
            safe_detail = self._sanitize(str(exc) or exc.__class__.__name__, secrets)
            raise error_cls(f"Supabase Storage request timed out ({safe_detail}).") from None
        except httpx.HTTPError as exc:
            safe_detail = self._sanitize(str(exc) or exc.__class__.__name__, secrets)
            raise error_cls(f"Supabase Storage transport error ({safe_detail}).") from None

    async def upload_object(
        self,
        path: str,
        content: bytes,
        content_type: str,
        *,
        upsert: bool = False,
    ) -> StoredObject:
        """Upload binary content to a private Supabase Storage object path."""
        if not isinstance(content, bytes) or len(content) == 0:
            raise BadRequestError("Upload content must be non-empty bytes.")
        cleaned_ct = content_type.strip() if isinstance(content_type, str) else ""
        if not cleaned_ct or _CONTROL_OR_UNSAFE_PATH_RE.search(cleaned_ct):
            raise BadRequestError("Upload content_type must be a valid MIME type.")

        clean_path = normalize_object_path(path)
        base_url, _scheme, _netloc, secret, bucket, secrets = self._resolve_config()
        encoded_bucket = quote(bucket, safe="")
        encoded_path = _encode_object_path(clean_path)
        endpoint = f"{base_url}/storage/v1/object/{encoded_bucket}/{encoded_path}"

        headers = build_storage_headers(secret, content_type=cleaned_ct)
        headers["x-upsert"] = "true" if upsert else "false"

        resp = await self._request(
            "POST",
            endpoint,
            headers=headers,
            secrets=secrets,
            error_cls=StorageUploadError,
            content=content,
        )
        if resp.status_code not in (200, 201):
            safe_body = self._sanitize(resp.text, secrets)[:300]
            raise StorageUploadError(
                f"Supabase Storage upload failed with HTTP {resp.status_code}: {safe_body}"
            )

        return StoredObject(
            bucket=bucket,
            path=clean_path,
            content_type=cleaned_ct,
            size_bytes=len(content),
        )

    async def create_signed_url(
        self,
        path: str,
        expires_in: int = DEFAULT_SIGNED_URL_TTL_SECONDS,
    ) -> str:
        """Create and validate a short-lived signed URL for a private Storage object."""
        if (
            isinstance(expires_in, bool)
            or not isinstance(expires_in, int)
            or not (1 <= expires_in <= MAX_SIGNED_URL_TTL_SECONDS)
        ):
            raise BadRequestError(
                f"Signed URL expires_in must be an integer between 1 and "
                f"{MAX_SIGNED_URL_TTL_SECONDS} seconds."
            )

        clean_path = normalize_object_path(path)
        base_url, expected_scheme, expected_netloc, secret, bucket, secrets = self._resolve_config()
        encoded_bucket = quote(bucket, safe="")
        encoded_path = _encode_object_path(clean_path)
        endpoint = f"{base_url}/storage/v1/object/sign/{encoded_bucket}/{encoded_path}"
        headers = build_storage_headers(secret, content_type="application/json")

        resp = await self._request(
            "POST",
            endpoint,
            headers=headers,
            secrets=secrets,
            error_cls=StorageSignedUrlError,
            json_body={"expiresIn": expires_in},
        )
        if resp.status_code != 200:
            safe_body = self._sanitize(resp.text, secrets)[:300]
            raise StorageSignedUrlError(
                f"Supabase Storage signed URL creation failed with HTTP {resp.status_code}: "
                f"{safe_body}"
            )

        try:
            payload = resp.json()
        except ValueError:
            raise StorageSignedUrlError(
                "Supabase Storage signed URL response was not valid JSON."
            ) from None

        if not isinstance(payload, dict):
            raise StorageSignedUrlError(
                "Supabase Storage signed URL response payload must be a JSON object."
            )

        raw_signed = payload.get("signedURL")
        if not isinstance(raw_signed, str) or not raw_signed.strip():
            raise StorageSignedUrlError(
                "Supabase Storage signed URL response did not contain a valid signedURL string."
            )

        return self._resolve_and_validate_signed_url(
            raw_signed.strip(),
            base_url=base_url,
            expected_scheme=expected_scheme,
            expected_netloc=expected_netloc,
            secrets=secrets,
        )

    def _resolve_and_validate_signed_url(
        self,
        raw_signed: str,
        *,
        base_url: str,
        expected_scheme: str,
        expected_netloc: str,
        secrets: list[str],
    ) -> str:
        parsed_raw = urlsplit(raw_signed)
        base_parsed = urlsplit(base_url)
        base_path_prefix = base_parsed.path.rstrip("/")

        if parsed_raw.scheme or parsed_raw.netloc:
            if parsed_raw.scheme != expected_scheme or parsed_raw.netloc != expected_netloc:
                raise StorageSignedUrlError(
                    "Supabase Storage returned a signed URL pointing to an unexpected host."
                )
            resolved = raw_signed
        elif raw_signed.startswith("/storage/v1/"):
            origin = f"{expected_scheme}://{expected_netloc}{base_path_prefix}"
            resolved = f"{origin}{raw_signed}"
        elif raw_signed.startswith("/object/sign/"):
            resolved = f"{base_url}/storage/v1{raw_signed}"
        elif raw_signed.startswith("object/sign/"):
            resolved = f"{base_url}/storage/v1/{raw_signed}"
        else:
            safe_val = self._sanitize(raw_signed, secrets)[:120]
            raise StorageSignedUrlError(
                f"Supabase Storage returned an unsupported signed URL path format: {safe_val}"
            )

        parsed_final = urlsplit(resolved)
        if parsed_final.scheme != expected_scheme or parsed_final.netloc != expected_netloc:
            raise StorageSignedUrlError(
                "Resolved Supabase Storage signed URL does not match configured Storage host."
            )
        if "/object/public/" in parsed_final.path or "/object/sign/" not in parsed_final.path:
            raise StorageSignedUrlError(
                "Supabase Storage signed URL does not point to a private signed object endpoint."
            )
        token_values = parse_qs(parsed_final.query).get("token")
        if not token_values or not token_values[0].strip():
            raise StorageSignedUrlError(
                "Supabase Storage signed URL response is missing a non-empty token parameter."
            )
        return resolved

    async def delete_object(self, path: str) -> None:
        """Delete a private object from Supabase Storage."""
        clean_path = normalize_object_path(path)
        base_url, _scheme, _netloc, secret, bucket, secrets = self._resolve_config()
        encoded_bucket = quote(bucket, safe="")
        encoded_path = _encode_object_path(clean_path)
        endpoint = f"{base_url}/storage/v1/object/{encoded_bucket}/{encoded_path}"
        headers = build_storage_headers(secret, content_type=None)

        resp = await self._request(
            "DELETE",
            endpoint,
            headers=headers,
            secrets=secrets,
            error_cls=StorageDeleteError,
        )
        if resp.status_code not in (200, 204):
            safe_body = self._sanitize(resp.text, secrets)[:300]
            raise StorageDeleteError(
                f"Supabase Storage delete failed with HTTP {resp.status_code}: {safe_body}"
            )

    async def download_object(
        self,
        path: str,
        *,
        max_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
    ) -> DownloadedObject:
        """Download private object bytes using authenticated Storage REST endpoint with size cap."""
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
            raise BadRequestError("max_bytes must be a positive integer.")

        clean_path = normalize_object_path(path)
        base_url, _scheme, _netloc, secret, bucket, secrets = self._resolve_config()
        encoded_bucket = quote(bucket, safe="")
        encoded_path = _encode_object_path(clean_path)
        endpoint = f"{base_url}/storage/v1/object/authenticated/{encoded_bucket}/{encoded_path}"
        headers = build_storage_headers(secret, content_type=None)

        try:
            async with (
                self._acquire_client() as client,
                client.stream(
                    "GET",
                    endpoint,
                    headers=headers,
                    timeout=self._timeout,
                    follow_redirects=False,
                ) as resp,
            ):
                if resp.status_code != 200:
                    err_chunks: list[bytes] = []
                    err_bytes = 0
                    async for chunk in resp.aiter_bytes():
                        if not chunk:
                            continue
                        err_chunks.append(chunk)
                        err_bytes += len(chunk)
                        if err_bytes >= 1024:
                            break
                    raw_err = b"".join(err_chunks)[:1024].decode("utf-8", errors="replace")
                    safe_body = self._sanitize(raw_err, secrets)[:300]
                    raise StorageDownloadError(
                        f"Supabase Storage download failed with HTTP {resp.status_code}: "
                        f"{safe_body}"
                    )

                raw_length = resp.headers.get("content-length")
                if raw_length is not None:
                    try:
                        declared_length = int(raw_length.strip())
                    except ValueError:
                        declared_length = -1
                    if declared_length > max_bytes:
                        raise StorageDownloadError(
                            f"Storage object exceeds maximum allowed size of {max_bytes} bytes."
                        )

                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise StorageDownloadError(
                            f"Storage object exceeds maximum allowed size of {max_bytes} bytes."
                        )
                    chunks.append(chunk)

                if total == 0:
                    raise StorageDownloadError("Downloaded Storage object is empty.")

                raw_ct = resp.headers.get("content-type", "")
                cleaned_ct = raw_ct.split(";", 1)[0].strip().lower() or None
                return DownloadedObject(
                    bucket=bucket,
                    path=clean_path,
                    content_type=cleaned_ct,
                    size_bytes=total,
                    content=b"".join(chunks),
                )
        except StorageError:
            raise
        except httpx.TimeoutException as exc:
            safe_detail = self._sanitize(str(exc) or exc.__class__.__name__, secrets)
            raise StorageDownloadError(
                f"Supabase Storage request timed out ({safe_detail})."
            ) from None
        except httpx.HTTPError as exc:
            safe_detail = self._sanitize(str(exc) or exc.__class__.__name__, secrets)
            raise StorageDownloadError(
                f"Supabase Storage transport error ({safe_detail})."
            ) from None

    async def list_objects(
        self,
        *,
        prefix: str = "",
        page_size: int = 100,
    ) -> list[ListedStorageObject]:
        """Recursively enumerate objects in the configured bucket using paginated list calls."""
        if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
            raise BadRequestError("page_size must be a positive integer.")

        clean_prefix = prefix.strip().strip("/")
        if clean_prefix:
            clean_prefix = normalize_object_path(clean_prefix)

        base_url, _scheme, _netloc, secret, bucket, secrets = self._resolve_config()
        encoded_bucket = quote(bucket, safe="")
        endpoint = f"{base_url}/storage/v1/object/list/{encoded_bucket}"
        headers = build_storage_headers(secret, content_type="application/json")

        results: list[ListedStorageObject] = []
        seen_paths: set[str] = set()
        queue: list[str] = [clean_prefix]
        visited_prefixes: set[str] = set()

        while queue:
            current_prefix = queue.pop(0)
            if current_prefix in visited_prefixes:
                continue
            visited_prefixes.add(current_prefix)
            api_prefix = f"{current_prefix}/" if current_prefix else ""
            offset = 0

            while True:
                resp = await self._request(
                    "POST",
                    endpoint,
                    headers=headers,
                    secrets=secrets,
                    error_cls=StorageListError,
                    json_body={
                        "prefix": api_prefix,
                        "limit": page_size,
                        "offset": offset,
                        "sortBy": {"column": "name", "order": "asc"},
                    },
                )
                if resp.status_code != 200:
                    safe_body = self._sanitize(resp.text, secrets)[:300]
                    raise StorageListError(
                        f"Supabase Storage list failed with HTTP {resp.status_code}: {safe_body}"
                    )

                try:
                    entries = resp.json()
                except ValueError:
                    raise StorageListError(
                        "Supabase Storage list response was not valid JSON."
                    ) from None

                if not isinstance(entries, list):
                    raise StorageListError("Supabase Storage list response must be a JSON array.")

                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    raw_name = entry.get("name")
                    if not isinstance(raw_name, str) or not raw_name.strip("/"):
                        continue
                    name_part = raw_name.strip("/")
                    full_path = (
                        name_part
                        if (api_prefix and name_part.startswith(api_prefix))
                        else f"{api_prefix}{name_part}"
                    )
                    entry_id = entry.get("id")
                    metadata = entry.get("metadata")
                    is_folder = entry_id is None and metadata is None
                    if is_folder:
                        if full_path not in visited_prefixes:
                            queue.append(full_path)
                        continue

                    clean_path = normalize_object_path(full_path)
                    if clean_path in seen_paths:
                        continue
                    seen_paths.add(clean_path)

                    meta_dict = metadata if isinstance(metadata, dict) else {}
                    raw_size = meta_dict.get("size")
                    size_bytes = int(raw_size) if isinstance(raw_size, int) else None
                    raw_ct = meta_dict.get("mimetype") or meta_dict.get("contentType")
                    content_type = (
                        str(raw_ct).strip() if isinstance(raw_ct, str) and raw_ct else None
                    )
                    raw_updated = entry.get("updated_at")
                    updated_at = (
                        str(raw_updated).strip()
                        if isinstance(raw_updated, str) and raw_updated
                        else None
                    )
                    results.append(
                        ListedStorageObject(
                            bucket=bucket,
                            path=clean_path,
                            size_bytes=size_bytes,
                            content_type=content_type,
                            updated_at=updated_at,
                        )
                    )

                if len(entries) < page_size:
                    break
                offset += page_size

        results.sort(key=lambda item: item.path)
        return results
