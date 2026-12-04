"""Offline HTTP integration tests for /api/v1/documents routes."""

from __future__ import annotations

import copy
import io
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.sql import Insert, Select

import backend.api.routes.documents as documents_route
from backend.api.routes.documents import (
    _read_bounded_upload,
    get_storage_client,
)
from backend.auth.dependencies import (
    DEV_ADMIN_USER_ID,
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
)
from backend.core.config import Settings, get_settings
from backend.db.session import get_db_session
from backend.integrations.supabase_storage import SupabaseStorageClient
from backend.main import create_app
from backend.schemas.shared.enums import DocumentKind, DocumentStatus
from backend.services.document_validation import MAX_UPLOAD_BYTES
from scripts import seed_dev

ORG_A = DEV_ORGANIZATION_ID
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_USER_B = UUID("11111111-1111-4111-8111-111111111199")

SB_SECRET = "sb_secret_route_test_secret_123456"
DB_SECRET_PW = "route_db_secret_pw_999"
DB_URL = f"postgresql://postgres:{DB_SECRET_PW}@db.example.com:5432/postgres"
SUPABASE_URL = "https://projref.supabase.co"
PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def _make_image_bytes(image_format: str) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (4, 4), color=(16, 64, 128))
    img.save(buf, format=image_format)
    return buf.getvalue()


PNG_BYTES = _make_image_bytes("PNG")
JPEG_BYTES = _make_image_bytes("JPEG")
WEBP_BYTES = _make_image_bytes("WEBP")


def _route_settings(
    *,
    auth_mode: str = "dev",
    dev_user_role: str = "client",
    supabase_url: str = SUPABASE_URL,
    secret_key: str | None = SB_SECRET,
    database_url: str | None = DB_URL,
    db_schema: str = "relay_sanjeet",
) -> Settings:
    return Settings(
        AUTH_MODE=auth_mode,  # type: ignore[arg-type]
        DEV_USER_ROLE=dev_user_role,  # type: ignore[arg-type]
        LLM_MODE="fake",
        DB_SCHEMA=db_schema,
        DATABASE_URL=database_url,
        SUPABASE_URL=supabase_url,
        SUPABASE_SECRET_KEY=secret_key,
        STORAGE_BUCKET="documents",
        _env_file=None,
    )


class _FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def first(self) -> dict[str, Any] | None:
        return copy.deepcopy(self._rows[0]) if self._rows else None

    def one(self) -> dict[str, Any]:
        assert len(self._rows) == 1
        return copy.deepcopy(self._rows[0])

    def all(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._rows)


class _FakeResult:
    def __init__(
        self,
        *,
        rows: list[dict[str, Any]] | None = None,
        scalar: int | None = None,
    ) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)

    def scalar_one(self) -> int:
        assert self._scalar is not None
        return self._scalar


