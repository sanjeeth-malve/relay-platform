"""Unit tests for Phase 10.5.4 local dev seeding guards, memberships, and /auth/me DB truth."""

from __future__ import annotations

import copy
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    DEV_ADMIN_USER_ID,
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
)
from backend.core.config import Settings
from backend.core.errors import ForbiddenError
from backend.db.session import get_db_session
from backend.main import create_app
from backend.schemas.bookkeeping import Client
from backend.schemas.membership import (
    BusinessRole,
    MembershipCollection,
    MembershipStatus,
    OrganizationMembership,
)
from scripts.seed_dev import (
    DEV_CLIENT_MEMBERSHIP_ID,
    DEV_REVIEWER_MEMBERSHIP_ID,
    DevSeedGuardError,
    DevSeedVerificationError,
    apply_dev_seed_on_connection,
    validate_dev_seed_settings,
)
from tests.test_dev_seed import _FakeSeedConn


class _ExtendedFakeSeedConn(_FakeSeedConn):
    """Fake asyncpg connection supporting clients.owner_user_id and organization_memberships."""

    def __init__(
        self,
        *,
        clients: dict[str, dict[str, object]] | None = None,
        user_profiles: dict[str, dict[str, object]] | None = None,
        memberships: list[dict[str, object]] | None = None,
    ) -> None:
        super().__init__(
            existing_tables={
                "schema_migrations",
                "clients",
                "user_profiles",
                "organization_memberships",
            },
            clients=clients,
            user_profiles=user_profiles,
        )
        self.memberships: list[dict[str, object]] = copy.deepcopy(memberships or [])

    @asynccontextmanager
    async def transaction(self):  # type: ignore[override]
        self.transactions_started += 1
        snap_c = copy.deepcopy(self.clients)
        snap_p = copy.deepcopy(self.user_profiles)
        snap_m = copy.deepcopy(self.memberships)
        try:
            yield self
        except Exception:
            self.clients = snap_c
            self.user_profiles = snap_p
            self.memberships = snap_m
            self.rolled_back += 1
            raise
        else:
            self.committed += 1

    async def execute(self, query: str, *args: object) -> None:
        self.execute_calls.append((query, args))
        if "UPDATE" in query and "SET owner_user_id" in query:
            owner_id, client_id = str(args[0]), str(args[1])
            if client_id in self.clients and self.clients[client_id].get("owner_user_id") is None:
                self.clients[client_id]["owner_user_id"] = owner_id
            return
        if "INSERT INTO" in query and "organization_memberships" in query:
            mid, uid, oid, role, is_owner, status = (
                str(args[0]),
                str(args[1]),
                str(args[2]),
                str(args[3]),
                bool(args[4]),
                str(args[5]),
            )
            if any(m["id"] == mid for m in self.memberships):
                return
            if any(
                m["user_id"] == uid
                and m["organization_id"] == oid
                and m["status"] in ("active", "suspended")
                for m in self.memberships
            ):
                return
            self.memberships.append(
                {
                    "id": mid,
                    "user_id": uid,
                    "organization_id": oid,
                    "role": role,
                    "is_owner": is_owner,
                    "status": status,
                }
            )
            return
        if "INSERT INTO" in query:
            self._exec_seed_sql(query)
            for c in self.clients.values():
                c.setdefault("owner_user_id", None)

    async def fetch(self, query: str, *args: object) -> list[dict[str, object]]:
        self.fetch_calls.append((query, args))
        if "information_schema.columns" in query:
            return [{"table_name": "clients", "column_name": "owner_user_id"}]
        if "information_schema.tables" in query:
            return [{"table_name": "organization_memberships"}]
        if "SELECT owner_user_id FROM" in query:
            cid = str(args[0])
            row = self.clients.get(cid)
            return [{"owner_user_id": row.get("owner_user_id")}] if row else []
        if "FROM" in query and "organization_memberships" in query:
            oid = str(args[0])
            uids = {str(a) for a in args[1:]}
            return [
                dict(m)
                for m in self.memberships
                if m["organization_id"] == oid
                and m["user_id"] in uids
                and m["status"] in ("active", "suspended")
            ]
        return await super().fetch(query, *args)


