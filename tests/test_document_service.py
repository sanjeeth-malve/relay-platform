"""Offline unit tests for document orchestration service, transactions, and compensation."""

from __future__ import annotations

import copy
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.sql import Insert, Select

from backend.core.config import Settings
from backend.core.errors import NotFoundError
from backend.db.documents import InactiveOrganizationError, InactiveUploaderError
from backend.integrations.supabase_storage import (
    StorageConfigurationError,
    StorageUploadError,
    SupabaseStorageClient,
)
from backend.schemas.shared.enums import DocumentKind, DocumentStatus, Role
from backend.services.document_validation import (
    MAX_UPLOAD_BYTES,
    DocumentTooLargeError,
    DocumentValidationError,
)
from backend.services.documents import (
    DocumentConflictError,
    DocumentDatabaseError,
    DocumentTransactionError,
    get_document_detail,
    list_client_documents,
    upload_document,
)

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_USER_A = UUID("11111111-1111-4111-8111-111111111111")
CLIENT_USER_B = UUID("11111111-1111-4111-8111-111111111199")
REVIEWER_USER = UUID("11111111-1111-4111-8111-111111111112")

SB_SECRET = "sb_secret_service_secret_123456"
DB_SECRET_PW = "service_db_password_999"
DB_URL = f"postgresql://postgres:{DB_SECRET_PW}@db.example.com:5432/postgres"
PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def _service_settings(
    *,
    supabase_url: str = "https://projref.supabase.co",
    secret_key: str | None = SB_SECRET,
    schema: str = "relay_sanjeet",
) -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA=schema,
        DATABASE_URL=DB_URL,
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


class _FakeServiceSession:
    """Fake SQLAlchemy 2.x AsyncSession tracking autobegin, begin, commit, and rollback."""

    def __init__(
        self,
        *,
        clients: dict[UUID, dict[str, Any]] | None = None,
        user_profiles: dict[UUID, dict[str, Any]] | None = None,
        documents: dict[UUID, dict[str, Any]] | None = None,
        initial_in_tx: bool = False,
        raise_on_insert: Exception | None = None,
        raise_on_commit: Exception | None = None,
    ) -> None:
        self.clients = copy.deepcopy(clients or {})
        self.user_profiles = copy.deepcopy(user_profiles or {})
        self.documents = copy.deepcopy(documents or {})
        self._in_tx = initial_in_tx
        self._snapshot: dict[UUID, dict[str, Any]] | None = (
            copy.deepcopy(self.documents) if initial_in_tx else None
        )
        self.raise_on_insert = raise_on_insert
        self.raise_on_commit = raise_on_commit
        self.events: list[str] = []
        self.commit_calls = 0
        self.rollback_calls = 0
        self.begin_calls = 0

    def in_transaction(self) -> bool:
        return self._in_tx

    @asynccontextmanager
    async def begin(self):
        if self._in_tx:
            raise RuntimeError("A transaction is already begun on this Session.")
        self._in_tx = True
        self._snapshot = copy.deepcopy(self.documents)
        self.begin_calls += 1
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

        raise AssertionError(f"Unsupported statement in _FakeServiceSession: {sql_text}")


def _seeded_session(
    *,
    initial_in_tx: bool = False,
    raise_on_insert: Exception | None = None,
    raise_on_commit: Exception | None = None,
) -> _FakeServiceSession:
    return _FakeServiceSession(
        clients={
            ORG_A: {"id": ORG_A, "is_active": True},
            ORG_B: {"id": ORG_B, "is_active": True},
        },
        user_profiles={
            CLIENT_USER_A: {
                "id": CLIENT_USER_A,
                "organization_id": ORG_A,
                "role": "client",
                "is_active": True,
            },
            CLIENT_USER_B: {
                "id": CLIENT_USER_B,
                "organization_id": ORG_B,
                "role": "client",
                "is_active": True,
            },
            REVIEWER_USER: {
                "id": REVIEWER_USER,
                "organization_id": None,
                "role": "reviewer",
                "is_active": True,
            },
        },
        initial_in_tx=initial_in_tx,
        raise_on_insert=raise_on_insert,
        raise_on_commit=raise_on_commit,
    )


