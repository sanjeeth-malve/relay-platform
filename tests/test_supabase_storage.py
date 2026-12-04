"""Offline tests for SupabaseStorageClient using httpx.MockTransport (no network)."""

from __future__ import annotations

from urllib.parse import quote

import httpx
import pytest

from backend.core.config import Settings
from backend.integrations.supabase_storage import (
    StorageConfigurationError,
    StorageDeleteError,
    StorageDownloadError,
    StoragePathError,
    StorageSignedUrlError,
    StorageUploadError,
    SupabaseStorageClient,
    build_storage_headers,
    is_storage_configured,
    normalize_object_path,
    validate_production_storage_config,
)

SB_SECRET = "sb_secret_test_top_secret_key_123456"
LEGACY_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.supersecret_signature"
DB_URL = "postgresql://postgres:dbpassword_secret@db.example.com:5432/postgres"


def _storage_settings(
    *,
    supabase_url: str = "https://projref.supabase.co",
    secret_key: str | None = SB_SECRET,
    bucket: str = "documents",
) -> Settings:
    return Settings(
        SUPABASE_URL=supabase_url,
        SUPABASE_SECRET_KEY=secret_key,
        STORAGE_BUCKET=bucket,
        DATABASE_URL=DB_URL,
        _env_file=None,
    )


async def test_upload_signed_url_and_delete_success_with_private_endpoints() -> None:
    recorded: list[httpx.Request] = []
    object_path = "relay_sanjeet/22222222-2222-4222-8222-222222222222/3333/Tax Invoice (1).pdf"

    def _handler(request: httpx.Request) -> httpx.Response:
        recorded.append(request)
        if request.method == "POST" and "/storage/v1/object/sign/" in request.url.path:
            return httpx.Response(
                200,
                json={"signedURL": f"/object/sign/documents/{quote(object_path)}?token=sig-tok-1"},
            )
        if request.method == "POST":
            return httpx.Response(200, json={"Key": f"documents/{object_path}"})
        if request.method == "DELETE":
            return httpx.Response(200, json={"message": "Deleted"})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    settings = _storage_settings()

    async with SupabaseStorageClient(settings, transport=transport) as storage:
        stored = await storage.upload_object(object_path, b"%PDF-1.4\n...", "application/pdf")
        assert stored.bucket == "documents"
        assert stored.path == object_path
        assert stored.content_type == "application/pdf"
        assert stored.size_bytes == len(b"%PDF-1.4\n...")

        signed = await storage.create_signed_url(object_path, expires_in=300)
        assert signed == (
            "https://projref.supabase.co/storage/v1/object/sign/documents/"
            "relay_sanjeet/22222222-2222-4222-8222-222222222222/3333/"
            "Tax%20Invoice%20%281%29.pdf?token=sig-tok-1"
        )
        assert "/object/public/" not in signed

        await storage.delete_object(object_path)

    assert len(recorded) == 3
    for req in recorded:
        assert "/object/public/" not in str(req.url)
        assert req.headers["apikey"] == SB_SECRET
        assert "authorization" not in req.headers

    upload_req, sign_req, delete_req = recorded
    assert upload_req.method == "POST"
    assert upload_req.url.raw_path == (
        b"/storage/v1/object/documents/relay_sanjeet/"
        b"22222222-2222-4222-8222-222222222222/3333/Tax%20Invoice%20%281%29.pdf"
    )
    assert upload_req.headers["x-upsert"] == "false"
    assert upload_req.headers["content-type"] == "application/pdf"
    assert upload_req.content == b"%PDF-1.4\n..."

    assert sign_req.method == "POST"
    assert sign_req.url.raw_path == (
        b"/storage/v1/object/sign/documents/relay_sanjeet/"
        b"22222222-2222-4222-8222-222222222222/3333/Tax%20Invoice%20%281%29.pdf"
    )
    assert sign_req.content == b'{"expiresIn":300}'
    assert delete_req.method == "DELETE"
    assert delete_req.url.raw_path == upload_req.url.raw_path


@pytest.mark.parametrize(
    ("raw_signed", "expected_url"),
    [
        (
            "/object/sign/documents/a/b.pdf?token=tok1",
            "https://projref.supabase.co/storage/v1/object/sign/documents/a/b.pdf?token=tok1",
        ),
        (
            "/storage/v1/object/sign/documents/a/b.pdf?token=tok2",
            "https://projref.supabase.co/storage/v1/object/sign/documents/a/b.pdf?token=tok2",
        ),
        (
            "https://projref.supabase.co/storage/v1/object/sign/documents/a/b.pdf?token=tok3",
            "https://projref.supabase.co/storage/v1/object/sign/documents/a/b.pdf?token=tok3",
        ),
    ],
)
async def test_signed_url_relative_and_same_host_absolute_formats(
    raw_signed: str, expected_url: str
) -> None:
    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"signedURL": raw_signed})
    )
    storage = SupabaseStorageClient(_storage_settings(), transport=transport)
    signed = await storage.create_signed_url("a/b.pdf", expires_in=120)
    assert signed == expected_url