def test_dev_seed_guards_accept_approved_schemas_and_reject_remote_or_unsafe() -> None:
    for schema in ("relay_sanjeet", "relay_dev", "relay_test_integration"):
        cfg = Settings(
            AUTH_MODE="dev",
            DB_SCHEMA=schema,
            DATABASE_URL="postgresql+asyncpg://relay_test:pw@127.0.0.1:5432/relay_test",
            _env_file=None,
        )
        resolved, _ = validate_dev_seed_settings(cfg)
        assert resolved == schema

    with pytest.raises(ValueError, match="forbidden"):
        validate_dev_seed_settings(Settings.model_construct(AUTH_MODE="dev", DB_SCHEMA="public"))

    with pytest.raises(DevSeedGuardError, match="not allowlisted"):
        validate_dev_seed_settings(
            Settings(AUTH_MODE="dev", DB_SCHEMA="relay_unknown", _env_file=None)
        )

    with pytest.raises(DevSeedGuardError, match="AUTH_MODE"):
        validate_dev_seed_settings(
            Settings(AUTH_MODE="prod", DB_SCHEMA="relay_test_integration", _env_file=None)
        )

    with pytest.raises(DevSeedGuardError, match="non-local DATABASE_URL host"):
        validate_dev_seed_settings(
            Settings(
                AUTH_MODE="dev",
                DB_SCHEMA="relay_test_integration",
                DATABASE_URL="postgresql+asyncpg://user:pw@db.prod.supabase.co:5432/postgres?sslmode=require",
                _env_file=None,
            )
        )


async def test_dev_seed_idempotent_memberships_no_admin_and_conflict_protection() -> None:
    cfg = Settings(
        AUTH_MODE="dev",
        DB_SCHEMA="relay_test_integration",
        DATABASE_URL="postgresql+asyncpg://relay_test:pw@127.0.0.1:5432/relay_test",
        _env_file=None,
    )
    conn = _ExtendedFakeSeedConn()

    # First run creates 1 client (with owner_user_id), 3 profiles, and 2 memberships (no admin)
    assert (
        await apply_dev_seed_on_connection(conn, schema="relay_test_integration", settings=cfg) == 0
    )
    assert conn.clients[str(DEV_ORGANIZATION_ID)]["owner_user_id"] == str(DEV_CLIENT_USER_ID)
    assert len(conn.memberships) == 2
    by_user = {m["user_id"]: m for m in conn.memberships}
    assert by_user[str(DEV_CLIENT_USER_ID)]["id"] == DEV_CLIENT_MEMBERSHIP_ID
    assert by_user[str(DEV_CLIENT_USER_ID)]["role"] == "client"
    assert by_user[str(DEV_CLIENT_USER_ID)]["is_owner"] is True
    assert by_user[str(DEV_REVIEWER_USER_ID)]["id"] == DEV_REVIEWER_MEMBERSHIP_ID
    assert by_user[str(DEV_REVIEWER_USER_ID)]["role"] == "reviewer"
    assert by_user[str(DEV_REVIEWER_USER_ID)]["is_owner"] is False
    assert str(DEV_ADMIN_USER_ID) not in by_user

    # Second run is idempotent
    assert (
        await apply_dev_seed_on_connection(conn, schema="relay_test_integration", settings=cfg) == 0
    )
    assert len(conn.memberships) == 2

    # Conflicting owner_user_id is never overwritten and fails clearly
    conflict_owner_conn = _ExtendedFakeSeedConn(
        clients={
            str(DEV_ORGANIZATION_ID): {
                "id": str(DEV_ORGANIZATION_ID),
                "name": "Sharma Traders Pvt Ltd",
                "gstin": "29AABCS1429B1ZS",
                "state_code": "29",
                "business_type": "pvt_ltd",
                "filing_frequency": "monthly",
                "is_active": True,
                "owner_user_id": "99999999-9999-4999-8999-999999999999",
            }
        }
    )
    with pytest.raises(DevSeedVerificationError, match="owner_user_id"):
        await apply_dev_seed_on_connection(
            conflict_owner_conn, schema="relay_test_integration", settings=cfg
        )
    assert (
        conflict_owner_conn.clients[str(DEV_ORGANIZATION_ID)]["owner_user_id"]
        == "99999999-9999-4999-8999-999999999999"
    )

    # Admin business membership conflict fails clearly
    admin_mem_conn = _ExtendedFakeSeedConn(
        memberships=[
            {
                "id": "44444444-4444-4444-8444-444444444444",
                "user_id": str(DEV_ADMIN_USER_ID),
                "organization_id": str(DEV_ORGANIZATION_ID),
                "role": "reviewer",
                "is_owner": False,
                "status": "active",
            }
        ]
    )
    with pytest.raises(DevSeedVerificationError, match="must not exist for dev admin"):
        await apply_dev_seed_on_connection(
            admin_mem_conn, schema="relay_test_integration", settings=cfg
        )