async def test_upload_document_success_and_no_transaction_open_during_storage_io() -> None:
    session = _seeded_session()
    settings = _service_settings()
    storage_requests: list[tuple[str, str, bool]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        # Critical invariant: no DB transaction may be held open across Storage HTTP calls.
        assert session.in_transaction() is False
        storage_requests.append((request.method, str(request.url), session.in_transaction()))
        session.events.append("storage:upload")
        return httpx.Response(200, json={"Key": "ok"})

    storage = SupabaseStorageClient(settings, transport=httpx.MockTransport(_handler))
    doc = await upload_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=CLIENT_USER_A,
        uploader_role=Role.client,
        kind=DocumentKind.invoice,
        filename=r"C:\Users\bob\..\..\Tax Invoice #1.PDF",
        content_type="application/pdf; charset=binary",
        content=PDF_BYTES,
        storage_client=storage,
        settings=settings,
    )

    assert doc.client_id == ORG_A
    assert doc.kind == DocumentKind.invoice
    assert doc.status == DocumentStatus.uploaded
    assert doc.original_filename == "Tax_Invoice_1.pdf"
    assert doc.content_type == "application/pdf"
    assert doc.size_bytes == len(PDF_BYTES)
    assert doc.storage_path == f"relay_sanjeet/{ORG_A}/{doc.id}/Tax_Invoice_1.pdf"
    assert doc.download_url is None

    assert len(storage_requests) == 1
    assert storage_requests[0][0] == "POST"
    assert storage_requests[0][2] is False

    stored = session.documents[doc.id]
    assert stored["client_uploaded_by"] == CLIENT_USER_A
    assert stored["client_uploader_role"] == "client"
    assert stored["staff_uploaded_by"] is None
    assert stored["staff_uploader_role"] is None

    # Preflight read tx ends cleanly BEFORE Storage upload; write tx opens/commits AFTER upload.
    assert session.events == [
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
    assert session.in_transaction() is False


async def test_upload_document_staff_provenance_and_caller_transaction_guard() -> None:
    session = _seeded_session()
    settings = _service_settings()
    storage = SupabaseStorageClient(
        settings,
        transport=httpx.MockTransport(lambda _req: httpx.Response(201, json={"Key": "ok"})),
    )

    doc = await upload_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=REVIEWER_USER,
        uploader_role=Role.reviewer,
        kind=DocumentKind.bank_statement,
        filename="statement.pdf",
        content_type="application/pdf",
        content=PDF_BYTES,
        storage_client=storage,
        settings=settings,
    )
    stored = session.documents[doc.id]
    assert stored["staff_uploaded_by"] == REVIEWER_USER
    assert stored["staff_uploader_role"] == "reviewer"
    assert stored["client_uploaded_by"] is None

    # Caller-owned active transaction must fail loudly without commit/rollback or Storage calls.
    busy_session = _seeded_session(initial_in_tx=True)
    called_storage = False

    def _never_called(_req: httpx.Request) -> httpx.Response:
        nonlocal called_storage
        called_storage = True
        return httpx.Response(200)

    guarded_storage = SupabaseStorageClient(settings, transport=httpx.MockTransport(_never_called))
    with pytest.raises(DocumentTransactionError, match="active caller transaction"):
        await upload_document(
            busy_session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            filename="inv.pdf",
            content_type="application/pdf",
            content=PDF_BYTES,
            storage_client=guarded_storage,
            settings=settings,
        )
    assert called_storage is False
    assert busy_session.commit_calls == 0
    assert busy_session.rollback_calls == 0
    assert busy_session.in_transaction() is True


async def test_validation_and_actor_failures_happen_before_storage_calls() -> None:
    settings = _service_settings()
    storage_called = False

    def _never_called(_req: httpx.Request) -> httpx.Response:
        nonlocal storage_called
        storage_called = True
        return httpx.Response(200)

    storage = SupabaseStorageClient(settings, transport=httpx.MockTransport(_never_called))
    session = _seeded_session()

    with pytest.raises(DocumentValidationError):
        await upload_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            filename="empty.pdf",
            content_type="application/pdf",
            content=b"",
            storage_client=storage,
            settings=settings,
        )

    with pytest.raises(DocumentTooLargeError):
        await upload_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            filename="huge.pdf",
            content_type="application/pdf",
            content=b"%PDF-1.4\n" + (b"x" * MAX_UPLOAD_BYTES),
            storage_client=storage,
            settings=settings,
        )

    assert session.events == []

    # Inactive client organization fails preflight before any Storage upload call.
    session.clients[ORG_A]["is_active"] = False
    with pytest.raises(InactiveOrganizationError):
        await upload_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            filename="inv.pdf",
            content_type="application/pdf",
            content=PDF_BYTES,
            storage_client=storage,
            settings=settings,
        )
    assert session.in_transaction() is False

    # Deactivated uploader fails preflight before any Storage upload call.
    session.clients[ORG_A]["is_active"] = True
    session.user_profiles[CLIENT_USER_A]["is_active"] = False
    with pytest.raises(InactiveUploaderError):
        await upload_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            filename="inv.pdf",
            content_type="application/pdf",
            content=PDF_BYTES,
            storage_client=storage,
            settings=settings,
        )
    assert storage_called is False
    assert session.documents == {}


