"""Offline tests for SQLAlchemy Core PostgreSQL document repository (fake AsyncSession)."""

from __future__ import annotations

import copy
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.sql import Insert, Select

from backend.core.config import Settings
from backend.core.errors import BadRequestError
from backend.db.documents import (
    DocumentConflictError,
    DocumentDatabaseError,
    InactiveOrganizationError,
    InactiveUploaderError,
    build_document_storage_path,
    count_documents,
    create_document,
    get_document_by_id,
    list_documents,
)
from backend.integrations.supabase_storage import StoragePathError
from backend.schemas.shared.enums import DocumentKind, DocumentStatus, Role

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_USER_A = UUID("11111111-1111-4111-8111-111111111111")
CLIENT_USER_B = UUID("11111111-1111-4111-8111-111111111199")
REVIEWER_USER = UUID("11111111-1111-4111-8111-111111111112")
ADMIN_USER = UUID("11111111-1111-4111-8111-111111111113")

DB_SECRET_PW = "repo_top_secret_pw"
DB_URL = f"postgresql://postgres:{DB_SECRET_PW}@db.example.com:5432/postgres"
SB_SECRET = "sb_secret_repo_test_secret_12345"


def _repo_settings(schema: str = "relay_sanjeet") -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA=schema,
        DATABASE_URL=DB_URL,
        SUPABASE_SECRET_KEY=SB_SECRET,
        _env_file=None,
    )


class _FakeMappingsResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def first(self) -> dict[str, Any] | None:
        return copy.deepcopy(self._rows[0]) if self._rows else None

    def one(self) -> dict[str, Any]:
        assert len(self._rows) == 1
        return copy.deepcopy(self._rows[0])

    def all(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._rows)


class _FakeExecuteResult:
    def __init__(
        self,
        *,
        rows: list[dict[str, Any]] | None = None,
        scalar: int | None = None,
    ) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def mappings(self) -> _FakeMappingsResult:
        return _FakeMappingsResult(self._rows)

    def scalar_one(self) -> int:
        assert self._scalar is not None
        return self._scalar