def test_legacy_jwt_header_includes_bearer() -> None:
    headers = build_storage_headers(LEGACY_JWT, content_type="image/png")
    assert headers["apikey"] == LEGACY_JWT
    assert headers["Authorization"] == f"Bearer {LEGACY_JWT}"
    assert headers["Content-Type"] == "image/png"


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        " leading/a.pdf",
        "/leading/a.pdf",
        "trailing/",
        "a//b.pdf",
        "a/./b.pdf",
        "a/../b.pdf",
        "../secret.pdf",
        "a\\b.pdf",
        "a\x00b.pdf",
        "%2e%2e/secret.pdf",
        "https://evil.com/a.pdf",
        "public/a.pdf",
        "object/public/a.pdf",
        "a/b.pdf?download=1",
        "a/b.pdf#frag",
    ],
)
async def test_invalid_and_traversal_paths_rejected_without_network(bad_path: str) -> None:
    def _should_not_run(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Network request must not run for bad path: {request.url}")

    transport = httpx.MockTransport(_should_not_run)
    storage = SupabaseStorageClient(_storage_settings(), transport=transport)

    with pytest.raises(StoragePathError):
        normalize_object_path(bad_path)
    with pytest.raises(StoragePathError):
        await storage.upload_object(bad_path, b"%PDF-1.4\n", "application/pdf")
    with pytest.raises(StoragePathError):
        await storage.create_signed_url(bad_path)
    with pytest.raises(StoragePathError):
        await storage.delete_object(bad_path)
    with pytest.raises(StoragePathError):
        await storage.download_object(bad_path)


async def test_missing_or_invalid_storage_configuration_fails_loudly() -> None:
    for bad_settings in (
        _storage_settings(supabase_url=""),
        _storage_settings(supabase_url="ftp://projref.supabase.co"),
        _storage_settings(supabase_url="https://user:pass@projref.supabase.co"),
        _storage_settings(secret_key=None),
        _storage_settings(secret_key="   "),
        _storage_settings(bucket=""),
        _storage_settings(bucket="../evil"),
    ):
        storage = SupabaseStorageClient(bad_settings)
        with pytest.raises(StorageConfigurationError):
            await storage.upload_object("a/b.pdf", b"%PDF-1.4\n", "application/pdf")
        with pytest.raises(StorageConfigurationError):
            await storage.create_signed_url("a/b.pdf")
        with pytest.raises(StorageConfigurationError):
            await storage.delete_object("a/b.pdf")
        with pytest.raises(StorageConfigurationError):
            await storage.download_object("a/b.pdf")


async def test_http_errors_and_secret_redaction() -> None:
    def _error_handler(request: httpx.Request) -> httpx.Response:
        body = f"Upstream rejected apikey={SB_SECRET} jwt={LEGACY_JWT} dsn={DB_URL}"
        return httpx.Response(409, text=body)

    transport = httpx.MockTransport(_error_handler)
    storage = SupabaseStorageClient(_storage_settings(secret_key=LEGACY_JWT), transport=transport)

    with pytest.raises(StorageUploadError) as upload_exc:
        await storage.upload_object("a/b.pdf", b"%PDF-1.4\n", "application/pdf")
    assert "409" in str(upload_exc.value)
    assert SB_SECRET not in str(upload_exc.value)
    assert LEGACY_JWT not in str(upload_exc.value)
    assert "dbpassword_secret" not in str(upload_exc.value)

    with pytest.raises(StorageSignedUrlError) as sign_exc:
        await storage.create_signed_url("a/b.pdf")
    assert "409" in str(sign_exc.value)
    assert LEGACY_JWT not in str(sign_exc.value)
    assert "dbpassword_secret" not in str(sign_exc.value)

    with pytest.raises(StorageDeleteError) as del_exc:
        await storage.delete_object("a/b.pdf")
    assert "409" in str(del_exc.value)
    assert LEGACY_JWT not in str(del_exc.value)
    assert "dbpassword_secret" not in str(del_exc.value)


@pytest.mark.parametrize(
    "bad_response",
    [
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json=["unexpected", "list"]),
        httpx.Response(200, json={"signedURL": ""}),
        httpx.Response(200, json={}),
        httpx.Response(
            200, json={"signedURL": "https://evil.example.com/storage/v1/object/sign/a?token=1"}
        ),
        httpx.Response(200, json={"signedURL": "//evil.example.com/object/sign/a?token=1"}),
        httpx.Response(200, json={"signedURL": "/object/public/documents/a.pdf?token=1"}),
        httpx.Response(200, json={"signedURL": "/object/sign/documents/a.pdf"}),
        httpx.Response(200, json={"signedURL": "/object/sign/documents/a.pdf?token="}),
        httpx.Response(200, json={"signedURL": "/unexpected/path?token=1"}),
    ],
)
async def test_malformed_or_unsafe_signed_url_responses_rejected(
    bad_response: httpx.Response,
) -> None:
    transport = httpx.MockTransport(lambda _req: bad_response)
    storage = SupabaseStorageClient(_storage_settings(), transport=transport)
    with pytest.raises(StorageSignedUrlError):
        await storage.create_signed_url("a/b.pdf")


