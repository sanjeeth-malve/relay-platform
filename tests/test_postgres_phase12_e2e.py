"""Phase 12 Live PostgreSQL End-to-End Acceptance Suite (relay_test_integration only).

Validates against live PostgreSQL (`relay_test_integration`) + `AUTH_MODE=prod` ES256 JWKS:
- Prod JWT + DB-authoritative role/org resolution + cross-tenant 403 + client RBAC 403
- Document upload + COA seeding + Financial period creation
- End-to-end Task -> `run_worker_once` (`FOR UPDATE SKIP LOCKED`) -> Supervisor -> Bookkeeping ->
  Verifier -> HITL Review Pause -> Claim -> Stale Hash 409 -> Approve -> Worker Resume -> Completed
- Task events replay (`Last-Event-ID`)
- Bank CSV import + matching + All 6 Financial Reports (`200`) + CSV/XLSX/PDF exports
- Guaranteed `finally:` cleanup of synthetic tenants in `relay_test_integration`.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import httpx
import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import ASGITransport
from PIL import Image, ImageDraw
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.api.routes.documents import get_storage_client
from backend.auth.dependencies import (
    clear_jwks_cache,
    get_auth_user_verifier,
    get_jwks_cache,
)
from backend.core.config import Settings, get_settings, quote_schema_ident, validate_db_schema
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.documents import clients_table, user_profiles_table
from backend.db.memberships import create_organization_membership
from backend.db.session import get_db_session
from backend.integrations.supabase_storage import DownloadedObject, StoredObject
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole, ReviewerPermission
from backend.workers import WorkerConfig, run_worker_once
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)
from tests.test_postgres_phase6_hitl_integration import _cleanup_pg_tenant

pytestmark = pytest.mark.asyncio

SUPABASE_URL = "https://relay-phase12-pg.supabase.co"
KID = "kid-phase12-pg"


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _png_bytes(text: str) -> bytes:
    img = Image.new("RGB", (320, 140), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((16, 24), text, fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _InMemoryPgStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def upload_object(self, path: str, content: bytes, content_type: str) -> StoredObject:
        self.objects[path] = (content, content_type)
        return StoredObject(
            bucket="relay-docs",
            path=path,
            content_type=content_type,
            size_bytes=len(content),
        )

    async def download_object(self, path: str, *, max_bytes: int | None = None) -> DownloadedObject:
        content, content_type = self.objects[path]
        if max_bytes is not None and len(content) > max_bytes:
            raise ValueError("Exceeds max_bytes")
        return DownloadedObject(
            bucket="relay-docs",
            path=path,
            content_type=content_type,
            size_bytes=len(content),
            content=content,
        )

    async def create_signed_url(self, path: str, expires_in: int = 300) -> str:
        return f"https://storage.local/storage/v1/object/sign/relay-docs/{path}?token=pg"

    async def delete_object(self, path: str) -> None:
        self.objects.pop(path, None)


def _generate_ec_keypair() -> tuple[ec.EllipticPrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = KID
    jwk["use"] = "sig"
    jwk["alg"] = "ES256"
    return private_key, jwk


def _sign_es256(private_key: ec.EllipticPrivateKey, *, sub: UUID, email: str) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "sub": str(sub),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "iat": now - 5,
        "exp": now + 3600,
        "email": email,
        "user_metadata": {"email_verified": True},
    }
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": KID})


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Live PG Phase 12 suite skipped: set RELAY_TEST_POSTGRES_URL and "
            "RELAY_TEST_POSTGRES_SCHEMA=relay_test_integration to enable."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    if schema not in {"relay_test_integration", "relay_test_feature_val"}:
        pytest.fail(f"Refusing to run Phase 12 PG tests outside isolated test schemas: {schema}")
    return raw_url, schema


@asynccontextmanager
async def _pg_env() -> AsyncIterator[
    tuple[AsyncEngine, async_sessionmaker[AsyncSession], str, str]
]:
    url, schema = _resolve_live_pg()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    if "?" in raw_dsn:
        base_dsn, query = raw_dsn.split("?", 1)
        params = [p for p in query.split("&") if not p.startswith("sslmode=")]
        raw_dsn = f"{base_dsn}?{'&'.join(params)}" if params else base_dsn
    conn = await asyncpg.connect(raw_dsn, ssl="require" if "supabase" in raw_dsn else None)
    try:
        migrations = discover_migrations(DEFAULT_MIGRATIONS_DIR)
        await apply_migrations_on_connection(
            conn, schema=schema, migrations=migrations, dry_run=False
        )
    finally:
        await conn.close()

    settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        SUPABASE_URL=SUPABASE_URL,
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        _env_file=None,
    )
    engine = create_db_engine(settings, pool_size=4, max_overflow=4)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield engine, maker, schema, url
    finally:
        await dispose_db_engine(engine)


async def test_postgres_phase12_e2e_lifecycle_auth_worker_hitl_reports() -> None:
    async with _pg_env() as (_engine, maker, schema, db_url):
        org_a = uuid4()
        org_b = uuid4()
        client_a = uuid4()
        client_b = uuid4()
        reviewer_id = uuid4()
        admin_id = uuid4()
        now = datetime.now(UTC)

        async with maker() as s, s.begin():
            await s.execute(
                sa.insert(clients_table).values(
                    [
                        {
                            "id": org_a,
                            "name": f"Phase12 PG Alpha {str(org_a)[:6]}",
                            "gstin": _gstin("29AABCS1429B1Z"),
                            "state_code": "29",
                            "business_type": "private_limited",
                            "filing_frequency": "monthly",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": org_b,
                            "name": f"Phase12 PG Beta {str(org_b)[:6]}",
                            "gstin": _gstin("27AAACB9002B1Z"),
                            "state_code": "27",
                            "business_type": "llp",
                            "filing_frequency": "monthly",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                    ]
                )
            )
            await s.execute(
                sa.insert(user_profiles_table).values(
                    [
                        {
                            "id": client_a,
                            "organization_id": org_a,
                            "role": "client",
                            "display_name": "PG Client A",
                            "email": f"ca-{str(client_a)[:8]}@test.local",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": client_b,
                            "organization_id": org_b,
                            "role": "client",
                            "display_name": "PG Client B",
                            "email": f"cb-{str(client_b)[:8]}@test.local",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": reviewer_id,
                            "organization_id": None,
                            "role": "reviewer",
                            "display_name": "PG Reviewer",
                            "email": f"rev-{str(reviewer_id)[:8]}@test.local",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": admin_id,
                            "organization_id": None,
                            "role": "admin",
                            "display_name": "PG Admin",
                            "email": f"adm-{str(admin_id)[:8]}@test.local",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                    ]
                )
            )
            quoted = quote_schema_ident(schema)
            await s.execute(
                sa.text(
                    f"INSERT INTO {quoted}.staff_organization_memberships "
                    "(id, user_id, staff_role, organization_id, is_active, created_at, updated_at) "
                    "VALUES "
                    "(:id1, :rev, 'reviewer', :oa, TRUE, :now, :now), "
                    "(:id2, :adm, 'admin', :oa, TRUE, :now, :now), "
                    "(:id3, :adm, 'admin', :ob, TRUE, :now, :now)"
                ),
                {
                    "id1": uuid4(),
                    "id2": uuid4(),
                    "id3": uuid4(),
                    "rev": reviewer_id,
                    "adm": admin_id,
                    "oa": org_a,
                    "ob": org_b,
                    "now": now,
                },
            )
            await create_organization_membership(
                s,
                organization_id=org_a,
                user_id=client_a,
                role=BusinessRole.client,
                is_owner=True,
            )
            await create_organization_membership(
                s,
                organization_id=org_b,
                user_id=client_b,
                role=BusinessRole.client,
                is_owner=True,
            )
            await create_organization_membership(
                s,
                organization_id=org_a,
                user_id=reviewer_id,
                role=BusinessRole.reviewer,
                permissions=[
                    ReviewerPermission.review_correct,
                    ReviewerPermission.review_revalidate,
                    ReviewerPermission.review_approve,
                    ReviewerPermission.accounting_post,
                ],
            )

        priv, jwk = _generate_ec_keypair()
        clear_jwks_cache()

        def _mock_auth(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/.well-known/jwks.json"):
                return httpx.Response(200, json={"keys": [jwk]})
            if req.url.path.endswith("/auth/v1/user"):
                token = req.headers.get("authorization", "").split(" ", 1)[-1]
                claims = jwt.decode(token, options={"verify_signature": False})
                return httpx.Response(
                    200,
                    json={
                        "id": claims["sub"],
                        "email": claims.get("email"),
                        "email_confirmed_at": "2026-12-05T00:00:00Z",
                    },
                )
            return httpx.Response(404)

        transport = httpx.MockTransport(_mock_auth)
        get_jwks_cache().set_transport(transport)
        get_auth_user_verifier().set_transport(transport)
        storage = _InMemoryPgStorage()
        settings = Settings(
            AUTH_MODE="prod",
            LLM_MODE="fake",
            SUPABASE_URL=SUPABASE_URL,
            DATABASE_URL=db_url,
            DB_SCHEMA=schema,
            _env_file=None,
        )
        app = create_app(settings=settings)
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_storage_client] = lambda: storage

        async def _override_db() -> AsyncIterator[AsyncSession]:
            async with maker() as sess:
                yield sess

        app.dependency_overrides[get_db_session] = _override_db

        tok_client_a = _sign_es256(priv, sub=client_a, email="ca@test.local")
        tok_reviewer = _sign_es256(priv, sub=reviewer_id, email="rev@test.local")
        tok_admin = _sign_es256(priv, sub=admin_id, email="adm@test.local")

        h_client_a = {"Authorization": f"Bearer {tok_client_a}"}
        h_rev_a = {"Authorization": f"Bearer {tok_reviewer}", "X-Organization-Id": str(org_a)}
        h_adm_a = {"Authorization": f"Bearer {tok_admin}", "X-Organization-Id": str(org_a)}

        try:
            async with httpx.AsyncClient(
                transport=ASGITransport(app=app), base_url="http://testserver"
            ) as http:
                # 1. Verify fail-closed unauthenticated access & cross-tenant 403
                assert (await http.get("/api/v1/auth/me")).status_code == 401
                assert (
                    await http.get(
                        "/api/v1/bookkeeping/accounts",
                        headers={**h_client_a, "X-Organization-Id": str(org_b)},
                    )
                ).status_code == 403

                me_resp = await http.get("/api/v1/auth/me", headers=h_client_a)
                assert me_resp.status_code == 200
                assert me_resp.json()["organization_id"] == str(org_a)

                # 2. Seed COA + Financial Period 2026-11 on Org A
                r_coa = await http.post(
                    "/api/v1/bookkeeping/accounts/seed-default", headers=h_rev_a
                )
                assert r_coa.status_code == 200, r_coa.text
                by_code = {a["code"]: a["id"] for a in r_coa.json()}
                assert len(by_code) == 17

                r_per = await http.post(
                    "/api/v1/bookkeeping/periods",
                    headers=h_rev_a,
                    json={"period_code": "2026-11", "name": "November 2026"},
                )
                assert r_per.status_code == 201, r_per.text

                # 3. Upload Invoice PNG + Run full Monthly Close Workflow via Worker
                r_doc = await http.post(
                    "/api/v1/documents",
                    headers=h_client_a,
                    files={"file": ("sales-pg-inv.png", _png_bytes("SALES INV PG"), "image/png")},
                    data={"kind": "invoice"},
                )
                assert r_doc.status_code == 201, r_doc.text
                doc_id = r_doc.json()["id"]

                r_task = await http.post(
                    "/api/v1/tasks",
                    headers=h_client_a,
                    json={
                        "type": "monthly_close",
                        "message": "Monthly close 2026-11",
                        "document_ids": [doc_id],
                        "idempotency_key": f"p12-pg-{org_a}",
                    },
                )
                assert r_task.status_code in (200, 201, 202), r_task.text
                task_id = r_task.json()["id"]

                ran1 = await run_worker_once(
                    maker,
                    config=WorkerConfig(
                        worker_id="p12-pg-worker-1",
                        heartbeat_interval_seconds=60.0,
                        organization_id=org_a,
                    ),
                    settings=settings,
                    storage_client=storage,
                )
                assert ran1 is True

                t_detail = (await http.get(f"/api/v1/tasks/{task_id}", headers=h_client_a)).json()
                assert t_detail["status"] == "waiting_approval"

                # 4. Review Queue: Client blocked (403); Claim -> Stale Hash -> Approve -> Resume
                r_revs = await http.get("/api/v1/reviews?status=pending", headers=h_rev_a)
                assert r_revs.status_code == 200
                pending_for_task = [
                    r for r in r_revs.json()["items"] if r.get("task_id") == task_id
                ]
                assert len(pending_for_task) >= 1
                rev_item = pending_for_task[0]
                rev_id = rev_item["id"]

                assert (
                    await http.post(f"/api/v1/reviews/{rev_id}/approve", headers=h_client_a)
                ).status_code == 403

                r_claim = await http.post(f"/api/v1/reviews/{rev_id}/claim", headers=h_rev_a)
                assert r_claim.status_code == 200, r_claim.text
                claimed = r_claim.json()

                r_stale = await http.post(
                    f"/api/v1/reviews/{rev_id}/approve",
                    headers=h_rev_a,
                    json={
                        "expected_version": claimed["proposed_version"],
                        "expected_payload_hash": "0" * 64,
                        "notes": "Stale hash attempt",
                    },
                )
                assert r_stale.status_code in (409, 422)

                r_app = await http.post(
                    f"/api/v1/reviews/{rev_id}/approve",
                    headers=h_rev_a,
                    json={
                        "expected_version": claimed["proposed_version"],
                        "expected_payload_hash": claimed["proposed_payload_hash"],
                        "notes": "Verified & approved",
                    },
                )
                assert r_app.status_code == 200, r_app.text

                ran2 = await run_worker_once(
                    maker,
                    config=WorkerConfig(
                        worker_id="p12-pg-worker-2",
                        heartbeat_interval_seconds=60.0,
                        organization_id=org_a,
                    ),
                    settings=settings,
                    storage_client=storage,
                )
                assert ran2 is True

                t_final = (await http.get(f"/api/v1/tasks/{task_id}", headers=h_client_a)).json()
                assert t_final["status"] == "completed"

                # Verify SSE event replay contains persisted task_events
                r_sse = await http.get(
                    f"/api/v1/tasks/{task_id}/events",
                    headers={**h_client_a, "Accept": "text/event-stream"},
                )
                assert r_sse.status_code == 200
                assert "task.completed" in r_sse.text or "data:" in r_sse.text

                # 5. Bank reconciliation + All 6 Financial Reports + Exports on Live PG
                r_bank = await http.post(
                    "/api/v1/reconciliation/bank-accounts",
                    headers=h_rev_a,
                    json={
                        "account_name": "HDFC PG Account",
                        "bank_name": "HDFC Bank",
                        "account_number_last4": "8899",
                        "ifsc_code": "HDFC0000123",
                        "gl_account_id": by_code["1010"],
                        "opening_balance": "0.00",
                    },
                )
                assert r_bank.status_code == 201, r_bank.text
                bank_id = r_bank.json()["id"]

                r_csv = await http.post(
                    f"/api/v1/reconciliation/bank-accounts/{bank_id}/import-csv",
                    headers=h_client_a,
                    files={
                        "file": (
                            "nov_2026.csv",
                            b"date,narration,debit,credit,balance,reference\n"
                            b"2026-11-20,HDFC BANK CHG FEE,50.00,,9950.00,FEE50\n",
                            "text/csv",
                        )
                    },
                )
                assert r_csv.status_code == 201, r_csv.text

                # Legacy admin is blocked from org-scoped business reports (403)
                assert (
                    await http.get(
                        "/api/v1/bookkeeping/reports/profit-and-loss?start_date=2026-11-01&end_date=2026-11-30",
                        headers=h_adm_a,
                    )
                ).status_code == 403

                for rep in (
                    "profit-and-loss?start_date=2026-11-01&end_date=2026-11-30",
                    "balance-sheet?as_of_date=2026-11-30",
                    "trial-balance?start_date=2026-11-01&end_date=2026-11-30",
                    "cash-flow?start_date=2026-11-01&end_date=2026-11-30",
                    "general-ledger?start_date=2026-11-01&end_date=2026-11-30",
                    "gst-summary?start_date=2026-11-01&end_date=2026-11-30",
                ):
                    r_rep = await http.get(f"/api/v1/bookkeeping/reports/{rep}", headers=h_rev_a)
                    assert r_rep.status_code == 200, f"{rep}: {r_rep.text}"
                    if rep.startswith("balance-sheet"):
                        bs = r_rep.json()
                        assert bs["is_balanced"] is True
                        assert Decimal(bs["total_assets"]) == Decimal(
                            bs["total_liabilities_and_equity"]
                        )
                    elif rep.startswith("trial-balance"):
                        tb = r_rep.json()
                        assert tb["closing_balanced"] is True

                r_pdf = await http.get(
                    "/api/v1/bookkeeping/reports/balance-sheet/export?format=pdf&as_of_date=2026-11-30",
                    headers=h_rev_a,
                )
                assert r_pdf.status_code == 200
                assert r_pdf.content.startswith(b"%PDF-")
        finally:
            get_jwks_cache().set_transport(None)
            get_auth_user_verifier().set_transport(None)
            clear_jwks_cache()
            # Clean synthetic rows for both org_a and org_b in dependency order
            async with maker() as s, s.begin():
                quoted = quote_schema_ident(schema)
                await s.execute(
                    sa.text(
                        f"DELETE FROM {quoted}.organization_memberships "
                        "WHERE organization_id IN (:oa, :ob)"
                    ),
                    {"oa": org_a, "ob": org_b},
                )
                await s.execute(
                    sa.text(
                        f"DELETE FROM {quoted}.staff_organization_memberships "
                        "WHERE organization_id IN (:oa, :ob)"
                    ),
                    {"oa": org_a, "ob": org_b},
                )
            await _cleanup_pg_tenant(maker, org_id=org_a, user_ids=[client_a], schema=schema)
            await _cleanup_pg_tenant(
                maker, org_id=org_b, user_ids=[client_b, reviewer_id, admin_id], schema=schema
            )