class _FakeAsyncSession:
    """In-memory fake AsyncSession executing PostgreSQL-compiled SQLAlchemy Core statements."""

    def __init__(
        self,
        *,
        clients: dict[UUID, dict[str, Any]] | None = None,
        user_profiles: dict[UUID, dict[str, Any]] | None = None,
        documents: dict[UUID, dict[str, Any]] | None = None,
        raise_on_execute: Exception | None = None,
    ) -> None:
        self.clients = copy.deepcopy(clients or {})
        self.user_profiles = copy.deepcopy(user_profiles or {})
        self.documents = copy.deepcopy(documents or {})
        self.raise_on_execute = raise_on_execute
        self.executed_sql: list[tuple[str, dict[str, Any]]] = []
        self.commit_calls = 0
        self.rollback_calls = 0
        self.begin_calls = 0

    async def execute(self, statement: Any, *_args: Any, **_kwargs: Any) -> _FakeExecuteResult:
        compiled = statement.compile(dialect=postgresql.dialect())
        sql_text = str(compiled)
        params = dict(compiled.params)
        self.executed_sql.append((sql_text, params))

        if self.raise_on_execute is not None:
            raise self.raise_on_execute

        if isinstance(statement, Insert) and statement.table.name == "documents":
            return self._handle_insert_document(params)

        if isinstance(statement, Select):
            return self._handle_select(statement, sql_text, params)

        raise AssertionError(f"Unsupported SQLAlchemy statement in fake session: {sql_text}")

    def _handle_insert_document(self, params: dict[str, Any]) -> _FakeExecuteResult:
        doc_id: UUID = params["id"]
        org_id: UUID = params["organization_id"]
        client_up: UUID | None = params.get("client_uploaded_by")
        client_role: str | None = params.get("client_uploader_role")
        staff_up: UUID | None = params.get("staff_uploaded_by")
        staff_role: str | None = params.get("staff_uploader_role")
        storage_path: str = params["storage_path"]

        if org_id not in self.clients:
            raise IntegrityError("INSERT documents", params, Exception("fk organization_id"))
        if any(doc["storage_path"] == storage_path for doc in self.documents.values()):
            raise IntegrityError("INSERT documents", params, Exception("uq_documents_storage_path"))

        is_client = (
            client_up is not None
            and client_role == "client"
            and staff_up is None
            and staff_role is None
        )
        is_staff = (
            client_up is None
            and client_role is None
            and staff_up is not None
            and staff_role in ("reviewer", "admin")
        )
        assert is_client or is_staff, "chk_documents_uploader_mutex invariant violated"

        row = {
            "id": doc_id,
            "organization_id": org_id,
            "client_uploaded_by": client_up,
            "client_uploader_role": client_role,
            "staff_uploaded_by": staff_up,
            "staff_uploader_role": staff_role,
            "kind": params["kind"],
            "storage_path": storage_path,
            "status": params["status"],
            "original_filename": params.get("original_filename"),
            "content_type": params.get("content_type"),
            "size_bytes": params.get("size_bytes"),
            "uploaded_at": params["uploaded_at"],
            "created_at": params["created_at"],
            "updated_at": params["updated_at"],
        }
        self.documents[doc_id] = row
        return _FakeExecuteResult(rows=[row])

    def _handle_select(
        self, statement: Select[Any], sql_text: str, params: dict[str, Any]
    ) -> _FakeExecuteResult:
        from_names = [tbl.name for tbl in statement.get_final_froms()]
        if from_names == ["clients"]:
            target_id = params.get("id_1")
            row = self.clients.get(target_id) if isinstance(target_id, UUID) else None
            return _FakeExecuteResult(rows=[row] if row is not None else [])

        if from_names == ["user_profiles"]:
            target_id = params.get("id_1")
            row = self.user_profiles.get(target_id) if isinstance(target_id, UUID) else None
            return _FakeExecuteResult(rows=[row] if row is not None else [])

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
                return _FakeExecuteResult(scalar=len(matched))

            matched.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
            offset = int(params.get("param_2", 0) or 0)
            limit = params.get("param_1")
            if limit is not None:
                matched = matched[offset : offset + int(limit)]
            elif offset:
                matched = matched[offset:]
            return _FakeExecuteResult(rows=matched)

        raise AssertionError(f"Unexpected SELECT FROMs in fake session: {from_names}")

    async def commit(self) -> None:
        self.commit_calls += 1

    async def rollback(self) -> None:
        self.rollback_calls += 1

    @asynccontextmanager
    async def begin(self):
        self.begin_calls += 1
        yield


def _seeded_session(*, extra_docs: dict[UUID, dict[str, Any]] | None = None) -> _FakeAsyncSession:
    return _FakeAsyncSession(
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
            ADMIN_USER: {
                "id": ADMIN_USER,
                "organization_id": None,
                "role": "admin",
                "is_active": True,
            },
        },
        documents=extra_docs,
    )


async def test_create_document_client_uploader_and_no_repository_commit() -> None:
    session = _seeded_session()
    settings = _repo_settings("relay_sanjeet")

    doc = await create_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=CLIENT_USER_A,
        uploader_role=Role.client,
        kind=DocumentKind.invoice,
        original_filename=r"C:\fakepath\bill (1).pdf",
        content_type="application/pdf",
        size_bytes=4096,
        settings=settings,
    )

    assert isinstance(doc.id, UUID)
    assert doc.client_id == ORG_A
    assert doc.kind == DocumentKind.invoice
    assert doc.status == DocumentStatus.uploaded
    assert doc.original_filename == "bill_1.pdf"
    assert doc.content_type == "application/pdf"
    assert doc.size_bytes == 4096
    assert doc.storage_path == f"relay_sanjeet/{ORG_A}/{doc.id}/bill_1.pdf"
    assert doc.uploaded_at is not None
    assert doc.download_url is None

    stored = session.documents[doc.id]
    assert stored["organization_id"] == ORG_A
    assert stored["client_uploaded_by"] == CLIENT_USER_A
    assert stored["client_uploader_role"] == "client"
    assert stored["staff_uploaded_by"] is None
    assert stored["staff_uploader_role"] is None

    # Service layer owns transaction commit/rollback, not the repository.
    assert session.commit_calls == 0
    assert session.rollback_calls == 0
    assert session.begin_calls == 0


