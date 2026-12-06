"""Phase 9.3 Cross-Phase Integration Tests (AUTH_MODE=prod, Live Isolated PostgreSQL).

Covers end-to-end cross-phase workflows:
1. Onboarding -> Invitation -> Encrypted Email Outbox -> MockEmailProvider Delivery
   -> Acceptance -> Dual-Role Identity & Replay Prevention.
2. Document Ingestion -> Invalid GSTIN Preservation -> Reviewer Correction
   -> Revalidation -> Approval -> Posting -> Journal Verification
   -> Duplicate/Replay Posting Guard -> Financial Period Close & Reopen.
"""

from __future__ import annotations

import base64
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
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
from backend.db.memberships import create_organization_membership
from backend.db.session import get_db_session
from backend.integrations.email_provider import EmailDeliveryOutcome, MockEmailProvider
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole, ReviewerPermission
from backend.services.email.delivery import process_email_outbox_batch

SUPABASE_URL = "https://relay-phase9-e2e.supabase.co"
KID = "phase9-e2e-k1"
_TEST_AES_KEY_B64 = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Set RELAY_TEST_POSTGRES_URL to an isolated local PostgreSQL instance to run "
            "Phase 9.3 cross-phase integration tests."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration")
    )
    if schema not in {"relay_test_integration", "relay_test_feature_val"}:
        pytest.fail(
            f"Refusing to run Phase 9.3 tests outside isolated test schemas (got {schema!r})."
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
            raise AssertionError(f"Unsafe PostgreSQL target: db={row['db']!r}, sch={row['sch']!r}")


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
        "user_metadata": {"full_name": "Phase9 E2E User"},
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
    settings: Settings,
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
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    class _FakeStorageClient:
        async def upload_object(self, storage_path: str, content: bytes, content_type: str) -> None:
            _ = (storage_path, content, content_type)

        async def delete_object(self, storage_path: str) -> None:
            _ = storage_path

        async def create_signed_url(self, storage_path: str, *, expires_in: int = 300) -> str:
            _ = expires_in
            return f"https://storage.local/{storage_path}"

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_documents_storage_client] = lambda: _FakeStorageClient()
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


