"""Tests for Phase 4 Task 4.7: Email outbox API, auth, tenancy, observability & OpenAPI."""

from __future__ import annotations

import base64
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from backend.auth.dependencies import (
    clear_jwks_cache,
    get_auth_user_verifier,
    get_jwks_cache,
)
from backend.core.config import Settings, get_settings
from backend.db.email_outbox import (
    claim_next_email_outbox_batch,
    enqueue_email_outbox,
    mark_email_outbox_dead_letter,
    mark_email_outbox_uncertain,
)
from backend.db.memberships import create_organization_membership
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.email import (
    EmailErrorClassification,
    EmailOutboxCreate,
    EmailOutboxStatus,
)
from backend.schemas.membership import BusinessRole
from backend.services.email.crypto import encrypt_email_context
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

SUPABASE_URL = "https://relay-phase4-api-test.supabase.co"
KID = "phase4-api-k1"


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _generate_ec_keypair() -> tuple[ec.EllipticPrivateKey, dict[str, object]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    jwk_dict = jwt.algorithms.ECAlgorithm.to_jwk(priv.public_key(), as_dict=True)
    jwk_dict["kid"] = KID
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "ES256"
    return priv, jwk_dict


def _sign_es256(priv: ec.EllipticPrivateKey, *, sub: UUID, email: str) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "sub": str(sub),
        "aud": "authenticated",
        "iss": f"{SUPABASE_URL}/auth/v1",
        "iat": now - 5,
        "exp": now + 3600,
        "email": email,
        "role": "authenticated",
        "user_metadata": {"full_name": "API User"},
        "app_metadata": {"provider": "email"},
    }
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return jwt.encode(payload, pem, algorithm="ES256", headers={"kid": KID})


def _new_api_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
        "20261206000000_sanjeet_reviewer_invitations.sql",
    ):
        sql = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql))
    m18_sql = (DEFAULT_MIGRATIONS_DIR / "20261206010000_sanjeet_email_outbox.sql").read_text(
        encoding="utf-8"
    )
    session.conn.executescript(
        _convert_ddl_for_sqlite(m18_sql[m18_sql.index("CREATE TABLE email_outbox") :])
    )
    return session


def _build_client(
    session: SqliteAsyncSession, *, jwk: dict[str, object], settings: Settings
) -> TestClient:
    clear_jwks_cache()
    get_jwks_cache().set_transport(
        httpx.MockTransport(lambda _req: httpx.Response(200, json={"keys": [jwk]}))
    )
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