@pytest.mark.parametrize(
    ("staff_id", "staff_role"),
    [
        (REVIEWER_USER, Role.reviewer),
        (ADMIN_USER, Role.admin),
    ],
)
async def test_create_document_staff_uploader_maps_staff_columns(
    staff_id: UUID,
    staff_role: Role,
) -> None:
    session = _seeded_session()
    settings = _repo_settings()
    doc_id = uuid4()
    storage_path = build_document_storage_path(
        db_schema="relay_sanjeet",
        organization_id=ORG_A,
        document_id=doc_id,
        filename="statement.png",
    )

    doc = await create_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=staff_id,
        uploader_role=staff_role,
        kind=DocumentKind.bank_statement,
        storage_path=storage_path,
        original_filename="statement.png",
        content_type="image/png",
        size_bytes=2048,
        document_id=doc_id,
        settings=settings,
    )

    assert doc.id == doc_id
    assert doc.client_id == ORG_A
    assert doc.storage_path == storage_path

    stored = session.documents[doc.id]
    assert stored["client_uploaded_by"] is None
    assert stored["client_uploader_role"] is None
    assert stored["staff_uploaded_by"] == staff_id
    assert stored["staff_uploader_role"] == staff_role.value


async def test_missing_or_inactive_client_rejected() -> None:
    missing_client_session = _seeded_session()
    unknown_org = UUID("22222222-2222-4222-8222-000000000000")
    with pytest.raises(InactiveOrganizationError):
        await create_document(
            missing_client_session,  # type: ignore[arg-type]
            organization_id=unknown_org,
            uploader_user_id=REVIEWER_USER,
            uploader_role=Role.reviewer,
            kind=DocumentKind.policy,
            original_filename="policy.pdf",
            settings=_repo_settings(),
        )
    assert missing_client_session.documents == {}

    inactive_client_session = _seeded_session()
    inactive_client_session.clients[ORG_A]["is_active"] = False
    with pytest.raises(InactiveOrganizationError):
        await create_document(
            inactive_client_session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            original_filename="inv.pdf",
            settings=_repo_settings(),
        )
    assert inactive_client_session.documents == {}


async def test_missing_inactive_or_scope_mismatched_uploader_rejected() -> None:
    session = _seeded_session()
    unknown_user = UUID("11111111-1111-4111-8111-000000000000")

    with pytest.raises(InactiveUploaderError):
        await create_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=unknown_user,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            original_filename="inv.pdf",
            settings=_repo_settings(),
        )

    # Deactivated client user blocked before INSERT
    session.user_profiles[CLIENT_USER_A]["is_active"] = False
    with pytest.raises(InactiveUploaderError):
        await create_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            original_filename="inv.pdf",
            settings=_repo_settings(),
        )

    # Client user from Org B cannot upload to Org A
    with pytest.raises(InactiveUploaderError, match="target organization"):
        await create_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_B,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            original_filename="inv.pdf",
            settings=_repo_settings(),
        )

    # Role spoofing mismatch (reviewer profile used with admin role)
    with pytest.raises(InactiveUploaderError, match="role"):
        await create_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=REVIEWER_USER,
            uploader_role=Role.admin,
            kind=DocumentKind.invoice,
            original_filename="inv.pdf",
            settings=_repo_settings(),
        )

    # Non-global staff profile rejected
    session.user_profiles[REVIEWER_USER]["organization_id"] = ORG_A
    with pytest.raises(InactiveUploaderError, match="global"):
        await create_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=REVIEWER_USER,
            uploader_role=Role.reviewer,
            kind=DocumentKind.invoice,
            original_filename="inv.pdf",
            settings=_repo_settings(),
        )
    assert session.documents == {}