class _FakeRouteSession:
    """Fake AsyncSession modeling SQLAlchemy 2.x autobegin, begin, commit, rollback, and close."""

    def __init__(
        self,
        *,
        clients: dict[UUID, dict[str, Any]] | None = None,
        user_profiles: dict[UUID, dict[str, Any]] | None = None,
        documents: dict[UUID, dict[str, Any]] | None = None,
        raise_on_insert: Exception | None = None,
        raise_on_commit: Exception | None = None,
    ) -> None:
        self.clients = copy.deepcopy(clients or {})
        self.user_profiles = copy.deepcopy(user_profiles or {})
        self.documents = copy.deepcopy(documents or {})
        self.raise_on_insert = raise_on_insert
        self.raise_on_commit = raise_on_commit
        self._in_tx = False
        self._snapshot: dict[UUID, dict[str, Any]] | None = None
        self.events: list[str] = []
        self.close_calls = 0
        self.commit_calls = 0
        self.rollback_calls = 0

    def in_transaction(self) -> bool:
        return self._in_tx

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[None]:
        if self._in_tx:
            raise RuntimeError("A transaction is already begun on this Session.")
        self._in_tx = True
        self._snapshot = copy.deepcopy(self.documents)
        self.events.append("session:begin")
        try:
            yield
        except Exception:
            await self.rollback()
            raise
        else:
            await self.commit()

    async def commit(self) -> None:
        if self.raise_on_commit is not None:
            await self.rollback()
            raise self.raise_on_commit
        self._in_tx = False
        self._snapshot = None
        self.commit_calls += 1
        self.events.append("session:commit")

    async def rollback(self) -> None:
        if self._snapshot is not None:
            self.documents = copy.deepcopy(self._snapshot)
        self._in_tx = False
        self._snapshot = None
        self.rollback_calls += 1
        self.events.append("session:rollback")

    async def close(self) -> None:
        self.close_calls += 1

    async def execute(self, statement: Any, *_args: Any, **_kwargs: Any) -> _FakeResult:
        if not self._in_tx:
            self._in_tx = True
            self._snapshot = copy.deepcopy(self.documents)
            self.events.append("session:autobegin")

        compiled = statement.compile(dialect=postgresql.dialect())
        sql_text = str(compiled)
        params = dict(compiled.params)

        if isinstance(statement, Insert) and statement.table.name == "documents":
            self.events.append("repo:insert_document")
            if self.raise_on_insert is not None:
                raise self.raise_on_insert
            row = {
                "id": params["id"],
                "organization_id": params["organization_id"],
                "client_uploaded_by": params.get("client_uploaded_by"),
                "client_uploader_role": params.get("client_uploader_role"),
                "staff_uploaded_by": params.get("staff_uploaded_by"),
                "staff_uploader_role": params.get("staff_uploader_role"),
                "kind": params["kind"],
                "storage_path": params["storage_path"],
                "status": params["status"],
                "original_filename": params.get("original_filename"),
                "content_type": params.get("content_type"),
                "size_bytes": params.get("size_bytes"),
                "uploaded_at": params["uploaded_at"],
                "created_at": params["created_at"],
                "updated_at": params["updated_at"],
            }
            self.documents[row["id"]] = row
            return _FakeResult(rows=[row])

        if isinstance(statement, Select):
            from_names = [tbl.name for tbl in statement.get_final_froms()]
            if from_names == ["clients"]:
                self.events.append("repo:select_client")
                row = self.clients.get(params.get("id_1"))
                return _FakeResult(rows=[row] if row is not None else [])
            if from_names == ["user_profiles"]:
                self.events.append("repo:select_profile")
                row = self.user_profiles.get(params.get("id_1"))
                return _FakeResult(rows=[row] if row is not None else [])
            if from_names == ["documents"]:
                org_id = params.get("organization_id_1")
                doc_id = params.get("id_1")
                kind = params.get("kind_1")
                status = params.get("status_1")
                matched = [
                    row
                    for row in self.documents.values()
                    if (org_id is None or row["organization_id"] == org_id)
                    and (doc_id is None or row["id"] == doc_id)
                    and (kind is None or row["kind"] == kind)
                    and (status is None or row["status"] == status)
                ]
                if "count(*)" in sql_text.lower():
                    self.events.append("repo:count_documents")
                    return _FakeResult(scalar=len(matched))
                self.events.append("repo:select_documents")
                matched.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
                offset = int(params.get("param_2", 0) or 0)
                limit = params.get("param_1")
                if limit is not None:
                    matched = matched[offset : offset + int(limit)]
                return _FakeResult(rows=matched)

        raise AssertionError(f"Unsupported SQL statement in _FakeRouteSession: {sql_text}")


def _seeded_route_session(
    *,
    raise_on_insert: Exception | None = None,
    raise_on_commit: Exception | None = None,
) -> _FakeRouteSession:
    profiles: dict[UUID, dict[str, Any]] = {
        UUID(profile.id): {
            "id": UUID(profile.id),
            "organization_id": UUID(profile.organization_id) if profile.organization_id else None,
            "role": profile.role,
            "is_active": profile.is_active,
        }
        for profile in seed_dev.EXPECTED_DEV_PROFILES
    }
    profiles[CLIENT_USER_B] = {
        "id": CLIENT_USER_B,
        "organization_id": ORG_B,
        "role": "client",
        "is_active": True,
    }
    return _FakeRouteSession(
        clients={
            ORG_A: {"id": ORG_A, "is_active": True},
            ORG_B: {"id": ORG_B, "is_active": True},
        },
        user_profiles=profiles,
        raise_on_insert=raise_on_insert,
        raise_on_commit=raise_on_commit,
    )


@dataclass
class _RouteHarness:
    app: FastAPI
    client: TestClient
    session: _FakeRouteSession
    settings: Settings
    storage_requests: list[tuple[str, str, bool]]
    created_storage_clients: list[SupabaseStorageClient]