async def _cleanup(
    factory: async_sessionmaker[AsyncSession],
    *,
    org_ids: list[UUID],
    user_ids: list[UUID],
) -> None:
    async with factory() as session, session.begin():
        for oid in org_ids:
            for tbl in (
                "bookkeeping_audit_events",
                "bookkeeping_review_items",
                "review_proposal_versions",
                "review_items",
                "audit_events",
                "ledger_entries",
                "accounting_invoices",
                "journal_entries",
                "accounting_parties",
                "document_extractions",
                "documents",
                "financial_periods",
                "accounts",
                "email_outbox",
                "organization_invitations",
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
async def test_postgres_phase9_onboarding_invitation_outbox_acceptance_replay() -> None:
    url, schema = _resolve_live_pg()
    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        EMAIL_PROVIDER="disabled",
        EMAIL_PAYLOAD_ENCRYPTION_KEY_ID="k1",
        EMAIL_PAYLOAD_ENCRYPTION_KEYS=f'{{"k1":"{_TEST_AES_KEY_B64}"}}',
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_PUBLISHABLE_KEY="test-anon",
        SUPABASE_SECRET_KEY="test-secret",
        _env_file=None,
    )
    engine = create_db_engine(settings, poolclass=sa.pool.NullPool, pool_pre_ping=False)
    await _verify_pg_identity(engine, schema)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    priv, jwk = _generate_ec_keypair()
    org_a, org_b = uuid4(), uuid4()
    owner_a, dual_user = uuid4(), uuid4()
    suffix = f"{uuid4().int % 10000:04d}"
    dual_email = f"dual-{suffix}@p9e2e.test"

    try:
        async with factory() as session, session.begin():
            for oid, name, gstin in (
                (org_a, f"P9 E2E Org A {suffix}", _gstin(f"27AABCE{suffix}H1Z")),
                (org_b, f"P9 E2E Org B {suffix}", _gstin(f"29AABCF{suffix}H1Z")),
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
            for uid, org_col, email in (
                (owner_a, org_a, f"own-a-{suffix}@p9e2e.test"),
                (dual_user, org_b, dual_email),
            ):
                await session.execute(
                    sa.text(
                        "INSERT INTO user_profiles (id, organization_id, role, display_name, "
                        "email, is_active, created_at, updated_at) "
                        "VALUES (:id, :org, 'client', 'E2E User', :email, true, NOW(), NOW())"
                    ),
                    {"id": uid, "org": org_col, "email": email},
                )
            await create_organization_membership(
                session,
                organization_id=org_a,
                user_id=owner_a,
                role=BusinessRole.client,
                is_owner=True,
            )
            await create_organization_membership(
                session,
                organization_id=org_b,
                user_id=dual_user,
                role=BusinessRole.client,
                is_owner=True,
            )

        tok_owner_a = _sign_es256(priv, sub=owner_a, email=f"own-a-{suffix}@p9e2e.test")
        tok_dual = _sign_es256(priv, sub=dual_user, email=dual_email)

        async with _build_prod_async_client(factory, jwk=jwk, settings=settings) as api:
            # 1. Owner A creates Reviewer invitation for existing Client B owner (dual_user)
            inv_resp = await api.post(
                "/api/v1/invitations",
                headers={"Authorization": f"Bearer {tok_owner_a}"},
                json={"email": dual_email},
            )
            assert inv_resp.status_code in (200, 201), inv_resp.text
            inv_id = inv_resp.json()["id"]

            # 2. Deliver queued invitation email via MockEmailProvider
            mock_provider = MockEmailProvider(default_outcome=EmailDeliveryOutcome.sent)
            await process_email_outbox_batch(
                factory,
                worker_id="p9-e2e-worker",
                settings=settings,
                email_provider=mock_provider,
                batch_size=10,
            )
            sent_for_dual = [
                m for m in mock_provider.sent_messages if m.recipient_email == dual_email
            ]
            assert len(sent_for_dual) == 1
            sent_msg = sent_for_dual[0]
            assert sent_msg.recipient_email == dual_email
            # Extract raw token from invitation URL inside html/text body
            marker = "/invitations/accept?token="
            assert marker in sent_msg.text_body
            raw_token = sent_msg.text_body.split(marker, 1)[1].split()[0].strip()

            # 3. Dual user accepts invitation -> gains Reviewer membership in Org A
            acc_resp = await api.post(
                "/api/v1/invitations/accept",
                headers={"Authorization": f"Bearer {tok_dual}"},
                json={"token": raw_token},
            )
            assert acc_resp.status_code == 200, acc_resp.text

            # 4. Idempotent re-accept for same user (200) & replay rejection for another user
            idem_resp = await api.post(
                "/api/v1/invitations/accept",
                headers={"Authorization": f"Bearer {tok_dual}"},
                json={"token": raw_token},
            )
            assert idem_resp.status_code == 200
            replay_resp = await api.post(
                "/api/v1/invitations/accept",
                headers={"Authorization": f"Bearer {tok_owner_a}"},
                json={"token": raw_token},
            )
            assert replay_resp.status_code in (400, 403, 404, 409, 410)

            # 5. Dual-role identity verified: Client in Org B, Reviewer in Org A
            me_b = await api.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {tok_dual}", "X-Organization-Id": str(org_b)},
            )
            assert me_b.status_code == 200
            assert me_b.json()["role"] == "client"

            me_a = await api.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {tok_dual}", "X-Organization-Id": str(org_a)},
            )
            assert me_a.status_code == 200
            assert me_a.json()["role"] == "reviewer"

            # 6. Audit history shows delivered outbox record for the invitation
            async with factory() as session:
                row = (
                    (
                        await session.execute(
                            sa.text(
                                "SELECT status, correlation_id FROM email_outbox "
                                "WHERE organization_id = :org AND correlation_id = :cid"
                            ),
                            {"org": org_a, "cid": UUID(inv_id)},
                        )
                    )
                    .mappings()
                    .one()
                )
                assert row["status"] == "sent"
    finally:
        await _cleanup(factory, org_ids=[org_a, org_b], user_ids=[owner_a, dual_user])
        await dispose_db_engine(engine)


