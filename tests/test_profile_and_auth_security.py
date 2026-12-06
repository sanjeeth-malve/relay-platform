"""Task 2 tests: Real user profile, private avatar storage, auth & tenant isolation security."""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from PIL import Image

from backend.api.routes.profile import get_profile_storage
from backend.auth.dependencies import (
    clear_jwks_cache,
    get_auth_user_verifier,
    get_db_session,
    get_jwks_cache,
    get_optional_db_session,
)
from backend.core.config import Settings, get_settings
from backend.db.profile import get_user_profile_record
from backend.integrations.supabase_storage import SupabaseStorageClient
from backend.main import create_app
from backend.services.profile import get_profile_storage_client
from scripts.migrate import discover_migrations
from tests.helpers.fake_pg_session import SqliteAsyncSession

SUPABASE_URL = "https://relay-task2-profile-security.supabase.co"
KID = "kid-task2-prof-1"
STORAGE_SECRET = "super-secret-storage-key-do-not-leak"

ORG_RELAY_DEMO = UUID("b1374282-bc9a-46e0-a223-b8950a889a26")
ORG_VECTORS = UUID("22222222-0000-4000-8000-000000000002")

USER_DEMO_CLIENT = UUID("11111111-0000-4000-8000-000000000011")
USER_VECTORS_CLIENT = UUID("22222222-0000-4000-8000-000000000022")
USER_REVIEWER = UUID("33333333-0000-4000-8000-000000000033")
USER_ADMIN = UUID("44444444-0000-4000-8000-000000000044")


def _generate_ec_keypair() -> tuple[ec.EllipticPrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = KID
    jwk["use"] = "sig"
    jwk["alg"] = "ES256"
    return private_key, jwk


def _sign_es256(
    private_key: ec.EllipticPrivateKey,
    *,
    sub: UUID,
    email: str,
    provider: str = "email",
    email_verified: bool | None = True,
    user_metadata_email_verified: bool | None = None,
) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "sub": str(sub),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "iat": now - 5,
        "exp": now + 3600,
        "email": email,
        "app_metadata": {"provider": provider},
    }

    if email_verified is not None:
        payload["email_verified"] = email_verified

    if user_metadata_email_verified is not None:
        payload["user_metadata"] = {"email_verified": user_metadata_email_verified}

    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": KID})


def _make_png_bytes(*, color: tuple[int, int, int] = (20, 90, 50)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (16, 16), color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_jpeg_with_exif() -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (16, 16), color=(120, 40, 20))
    exif = Image.Exif()
    exif[0x010E] = "Sensitive-Camera-GPS-Marker"
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


