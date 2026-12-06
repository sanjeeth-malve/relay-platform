"""Phase 9.2 Live PostgreSQL Cross-Tenant IDOR Matrix & Reviewer Permission Tests.

Runs ONLY when RELAY_TEST_POSTGRES_URL is explicitly set to the isolated local
`relay_test` database and RELAY_TEST_POSTGRES_SCHEMA=relay_test_integration.
Exercises all routes under AUTH_MODE=prod with mocked ES256 JWKS / Auth transports.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.api.routes.documents import get_storage_client as get_documents_storage_client
from backend.auth.dependencies import (
    clear_jwks_cache,
    get_auth_user_verifier,
    get_jwks_cache,
)
from backend.core.config import Settings, get_settings, validate_db_schema
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.memberships import (
    create_organization_membership,
    revoke_organization_membership,
)
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import (
    BusinessRole,
    MembershipStatus,
    ReviewerPermission,
)

SUPABASE_URL = "https://relay-phase9-pg-test.supabase.co"
KID = "phase9-pg-k1"


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Set RELAY_TEST_POSTGRES_URL to an isolated local PostgreSQL instance to run "
            "Phase 9.2 live PostgreSQL security tests."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration")
    )
    if schema not in {"relay_test_integration", "relay_test_feature_val"}:
        pytest.fail(
            f"Refusing to run Phase 9.2 PG security tests outside isolated test schemas "
            f"(got {schema!r})."
        )
    return raw_url, schema


async def _verify_pg_identity(engine: AsyncEngine, expected_schema: str) -> None:
    async with engine.connect() as conn:
        row = (
            (
                await conn.execute(
                    sa.text("SELECT current_database() AS db, current_schema() AS sch")
                )
            )
            .mappings()
            .one()
        )
        if row["db"] != "relay_test" or row["sch"] != expected_schema:
            raise AssertionError(
                f"Unsafe PostgreSQL target detected: db={row['db']!r}, sch={row['sch']!r}"
            )


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _generate_ec_keypair() -> tuple[ec.EllipticPrivateKey, dict[str, object]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key()
    jwk_dict = jwt.algorithms.ECAlgorithm.to_jwk(pub, as_dict=True)
    jwk_dict["kid"] = KID
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "ES256"
    return priv, jwk_dict


def _sign_es256(priv: ec.EllipticPrivateKey, *, sub: UUID, email: str) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload: dict[str, object] = {
        "sub": str(sub),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "iat": now - 10,
        "exp": now + 3600,
        "email": email,
        "role": "authenticated",
        "user_metadata": {"full_name": "Phase9 PG User"},
        "app_metadata": {"provider": "email"},
    }
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": KID})


def _build_prod_async_client(
    factory: async_sessionmaker[AsyncSession],
    *,
    jwk: dict[str, object],
) -> httpx.AsyncClient:
    clear_jwks_cache()
    get_jwks_cache().set_transport(
        httpx.MockTransport(
            lambda req: (
                httpx.Response(200, json={"keys": [jwk]})
                if req.url.path.endswith("/.well-known/jwks.json")
                else httpx.Response(404)
            )
        )
    )

    def _auth_user_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/v1/user"):
            token = req.headers.get("authorization", "").split(" ", 1)[-1]
            claims = jwt.decode(token, options={"verify_signature": False})
            return httpx.Response(
                200,
                json={
                    "id": str(claims["sub"]),
                    "email": claims.get("email"),
                    "email_confirmed_at": "2026-12-06T00:00:00Z",
                },
            )
        return httpx.Response(404)

    get_auth_user_verifier().set_transport(httpx.MockTransport(_auth_user_handler))
    cfg = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        EMAIL_PROVIDER="disabled",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_PUBLISHABLE_KEY="test-anon-key",
        SUPABASE_SECRET_KEY="test-secret-key",
        _env_file=None,
    )
    app = create_app(settings=cfg)
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    class _FakeStorageClient:
        async def create_signed_url(self, storage_path: str, *, expires_in: int = 300) -> str:
            _ = expires_in
            return f"https://storage.local/{storage_path}"

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_documents_storage_client] = lambda: _FakeStorageClient()
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


async def _seed_org_resources(
    session: AsyncSession,
    *,
    org_id: UUID,
    owner_id: UUID,
    suffix: str,
) -> dict[str, UUID]:
    """Seed all 8 resource families for one synthetic organization."""
    period_id = uuid4()
    invoice_id = uuid4()
    journal_id = uuid4()
    tax_period_id = uuid4()
    tax_draft_id = uuid4()
    email_id = uuid4()
    task_id = uuid4()
    document_id = uuid4()
    review_id = uuid4()
    acct_id = uuid4()
    offset_acct_id = uuid4()

    await session.execute(
        sa.text(
            "INSERT INTO financial_periods "
            "(id, organization_id, period_code, name, start_date, end_date, status, "
            "created_at, updated_at) "
            "VALUES (:id, :org, '2026-11', 'Nov 2026', :sd, :ed, 'open', NOW(), NOW())"
        ),
        {"id": period_id, "org": org_id, "sd": date(2026, 11, 1), "ed": date(2026, 11, 30)},
    )
    await session.execute(
        sa.text(
            "INSERT INTO accounts "
            "(id, organization_id, code, name, account_type, normal_balance, is_system, "
            "is_active, created_at, updated_at) "
            "VALUES (:id, :org, :code, 'Sales', 'income', 'credit', false, true, NOW(), NOW()), "
            "(:oid, :org, :ocode, 'AR', 'asset', 'debit', false, true, NOW(), NOW())"
        ),
        {
            "id": acct_id,
            "oid": offset_acct_id,
            "org": org_id,
            "code": f"4{suffix}",
            "ocode": f"1{suffix}",
        },
    )
    await session.execute(
        sa.text(
            "INSERT INTO documents "
            "(id, organization_id, kind, storage_path) "
            "VALUES (:id, :org, 'invoice', :path)"
        ),
        {"id": document_id, "org": org_id, "path": f"orgs/{org_id}/{document_id}.pdf"},
    )
    await session.execute(
        sa.text(
            "INSERT INTO accounting_invoices "
            "(id, organization_id, direction, party_name, invoice_number, "
            "normalized_invoice_number, invoice_date, period, taxable_total, grand_total, "
            "workflow_status, validation_status, created_at, updated_at) "
            "VALUES (:id, :org, 'sales', 'Acme Co', :num, :nnum, :dt, '2026-11', 1000.00, "
            "1180.00, 'needs_review', 'valid', NOW(), NOW())"
        ),
        {
            "id": invoice_id,
            "org": org_id,
            "num": f"INV-{suffix}",
            "nnum": f"inv-{suffix}",
            "dt": date(2026, 11, 10),
        },
    )
    await session.execute(
        sa.text(
            "INSERT INTO journal_entries "
            "(id, organization_id, entry_number, entry_date, period, period_id, source_type, "
            "source_id, memo, status, idempotency_key, created_at, updated_at) "
            "VALUES (:id, :org, :num, :dt, '2026-11', :pid, 'manual_adjustment', :src, "
            "'Test journal', 'draft', :idem, NOW(), NOW())"
        ),
        {
            "id": journal_id,
            "org": org_id,
            "num": f"JE-{suffix}",
            "dt": date(2026, 11, 10),
            "pid": period_id,
            "src": uuid4(),
            "idem": f"je-{journal_id}",
        },
    )
    await session.execute(
        sa.text(
            "INSERT INTO tax_periods (id, organization_id, period, status, created_at, updated_at) "
            "VALUES (:id, :org, '2026-11', 'draft', NOW(), NOW())"
        ),
        {"id": tax_period_id, "org": org_id},
    )
    await session.execute(
        sa.text(
            "INSERT INTO tax_return_drafts "
            "(id, organization_id, tax_period_id, period, return_type, status, current_version, "
            "payload_hash, rule_version, created_at, updated_at) "
            "VALUES (:id, :org, :tpid, '2026-11', 'gstr_1', 'draft', 1, :phash, 'v1', NOW(), NOW())"
        ),
        {"id": tax_draft_id, "org": org_id, "tpid": tax_period_id, "phash": "a" * 64},
    )
    await session.execute(
        sa.text(
            "INSERT INTO email_outbox "
            "(id, organization_id, email_type, recipient_email, template_id, template_version, "
            "status, provider_idempotency_key, idempotency_key, request_fingerprint, "
            "created_at, updated_at) "
            "VALUES (:id, :org, 'reviewer_invitation', 'dest@p9.test', "
            "'reviewer_invitation', 'v1', 'pending', :pik, :ik, :fp, NOW(), NOW())"
        ),
        {
            "id": email_id,
            "org": org_id,
            "pik": f"pik-{email_id}",
            "ik": f"ik-{email_id}",
            "fp": f"fp-{email_id}",
        },
    )
    await session.execute(
        sa.text(
            "INSERT INTO tasks "
            "(id, organization_id, type, status, idempotency_key, request_fingerprint, "
            "created_at, updated_at) "
            "VALUES (:id, :org, 'monthly_close', 'queued', :ik, :fp, NOW(), NOW())"
        ),
        {
            "id": task_id,
            "org": org_id,
            "ik": f"tk-{task_id}",
            "fp": "b" * 64,
        },
    )
    await session.execute(
        sa.text(
            "INSERT INTO review_items "
            "(id, organization_id, task_id, kind, action_type, entity_type, entity_id, status, "
            "summary, suggested_action, proposed_payload_hash, created_at, updated_at) "
            "VALUES (:id, :org, :tid, 'bookkeeping', 'post_invoice', 'accounting_invoice', :eid, "
            "'pending', 'Review invoice', 'Approve invoice', :rhash, NOW(), NOW())"
        ),
        {"id": review_id, "org": org_id, "tid": task_id, "eid": invoice_id, "rhash": "c" * 64},
    )

    return {
        "period_id": period_id,
        "invoice_id": invoice_id,
        "journal_id": journal_id,
        "tax_period_id": tax_period_id,
        "tax_draft_id": tax_draft_id,
        "email_id": email_id,
        "task_id": task_id,
        "document_id": document_id,
        "review_id": review_id,
        "acct_id": acct_id,
    }


async def _cleanup_orgs(
    factory: async_sessionmaker[AsyncSession], org_ids: list[UUID], user_ids: list[UUID]
) -> None:
    async with factory() as session, session.begin():
        for oid in org_ids:
            for tbl in (
                "bookkeeping_audit_events",
                "audit_events",
                "review_proposal_versions",
                "review_information_requests",
                "review_items",
                "task_events",
                "task_documents",
                "tasks",
                "email_outbox",
                "tax_return_versions",
                "tax_return_drafts",
                "tax_periods",
                "journal_entries",
                "accounting_invoices",
                "documents",
                "financial_periods",
                "accounts",
                "organization_memberships",
            ):
                await session.execute(
                    sa.text(f"DELETE FROM {tbl} WHERE organization_id = :org"),
                    {"org": oid},
                )
        await session.execute(
            sa.text("DELETE FROM user_profiles WHERE id = ANY(:uids)"),
            {"uids": user_ids},
        )
        await session.execute(
            sa.text("DELETE FROM clients WHERE id = ANY(:oids)"),
            {"oids": org_ids},
        )


@pytest.mark.asyncio
async def test_postgres_phase9_cross_tenant_idor_matrix() -> None:
    url, schema = _resolve_live_pg()
    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        _env_file=None,
    )
    engine = create_db_engine(settings, poolclass=sa.pool.NullPool, pool_pre_ping=False)
    await _verify_pg_identity(engine, schema)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    priv, jwk = _generate_ec_keypair()
    org_a, org_b = uuid4(), uuid4()
    client_a, client_b = uuid4(), uuid4()
    rev_a_only, rev_ab, rev_suspended = uuid4(), uuid4(), uuid4()
    suffix_a = f"{uuid4().int % 10000:04d}"
    suffix_b = f"{uuid4().int % 10000:04d}"

    try:
        async with factory() as session, session.begin():
            for oid, name, gstin in (
                (org_a, f"P9 Org A {suffix_a}", _gstin(f"27AABCA{suffix_a}H1Z")),
                (org_b, f"P9 Org B {suffix_b}", _gstin(f"29AABCB{suffix_b}H1Z")),
            ):
                await session.execute(
                    sa.text(
                        "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                        "filing_frequency, is_active, created_at, updated_at) "
                        "VALUES (:id, :name, :gstin, '27', 'pvt_ltd', 'monthly', true, "
                        "NOW(), NOW())"
                    ),
                    {"id": oid, "name": name, "gstin": gstin},
                )
            for uid, role, org_col, email in (
                (client_a, "client", org_a, f"ca-{suffix_a}@p9.test"),
                (client_b, "client", org_b, f"cb-{suffix_b}@p9.test"),
                (rev_a_only, "reviewer", None, f"ra-{suffix_a}@p9.test"),
                (rev_ab, "reviewer", None, f"rab-{suffix_a}@p9.test"),
                (rev_suspended, "reviewer", None, f"rs-{suffix_a}@p9.test"),
            ):
                await session.execute(
                    sa.text(
                        "INSERT INTO user_profiles (id, organization_id, role, display_name, "
                        "email, is_active, created_at, updated_at) "
                        "VALUES (:id, :org, :role, 'P9 User', :email, true, NOW(), NOW())"
                    ),
                    {"id": uid, "org": org_col, "role": role, "email": email},
                )

            await create_organization_membership(
                session,
                organization_id=org_a,
                user_id=client_a,
                role=BusinessRole.client,
                is_owner=True,
            )
            await create_organization_membership(
                session,
                organization_id=org_b,
                user_id=client_b,
                role=BusinessRole.client,
                is_owner=True,
            )
            await create_organization_membership(
                session, organization_id=org_a, user_id=rev_a_only, role=BusinessRole.reviewer
            )
            await create_organization_membership(
                session, organization_id=org_a, user_id=rev_ab, role=BusinessRole.reviewer
            )
            await create_organization_membership(
                session, organization_id=org_b, user_id=rev_ab, role=BusinessRole.reviewer
            )
            await create_organization_membership(
                session,
                organization_id=org_b,
                user_id=rev_suspended,
                role=BusinessRole.reviewer,
                status=MembershipStatus.suspended,
            )

            res_a = await _seed_org_resources(
                session, org_id=org_a, owner_id=client_a, suffix=suffix_a
            )
            res_b = await _seed_org_resources(
                session, org_id=org_b, owner_id=client_b, suffix=suffix_b
            )

        tok_ca = _sign_es256(priv, sub=client_a, email=f"ca-{suffix_a}@p9.test")
        tok_ra = _sign_es256(priv, sub=rev_a_only, email=f"ra-{suffix_a}@p9.test")
        tok_rab = _sign_es256(priv, sub=rev_ab, email=f"rab-{suffix_a}@p9.test")
        tok_rs = _sign_es256(priv, sub=rev_suspended, email=f"rs-{suffix_a}@p9.test")

        async with _build_prod_async_client(factory, jwk=jwk) as api:
            # --- Case 1 & 9: Client A attempts to access Client B's resources ---
            b_endpoints_for_client_a = [
                ("GET", f"/api/v1/bookkeeping/invoices/{res_b['invoice_id']}"),
                ("GET", f"/api/v1/bookkeeping/journals/{res_b['journal_id']}"),
                ("GET", f"/api/v1/tax/gst/returns/{res_b['tax_draft_id']}"),
                ("GET", f"/api/v1/email/deliveries/{res_b['email_id']}"),
                ("POST", f"/api/v1/email/deliveries/{res_b['email_id']}/cancel"),
                ("GET", f"/api/v1/tasks/{res_b['task_id']}"),
                ("POST", f"/api/v1/tasks/{res_b['task_id']}/cancel"),
                ("GET", f"/api/v1/documents/{res_b['document_id']}"),
                ("GET", f"/api/v1/reviews/{res_b['review_id']}/evidence"),
                ("GET", f"/api/v1/reviews/{res_b['review_id']}/detail"),
                ("POST", f"/api/v1/bookkeeping/periods/{res_b['period_id']}/close"),
            ]
            for method, path in b_endpoints_for_client_a:
                resp = await api.request(
                    method,
                    path,
                    headers={"Authorization": f"Bearer {tok_ca}", "X-Organization-Id": str(org_a)},
                    json={"reason": "idor"} if method == "POST" else None,
                )
                assert resp.status_code in (403, 404), (
                    f"Client A leaked {method} {path}: {resp.status_code}"
                )

            # --- Case 2: Reviewer A-only attempts to access Org B's resources (read & mutation) ---
            for method, path in (
                ("GET", f"/api/v1/bookkeeping/invoices/{res_b['invoice_id']}"),
                ("PATCH", f"/api/v1/bookkeeping/invoices/{res_b['invoice_id']}/correct"),
                ("GET", f"/api/v1/bookkeeping/journals/{res_b['journal_id']}"),
                ("POST", f"/api/v1/bookkeeping/journals/{res_b['journal_id']}/post"),
                ("GET", f"/api/v1/tax/gst/returns/{res_b['tax_draft_id']}"),
                ("POST", f"/api/v1/tax/gst/returns/{res_b['tax_draft_id']}/validate"),
                ("GET", f"/api/v1/email/deliveries/{res_b['email_id']}"),
                ("GET", f"/api/v1/tasks/{res_b['task_id']}"),
                ("GET", f"/api/v1/documents/{res_b['document_id']}"),
                ("GET", f"/api/v1/reviews/{res_b['review_id']}/evidence"),
                ("POST", f"/api/v1/reviews/{res_b['review_id']}/claim"),
                ("POST", f"/api/v1/bookkeeping/periods/{res_b['period_id']}/close"),
            ):
                body = {"reason": "Phase 9 IDOR test"} if path.endswith("/correct") else None
                # With Org A header -> 403/404
                r_org_a = await api.request(
                    method,
                    path,
                    headers={"Authorization": f"Bearer {tok_ra}", "X-Organization-Id": str(org_a)},
                    json=body,
                )
                assert r_org_a.status_code in (403, 404), (
                    f"Rev A leaked {method} {path}: {r_org_a.status_code}"
                )
                # Spoofing Org B header -> 403
                r_org_b = await api.request(
                    method,
                    path,
                    headers={"Authorization": f"Bearer {tok_ra}", "X-Organization-Id": str(org_b)},
                    json=body,
                )
                assert r_org_b.status_code == 403, (
                    f"Rev A spoofed Org B {method} {path}: {r_org_b.status_code}"
                )

            # --- Case 3: Reviewer A+B accesses Org A and Org B with matching headers ---
            for org_id, res in ((org_a, res_a), (org_b, res_b)):
                h = {"Authorization": f"Bearer {tok_rab}", "X-Organization-Id": str(org_id)}
                assert (
                    await api.get(f"/api/v1/bookkeeping/invoices/{res['invoice_id']}", headers=h)
                ).status_code == 200
                assert (
                    await api.get(f"/api/v1/bookkeeping/journals/{res['journal_id']}", headers=h)
                ).status_code == 200
                assert (
                    await api.get(f"/api/v1/tax/gst/returns/{res['tax_draft_id']}", headers=h)
                ).status_code == 200
                assert (
                    await api.get(f"/api/v1/email/deliveries/{res['email_id']}", headers=h)
                ).status_code == 200
                assert (
                    await api.get(f"/api/v1/tasks/{res['task_id']}", headers=h)
                ).status_code == 200
                assert (
                    await api.get(f"/api/v1/documents/{res['document_id']}", headers=h)
                ).status_code == 200
                assert (
                    await api.get(f"/api/v1/reviews/{res['review_id']}/detail", headers=h)
                ).status_code == 200
                assert (await api.get("/api/v1/bookkeeping/periods", headers=h)).status_code == 200

            # Cross-org mismatch: Org A header + Org B resource ID -> 404/403
            h_a = {"Authorization": f"Bearer {tok_rab}", "X-Organization-Id": str(org_a)}
            assert (
                await api.get(f"/api/v1/bookkeeping/invoices/{res_b['invoice_id']}", headers=h_a)
            ).status_code in (403, 404)
            assert (
                await api.get(f"/api/v1/tax/gst/returns/{res_b['tax_draft_id']}", headers=h_a)
            ).status_code in (403, 404)
            assert (
                await api.get(f"/api/v1/reviews/{res_b['review_id']}/evidence", headers=h_a)
            ).status_code in (403, 404)

            # --- Case 4: Reviewer loses membership and attempts access again -> 403 ---
            async with factory() as session, session.begin():
                await revoke_organization_membership(
                    session, organization_id=org_a, target_user_id=rev_a_only
                )
            assert (
                await api.get(
                    f"/api/v1/bookkeeping/invoices/{res_a['invoice_id']}",
                    headers={"Authorization": f"Bearer {tok_ra}", "X-Organization-Id": str(org_a)},
                )
            ).status_code == 403

            # --- Case 5: Suspended Reviewer attempts access -> 403 ---
            assert (
                await api.get(
                    f"/api/v1/bookkeeping/invoices/{res_b['invoice_id']}",
                    headers={"Authorization": f"Bearer {tok_rs}", "X-Organization-Id": str(org_b)},
                )
            ).status_code == 403

            # --- Case 6: Missing X-Organization-Id header for multi-org reviewer ---
            assert (
                await api.get(
                    f"/api/v1/bookkeeping/invoices/{res_a['invoice_id']}",
                    headers={"Authorization": f"Bearer {tok_rab}"},
                )
            ).status_code in (400, 403)

            # --- Case 7: Mismatched X-Organization-Id header and query parameter ---
            assert (
                await api.get(
                    f"/api/v1/bookkeeping/periods?organization_id={org_b}",
                    headers={"Authorization": f"Bearer {tok_rab}", "X-Organization-Id": str(org_a)},
                )
            ).status_code in (400, 403)

            # --- Case 8: Forged resource IDs -> 404 ---
            for path in (
                f"/api/v1/bookkeeping/invoices/{uuid4()}",
                f"/api/v1/bookkeeping/journals/{uuid4()}",
                f"/api/v1/tax/gst/returns/{uuid4()}",
                f"/api/v1/email/deliveries/{uuid4()}",
                f"/api/v1/tasks/{uuid4()}",
                f"/api/v1/documents/{uuid4()}",
                f"/api/v1/reviews/{uuid4()}/detail",
            ):
                assert (await api.get(path, headers=h_a)).status_code == 404
    finally:
        await _cleanup_orgs(
            factory,
            [org_a, org_b],
            [client_a, client_b, rev_a_only, rev_ab, rev_suspended],
        )
        await dispose_db_engine(engine)


@pytest.mark.asyncio
async def test_postgres_phase9_reviewer_permissions_prod_mode() -> None:
    url, schema = _resolve_live_pg()
    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        _env_file=None,
    )
    engine = create_db_engine(settings, poolclass=sa.pool.NullPool, pool_pre_ping=False)
    await _verify_pg_identity(engine, schema)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    priv, jwk = _generate_ec_keypair()
    org_id = uuid4()
    owner_id = uuid4()
    rev_default = uuid4()
    rev_correct_only = uuid4()
    rev_reval_only = uuid4()
    rev_approve_only = uuid4()
    rev_post_only = uuid4()
    suffix = f"{uuid4().int % 10000:04d}"

    try:
        async with factory() as session, session.begin():
            await session.execute(
                sa.text(
                    "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                    "filing_frequency, is_active, created_at, updated_at) "
                    "VALUES (:id, :name, :gstin, '27', 'pvt_ltd', 'monthly', true, "
                    "NOW(), NOW())"
                ),
                {
                    "id": org_id,
                    "name": f"P9 Perm Org {suffix}",
                    "gstin": _gstin(f"27AABCP{suffix}H1Z"),
                },
            )
            users = (
                (owner_id, "client", org_id, f"own-{suffix}@p9.test"),
                (rev_default, "reviewer", None, f"rdef-{suffix}@p9.test"),
                (rev_correct_only, "reviewer", None, f"rcor-{suffix}@p9.test"),
                (rev_reval_only, "reviewer", None, f"rrev-{suffix}@p9.test"),
                (rev_approve_only, "reviewer", None, f"rapp-{suffix}@p9.test"),
                (rev_post_only, "reviewer", None, f"rpst-{suffix}@p9.test"),
            )
            for uid, role, org_col, email in users:
                await session.execute(
                    sa.text(
                        "INSERT INTO user_profiles (id, organization_id, role, display_name, "
                        "email, is_active, created_at, updated_at) "
                        "VALUES (:id, :org, :role, 'Perm User', :email, true, NOW(), NOW())"
                    ),
                    {"id": uid, "org": org_col, "role": role, "email": email},
                )

            await create_organization_membership(
                session,
                organization_id=org_id,
                user_id=owner_id,
                role=BusinessRole.client,
                is_owner=True,
            )
            await create_organization_membership(
                session,
                organization_id=org_id,
                user_id=rev_default,
                role=BusinessRole.reviewer,
                permissions=None,
            )
            await create_organization_membership(
                session,
                organization_id=org_id,
                user_id=rev_correct_only,
                role=BusinessRole.reviewer,
                permissions=[ReviewerPermission.review_correct],
            )
            await create_organization_membership(
                session,
                organization_id=org_id,
                user_id=rev_reval_only,
                role=BusinessRole.reviewer,
                permissions=[ReviewerPermission.review_revalidate],
            )
            await create_organization_membership(
                session,
                organization_id=org_id,
                user_id=rev_approve_only,
                role=BusinessRole.reviewer,
                permissions=[ReviewerPermission.review_approve],
            )
            await create_organization_membership(
                session,
                organization_id=org_id,
                user_id=rev_post_only,
                role=BusinessRole.reviewer,
                permissions=[ReviewerPermission.accounting_post],
            )
            res = await _seed_org_resources(
                session, org_id=org_id, owner_id=owner_id, suffix=suffix
            )
            inv_app_id = uuid4()
            await session.execute(
                sa.text(
                    "INSERT INTO accounting_invoices "
                    "(id, organization_id, direction, party_name, invoice_number, "
                    "normalized_invoice_number, invoice_date, period, taxable_total, "
                    "grand_total, workflow_status, validation_status, created_at, updated_at) "
                    "VALUES (:id, :org, 'sales', 'Valid Co', :num, :nnum, :dt, '2026-11', "
                    "1000.00, 1000.00, 'needs_review', 'valid', NOW(), NOW())"
                ),
                {
                    "id": inv_app_id,
                    "org": org_id,
                    "num": f"INV-APP-{suffix}",
                    "nnum": f"inv-app-{suffix}",
                    "dt": date(2026, 11, 10),
                },
            )

        def _headers(sub: UUID, email: str) -> dict[str, str]:
            tok = _sign_es256(priv, sub=sub, email=email)
            return {"Authorization": f"Bearer {tok}", "X-Organization-Id": str(org_id)}

        h_def = _headers(rev_default, f"rdef-{suffix}@p9.test")
        h_cor = _headers(rev_correct_only, f"rcor-{suffix}@p9.test")
        h_rev = _headers(rev_reval_only, f"rrev-{suffix}@p9.test")
        h_app = _headers(rev_approve_only, f"rapp-{suffix}@p9.test")
        h_pst = _headers(rev_post_only, f"rpst-{suffix}@p9.test")
        inv_id = res["invoice_id"]

        async with _build_prod_async_client(factory, jwk=jwk) as api:
            # 1. Default permissions: lacks accounting.post -> rejected on post,
            #    monthly-close auto_post, approve-adjustment
            assert (
                await api.post(f"/api/v1/bookkeeping/invoices/{inv_id}/post", headers=h_def)
            ).status_code == 403
            assert (
                await api.post(
                    "/api/v1/bookkeeping/periods/2026-11/monthly-close",
                    headers=h_def,
                    json={"auto_post_eligible": True},
                )
            ).status_code == 403
            assert (
                await api.post(
                    f"/api/v1/reconciliation/transactions/{uuid4()}/approve-adjustment",
                    headers=h_def,
                    json={},
                )
            ).status_code == 403

            # 2. Correct-only reviewer: can correct (does NOT approve);
            #    denied revalidate/approve/post
            r_cor = await api.patch(
                f"/api/v1/bookkeeping/invoices/{inv_id}/correct",
                headers=h_cor,
                json={"party_name": "Corrected Party", "reason": "Phase 9 permission test"},
            )
            assert r_cor.status_code == 200
            assert r_cor.json()["workflow_status"] != "approved"
            assert (
                await api.post(f"/api/v1/bookkeeping/invoices/{inv_id}/revalidate", headers=h_cor)
            ).status_code == 403
            assert (
                await api.post(f"/api/v1/bookkeeping/invoices/{inv_id}/approve", headers=h_cor)
            ).status_code == 403
            assert (
                await api.post(f"/api/v1/bookkeeping/invoices/{inv_id}/post", headers=h_cor)
            ).status_code == 403

            # 3. Revalidate-only reviewer: can revalidate (does NOT approve);
            #    denied correct/approve/post
            r_rev = await api.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/revalidate",
                headers=h_rev,
            )
            assert r_rev.status_code == 200
            assert r_rev.json()["workflow_status"] != "approved"
            assert (
                await api.patch(
                    f"/api/v1/bookkeeping/invoices/{inv_id}/correct",
                    headers=h_rev,
                    json={"party_name": "Nope", "reason": "Phase 9 denied test"},
                )
            ).status_code == 403
            assert (
                await api.post(f"/api/v1/bookkeeping/invoices/{inv_id}/approve", headers=h_rev)
            ).status_code == 403

            # 4. Approve-only reviewer: can approve (does NOT post);
            #    denied post / monthly-close auto_post / approve-adjustment
            r_app = await api.post(
                f"/api/v1/bookkeeping/invoices/{inv_app_id}/approve",
                headers=h_app,
            )
            assert r_app.status_code == 200
            assert r_app.json()["workflow_status"] == "approved"
            assert (
                await api.post(f"/api/v1/bookkeeping/invoices/{inv_app_id}/post", headers=h_app)
            ).status_code == 403
            assert (
                await api.post(
                    "/api/v1/bookkeeping/periods/2026-11/monthly-close",
                    headers=h_app,
                    json={"auto_post_eligible": True},
                )
            ).status_code == 403
            assert (
                await api.post(
                    f"/api/v1/reconciliation/transactions/{uuid4()}/approve-adjustment",
                    headers=h_app,
                    json={},
                )
            ).status_code == 403

            # 5. Post-only reviewer: denied correct/revalidate/approve and approve-adjustment
            #    (needs review.approve + accounting.post); passes accounting.post gate on post
            assert (
                await api.post(f"/api/v1/bookkeeping/invoices/{inv_app_id}/approve", headers=h_pst)
            ).status_code == 403
            assert (
                await api.post(
                    f"/api/v1/reconciliation/transactions/{uuid4()}/approve-adjustment",
                    headers=h_pst,
                    json={},
                )
            ).status_code == 403
            r_pst = await api.post(f"/api/v1/bookkeeping/invoices/{inv_app_id}/post", headers=h_pst)
            assert r_pst.status_code != 403
    finally:
        await _cleanup_orgs(
            factory,
            [org_id],
            [
                owner_id,
                rev_default,
                rev_correct_only,
                rev_reval_only,
                rev_approve_only,
                rev_post_only,
            ],
        )
        await dispose_db_engine(engine)