@pytest.mark.asyncio
async def test_postgres_phase9_invoice_to_accounting_full_lifecycle_prod() -> None:
    url, schema = _resolve_live_pg()
    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_PUBLISHABLE_KEY="test-anon",
        SUPABASE_SECRET_KEY="test-secret",
        _env_file=None,
    )
    engine = create_db_engine(settings, poolclass=sa.pool.NullPool, pool_pre_ping=False)
    await _verify_pg_identity(engine, schema)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    priv, jwk = _generate_ec_keypair()
    org_id, client_id, reviewer_id = uuid4(), uuid4(), uuid4()
    suffix = f"{uuid4().int % 10000:04d}"

    try:
        async with factory() as session, session.begin():
            await session.execute(
                sa.text(
                    "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                    "filing_frequency, is_active, created_at, updated_at) "
                    "VALUES (:id, :name, :gstin, '27', 'pvt_ltd', 'monthly', true, NOW(), NOW())"
                ),
                {
                    "id": org_id,
                    "name": f"P9 Inv Org {suffix}",
                    "gstin": _gstin(f"27AABCG{suffix}H1Z"),
                },
            )
            for uid, role, org_col, email in (
                (client_id, "client", org_id, f"cli-{suffix}@p9inv.test"),
                (reviewer_id, "reviewer", None, f"rev-{suffix}@p9inv.test"),
            ):
                await session.execute(
                    sa.text(
                        "INSERT INTO user_profiles (id, organization_id, role, display_name, "
                        "email, is_active, created_at, updated_at) "
                        "VALUES (:id, :org, :role, 'Inv User', :email, true, NOW(), NOW())"
                    ),
                    {"id": uid, "org": org_col, "role": role, "email": email},
                )
            await create_organization_membership(
                session,
                organization_id=org_id,
                user_id=client_id,
                role=BusinessRole.client,
                is_owner=True,
            )
            await create_organization_membership(
                session,
                organization_id=org_id,
                user_id=reviewer_id,
                role=BusinessRole.reviewer,
                permissions=[
                    ReviewerPermission.review_correct,
                    ReviewerPermission.review_revalidate,
                    ReviewerPermission.review_approve,
                    ReviewerPermission.accounting_post,
                ],
            )

        tok_cli = _sign_es256(priv, sub=client_id, email=f"cli-{suffix}@p9inv.test")
        tok_rev = _sign_es256(priv, sub=reviewer_id, email=f"rev-{suffix}@p9inv.test")
        h_cli = {"Authorization": f"Bearer {tok_cli}"}
        h_rev = {"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(org_id)}

        async with _build_prod_async_client(factory, jwk=jwk, settings=settings) as api:
            # 1. Seed CoA and create open Financial Period
            assert (
                await api.post("/api/v1/bookkeeping/accounts/seed-default", headers=h_rev)
            ).status_code == 200
            p_resp = await api.post(
                "/api/v1/bookkeeping/periods",
                headers=h_rev,
                json={
                    "period_code": "2026-11",
                    "name": "November 2026",
                    "start_date": "2026-11-01",
                    "end_date": "2026-11-30",
                },
            )
            assert p_resp.status_code == 201
            period_id = p_resp.json()["id"]

            # 2. Client ingests document
            doc_resp = await api.post(
                "/api/v1/documents",
                headers=h_cli,
                data={"kind": "invoice"},
                files={"file": ("invoice.pdf", b"%PDF-1.4\n%test\n", "application/pdf")},
            )
            assert doc_resp.status_code == 201, doc_resp.text
            doc_id = doc_resp.json()["id"]

            # 3. Persist extraction with INVALID GSTIN and convert to invoice (preserved)
            ext_id = uuid4()
            import json as _json

            ext_payload = _json.dumps(
                {
                    "direction": "sales",
                    "document_kind": "invoice",
                    "supplier": {"name": f"P9 Inv Org {suffix}"},
                    "buyer": {
                        "name": "Invalid GSTIN Buyer",
                        "gstin": "27INVALID0000Z0",
                        "state_code": "27",
                    },
                    "invoice_number": f"INV-E2E-{suffix}",
                    "invoice_date": "2026-11-15",
                    "taxable_total": "1000.00",
                    "grand_total": "1000.00",
                    "currency": "INR",
                    "lines": [],
                }
            )
            async with factory() as session, session.begin():
                await session.execute(
                    sa.text(
                        "INSERT INTO document_extractions "
                        "(id, organization_id, document_id, idempotency_key, content_sha256, "
                        "extractor_version, llm_mode, prompt_version, status, doc_type, "
                        "extracted_payload, validation_status, created_at, updated_at) "
                        "VALUES (:id, :org, :did, :ik, :sha, 'v1', 'fake', 'v1', 'completed', "
                        "'sales_invoice', CAST(:payload AS jsonb), 'needs_review', NOW(), NOW())"
                    ),
                    {
                        "id": ext_id,
                        "org": org_id,
                        "did": UUID(doc_id),
                        "ik": f"ext-{ext_id}",
                        "sha": "e" * 64,
                        "payload": ext_payload,
                    },
                )

            inv_resp = await api.post(
                "/api/v1/bookkeeping/invoices/from-extraction",
                headers=h_rev,
                json={"extraction_id": str(ext_id), "direction": "sales"},
            )
            assert inv_resp.status_code in (200, 201), inv_resp.text
            inv_id = inv_resp.json()["id"]
            assert inv_resp.json()["party_gstin"] == "27INVALID0000Z0"

            # 4. Correction preserves separation (does NOT approve)
            cor_resp = await api.patch(
                f"/api/v1/bookkeeping/invoices/{inv_id}/correct",
                headers=h_rev,
                json={
                    "party_gstin": _gstin("27AABCB1234C1Z"),
                    "reason": "Correct invalid GSTIN",
                },
            )
            assert cor_resp.status_code == 200, cor_resp.text
            assert cor_resp.json()["workflow_status"] != "approved"

            # 5. Revalidation preserves separation (does NOT approve)
            rev_resp = await api.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/revalidate", headers=h_rev
            )
            assert rev_resp.status_code == 200
            assert rev_resp.json()["workflow_status"] != "approved"

            # 6. Approval marks approved (does NOT post)
            app_resp = await api.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/approve", headers=h_rev
            )
            assert app_resp.status_code == 200
            assert app_resp.json()["workflow_status"] == "approved"

            # 7. Posting creates balanced journal; replay posting rejected (409)
            post_resp = await api.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/post", headers=h_rev, json={}
            )
            assert post_resp.status_code == 200, post_resp.text
            journal_id = post_resp.json()["journal_entry"]["id"]

            j_resp = await api.get(f"/api/v1/bookkeeping/journals/{journal_id}", headers=h_rev)
            assert j_resp.status_code == 200
            assert j_resp.json()["status"] == "posted"

            dup_post = await api.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/post", headers=h_rev, json={}
            )
            assert dup_post.status_code == 409

            # 8. Period close & audited reopen
            close_resp = await api.post(
                f"/api/v1/bookkeeping/periods/{period_id}/close", headers=h_rev
            )
            assert close_resp.status_code == 200
            assert close_resp.json()["status"] == "closed"

            reopen_resp = await api.post(
                f"/api/v1/bookkeeping/periods/{period_id}/reopen",
                headers=h_rev,
                json={"reason": "Phase 9 E2E verification reopen"},
            )
            assert reopen_resp.status_code == 200
            assert reopen_resp.json()["status"] == "open"
    finally:
        await _cleanup(factory, org_ids=[org_id], user_ids=[client_id, reviewer_id])
        await dispose_db_engine(engine)