def _seed_sqlite_profile_env() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    # Apply Migration 13 + Migration 15 extensions onto isolated SQLite DB.
    session.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS staff_organization_memberships (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            staff_role TEXT NOT NULL CHECK (staff_role IN ('reviewer', 'admin')),
            organization_id TEXT NOT NULL REFERENCES clients(id) ON DELETE RESTRICT,
            is_active BOOLEAN NOT NULL DEFAULT 1,
            granted_by TEXT REFERENCES user_profiles(id) ON DELETE RESTRICT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CONSTRAINT uq_staff_org_membership_user_org UNIQUE (user_id, organization_id)
        );

        ALTER TABLE user_profiles ADD COLUMN job_title TEXT NULL;
        ALTER TABLE user_profiles ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata';
        ALTER TABLE user_profiles ADD COLUMN avatar_storage_path TEXT NULL;
        ALTER TABLE user_profiles ADD COLUMN preferences_json TEXT NOT NULL DEFAULT '{}';
        """
    )
    now = datetime.now(UTC).isoformat()
    session.conn.execute(
        "INSERT INTO clients "
        "(id, name, gstin, state_code, business_type, filing_frequency, "
        "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (
            str(ORG_RELAY_DEMO),
            "Relay Demo",
            "29AAACR1234A1Z5",
            "29",
            "pvt_ltd",
            "monthly",
            now,
            now,
        ),
    )
    session.conn.execute(
        "INSERT INTO clients "
        "(id, name, gstin, state_code, business_type, filing_frequency, "
        "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (
            str(ORG_VECTORS),
            "Vectors Pvt Ltd",
            "27AAACV5678B1Z2",
            "27",
            "pvt_ltd",
            "quarterly",
            now,
            now,
        ),
    )
    session.conn.execute(
        "INSERT INTO user_profiles "
        "(id, organization_id, role, display_name, email, job_title, timezone, "
        "avatar_storage_path, preferences_json, is_active, created_at, updated_at) "
        "VALUES (?, ?, 'client', ?, ?, ?, 'Asia/Kolkata', NULL, '{}', 1, ?, ?)",
        (
            str(USER_DEMO_CLIENT),
            str(ORG_RELAY_DEMO),
            "Meera Deshmukh",
            "meera@relaydemo.in",
            "Founder",
            now,
            now,
        ),
    )
    session.conn.execute(
        "INSERT INTO user_profiles "
        "(id, organization_id, role, display_name, email, job_title, timezone, "
        "avatar_storage_path, preferences_json, is_active, created_at, updated_at) "
        "VALUES (?, ?, 'client', ?, ?, ?, 'Asia/Kolkata', NULL, '{}', 1, ?, ?)",
        (
            str(USER_VECTORS_CLIENT),
            str(ORG_VECTORS),
            "Vikram Kulkarni",
            "vikram@vectors.in",
            "Director",
            now,
            now,
        ),
    )
    session.conn.execute(
        "INSERT INTO user_profiles "
        "(id, organization_id, role, display_name, email, job_title, timezone, "
        "avatar_storage_path, preferences_json, is_active, created_at, updated_at) "
        "VALUES (?, NULL, 'reviewer', ?, ?, ?, 'Asia/Kolkata', NULL, '{}', 1, ?, ?)",
        (
            str(USER_REVIEWER),
            "Ananya Rao",
            "ananya@relay.in",
            "Senior Reviewer",
            now,
            now,
        ),
    )
    session.conn.execute(
        "INSERT INTO user_profiles "
        "(id, organization_id, role, display_name, email, job_title, timezone, "
        "avatar_storage_path, preferences_json, is_active, created_at, updated_at) "
        "VALUES (?, NULL, 'admin', ?, ?, ?, 'Asia/Kolkata', NULL, '{}', 1, ?, ?)",
        (
            str(USER_ADMIN),
            "Kavita Nair",
            "kavita@relay.in",
            "Managing Partner",
            now,
            now,
        ),
    )
    # Reviewer belongs ONLY to Relay Demo (NOT Vectors Pvt Ltd).
    session.conn.execute(
        "INSERT INTO staff_organization_memberships "
        "(id, user_id, staff_role, organization_id, is_active, granted_by, created_at, updated_at) "
        "VALUES (?, ?, 'reviewer', ?, 1, ?, ?, ?)",
        (
            "77777777-0000-4000-8000-000000000001",
            str(USER_REVIEWER),
            str(ORG_RELAY_DEMO),
            str(USER_ADMIN),
            now,
            now,
        ),
    )
    session.conn.commit()
    return session


class _FakeStorageRecorder:
    """In-memory Supabase Storage REST simulator enforcing private URL semantics."""

    def __init__(self, expected_secret: str) -> None:
        self.expected_secret = expected_secret
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.operations: list[tuple[str, str]] = []
        self.sign_counter = 0

    def build_transport(self) -> httpx.MockTransport:
        async def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("apikey") == self.expected_secret
            path = request.url.path
            self.operations.append((request.method, path))

            if request.method == "POST" and "/storage/v1/object/sign/" in path:
                obj_key = path.split("/storage/v1/object/sign/", 1)[1]
                assert obj_key in self.objects
                self.sign_counter += 1
                signed_path = f"/object/sign/{obj_key}?token=signed-{self.sign_counter}"
                return httpx.Response(200, json={"signedURL": signed_path})

            if request.method == "POST" and "/storage/v1/object/" in path:
                assert "/object/public/" not in path
                assert request.headers.get("x-upsert") == "false"
                obj_key = path.split("/storage/v1/object/", 1)[1]
                self.objects[obj_key] = (
                    request.content,
                    request.headers.get("content-type", ""),
                )
                return httpx.Response(200, json={"Key": obj_key})

            if request.method == "DELETE" and "/storage/v1/object/" in path:
                obj_key = path.split("/storage/v1/object/", 1)[1]
                self.objects.pop(obj_key, None)
                return httpx.Response(200, json={"message": "Deleted"})

            return httpx.Response(404, json={"error": "Not found"})

        return httpx.MockTransport(handler)


def _build_prod_test_client(
    session: SqliteAsyncSession,
    *,
    jwk: dict[str, Any],
    storage_recorder: _FakeStorageRecorder | None = None,
) -> TestClient:
    clear_jwks_cache()
    settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_SECRET_KEY=STORAGE_SECRET,
        STORAGE_BUCKET="relay-private-docs",
        _env_file=None,
    )

    def _jwks_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/jwks.json"):
            return httpx.Response(200, json={"keys": [jwk]})
        if request.url.path.endswith("/auth/v1/user"):
            token = request.headers.get("authorization", "").split(" ", 1)[-1]
            claims = jwt.decode(token, options={"verify_signature": False})
            verified = claims.get("email_verified") is True
            return httpx.Response(
                200,
                json={
                    "id": claims["sub"],
                    "email": claims.get("email"),
                    "email_confirmed_at": "2026-12-05T00:00:00Z" if verified else None,
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_jwks_handler)
    get_jwks_cache().set_transport(transport)
    get_auth_user_verifier().set_transport(transport)
    app = create_app(settings=settings)

    async def override_settings() -> Settings:
        return settings

    async def override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    async def override_storage() -> AsyncIterator[SupabaseStorageClient | None]:
        if storage_recorder is None:
            yield None
            return
        async with SupabaseStorageClient(
            settings,
            transport=storage_recorder.build_transport(),
        ) as client:
            yield client

    app.dependency_overrides[get_settings] = override_settings
    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_optional_db_session] = override_db
    app.dependency_overrides[get_profile_storage] = override_storage
    return TestClient(app)


def test_migration_15_discovered_and_schema_agnostic() -> None:
    migrations = discover_migrations(Path("supabase/migrations"))
    filenames = [m.name for m in migrations]
    assert "20261205120000_sanjeet_user_profile_and_preferences.sql" in filenames
    sql_text = (
        Path("supabase/migrations") / "20261205120000_sanjeet_user_profile_and_preferences.sql"
    ).read_text(encoding="utf-8")
    assert "ALTER TABLE user_profiles" in sql_text
    assert "preferences_json JSONB NOT NULL DEFAULT '{}'::jsonb" in sql_text
    assert "relay_prod." not in sql_text


def test_profile_requires_authentication_in_prod() -> None:
    _, jwk = _generate_ec_keypair()
    session = _seed_sqlite_profile_env()
    try:
        with _build_prod_test_client(session, jwk=jwk) as client:
            assert client.get("/api/v1/profile").status_code == 401
            assert (
                client.patch("/api/v1/profile", json={"display_name": "Test User"}).status_code
                == 401
            )
            assert (
                client.post(
                    "/api/v1/profile/avatar",
                    files={"file": ("avatar.png", _make_png_bytes(), "image/png")},
                ).status_code
                == 401
            )
            assert client.delete("/api/v1/profile/avatar").status_code == 401
    finally:
        get_jwks_cache().set_transport(None)
        clear_jwks_cache()
        session.conn.close()


def test_profile_does_not_trust_user_metadata_for_email_verification() -> None:
    private_key, jwk = _generate_ec_keypair()
    session = _seed_sqlite_profile_env()

    forged_tokens = [
        _sign_es256(
            private_key,
            sub=USER_DEMO_CLIENT,
            email="meera@relaydemo.in",
            email_verified=False,
            user_metadata_email_verified=True,
        ),
        _sign_es256(
            private_key,
            sub=USER_DEMO_CLIENT,
            email="meera@relaydemo.in",
            email_verified=None,
            user_metadata_email_verified=True,
        ),
    ]

    try:
        with _build_prod_test_client(session, jwk=jwk) as client:
            for token in forged_tokens:
                response = client.get(
                    "/api/v1/profile",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert response.status_code == 200
                assert response.json()["email_verified"] is False
    finally:
        get_jwks_cache().set_transport(None)
        clear_jwks_cache()
        session.conn.close()


def test_profile_crud_persistence_validation_and_preferences() -> None:
    private_key, jwk = _generate_ec_keypair()
    session = _seed_sqlite_profile_env()
    tok_demo = _sign_es256(
        private_key,
        sub=USER_DEMO_CLIENT,
        email="meera@relaydemo.in",
        provider="google",
        email_verified=True,
    )
    try:
        with _build_prod_test_client(session, jwk=jwk) as client:
            headers = {"Authorization": f"Bearer {tok_demo}"}
            res = client.get("/api/v1/profile", headers=headers)
            assert res.status_code == 200
            body = res.json()
            assert body["user_id"] == str(USER_DEMO_CLIENT)
            assert body["display_name"] == "Meera Deshmukh"
            assert body["email"] == "meera@relaydemo.in"
            assert body["role"] == "client"
            assert body["organization_id"] == str(ORG_RELAY_DEMO)
            assert body["client"]["name"] == "Relay Demo"
            assert body["auth_mode"] == "prod"
            assert body["auth_provider"] == "google"
            assert body["email_verified"] is True

            # Update permitted profile + Bookkeeping/GST domain preferences
            patch_res = client.patch(
                "/api/v1/profile",
                headers=headers,
                json={
                    "display_name": "Meera   Deshmukh-Patel",
                    "job_title": "Managing   Director",
                    "timezone": "UTC",
                    "preferences": {
                        "default_period": "2026-10",
                        "default_document_kind": "bank_statement",
                        "default_report_export_format": "xlsx",
                        "default_gst_return_view": "gstr3b",
                        "compact_data_density": True,
                        "notify_gst_filing_updates": False,
                    },
                },
            )
            assert patch_res.status_code == 200
            updated = patch_res.json()
            assert updated["display_name"] == "Meera Deshmukh-Patel"
            assert updated["job_title"] == "Managing Director"
            assert updated["timezone"] == "UTC"
            assert updated["preferences"] == {
                "default_period": "2026-10",
                "default_document_kind": "bank_statement",
                "default_report_export_format": "xlsx",
                "default_gst_return_view": "gstr3b",
                "notify_approval_required": True,
                "notify_gst_filing_updates": False,
                "auto_scroll_sse_logs": True,
                "compact_data_density": True,
                "reduce_ui_motion": False,
            }

            # Verify persistence across a new GET request (simulating refresh/new session)
            refetched = client.get("/api/v1/profile", headers=headers)
            assert refetched.status_code == 200
            assert refetched.json()["display_name"] == "Meera Deshmukh-Patel"
            assert refetched.json()["preferences"]["default_period"] == "2026-10"
            assert refetched.json()["preferences"]["default_gst_return_view"] == "gstr3b"

            # Reject HTML/script payloads, unsupported zones, unsupported doc kinds, empty payload
            assert client.patch("/api/v1/profile", headers=headers, json={}).status_code == 422
            assert (
                client.patch(
                    "/api/v1/profile",
                    headers=headers,
                    json={"display_name": "<script>alert(1)</script>"},
                ).status_code
                == 422
            )
            assert (
                client.patch(
                    "/api/v1/profile",
                    headers=headers,
                    json={"timezone": "Mars/Olympus"},
                ).status_code
                == 422
            )
            assert (
                client.patch(
                    "/api/v1/profile",
                    headers=headers,
                    json={"preferences": {"default_document_kind": "resume"}},
                ).status_code
                == 422
            )
            assert (
                client.patch(
                    "/api/v1/profile",
                    headers=headers,
                    json={"preferences": {"default_period": "2026-13"}},
                ).status_code
                == 422
            )
    finally:
        get_jwks_cache().set_transport(None)
        clear_jwks_cache()
        session.conn.close()


def test_role_escalation_cross_user_and_tenant_isolation_enforced() -> None:
    private_key, jwk = _generate_ec_keypair()
    session = _seed_sqlite_profile_env()
    tok_demo = _sign_es256(private_key, sub=USER_DEMO_CLIENT, email="meera@relaydemo.in")
    tok_vectors = _sign_es256(private_key, sub=USER_VECTORS_CLIENT, email="vikram@vectors.in")
    tok_reviewer = _sign_es256(private_key, sub=USER_REVIEWER, email="ananya@relay.in")
    try:
        with _build_prod_test_client(session, jwk=jwk) as client:
            demo_headers = {"Authorization": f"Bearer {tok_demo}"}
            vectors_headers = {"Authorization": f"Bearer {tok_vectors}"}
            reviewer_headers = {"Authorization": f"Bearer {tok_reviewer}"}

            # 1. Privilege escalation & protected field modification blocked (422)
            for forbidden_field in (
                {"role": "admin"},
                {"organization_id": str(ORG_VECTORS)},
                {"user_id": str(USER_VECTORS_CLIENT)},
                {"id": str(USER_VECTORS_CLIENT)},
                {"email": "attacker@evil.in"},
                {"is_active": False},
                {"avatar_storage_path": "relay_test/avatars/stolen.png"},
            ):
                resp = client.patch(
                    "/api/v1/profile",
                    headers=demo_headers,
                    json={"display_name": "Meera", **forbidden_field},
                )
                assert resp.status_code == 422

            # No direct user-id route exists to view/overwrite another user's profile
            assert (
                client.get(
                    f"/api/v1/profile/{USER_VECTORS_CLIENT}", headers=demo_headers
                ).status_code
                == 404
            )
            assert (
                client.patch(
                    f"/api/v1/profile/{USER_VECTORS_CLIENT}",
                    headers=demo_headers,
                    json={"display_name": "Hacked"},
                ).status_code
                == 404
            )

            # Vectors Pvt Ltd user remains untouched and sees only Vectors Pvt Ltd
            vec_res = client.get("/api/v1/profile", headers=vectors_headers)
            assert vec_res.status_code == 200
            assert vec_res.json()["display_name"] == "Vikram Kulkarni"
            assert vec_res.json()["client"]["name"] == "Vectors Pvt Ltd"

            # 2. Client cross-tenant isolation via X-Organization-Id rejected (403)
            assert (
                client.get(
                    "/api/v1/profile",
                    headers={**demo_headers, "X-Organization-Id": str(ORG_VECTORS)},
                ).status_code
                == 403
            )
            assert (
                client.get(
                    "/api/v1/documents",
                    headers={**demo_headers, "X-Organization-Id": str(ORG_VECTORS)},
                ).status_code
                == 403
            )

            # 3. Client cannot cross-tenant read reviews or perform reviewer-only actions (403)
            assert (
                client.get(
                    "/api/v1/reviews",
                    headers={**demo_headers, "X-Organization-Id": str(ORG_VECTORS)},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/reviews/00000000-0000-4000-8000-000000000999/approve",
                    headers=demo_headers,
                    json={"notes": "self-approve attempt"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/tax/gst/returns/gstr1/prepare",
                    headers=demo_headers,
                    json={"period": "2026-11"},
                ).status_code
                == 403
            )

            # 4. Staff org switching obeys staff_organization_memberships
            rev_ok = client.get(
                "/api/v1/profile",
                headers={**reviewer_headers, "X-Organization-Id": str(ORG_RELAY_DEMO)},
            )
            assert rev_ok.status_code == 200
            assert rev_ok.json()["organization_id"] == str(ORG_RELAY_DEMO)
            assert len(rev_ok.json()["authorized_organizations"]) == 1

            # Reviewer NOT a member of Vectors Pvt Ltd -> 403
            rev_forbidden = client.get(
                "/api/v1/profile",
                headers={**reviewer_headers, "X-Organization-Id": str(ORG_VECTORS)},
            )
            assert rev_forbidden.status_code == 403

            # Malformed X-Organization-Id -> 400
            assert (
                client.get(
                    "/api/v1/profile",
                    headers={**reviewer_headers, "X-Organization-Id": "not-a-uuid"},
                ).status_code
                == 400
            )
    finally:
        get_jwks_cache().set_transport(None)
        clear_jwks_cache()
        session.conn.close()


async def test_avatar_upload_exif_strip_signed_url_and_cleanup() -> None:
    private_key, jwk = _generate_ec_keypair()
    session = _seed_sqlite_profile_env()
    recorder = _FakeStorageRecorder(expected_secret=STORAGE_SECRET)
    tok_demo = _sign_es256(private_key, sub=USER_DEMO_CLIENT, email="meera@relaydemo.in")
    headers = {"Authorization": f"Bearer {tok_demo}"}
    try:
        with _build_prod_test_client(session, jwk=jwk, storage_recorder=recorder) as client:
            # 1. Invalid file types rejected (SVG/HTML, fake PNG bytes, empty, oversized)
            svg_resp = client.post(
                "/api/v1/profile/avatar",
                headers=headers,
                files={"file": ("evil.svg", b"<svg onload='alert(1)'/>", "image/svg+xml")},
            )
            assert svg_resp.status_code == 415

            spoof_resp = client.post(
                "/api/v1/profile/avatar",
                headers=headers,
                files={"file": ("doc.png", b"%PDF-1.7\nfake", "image/png")},
            )
            assert spoof_resp.status_code == 415

            empty_resp = client.post(
                "/api/v1/profile/avatar",
                headers=headers,
                files={"file": ("empty.png", b"", "image/png")},
            )
            assert empty_resp.status_code == 400

            oversize_resp = client.post(
                "/api/v1/profile/avatar",
                headers=headers,
                files={
                    "file": (
                        "huge.png",
                        b"\x89PNG\r\n\x1a\n" + b"0" * (2 * 1024 * 1024 + 50),
                        "image/png",
                    )
                },
            )
            assert oversize_resp.status_code == 413

            # 2. Upload JPEG with EXIF marker -> EXIF stripped and stored in private user prefix
            jpeg_bytes = _make_jpeg_with_exif()
            upload_res = client.post(
                "/api/v1/profile/avatar",
                headers=headers,
                files={"file": ("me.jpg", jpeg_bytes, "image/jpeg")},
            )
            assert upload_res.status_code == 200
            up_body = upload_res.json()
            assert up_body["has_avatar"] is True
            assert up_body["content_type"] == "image/jpeg"
            assert "/object/sign/" in up_body["avatar_url"]
            assert STORAGE_SECRET not in json.dumps(up_body)

            record = await get_user_profile_record(session, user_id=USER_DEMO_CLIENT)
            assert record is not None
            assert record.avatar_storage_path is not None
            assert f"relay_test/avatars/{USER_DEMO_CLIENT}/" in record.avatar_storage_path
            encoded_bucket = quote("relay-private-docs", safe="")
            full_obj_key = f"{encoded_bucket}/{record.avatar_storage_path}"
            stored_bytes, stored_ct = recorder.objects[full_obj_key]
            assert stored_ct == "image/jpeg"
            assert b"Sensitive-Camera-GPS-Marker" not in stored_bytes

            # 3. Subsequent GET /api/v1/profile returns fresh signed URL
            profile_res = client.get("/api/v1/profile", headers=headers)
            assert profile_res.status_code == 200
            assert profile_res.json()["has_avatar"] is True
            assert "/object/sign/" in profile_res.json()["avatar_url"]

            # 4. Replacing avatar uploads new object and deletes previous object
            first_obj_key = full_obj_key
            replace_res = client.post(
                "/api/v1/profile/avatar",
                headers=headers,
                files={"file": ("next.png", _make_png_bytes(), "image/png")},
            )
            assert replace_res.status_code == 200
            assert first_obj_key not in recorder.objects
            assert len(recorder.objects) == 1

            # 5. Deleting avatar clears DB column and removes Storage object
            del_res = client.delete("/api/v1/profile/avatar", headers=headers)
            assert del_res.status_code == 204
            assert len(recorder.objects) == 0
            after_del = client.get("/api/v1/profile", headers=headers)
            assert after_del.json()["has_avatar"] is False
            assert after_del.json()["avatar_url"] is None
    finally:
        get_jwks_cache().set_transport(None)
        clear_jwks_cache()
        session.conn.close()


def test_avatar_upload_fails_explicitly_when_storage_unconfigured() -> None:
    unconfigured_settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_SECRET_KEY=None,
        STORAGE_BUCKET="relay-private-docs",
        _env_file=None,
    )
    assert get_profile_storage_client(unconfigured_settings) is None

    private_key, jwk = _generate_ec_keypair()
    session = _seed_sqlite_profile_env()
    tok_demo = _sign_es256(private_key, sub=USER_DEMO_CLIENT, email="meera@relaydemo.in")
    try:
        with _build_prod_test_client(session, jwk=jwk, storage_recorder=None) as client:
            resp = client.post(
                "/api/v1/profile/avatar",
                headers={"Authorization": f"Bearer {tok_demo}"},
                files={"file": ("me.png", _make_png_bytes(), "image/png")},
            )
            assert resp.status_code == 503
            assert resp.json()["error"]["code"] == "STORAGE_NOT_CONFIGURED"
    finally:
        get_jwks_cache().set_transport(None)
        clear_jwks_cache()
        session.conn.close()