async def test_email_api_auth_tenancy_retry_resolve_cancel_and_observability() -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_api_session()
    key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        SUPABASE_URL=SUPABASE_URL,
        SUPABASE_SECRET_KEY="test-supabase-secret",
        EMAIL_PROVIDER="mock",
        EMAIL_PAYLOAD_ENCRYPTION_KEY_ID="k1",
        EMAIL_PAYLOAD_ENCRYPTION_KEYS=json.dumps({"k1": key}),
        _env_file=None,
    )

    org_a = uuid4()
    org_b = uuid4()
    client_a = uuid4()
    reviewer_a = uuid4()
    admin_u = uuid4()
    now = datetime.now(UTC).isoformat()

    for oid, name, gstin in (
        (org_a, "Org A", _gstin("29AABCP5001A1Z")),
        (org_b, "Org B", _gstin("29AABCP5002A1Z")),
    ):
        session.conn.execute(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, "
            "filing_frequency, is_active, created_at, updated_at) VALUES "
            "(?, ?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?)",
            (str(oid), name, gstin, now, now),
        )
    session.conn.execute(
        "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
        "is_active, created_at, updated_at) VALUES "
        "(?, ?, 'client', 'Client A', 'clienta@orga.in', 1, ?, ?)",
        (str(client_a), str(org_a), now, now),
    )
    session.conn.execute(
        "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
        "is_active, created_at, updated_at) VALUES "
        "(?, NULL, 'reviewer', 'Reviewer A', 'reva@firm.in', 1, ?, ?)",
        (str(reviewer_a), now, now),
    )
    session.conn.execute(
        "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
        "is_active, created_at, updated_at) VALUES "
        "(?, NULL, 'admin', 'Admin U', 'admin@firm.in', 1, ?, ?)",
        (str(admin_u), now, now),
    )
    session.conn.execute(
        "INSERT INTO staff_organization_memberships "
        "(id, user_id, organization_id, staff_role, is_active, created_at, updated_at) "
        "VALUES (?, ?, ?, 'reviewer', 1, ?, ?)",
        (str(uuid4()), str(reviewer_a), str(org_a), now, now),
    )
    await create_organization_membership(
        session, user_id=client_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
    )

    # Seed org_a records: pending, processing, uncertain, non-inv dead_letter, inv dead_letter
    r_pend, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="organization_notification",
            recipient_email="secret.pii@orga.in",
            template_id="organization_notification",
            template_vars={"organization_name": "Org A", "title": "Secret Title", "message": "PII"},
            idempotency_key="api:pend:1",
        ),
    )
    r_proc, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="organization_notification",
            recipient_email="proc@orga.in",
            template_id="organization_notification",
            template_vars={"organization_name": "Org A", "title": "P", "message": "M"},
            idempotency_key="api:proc:1",
        ),
    )
    r_unc, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="organization_notification",
            recipient_email="unc@orga.in",
            template_id="organization_notification",
            template_vars={"organization_name": "Org A", "title": "U", "message": "M"},
            idempotency_key="api:unc:1",
        ),
    )
    r_dl, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="organization_notification",
            recipient_email="dl@orga.in",
            template_id="organization_notification",
            template_vars={"organization_name": "Org A", "title": "D", "message": "M"},
            idempotency_key="api:dl:1",
        ),
    )
    inv_id = uuid4()
    r_inv_dl, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="reviewer_invitation",
            recipient_email="inv@orga.in",
            template_id="reviewer_invitation",
            template_vars={"organization_name": "Org A"},
            idempotency_key=f"inv:{inv_id}:dead",
            correlation_type="invitation",
            correlation_id=inv_id,
        ),
        encrypted_context_builder=lambda oid: encrypt_email_context(
            {"invitation_url": "https://app.relay.local/inv/secret"},
            outbox_id=oid,
            organization_id=org_a,
            correlation_type="invitation",
            correlation_id=inv_id,
            settings=settings,
        ),
    )
    r_org_b, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_b,
            email_type="organization_notification",
            recipient_email="other@orgb.in",
            template_id="organization_notification",
            template_vars={"organization_name": "Org B", "title": "B", "message": "M"},
            idempotency_key="api:orgb:1",
        ),
    )

    claimed = await claim_next_email_outbox_batch(session, worker_id="w1", batch_size=10)
    by_id = {c.outbox.id: c for c in claimed}
    # Leave r_proc in processing; mark r_unc uncertain; mark r_dl & r_inv_dl dead_letter
    await mark_email_outbox_uncertain(
        session,
        organization_id=org_a,
        outbox_id=r_unc.id,
        expected_worker_id="w1",
        expected_fencing_token=by_id[r_unc.id].lease_fencing_token,
        error_code="TIMEOUT",
        error_message="Provider timeout",
    )
    for dl_id in (r_dl.id, r_inv_dl.id):
        await mark_email_outbox_dead_letter(
            session,
            organization_id=org_a,
            outbox_id=dl_id,
            expected_worker_id="w1",
            expected_fencing_token=by_id[dl_id].lease_fencing_token,
            error_code="PERM",
            error_classification=EmailErrorClassification.permanent,
            error_message="Hard bounce",
        )
    # Re-insert r_pend as fresh pending since claimed batch claimed r_pend too
    r_pend_fresh, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="organization_notification",
            recipient_email="secret.pii@orga.in",
            template_id="organization_notification",
            template_vars={"organization_name": "Org A", "title": "Secret Title", "message": "PII"},
            idempotency_key="api:pend:fresh",
        ),
    )
    await session.commit()

    tok_client = _sign_es256(priv, sub=client_a, email="clienta@orga.in")
    tok_reviewer = _sign_es256(priv, sub=reviewer_a, email="reva@firm.in")
    tok_admin = _sign_es256(priv, sub=admin_u, email="admin@firm.in")

    try:
        with _build_client(session, jwk=jwk, settings=settings) as tc:
            # 1. Unauthenticated requests rejected (401)
            assert tc.get("/api/v1/email/deliveries").status_code == 401
            assert tc.get("/api/v1/email/observability").status_code == 401
            assert tc.post(f"/api/v1/email/deliveries/{r_dl.id}/retry", json={}).status_code == 401

            # 2. Admin role rejected (403)
            assert (
                tc.get(
                    "/api/v1/email/deliveries",
                    headers={
                        "Authorization": f"Bearer {tok_admin}",
                        "X-Organization-Id": str(org_a),
                    },
                ).status_code
                == 403
            )

            # 3. Client list & detail with pagination & safe serialization (zero PII/secrets)
            res_list = tc.get(
                "/api/v1/email/deliveries?limit=2&offset=0",
                headers={"Authorization": f"Bearer {tok_client}"},
            )
            assert res_list.status_code == 200
            body = res_list.json()
            assert body["organization_id"] == str(org_a)
            assert len(body["items"]) == 2
            assert body["total"] >= 5
            dumped = json.dumps(body)
            assert "secret.pii@orga.in" not in dumped
            assert "template_vars" not in dumped
            assert "encrypted_context" not in dumped
            assert "invitation_url" not in dumped

            # Cross-org access by client -> 403 on X-Organization-Id, 404 on org_b outbox ID
            assert (
                tc.get(
                    "/api/v1/email/deliveries",
                    headers={
                        "Authorization": f"Bearer {tok_client}",
                        "X-Organization-Id": str(org_b),
                    },
                ).status_code
                == 403
            )
            assert (
                tc.get(
                    f"/api/v1/email/deliveries/{r_org_b.id}",
                    headers={"Authorization": f"Bearer {tok_client}"},
                ).status_code
                == 404
            )

            # 4. Client denied on reviewer-only retry & resolve-uncertain
            assert (
                tc.post(
                    f"/api/v1/email/deliveries/{r_dl.id}/retry",
                    headers={"Authorization": f"Bearer {tok_client}"},
                    json={},
                ).status_code
                == 403
            )
            assert (
                tc.post(
                    f"/api/v1/email/deliveries/{r_unc.id}/resolve-uncertain",
                    headers={"Authorization": f"Bearer {tok_client}"},
                    json={"resolution": "dead_letter", "rationale": "Client cannot resolve"},
                ).status_code
                == 403
            )

            # 5. Client cancels pending; processing cancel rejected (409)
            assert (
                tc.post(
                    f"/api/v1/email/deliveries/{r_pend_fresh.id}/cancel",
                    headers={"Authorization": f"Bearer {tok_client}"},
                    json={"reason": "No longer needed"},
                ).status_code
                == 200
            )
            assert (
                tc.post(
                    f"/api/v1/email/deliveries/{r_proc.id}/cancel",
                    headers={"Authorization": f"Bearer {tok_client}"},
                    json={"reason": "Too late"},
                ).status_code
                == 409
            )

            # 6. Reviewer access to assigned org_a; rejected on unassigned org_b
            assert (
                tc.get(
                    "/api/v1/email/deliveries",
                    headers={
                        "Authorization": f"Bearer {tok_reviewer}",
                        "X-Organization-Id": str(org_b),
                    },
                ).status_code
                == 403
            )

            # System actor spoofing rejected (422 extra="forbid")
            assert (
                tc.post(
                    f"/api/v1/email/deliveries/{r_dl.id}/retry",
                    headers={
                        "Authorization": f"Bearer {tok_reviewer}",
                        "X-Organization-Id": str(org_a),
                    },
                    json={"actor_kind": "system"},
                ).status_code
                == 422
            )

            # Invitation dead_letter retry rejected (409); non-inv dead_letter retried (200)
            assert (
                tc.post(
                    f"/api/v1/email/deliveries/{r_inv_dl.id}/retry",
                    headers={
                        "Authorization": f"Bearer {tok_reviewer}",
                        "X-Organization-Id": str(org_a),
                    },
                    json={},
                ).status_code
                == 409
            )
            res_retry = tc.post(
                f"/api/v1/email/deliveries/{r_dl.id}/retry",
                headers={
                    "Authorization": f"Bearer {tok_reviewer}",
                    "X-Organization-Id": str(org_a),
                },
                json={},
            )
            assert res_retry.status_code == 200
            assert res_retry.json()["status"] == EmailOutboxStatus.pending.value

            # Uncertain resolution requires valid rationale (422 on short/blank)
            assert (
                tc.post(
                    f"/api/v1/email/deliveries/{r_unc.id}/resolve-uncertain",
                    headers={
                        "Authorization": f"Bearer {tok_reviewer}",
                        "X-Organization-Id": str(org_a),
                    },
                    json={"resolution": "dead_letter", "rationale": "   "},
                ).status_code
                == 422
            )
            res_resolve = tc.post(
                f"/api/v1/email/deliveries/{r_unc.id}/resolve-uncertain",
                headers={
                    "Authorization": f"Bearer {tok_reviewer}",
                    "X-Organization-Id": str(org_a),
                },
                json={
                    "resolution": "dead_letter",
                    "rationale": "Verified not accepted by provider",
                },
            )
            assert res_resolve.status_code == 200
            assert res_resolve.json()["status"] == EmailOutboxStatus.dead_letter.value

            # 7. Observability metrics
            res_obs = tc.get(
                "/api/v1/email/observability",
                headers={
                    "Authorization": f"Bearer {tok_reviewer}",
                    "X-Organization-Id": str(org_a),
                },
            )
            assert res_obs.status_code == 200
            obs = res_obs.json()
            assert obs["organization_id"] == str(org_a)
            assert obs["total_count"] >= 5
            assert obs["dead_letter_count"] >= 2

            # 8. OpenAPI routes check
            openapi_paths = tc.app.openapi()["paths"]  # type: ignore[union-attr]
            assert "/api/v1/email/deliveries" in openapi_paths
            assert "/api/v1/email/deliveries/{outbox_id}" in openapi_paths
            assert "/api/v1/email/deliveries/{outbox_id}/retry" in openapi_paths
            assert "/api/v1/email/deliveries/{outbox_id}/resolve-uncertain" in openapi_paths
            assert "/api/v1/email/deliveries/{outbox_id}/cancel" in openapi_paths
            assert "/api/v1/email/observability" in openapi_paths
    finally:
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        await session.close()