def _default_storage_handler(
    session: _FakeRouteSession,
    requests_log: list[tuple[str, str, bool]],
) -> Callable[[httpx.Request], httpx.Response]:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert session.in_transaction() is False
        requests_log.append((request.method, request.url.path, session.in_transaction()))
        if request.method == "POST" and "/storage/v1/object/sign/" in request.url.path:
            session.events.append("storage:sign")
            object_suffix = request.url.path.split("/storage/v1/object/sign/", 1)[1]
            return httpx.Response(
                200,
                json={"signedURL": f"/object/sign/{object_suffix}?token=dl-tok-secret"},
            )
        if request.method == "POST":
            session.events.append("storage:upload")
            return httpx.Response(200, json={"Key": request.url.path})
        if request.method == "DELETE":
            session.events.append("storage:delete")
            return httpx.Response(200, json={"message": "Deleted"})
        return httpx.Response(404)

    return _handler


def _build_route_harness(
    *,
    settings: Settings | None = None,
    session: _FakeRouteSession | None = None,
    storage_handler: Callable[[httpx.Request], httpx.Response] | None = None,
    override_storage: bool = True,
) -> _RouteHarness:
    cfg = settings or _route_settings()
    db_session = session or _seeded_route_session()
    requests_log: list[tuple[str, str, bool]] = []
    created_clients: list[SupabaseStorageClient] = []
    handler = storage_handler or _default_storage_handler(db_session, requests_log)

    app = create_app(settings=cfg)
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db_session() -> AsyncIterator[_FakeRouteSession]:
        try:
            yield db_session
        except Exception:
            await db_session.rollback()
            raise
        finally:
            await db_session.close()

    app.dependency_overrides[get_db_session] = _override_db_session  # type: ignore[assignment]

    if override_storage:

        async def _override_storage_client() -> AsyncIterator[SupabaseStorageClient]:
            async with SupabaseStorageClient(
                cfg,
                transport=httpx.MockTransport(handler),
            ) as storage_client:
                created_clients.append(storage_client)
                yield storage_client

        app.dependency_overrides[get_storage_client] = _override_storage_client

    return _RouteHarness(
        app=app,
        client=TestClient(app),
        session=db_session,
        settings=cfg,
        storage_requests=requests_log,
        created_storage_clients=created_clients,
    )


def _seed_document_row(
    session: _FakeRouteSession,
    *,
    organization_id: UUID = ORG_A,
    kind: DocumentKind = DocumentKind.invoice,
    doc_status: DocumentStatus = DocumentStatus.uploaded,
    filename: str = "inv.pdf",
    created_at: datetime | None = None,
) -> UUID:
    doc_id = uuid4()
    ts = created_at or datetime.now(UTC)
    session.documents[doc_id] = {
        "id": doc_id,
        "organization_id": organization_id,
        "client_uploaded_by": DEV_CLIENT_USER_ID if organization_id == ORG_A else CLIENT_USER_B,
        "client_uploader_role": "client",
        "staff_uploaded_by": None,
        "staff_uploader_role": None,
        "kind": kind.value,
        "storage_path": f"relay_sanjeet/{organization_id}/{doc_id}/{filename}",
        "status": doc_status.value,
        "original_filename": filename,
        "content_type": "application/pdf",
        "size_bytes": len(PDF_BYTES),
        "uploaded_at": ts,
        "created_at": ts,
        "updated_at": ts,
    }
    return doc_id