async def test_auth_me_dev_mode_reflects_db_presence_and_absence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.api.routes.auth as auth_routes
    import backend.db.memberships as memberships_db

    cfg = Settings(AUTH_MODE="dev", DB_SCHEMA="relay_test_integration", _env_file=None)
    app = create_app(cfg)

    class _FakeMappingResult:
        def __init__(self, row: dict[str, object] | None) -> None:
            self._row = row

        def mappings(self) -> _FakeMappingResult:
            return self

        def first(self) -> dict[str, object] | None:
            return self._row

    state: dict[str, object] = {"profile": None, "client": None, "memberships": []}

    class _FakeSession:
        def in_transaction(self) -> bool:
            return False

        async def rollback(self) -> None:
            return None

        async def execute(self, *_args: object, **_kwargs: object) -> _FakeMappingResult:
            return _FakeMappingResult(state["profile"])  # type: ignore[arg-type]

    async def _override_db():
        yield _FakeSession()

    async def _fake_get_client(
        _sess: AsyncSession, *, organization_id: UUID, require_active: bool = True
    ):
        _ = require_active
        c = state["client"]
        if isinstance(c, Client) and c.id == organization_id:
            return c
        return None

    async def _fake_has_table(_sess: AsyncSession) -> bool:
        return bool(state.get("has_mem_table", True))

    async def _fake_list_mems(
        _sess: AsyncSession, *, user_id: UUID, include_inactive: bool = False
    ):
        _ = include_inactive
        return MembershipCollection(
            user_id=user_id,
            memberships=[m for m in state["memberships"] if m.user_id == user_id],  # type: ignore[attr-defined]
        )

    async def _fake_list_orgs(_sess: AsyncSession, *, user_id: UUID):
        _ = user_id
        c = state["client"]
        return [c] if isinstance(c, Client) and state["memberships"] else []

    app.dependency_overrides[get_db_session] = _override_db
    monkeypatch.setattr(auth_routes, "get_client_summary_by_id", _fake_get_client)
    monkeypatch.setattr(memberships_db, "has_organization_memberships_table", _fake_has_table)
    monkeypatch.setattr(memberships_db, "list_user_memberships", _fake_list_mems)
    monkeypatch.setattr(
        memberships_db, "list_authorized_organizations_by_membership", _fake_list_orgs
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # 1. Missing DB profile -> no synthetic Sharma Traders or workspaces
        missing_resp = await client.get("/api/v1/auth/me", headers={"X-Dev-Role": "client"})
        assert missing_resp.status_code == 200
        missing_body = missing_resp.json()
        assert missing_body["client"] is None
        assert missing_body["authorized_organizations"] == []
        assert missing_body["available_workspaces"] == []
        assert missing_body["account_state"] == "no_active_membership"
        assert missing_body["profile_completed"] is False

        # 2. Seeded Client + Membership -> DB-backed active_client
        now = datetime.now(UTC)
        seeded_client = Client(
            id=DEV_ORGANIZATION_ID,
            name="Sharma Traders Pvt Ltd",
            gstin="29AABCS1429B1ZS",
            state_code="29",
            business_type="pvt_ltd",
            filing_frequency="monthly",
            is_active=True,
        )
        state["profile"] = {"id": DEV_CLIENT_USER_ID, "is_active": True}
        state["client"] = seeded_client
        state["memberships"] = [
            OrganizationMembership(
                id=UUID(DEV_CLIENT_MEMBERSHIP_ID),
                user_id=DEV_CLIENT_USER_ID,
                organization_id=DEV_ORGANIZATION_ID,
                role=BusinessRole.client,
                is_owner=True,
                status=MembershipStatus.active,
                created_at=now,
                updated_at=now,
            )
        ]
        client_resp = await client.get("/api/v1/auth/me", headers={"X-Dev-Role": "client"})
        assert client_resp.status_code == 200
        client_body = client_resp.json()
        assert client_body["client"]["id"] == str(DEV_ORGANIZATION_ID)
        assert client_body["available_workspaces"] == ["my_business"]
        assert client_body["account_state"] == "active_client"
        assert client_body["is_owner"] is True
        assert len(client_body["memberships"]) == 1
        assert client_body["active_membership"]["id"] == DEV_CLIENT_MEMBERSHIP_ID

        # 3. Seeded Reviewer + Membership -> DB-backed active_reviewer
        state["profile"] = {"id": DEV_REVIEWER_USER_ID, "is_active": True}
        state["memberships"] = [
            OrganizationMembership(
                id=UUID(DEV_REVIEWER_MEMBERSHIP_ID),
                user_id=DEV_REVIEWER_USER_ID,
                organization_id=DEV_ORGANIZATION_ID,
                role=BusinessRole.reviewer,
                is_owner=False,
                status=MembershipStatus.active,
                created_at=now,
                updated_at=now,
            )
        ]
        rev_resp = await client.get("/api/v1/auth/me", headers={"X-Dev-Role": "reviewer"})
        assert rev_resp.status_code == 200
        rev_body = rev_resp.json()
        assert rev_body["available_workspaces"] == ["review_work"]
        assert rev_body["account_state"] == "active_reviewer"
        assert rev_body["is_owner"] is False
        assert len(rev_body["memberships"]) == 1
        assert rev_body["active_membership"]["id"] == DEV_REVIEWER_MEMBERSHIP_ID

        # 4. Missing membership table -> falls back cleanly to memberships=[]
        state["has_mem_table"] = False
        no_tbl_resp = await client.get("/api/v1/auth/me", headers={"X-Dev-Role": "client"})
        assert no_tbl_resp.status_code == 200
        assert no_tbl_resp.json()["memberships"] == []
        assert no_tbl_resp.json()["active_membership"] is None


async def test_auth_me_does_not_swallow_programming_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.api.routes.auth as auth_routes
    import backend.db.memberships as memberships_db

    cfg = Settings(AUTH_MODE="dev", DB_SCHEMA="relay_test_integration", _env_file=None)
    app = create_app(cfg)

    class _FakeMappingResult:
        def mappings(self) -> _FakeMappingResult:
            return self

        def first(self) -> dict[str, object]:
            return {"id": DEV_CLIENT_USER_ID, "is_active": True}

    class _FakeSession:
        def in_transaction(self) -> bool:
            return False

        async def rollback(self) -> None:
            return None

        async def execute(self, *_args: object, **_kwargs: object) -> _FakeMappingResult:
            return _FakeMappingResult()

    async def _override_db():
        yield _FakeSession()

    async def _fake_get_client(
        _sess: AsyncSession, *, organization_id: UUID, require_active: bool = True
    ):
        _ = (organization_id, require_active)
        return None

    async def _fake_has_table(_sess: AsyncSession) -> bool:
        return True

    async def _broken_list_mems(_sess: AsyncSession, *, user_id: UUID):
        _ = user_id
        raise TypeError("simulated programming bug")

    app.dependency_overrides[get_db_session] = _override_db
    monkeypatch.setattr(auth_routes, "get_client_summary_by_id", _fake_get_client)
    monkeypatch.setattr(memberships_db, "has_organization_memberships_table", _fake_has_table)
    monkeypatch.setattr(memberships_db, "list_user_memberships", _broken_list_mems)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        with pytest.raises(TypeError, match="simulated programming bug"):
            await client.get("/api/v1/auth/me", headers={"X-Dev-Role": "client"})


async def test_dev_mode_reviewer_org_isolation_enforced_for_unassigned_suspended_and_revoked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.auth.dependencies as auth_deps
    from backend.auth.dependencies import AuthContext, resolve_scoped_organization_id
    from backend.schemas.shared.enums import Role

    cfg = Settings(AUTH_MODE="dev", DB_SCHEMA="relay_test_integration", _env_file=None)
    unassigned_org = UUID("99999999-9999-4999-8999-999999999999")
    membership_statuses: dict[UUID, str] = {DEV_ORGANIZATION_ID: "active"}

    class _FakeSession:
        def in_transaction(self) -> bool:
            return False

        async def rollback(self) -> None:
            return None

    async def _fake_verify_staff(
        _sess: AsyncSession,
        *,
        user_id: UUID,
        expected_role: Role,
        organization_id: UUID,
        for_share: bool = False,
    ) -> Client:
        _ = (user_id, expected_role, for_share)
        status = membership_statuses.get(organization_id)
        if status != "active":
            raise ForbiddenError(f"Membership missing or {status or 'absent'}.")
        return Client(
            id=organization_id,
            name="Assigned Org",
            gstin="29AABCS1429B1ZS",
            state_code="29",
            business_type="pvt_ltd",
            filing_frequency="monthly",
            is_active=True,
        )

    monkeypatch.setattr(auth_deps, "verify_staff_org_membership", _fake_verify_staff)
    reviewer_ctx = AuthContext(
        user_id=DEV_REVIEWER_USER_ID,
        organization_id=DEV_ORGANIZATION_ID,
        role=Role.reviewer,
        is_active=True,
        email_verified=True,
    )
    sess = _FakeSession()

    # 1. Assigned active organization succeeds (both scoped and allow_unscoped_staff_in_dev)
    assert (
        await resolve_scoped_organization_id(
            sess,  # type: ignore[arg-type]
            current_user=reviewer_ctx,
            settings=cfg,
            x_organization_id=str(DEV_ORGANIZATION_ID),
            action="list review items",
            allow_unscoped_staff_in_dev=True,
        )
        == DEV_ORGANIZATION_ID
    )

    # 2. Unassigned organization rejected with 403
    with pytest.raises(ForbiddenError):
        await resolve_scoped_organization_id(
            sess,  # type: ignore[arg-type]
            current_user=reviewer_ctx,
            settings=cfg,
            x_organization_id=str(unassigned_org),
            action="list review items",
            allow_unscoped_staff_in_dev=True,
        )
    with pytest.raises(ForbiddenError):
        await resolve_scoped_organization_id(
            sess,  # type: ignore[arg-type]
            current_user=reviewer_ctx,
            settings=cfg,
            requested_organization_id=unassigned_org,
            action="list financial periods",
        )

    # 3. Suspended or revoked Reviewer membership rejected with 403
    for bad_status in ("suspended", "revoked"):
        membership_statuses[DEV_ORGANIZATION_ID] = bad_status
        with pytest.raises(ForbiddenError):
            await resolve_scoped_organization_id(
                sess,  # type: ignore[arg-type]
                current_user=reviewer_ctx,
                settings=cfg,
                x_organization_id=str(DEV_ORGANIZATION_ID),
                action="list review items",
            )

    # 4. Client cross-org rejection remains intact
    client_ctx = AuthContext(
        user_id=DEV_CLIENT_USER_ID,
        organization_id=DEV_ORGANIZATION_ID,
        role=Role.client,
        is_active=True,
        email_verified=True,
    )
    with pytest.raises(ForbiddenError, match="cannot access another organization"):
        await resolve_scoped_organization_id(
            sess,  # type: ignore[arg-type]
            current_user=client_ctx,
            settings=cfg,
            x_organization_id=str(unassigned_org),
            action="list documents",
        )