async def test_storage_path_anti_forgery_rejects_foreign_org_doc_or_traversal() -> None:
    session = _seeded_session()
    doc_id = uuid4()

    for bad_path in (
        f"relay_sanjeet/{ORG_B}/{doc_id}/evil.pdf",
        f"relay_sanjeet/{ORG_A}/{uuid4()}/evil.pdf",
        f"public/{ORG_A}/{doc_id}/evil.pdf",
        f"relay_sanjeet/{ORG_A}/../{doc_id}/evil.pdf",
        "only-two/segments",
    ):
        with pytest.raises(StoragePathError):
            await create_document(
                session,  # type: ignore[arg-type]
                organization_id=ORG_A,
                uploader_user_id=CLIENT_USER_A,
                uploader_role=Role.client,
                kind=DocumentKind.invoice,
                storage_path=bad_path,
                document_id=doc_id,
                settings=_repo_settings(),
            )

    with pytest.raises(StoragePathError):
        await create_document(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            uploader_user_id=CLIENT_USER_A,
            uploader_role=Role.client,
            kind=DocumentKind.invoice,
            storage_path=f"relay_sanjeet/{ORG_A}/{doc_id}/evil.pdf",
            document_id=None,
            settings=_repo_settings(),
        )
    assert session.documents == {}


async def test_get_document_by_id_enforces_cross_tenant_invisibility() -> None:
    session = _seeded_session()
    settings = _repo_settings()
    doc_a = await create_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=CLIENT_USER_A,
        uploader_role=Role.client,
        kind=DocumentKind.invoice,
        original_filename="a.pdf",
        settings=settings,
    )
    doc_b = await create_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_B,
        uploader_user_id=CLIENT_USER_B,
        uploader_role=Role.client,
        kind=DocumentKind.invoice,
        original_filename="b.pdf",
        settings=settings,
    )

    found_a = await get_document_by_id(
        session,  # type: ignore[arg-type]
        document_id=doc_a.id,
        organization_id=ORG_A,
        settings=settings,
    )
    assert found_a is not None
    assert found_a.id == doc_a.id
    assert found_a.client_id == ORG_A

    # Org A cannot inspect Org B's document; Org B cannot inspect Org A's document.
    assert (
        await get_document_by_id(
            session,  # type: ignore[arg-type]
            document_id=doc_b.id,
            organization_id=ORG_A,
            settings=settings,
        )
        is None
    )
    assert (
        await get_document_by_id(
            session,  # type: ignore[arg-type]
            document_id=doc_a.id,
            organization_id=ORG_B,
            settings=settings,
        )
        is None
    )