@pytest.mark.parametrize(
    ("role_header", "expected_user_id", "is_staff"),
    [
        (None, DEV_CLIENT_USER_ID, False),
        ("client", DEV_CLIENT_USER_ID, False),
        ("reviewer", DEV_REVIEWER_USER_ID, True),
        ("admin", DEV_ADMIN_USER_ID, True),
    ],
)
def test_upload_document_success_across_roles_and_provenance(
    role_header: str | None,
    expected_user_id: UUID,
    is_staff: bool,
) -> None:
    harness = _build_route_harness()
    headers = {"X-Dev-Role": role_header} if role_header is not None else {}

    resp = harness.client.post(
        "/api/v1/documents",
        headers=headers,
        data={"kind": "invoice"},
        files={"file": ("gst-bill.pdf", PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == 201
    body = resp.json()
    doc_id = UUID(body["id"])
    assert body["client_id"] == str(ORG_A)
    assert body["kind"] == "invoice"
    assert body["status"] == "uploaded"
    assert body["original_filename"] == "gst-bill.pdf"
    assert body["content_type"] == "application/pdf"
    assert body["size_bytes"] == len(PDF_BYTES)
    assert body["download_url"] is None
    assert body["storage_path"] == f"relay_sanjeet/{ORG_A}/{doc_id}/gst-bill.pdf"

    stored = harness.session.documents[doc_id]
    if is_staff:
        assert stored["staff_uploaded_by"] == expected_user_id
        assert stored["staff_uploader_role"] == role_header
        assert stored["client_uploaded_by"] is None
        assert stored["client_uploader_role"] is None
    else:
        assert stored["client_uploaded_by"] == expected_user_id
        assert stored["client_uploader_role"] == "client"
        assert stored["staff_uploaded_by"] is None
        assert stored["staff_uploader_role"] is None

    assert len(harness.storage_requests) == 1
    assert harness.storage_requests[0][0] == "POST"
    assert harness.storage_requests[0][2] is False
    assert harness.session.events == [
        "session:autobegin",
        "repo:select_client",
        "repo:select_profile",
        "session:rollback",
        "storage:upload",
        "session:begin",
        "repo:select_client",
        "repo:select_profile",
        "repo:insert_document",
        "session:commit",
    ]
    assert harness.session.in_transaction() is False
    assert harness.session.close_calls == 1
    assert len(harness.created_storage_clients) == 1
    assert harness.created_storage_clients[0]._owned_client is None


@pytest.mark.parametrize(
    ("filename", "payload", "content_type", "kind"),
    [
        ("tax.pdf", PDF_BYTES, "application/pdf", "invoice"),
        ("scan.png", PNG_BYTES, "image/png", "bank_statement"),
        ("photo.jpeg", JPEG_BYTES, "image/jpeg", "policy"),
        ("receipt.webp", WEBP_BYTES, "image/webp", "other"),
    ],
)
def test_upload_accepts_pdf_png_jpeg_and_webp(
    filename: str,
    payload: bytes,
    content_type: str,
    kind: str,
) -> None:
    harness = _build_route_harness()
    resp = harness.client.post(
        "/api/v1/documents",
        data={"kind": kind},
        files={"file": (filename, payload, content_type)},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["kind"] == kind
    assert body["original_filename"] == filename
    assert body["content_type"] == content_type
    assert body["size_bytes"] == len(payload)


def test_upload_rejects_invalid_files_closes_upload_and_never_calls_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_after_read: list[bool] = []
    read_byte_lengths: list[int] = []
    real_read_bounded = documents_route._read_bounded_upload

    async def _spied_read_bounded(
        file: Any,
        *,
        max_bytes: int = MAX_UPLOAD_BYTES,
    ) -> bytes:
        data = await real_read_bounded(file, max_bytes=max_bytes)
        closed_after_read.append(file.file.closed)
        read_byte_lengths.append(len(data))
        return data

    monkeypatch.setattr(documents_route, "_read_bounded_upload", _spied_read_bounded)
    harness = _build_route_harness()

    invalid_cases = [
        ("empty.pdf", b"", "application/pdf"),
        ("oversize.pdf", b"%PDF-1.7\n" + (b"x" * (MAX_UPLOAD_BYTES + 1024)), "application/pdf"),
        ("bill.jpg", b"fake-image-bytes", "image/jpeg"),
        ("wrong-ext.jpg", PNG_BYTES, "image/png"),
        ("wrong-mime.png", PNG_BYTES, "image/jpeg"),
        ("noext", PDF_BYTES, "application/pdf"),
    ]
    for filename, content, content_type in invalid_cases:
        resp = harness.client.post(
            "/api/v1/documents",
            data={"kind": "invoice"},
            files={"file": (filename, content, content_type)},
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "BAD_REQUEST"

    assert closed_after_read == [True] * len(invalid_cases)
    assert read_byte_lengths[1] == MAX_UPLOAD_BYTES + 1
    assert harness.storage_requests == []
    assert harness.session.documents == {}
    assert all(client._owned_client is None for client in harness.created_storage_clients)

    # Unconfigured Storage fails only when reached; invalid files still fail with 400 first.
    unconfigured = _route_settings(supabase_url="", secret_key=None)
    unconfigured_harness = _build_route_harness(settings=unconfigured, override_storage=False)
    early_400 = unconfigured_harness.client.post(
        "/api/v1/documents",
        data={"kind": "invoice"},
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert early_400.status_code == 400
    assert early_400.json()["error"]["code"] == "BAD_REQUEST"


async def test_bounded_upload_reader_caps_reads_and_closes_on_error() -> None:
    read_sizes: list[int] = []
    closed = False
    oversize_payload = b"%PDF-1.7\n" + (b"z" * (MAX_UPLOAD_BYTES + 250_000))

    class _TrackingUploadFile:
        def __init__(self, data: bytes, *, fail_on_second_read: bool = False) -> None:
            self._stream = io.BytesIO(data)
            self._fail_on_second_read = fail_on_second_read
            self._reads = 0

        async def read(self, size: int = -1) -> bytes:
            assert size > 0, "unbounded UploadFile.read() is forbidden"
            read_sizes.append(size)
            self._reads += 1
            if self._fail_on_second_read and self._reads >= 2:
                raise OSError("simulated client disconnect")
            return self._stream.read(size)

        async def close(self) -> None:
            nonlocal closed
            closed = True

    bounded = await _read_bounded_upload(_TrackingUploadFile(oversize_payload))  # type: ignore[arg-type]
    assert len(bounded) == MAX_UPLOAD_BYTES + 1
    assert sum(read_sizes) == MAX_UPLOAD_BYTES + 1
    assert closed is True

    closed = False
    with pytest.raises(OSError, match="simulated client disconnect"):
        await _read_bounded_upload(
            _TrackingUploadFile(oversize_payload, fail_on_second_read=True)  # type: ignore[arg-type]
        )
    assert closed is True


def test_upload_validation_422_and_inactive_actor_403_skip_storage() -> None:
    harness = _build_route_harness()

    missing_file = harness.client.post("/api/v1/documents", data={"kind": "invoice"})
    assert missing_file.status_code == 422
    assert missing_file.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_kind = harness.client.post(
        "/api/v1/documents",
        data={"kind": "not_a_kind"},
        files={"file": ("inv.pdf", PDF_BYTES, "application/pdf")},
    )
    assert bad_kind.status_code == 422
    assert bad_kind.json()["error"]["code"] == "VALIDATION_ERROR"

    harness.session.clients[ORG_A]["is_active"] = False
    inactive_org = harness.client.post(
        "/api/v1/documents",
        data={"kind": "invoice"},
        files={"file": ("inv.pdf", PDF_BYTES, "application/pdf")},
    )
    assert inactive_org.status_code == 403
    assert inactive_org.json()["error"]["code"] == "FORBIDDEN"

    harness.session.clients[ORG_A]["is_active"] = True
    harness.session.user_profiles[DEV_CLIENT_USER_ID]["is_active"] = False
    inactive_user = harness.client.post(
        "/api/v1/documents",
        data={"kind": "invoice"},
        files={"file": ("inv.pdf", PDF_BYTES, "application/pdf")},
    )
    assert inactive_user.status_code == 403
    assert inactive_user.json()["error"]["code"] == "FORBIDDEN"
    assert harness.storage_requests == []
    assert harness.session.in_transaction() is False


def test_upload_ignores_client_supplied_tenancy_and_storage_fields() -> None:
    harness = _build_route_harness()
    resp = harness.client.post(
        "/api/v1/documents",
        data={
            "kind": "invoice",
            "organization_id": str(ORG_B),
            "client_id": str(ORG_B),
            "user_id": str(CLIENT_USER_B),
            "uploader_user_id": str(CLIENT_USER_B),
            "storage_path": "public/evil/override.pdf",
            "status": "processed",
        },
        files={"file": ("inv.pdf", PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["client_id"] == str(ORG_A)
    assert body["status"] == "uploaded"
    assert body["storage_path"].startswith(f"relay_sanjeet/{ORG_A}/{body['id']}/")
    stored = harness.session.documents[UUID(body["id"])]
    assert stored["organization_id"] == ORG_A
    assert stored["client_uploaded_by"] == DEV_CLIENT_USER_ID


def test_upload_storage_failure_returns_502_redacted_with_cleanup() -> None:
    methods: list[str] = []

    def _fail_storage(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(500, text=f"storage boom key={SB_SECRET}")

    harness = _build_route_harness(storage_handler=_fail_storage)
    resp = harness.client.post(
        "/api/v1/documents",
        data={"kind": "invoice"},
        files={"file": ("inv.pdf", PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == 502
    body = resp.json()
    assert body["error"]["code"] == "BAD_GATEWAY"
    assert SB_SECRET not in body["error"]["message"]
    assert methods == ["POST"]
    assert harness.session.documents == {}
    assert harness.session.in_transaction() is False
    assert harness.session.close_calls == 1
    assert harness.created_storage_clients[0]._owned_client is None


@pytest.mark.parametrize(
    ("failure_kwargs", "expected_status", "expected_code"),
    [
        (
            {
                "raise_on_insert": IntegrityError(
                    "INSERT", {}, Exception(f"uq_documents_storage_path key={SB_SECRET}")
                )
            },
            409,
            "CONFLICT",
        ),
        (
            {"raise_on_insert": OperationalError("INSERT", {}, Exception(f"db down dsn={DB_URL}"))},
            503,
            "SERVICE_UNAVAILABLE",
        ),
        (
            {
                "raise_on_commit": OperationalError(
                    "COMMIT", {}, Exception(f"commit lost dsn={DB_URL}")
                )
            },
            503,
            "SERVICE_UNAVAILABLE",
        ),
    ],
)
def test_upload_db_insert_or_commit_failure_compensates_storage_delete(
    failure_kwargs: dict[str, Any],
    expected_status: int,
    expected_code: str,
) -> None:
    session = _seeded_route_session(**failure_kwargs)
    harness = _build_route_harness(session=session)
    resp = harness.client.post(
        "/api/v1/documents",
        data={"kind": "invoice"},
        files={"file": ("inv.pdf", PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == expected_status
    body = resp.json()
    assert body["error"]["code"] == expected_code
    assert DB_SECRET_PW not in body["error"]["message"]
    assert SB_SECRET not in body["error"]["message"]

    assert len(harness.storage_requests) == 2
    assert harness.storage_requests[0][0] == "POST"
    assert harness.storage_requests[1][0] == "DELETE"
    assert harness.storage_requests[1][1] == harness.storage_requests[0][1]
    assert harness.session.documents == {}
    assert harness.session.in_transaction() is False
    assert harness.session.close_calls == 1
    assert harness.created_storage_clients[0]._owned_client is None


def test_upload_failed_compensation_delete_preserves_db_error_and_redacts_logs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    session = _seeded_route_session(
        raise_on_insert=IntegrityError("INSERT", {}, Exception("uq_documents_storage_path"))
    )

    def _upload_ok_delete_fails(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"Key": "ok"})
        return httpx.Response(500, text=f"delete boom {SB_SECRET} {DB_URL}")

    harness = _build_route_harness(session=session, storage_handler=_upload_ok_delete_fails)
    capsys.readouterr()
    resp = harness.client.post(
        "/api/v1/documents",
        data={"kind": "invoice"},
        files={"file": ("inv.pdf", PDF_BYTES, "application/pdf")},
    )
    stderr_logs = capsys.readouterr().err
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CONFLICT"
    assert "uq_documents_storage_path" in resp.json()["error"]["message"]
    assert "Best-effort Supabase Storage cleanup failed" in stderr_logs
    assert SB_SECRET not in stderr_logs
    assert DB_SECRET_PW not in stderr_logs
    assert harness.session.documents == {}
    assert harness.created_storage_clients[0]._owned_client is None


def test_list_documents_pagination_filters_isolation_and_no_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _seeded_route_session()
    base = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    doc_a1 = _seed_document_row(
        session,
        organization_id=ORG_A,
        kind=DocumentKind.invoice,
        doc_status=DocumentStatus.uploaded,
        filename="a1.pdf",
        created_at=base,
    )
    doc_a2 = _seed_document_row(
        session,
        organization_id=ORG_A,
        kind=DocumentKind.invoice,
        doc_status=DocumentStatus.processed,
        filename="a2.pdf",
        created_at=base + timedelta(minutes=1),
    )
    doc_a3 = _seed_document_row(
        session,
        organization_id=ORG_A,
        kind=DocumentKind.bank_statement,
        doc_status=DocumentStatus.uploaded,
        filename="a3.pdf",
        created_at=base + timedelta(minutes=2),
    )
    _seed_document_row(
        session,
        organization_id=ORG_B,
        kind=DocumentKind.invoice,
        doc_status=DocumentStatus.uploaded,
        filename="foreign.pdf",
        created_at=base + timedelta(minutes=3),
    )

    def _forbid_storage(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("GET /api/v1/documents must not instantiate Storage")

    monkeypatch.setattr(documents_route, "SupabaseStorageClient", _forbid_storage)

    harness = _build_route_harness(
        settings=_route_settings(supabase_url="", secret_key=None),
        session=session,
        override_storage=False,
    )

    page = harness.client.get("/api/v1/documents?limit=2&offset=0")
    assert page.status_code == 200
    data = page.json()
    assert data["total"] == 3
    assert data["limit"] == 2
    assert data["offset"] == 0
    assert [UUID(item["id"]) for item in data["items"]] == [doc_a3, doc_a2]
    assert all(item["client_id"] == str(ORG_A) for item in data["items"])
    assert all(item["download_url"] is None for item in data["items"])

    second_page = harness.client.get("/api/v1/documents?limit=2&offset=2")
    assert second_page.status_code == 200
    assert [UUID(item["id"]) for item in second_page.json()["items"]] == [doc_a1]

    filtered = harness.client.get("/api/v1/documents?kind=invoice&status=uploaded")
    assert filtered.status_code == 200
    filtered_body = filtered.json()
    assert filtered_body["total"] == 1
    assert [UUID(item["id"]) for item in filtered_body["items"]] == [doc_a1]

    for bad_query in ("?limit=0", "?limit=101", "?offset=-1", "?kind=unknown", "?status=unknown"):
        bad_resp = harness.client.get(f"/api/v1/documents{bad_query}")
        assert bad_resp.status_code == 422
        assert bad_resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_get_document_detail_signed_url_isolation_and_error_handling(
    capsys: pytest.CaptureFixture[str],
) -> None:
    session = _seeded_route_session()
    doc_a = _seed_document_row(session, organization_id=ORG_A, filename="own.pdf")
    doc_b = _seed_document_row(session, organization_id=ORG_B, filename="foreign.pdf")
    own_path = session.documents[doc_a]["storage_path"]
    signed_token = "private-signed-token-987"
    sign_requests: list[str] = []

    def _sign_ok(request: httpx.Request) -> httpx.Response:
        assert session.in_transaction() is False
        assert "/object/public/" not in str(request.url)
        sign_requests.append(request.url.path)
        return httpx.Response(
            200,
            json={"signedURL": f"/object/sign/documents/{quote(own_path)}?token={signed_token}"},
        )

    harness = _build_route_harness(storage_handler=_sign_ok, session=session)
    capsys.readouterr()
    ok_resp = harness.client.get(f"/api/v1/documents/{doc_a}")
    ok_logs = capsys.readouterr().err
    assert ok_resp.status_code == 200
    ok_body = ok_resp.json()
    assert ok_body["id"] == str(doc_a)
    assert ok_body["client_id"] == str(ORG_A)
    assert ok_body["download_url"] == (
        f"{SUPABASE_URL}/storage/v1/object/sign/documents/{quote(own_path)}?token={signed_token}"
    )
    assert "/object/public/" not in ok_body["download_url"]
    assert signed_token not in ok_logs
    assert len(sign_requests) == 1
    assert harness.created_storage_clients[0]._owned_client is None

    missing_resp = harness.client.get(f"/api/v1/documents/{uuid4()}")
    assert missing_resp.status_code == 404
    assert missing_resp.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

    foreign_resp = harness.client.get(f"/api/v1/documents/{doc_b}")
    assert foreign_resp.status_code == 404
    assert foreign_resp.json()["error"]["code"] == "RESOURCE_NOT_FOUND"
    assert len(sign_requests) == 1

    bad_uuid = harness.client.get("/api/v1/documents/not-a-uuid")
    assert bad_uuid.status_code == 422
    assert bad_uuid.json()["error"]["code"] == "VALIDATION_ERROR"

    # Storage upstream/unexpected host error -> 502 without leaking secret or token
    def _sign_bad_host(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"signedURL": "https://evil.example/object/sign/documents/x.pdf?token=leak-tok"},
        )

    bad_host_harness = _build_route_harness(session=session, storage_handler=_sign_bad_host)
    capsys.readouterr()
    bad_host_resp = bad_host_harness.client.get(f"/api/v1/documents/{doc_a}")
    bad_host_logs = capsys.readouterr().err
    assert bad_host_resp.status_code == 502
    assert bad_host_resp.json()["error"]["code"] == "BAD_GATEWAY"
    assert "leak-tok" not in bad_host_resp.json()["error"]["message"]
    assert "leak-tok" not in bad_host_logs

    # Unconfigured Storage on detail -> 503
    unconfigured = _route_settings(supabase_url="", secret_key=None)
    unconfigured_harness = _build_route_harness(
        settings=unconfigured,
        session=session,
        override_storage=False,
    )
    unconfigured_resp = unconfigured_harness.client.get(f"/api/v1/documents/{doc_a}")
    assert unconfigured_resp.status_code == 503
    assert unconfigured_resp.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_document_routes_return_503_when_database_url_missing() -> None:
    no_db_settings = _route_settings(database_url=None)
    app = create_app(settings=no_db_settings)
    app.dependency_overrides[get_settings] = lambda: no_db_settings

    with TestClient(app) as tc:
        list_resp = tc.get("/api/v1/documents")
        assert list_resp.status_code == 503
        assert list_resp.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "DATABASE_URL" in list_resp.json()["error"]["message"]

        detail_resp = tc.get(f"/api/v1/documents/{uuid4()}")
        assert detail_resp.status_code == 503
        assert detail_resp.json()["error"]["code"] == "SERVICE_UNAVAILABLE"

        upload_resp = tc.post(
            "/api/v1/documents",
            data={"kind": "invoice"},
            files={"file": ("inv.pdf", PDF_BYTES, "application/pdf")},
        )
        assert upload_resp.status_code == 503
        assert upload_resp.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_document_routes_auth_modes_and_invalid_dev_role() -> None:
    harness = _build_route_harness()
    bad_role = harness.client.get("/api/v1/documents", headers={"X-Dev-Role": "owner"})
    assert bad_role.status_code == 400
    assert bad_role.json()["error"]["code"] == "BAD_REQUEST"

    # Configured DEV_USER_ROLE=admin also resolves to seeded admin identity on upload.
    admin_cfg = _route_settings(dev_user_role="admin")
    admin_harness = _build_route_harness(settings=admin_cfg)
    admin_upload = admin_harness.client.post(
        "/api/v1/documents",
        data={"kind": "invoice"},
        files={"file": ("admin.pdf", PDF_BYTES, "application/pdf")},
    )
    assert admin_upload.status_code == 201
    admin_doc_id = UUID(admin_upload.json()["id"])
    assert admin_harness.session.documents[admin_doc_id]["staff_uploaded_by"] == DEV_ADMIN_USER_ID
    assert admin_harness.session.documents[admin_doc_id]["staff_uploader_role"] == "admin"

    # AUTH_MODE=prod fails closed with 401 UNAUTHORIZED when Bearer token is missing.
    prod_harness = _build_route_harness(settings=_route_settings(auth_mode="prod"))
    assert prod_harness.client.get("/api/v1/documents").status_code == 401
    assert prod_harness.client.get(f"/api/v1/documents/{uuid4()}").status_code == 401
    prod_post = prod_harness.client.post(
        "/api/v1/documents",
        data={"kind": "invoice"},
        files={"file": ("inv.pdf", PDF_BYTES, "application/pdf")},
    )
    assert prod_post.status_code == 401
    assert prod_post.json()["error"]["code"] == "UNAUTHORIZED"
    assert prod_harness.storage_requests == []


def test_no_storage_client_created_on_document_route_import() -> None:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["AUTH_MODE"] = "dev"
    env["LLM_MODE"] = "fake"
    env["SUPABASE_URL"] = SUPABASE_URL
    env["SUPABASE_SECRET_KEY"] = SB_SECRET

    script = (
        "import httpx\n"
        "def _fail_client(*args, **kwargs):\n"
        "    raise AssertionError('unexpected httpx.AsyncClient created during import')\n"
        "httpx.AsyncClient = _fail_client\n"
        "import backend.api.routes.documents\n"
        "import backend.main\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"


async def test_real_get_storage_client_closes_owned_httpx_client_on_success_and_error() -> None:
    cfg = _route_settings(supabase_url="", secret_key=None)
    gen = get_storage_client(settings=cfg)
    client_ok = await anext(gen)
    owned_ok = client_ok._owned_client
    assert owned_ok is not None
    assert owned_ok.is_closed is False
    with pytest.raises(StopAsyncIteration):
        await anext(gen)
    assert client_ok._owned_client is None
    assert owned_ok.is_closed is True

    err_gen = get_storage_client(settings=cfg)
    client_err = await anext(err_gen)
    owned_err = client_err._owned_client
    assert owned_err is not None
    assert owned_err.is_closed is False
    with pytest.raises(RuntimeError, match="boom"):
        await err_gen.athrow(RuntimeError("boom"))
    assert client_err._owned_client is None
    assert owned_err.is_closed is True