async def test_storage_upload_failure_creates_no_db_row_or_delete() -> None:
    session = _seeded_session()
    settings = _service_settings()
    methods: list[str] = []

    def _fail_upload(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(500, text=f"upstream err key={SB_SECRET}")

    storage = SupabaseStorageClient(settings, transport=httpx.MockTransport(_fail_upload))
    with pytest.raises(StorageUploadError) as exc_info:
        await upload_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            filename="inv.pdf",
            content_type="application/pdf",
            content=PDF_BYTES,
            storage_client=storage,
            settings=settings,
        )

    assert SB_SECRET not in str(exc_info.value)
    assert methods == ["POST"]
    assert session.documents == {}
    assert session.begin_calls == 0

    # Missing Storage configuration fails safely before DB insert.
    bad_cfg = _service_settings(supabase_url="", secret_key=None)
    with pytest.raises(StorageConfigurationError):
        await upload_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            filename="inv.pdf",
            content_type="application/pdf",
            content=PDF_BYTES,
            settings=bad_cfg,
        )
    assert session.documents == {}


async def test_db_insert_and_commit_failures_trigger_storage_compensation() -> None:
    settings = _service_settings()

    for failure, expected_err in (
        (
            OperationalError("INSERT", {}, Exception(f"db down dsn={DB_URL}")),
            DocumentDatabaseError,
        ),
        (
            IntegrityError("INSERT", {}, Exception(f"uq conflict key={SB_SECRET}")),
            DocumentConflictError,
        ),
    ):
        session = _seeded_session(raise_on_insert=failure)
        requests: list[tuple[str, str]] = []

        def _handler(
            request: httpx.Request, log: list[tuple[str, str]] = requests
        ) -> httpx.Response:
            log.append((request.method, request.url.path))
            return httpx.Response(200, json={"ok": True})

        storage = SupabaseStorageClient(settings, transport=httpx.MockTransport(_handler))
        with pytest.raises(expected_err) as exc_info:
            await upload_document(
                session,  # type: ignore[arg-type]
                organization_id=ORG_A,
                uploader_user_id=CLIENT_USER_A,
                uploader_role=Role.client,
                kind=DocumentKind.invoice,
                filename="inv.pdf",
                content_type="application/pdf",
                content=PDF_BYTES,
                storage_client=storage,
                settings=settings,
            )

        assert DB_SECRET_PW not in str(exc_info.value)
        assert SB_SECRET not in str(exc_info.value)
        assert len(requests) == 2
        assert requests[0][0] == "POST"
        assert requests[1][0] == "DELETE"
        assert requests[1][1] == requests[0][1]
        assert session.documents == {}
        assert session.in_transaction() is False

    # Commit failure (after INSERT succeeded) also rolls back and deletes Storage object.
    commit_fail_session = _seeded_session(
        raise_on_commit=OperationalError("COMMIT", {}, Exception(f"commit lost {DB_URL}"))
    )
    commit_reqs: list[str] = []

    def _commit_handler(request: httpx.Request) -> httpx.Response:
        commit_reqs.append(request.method)
        return httpx.Response(200, json={"ok": True})

    commit_storage = SupabaseStorageClient(settings, transport=httpx.MockTransport(_commit_handler))
    with pytest.raises(DocumentDatabaseError) as commit_exc:
        await upload_document(
            commit_fail_session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            filename="inv.pdf",
            content_type="application/pdf",
            content=PDF_BYTES,
            storage_client=commit_storage,
            settings=settings,
        )

    assert DB_SECRET_PW not in str(commit_exc.value)
    assert commit_exc.value.__cause__ is None
    assert commit_reqs == ["POST", "DELETE"]
    assert commit_fail_session.documents == {}
    assert commit_fail_session.in_transaction() is False