async def test_list_and_count_documents_pagination_filtering_and_isolation() -> None:
    session = _seeded_session()
    settings = _repo_settings()
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    inv1 = await create_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=CLIENT_USER_A,
        uploader_role=Role.client,
        kind=DocumentKind.invoice,
        original_filename="inv1.pdf",
        uploaded_at=t0,
        settings=settings,
    )
    bank = await create_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=CLIENT_USER_A,
        uploader_role=Role.client,
        kind=DocumentKind.bank_statement,
        original_filename="bank.pdf",
        uploaded_at=t0 + timedelta(minutes=1),
        settings=settings,
    )
    inv2 = await create_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=REVIEWER_USER,
        uploader_role=Role.reviewer,
        kind=DocumentKind.invoice,
        original_filename="inv2.pdf",
        uploaded_at=t0 + timedelta(minutes=2),
        settings=settings,
    )
    # Mark inv2 processed in DB state to test status filtering
    session.documents[inv2.id]["status"] = DocumentStatus.processed.value

    # Org B document must never show up in Org A counts or pages.
    await create_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_B,
        uploader_user_id=CLIENT_USER_B,
        uploader_role=Role.client,
        kind=DocumentKind.invoice,
        original_filename="other-org.pdf",
        uploaded_at=t0 + timedelta(minutes=3),
        settings=settings,
    )

    assert await count_documents(session, organization_id=ORG_A, settings=settings) == 3  # type: ignore[arg-type]
    assert await count_documents(session, organization_id=ORG_B, settings=settings) == 1  # type: ignore[arg-type]
    assert (
        await count_documents(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            settings=settings,
        )
        == 2
    )
    assert (
        await count_documents(
            session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            status=DocumentStatus.processed,
            settings=settings,
        )
        == 1
    )

    page_1 = await list_documents(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        limit=2,
        offset=0,
        settings=settings,
    )
    page_2 = await list_documents(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        limit=2,
        offset=2,
        settings=settings,
    )
    assert [d.id for d in page_1] == [inv2.id, bank.id]
    assert [d.id for d in page_2] == [inv1.id]

    filtered = await list_documents(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        kind=DocumentKind.invoice,
        status=DocumentStatus.processed,
        settings=settings,
    )
    assert [d.id for d in filtered] == [inv2.id]

    with pytest.raises(BadRequestError):
        await list_documents(session, organization_id=ORG_A, limit=0, settings=settings)  # type: ignore[arg-type]
    with pytest.raises(BadRequestError):
        await list_documents(session, organization_id=ORG_A, limit=101, settings=settings)  # type: ignore[arg-type]
    with pytest.raises(BadRequestError):
        await list_documents(session, organization_id=ORG_A, offset=-1, settings=settings)  # type: ignore[arg-type]


async def test_parameterized_sql_and_credential_safe_error_propagation() -> None:
    session = _seeded_session()
    settings = _repo_settings()
    evil_marker = "weird'; DROP TABLE documents;--"
    doc = await create_document(
        session,  # type: ignore[arg-type]
        organization_id=ORG_A,
        uploader_user_id=CLIENT_USER_A,
        uploader_role=Role.client,
        kind=DocumentKind.other,
        original_filename=f"{evil_marker}.pdf",
        content_type="application/pdf",
        settings=settings,
    )
    # Compiled SQL statements must bind values rather than interpolating strings.
    for sql_text, _params in session.executed_sql:
        assert "DROP TABLE" not in sql_text
        assert str(ORG_A) not in sql_text
        assert str(doc.id) not in sql_text

    # OperationalError containing DB_URL / password / Supabase key must be scrubbed.
    failing_session = _FakeAsyncSession(
        raise_on_execute=OperationalError(
            "SELECT 1",
            {},
            Exception(f"failed dsn={DB_URL} pw={DB_SECRET_PW} key={SB_SECRET}"),
        )
    )
    with pytest.raises(DocumentDatabaseError) as db_exc:
        await list_documents(
            failing_session,  # type: ignore[arg-type]
            organization_id=ORG_A,
            settings=settings,
        )
    assert DB_SECRET_PW not in str(db_exc.value)
    assert SB_SECRET not in str(db_exc.value)
    assert db_exc.value.__cause__ is None

    # IntegrityError propagates cleanly as DocumentConflictError with secrets scrubbed.
    conflict_session = _FakeAsyncSession(
        raise_on_execute=IntegrityError(
            "INSERT INTO documents",
            {},
            Exception(f"duplicate storage_path with {DB_URL} and {SB_SECRET}"),
        )
    )
    with pytest.raises(DocumentConflictError) as conflict_exc:
        await get_document_by_id(
            conflict_session,  # type: ignore[arg-type]
            document_id=uuid4(),
            organization_id=ORG_A,
            settings=settings,
        )
    assert DB_SECRET_PW not in str(conflict_exc.value)
    assert SB_SECRET not in str(conflict_exc.value)
    assert conflict_exc.value.__cause__ is None