async def test_timeout_and_transport_errors_sanitized() -> None:
    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout reaching {request.url} key={SB_SECRET}", request=request)

    timeout_storage = SupabaseStorageClient(
        _storage_settings(),
        transport=httpx.MockTransport(_timeout_handler),
    )
    with pytest.raises(StorageUploadError) as exc_info:
        await timeout_storage.upload_object("a/b.pdf", b"%PDF-1.4\n", "application/pdf")
    assert "timed out" in str(exc_info.value)
    assert SB_SECRET not in str(exc_info.value)

    def _connect_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed with {LEGACY_JWT} and {DB_URL}", request=request)

    connect_storage = SupabaseStorageClient(
        _storage_settings(secret_key=LEGACY_JWT),
        transport=httpx.MockTransport(_connect_handler),
    )
    with pytest.raises(StorageDeleteError) as del_exc:
        await connect_storage.delete_object("a/b.pdf")
    assert "transport error" in str(del_exc.value)
    assert LEGACY_JWT not in str(del_exc.value)
    assert "dbpassword_secret" not in str(del_exc.value)


async def test_injected_and_owned_client_lifecycle() -> None:
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json={"Key": "ok"}))
    injected = httpx.AsyncClient(transport=transport)
    try:
        async with SupabaseStorageClient(_storage_settings(), client=injected) as storage:
            await storage.upload_object("a/b.pdf", b"%PDF-1.4\n", "application/pdf")
        # Injected client remains open because the wrapper does not own it.
        assert injected.is_closed is False
    finally:
        await injected.aclose()

    owned_wrapper = SupabaseStorageClient(_storage_settings(), transport=transport)
    async with owned_wrapper:
        await owned_wrapper.upload_object("a/b.pdf", b"%PDF-1.4\n", "application/pdf")
        assert owned_wrapper._owned_client is not None
        internal = owned_wrapper._owned_client
        assert internal.is_closed is False
    assert owned_wrapper._owned_client is None
    assert internal.is_closed is True


async def test_download_object_authenticated_bounds_and_redacted_errors() -> None:
    object_path = "relay_sanjeet/22222222-2222-4222-8222-222222222222/3333/inv.pdf"
    recorded: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        recorded.append(request)
        if request.url.path.endswith("/oversize.pdf"):
            return httpx.Response(
                200,
                content=b"A" * 64,
                headers={"content-type": "application/pdf"},
            )
        if request.url.path.endswith("/empty.pdf"):
            return httpx.Response(200, content=b"", headers={"content-type": "application/pdf"})
        if request.url.path.endswith("/missing.pdf"):
            return httpx.Response(404, text=f"not found key={SB_SECRET}")
        return httpx.Response(
            200,
            content=b"%PDF-1.7\nhello",
            headers={"content-type": "application/pdf; charset=utf-8"},
        )

    storage = SupabaseStorageClient(_storage_settings(), transport=httpx.MockTransport(_handler))
    async with storage:
        downloaded = await storage.download_object(object_path, max_bytes=1024)
        assert downloaded.bucket == "documents"
        assert downloaded.path == object_path
        assert downloaded.content_type == "application/pdf"
        assert downloaded.size_bytes == len(b"%PDF-1.7\nhello")
        assert downloaded.content == b"%PDF-1.7\nhello"

        with pytest.raises(StorageDownloadError, match="maximum allowed size"):
            await storage.download_object("relay_sanjeet/org/doc/oversize.pdf", max_bytes=32)

        with pytest.raises(StorageDownloadError, match="empty"):
            await storage.download_object("relay_sanjeet/org/doc/empty.pdf", max_bytes=1024)

        with pytest.raises(StorageDownloadError) as err_info:
            await storage.download_object("relay_sanjeet/org/doc/missing.pdf", max_bytes=1024)
        assert "404" in str(err_info.value)
        assert SB_SECRET not in str(err_info.value)

    assert len(recorded) == 4
    first_req = recorded[0]
    assert first_req.method == "GET"
    assert "/object/public/" not in str(first_req.url)
    assert first_req.url.path == (
        "/storage/v1/object/authenticated/documents/"
        "relay_sanjeet/22222222-2222-4222-8222-222222222222/3333/inv.pdf"
    )
    assert first_req.headers["apikey"] == SB_SECRET