async def test_failed_compensation_delete_preserves_original_db_error_and_redacts_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    settings = _service_settings()
    session = _seeded_session(
        raise_on_insert=IntegrityError("INSERT", {}, Exception("uq_documents_storage_path"))
    )

    def _upload_ok_delete_fails(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"Key": "ok"})
        return httpx.Response(500, text=f"delete crashed with {SB_SECRET} and {DB_URL}")

    storage = SupabaseStorageClient(
        settings,
        transport=httpx.MockTransport(_upload_ok_delete_fails),
    )

    with pytest.raises(DocumentConflictError, match="uq_documents_storage_path"):
        await upload_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            filename="inv.pdf",
            content_type="application/pdf",
            content=PDF_BYTES,
            storage_client=storage,
            settings=settings,
        )

    assert "Best-effort Supabase Storage cleanup failed" in caplog.text
    assert SB_SECRET not in caplog.text
    assert DB_SECRET_PW not in caplog.text
    assert session.documents == {}


async def test_list_and_detail_scoping_and_signed_url_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _service_settings()
    session = _seeded_session()
    upload_storage = SupabaseStorageClient(
        settings,
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"Key": "ok"})),
    )

    doc1 = await upload_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=CLIENT_USER_A,
        uploader_role=Role.client,
        kind=DocumentKind.invoice,
        filename="inv1.pdf",
        content_type="application/pdf",
        content=PDF_BYTES,
        storage_client=upload_storage,
        settings=settings,
    )
    doc2 = await upload_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=CLIENT_USER_A,
        uploader_role=Role.client,
        kind=DocumentKind.bank_statement,
        filename="bank.pdf",
        content_type="application/pdf",
        content=PDF_BYTES,
        storage_client=upload_storage,
        settings=settings,
    )
    doc_b = await upload_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_B,
        uploader_user_id=CLIENT_USER_B,
        uploader_role=Role.client,
        kind=DocumentKind.invoice,
        filename="orgb.pdf",
        content_type="application/pdf",
        content=PDF_BYTES,
        storage_client=upload_storage,
        settings=settings,
    )
    # Force deterministic ordering across timestamps in fake store.
    base_ts = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    session.documents[doc1.id]["created_at"] = base_ts
    session.documents[doc2.id]["created_at"] = base_ts + timedelta(minutes=1)
    session.documents[doc_b.id]["created_at"] = base_ts + timedelta(minutes=2)

    # list_client_documents must never invoke Storage signing.
    def _fail_if_storage_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("list_client_documents must not instantiate SupabaseStorageClient")

    monkeypatch.setattr(
        "backend.services.documents.SupabaseStorageClient",
        _fail_if_storage_called,
    )
    page = await list_client_documents(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        limit=1,
        offset=0,
        settings=settings,
    )
    assert page.total == 2
    assert len(page.items) == 1
    assert page.items[0].id == doc2.id
    assert page.items[0].download_url is None
    assert session.in_transaction() is False

    # Detail lookup for Org A creates short-lived private signed URL outside DB tx.
    sign_calls: list[str] = []

    def _sign_handler(request: httpx.Request) -> httpx.Response:
        assert session.in_transaction() is False
        assert "/object/public/" not in str(request.url)
        sign_calls.append(request.url.path)
        return httpx.Response(
            200,
            json={"signedURL": f"/object/sign/documents/{quote(doc1.storage_path)}?token=dl-tok"},
        )

    detail_storage = SupabaseStorageClient(settings, transport=httpx.MockTransport(_sign_handler))
    detail = await get_document_detail(
        session,  # type: ignore[arg-type]
        document_id=doc1.id,
        organization_id=ORG_A,
        expires_in=180,
        storage_client=detail_storage,
        settings=settings,
    )
    assert detail.id == doc1.id
    assert detail.client_id == ORG_A
    assert detail.download_url is not None
    assert detail.download_url.startswith("https://projref.supabase.co/storage/v1/object/sign/")
    assert "/object/public/" not in detail.download_url
    assert len(sign_calls) == 1

    # Cross-tenant detail must return NotFoundError without calling Storage signing.
    with pytest.raises(NotFoundError):
        await get_document_detail(
            session,  # type: ignore[arg-type]
            document_id=doc_b.id,
            organization_id=ORG_A,
            storage_client=detail_storage,
            settings=settings,
        )
    assert len(sign_calls) == 1

    # Missing Storage configuration during detail signed-URL generation fails safely.
    monkeypatch.undo()
    unconfigured = _service_settings(supabase_url="", secret_key=None)
    with pytest.raises(StorageConfigurationError):
        await get_document_detail(
            session,  # type: ignore[arg-type]
            document_id=doc1.id,
            organization_id=ORG_A,
            settings=unconfigured,
        )