def test_validate_production_storage_config_and_dev_compatibility() -> None:
    valid_prod = Settings(
        AUTH_MODE="prod",
        SUPABASE_URL="https://projref.supabase.co",
        SUPABASE_SECRET_KEY=SB_SECRET,
        STORAGE_BUCKET="documents",
        DATABASE_URL=DB_URL + "?sslmode=require",
        _env_file=None,
    )
    assert validate_production_storage_config(valid_prod) == []
    assert is_storage_configured(valid_prod) is True

    # Dev mode stays permissive for startup validation even without Storage credentials,
    # while local HTTP mock URLs remain supported in SupabaseStorageClient.
    dev_missing = Settings(
        AUTH_MODE="dev",
        SUPABASE_URL="",
        SUPABASE_SECRET_KEY=None,
        STORAGE_BUCKET="documents",
        _env_file=None,
    )
    assert validate_production_storage_config(dev_missing) == []
    assert is_storage_configured(dev_missing) is False

    dev_http = Settings(
        AUTH_MODE="dev",
        SUPABASE_URL="http://localhost:54321",
        SUPABASE_SECRET_KEY=SB_SECRET,
        STORAGE_BUCKET="documents",
        _env_file=None,
    )
    assert validate_production_storage_config(dev_http) == []
    assert is_storage_configured(dev_http) is True


@pytest.mark.parametrize(
    ("url", "secret", "bucket", "expected_fragment"),
    [
        ("", SB_SECRET, "documents", "https:// URL"),
        ("   ", SB_SECRET, "documents", "https:// URL"),
        ("http://projref.supabase.co", SB_SECRET, "documents", "must use https://"),
        ("not-a-url", SB_SECRET, "documents", "https:// URL"),
        ("ftp://projref.supabase.co", SB_SECRET, "documents", "https:// URL"),
        ("https://bad host.supabase.co", SB_SECRET, "documents", "https:// URL"),
        ("https://[::1", SB_SECRET, "documents", "not a valid URL"),
        ("https://projref.supabase.co:badport", SB_SECRET, "documents", "not a valid URL"),
        ("https://user:url_secret_pw@projref.supabase.co", SB_SECRET, "documents", "credentials"),
        ("https://projref.supabase.co?token=abc", SB_SECRET, "documents", "credentials"),
        ("https://projref.supabase.co", None, "documents", "SUPABASE_SECRET_KEY"),
        ("https://projref.supabase.co", "", "documents", "SUPABASE_SECRET_KEY"),
        ("https://projref.supabase.co", "   ", "documents", "SUPABASE_SECRET_KEY"),
        ("https://projref.supabase.co", SB_SECRET, "", "STORAGE_BUCKET"),
        ("https://projref.supabase.co", SB_SECRET, "   ", "STORAGE_BUCKET"),
        ("https://projref.supabase.co", SB_SECRET, "../evil", "STORAGE_BUCKET"),
        ("https://projref.supabase.co", SB_SECRET, "docs/nested", "STORAGE_BUCKET"),
    ],
)
async def test_validate_production_storage_config_rejects_invalid_prod_settings_without_leaks(
    url: str,
    secret: str | None,
    bucket: str,
    expected_fragment: str,
) -> None:
    prod_cfg = Settings(
        AUTH_MODE="prod",
        SUPABASE_URL=url,
        SUPABASE_SECRET_KEY=secret,
        STORAGE_BUCKET=bucket,
        DATABASE_URL=DB_URL + "?sslmode=require",
        _env_file=None,
    )
    issues = validate_production_storage_config(prod_cfg)
    assert issues
    joined = "; ".join(issues)
    assert expected_fragment in joined
    assert is_storage_configured(prod_cfg) is False
    assert SB_SECRET not in joined
    assert "url_secret_pw" not in joined
    assert "dbpassword_secret" not in joined

    if url == "http://projref.supabase.co":
        client = SupabaseStorageClient(prod_cfg)
        with pytest.raises(StorageConfigurationError, match="https://"):
            await client.upload_object("a/b.pdf", b"%PDF-1.4\n", "application/pdf")
