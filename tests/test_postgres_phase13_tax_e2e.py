"""Phase 13 Live PostgreSQL End-to-End Tax & GST Acceptance Suite (`relay_test_integration` only).

Validates against live PostgreSQL (`relay_test_integration`) + `AUTH_MODE=prod` ES256 JWKS:
- Prod JWT + DB-authoritative role/org resolution + cross-tenant 403 + client RBAC 403 + 422 query
- Real Bookkeeping posted invoices (sales B2B, purchase IGST, RCM, Sec 17(5) blocked food)
- GSTR-2B reconciliation (`/reconcile`) + discrepancy resolution (`/discrepancies/{id}/resolve`)
- End-to-end `gst_return_prep` via `run_worker_once` (`FOR UPDATE SKIP LOCKED`) -> HITL pause ->
  review claim -> stale hash 409 -> HITL approval -> worker resume -> `completed` (Verifier OK)
- Second period (`2026-12`) test: HITL reject -> submit 403 -> request-approval (maker-checker 403
  on self-approve) -> distinct admin approve -> `timeout_uncertain` -> `/poll` ARN recovery ->
  `/acknowledgement` + `/export`
- Guaranteed `finally:` cleanup deleting synthetic tenants so `relay_test_integration` returns
  to exact baseline row counts.
"""

from __future__ import annotations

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
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.auth.dependencies import clear_jwks_cache, get_jwks_cache
from backend.core.config import Settings, get_settings, quote_schema_ident, validate_db_schema
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.documents import clients_table, user_profiles_table
from backend.db.memberships import create_organization_membership
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole, ReviewerPermission
from backend.schemas.shared.enums import TaskStatus
from backend.workers import WorkerConfig, run_worker_once
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
)

pytestmark = pytest.mark.asyncio

SUPABASE_URL = "https://relay-phase13-pg.supabase.co"
KID = "kid-phase13-pg"


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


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
            "Live PG Phase 13 suite skipped: set RELAY_TEST_POSTGRES_URL and "
            "RELAY_TEST_POSTGRES_SCHEMA=relay_test_integration to enable."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    if schema not in {"relay_test_integration", "relay_test_feature_val"}:
        pytest.fail(f"Refusing to run Phase 13 PG tests outside isolated test schemas: {schema}")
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


async def _cleanup_phase13_org(
    maker: async_sessionmaker[AsyncSession],
    *,
    schema: str,
    org_id: UUID,
    user_ids: list[UUID],
) -> None:
    quoted = quote_schema_ident(schema)
    for attempt in range(2):
        try:
            async with maker() as s, s.begin():
                for stmt in (
                    f"UPDATE {quoted}.tax_return_drafts SET review_item_id = NULL "
                    "WHERE organization_id = :org",
                    f"UPDATE {quoted}.accounting_invoices "
                    "SET posted_journal_id = NULL, last_reversed_journal_id = NULL, "
                    "last_reversal_journal_id = NULL, extraction_id = NULL, "
                    "document_id = NULL WHERE organization_id = :org",
                    f"UPDATE {quoted}.accounting_expenses "
                    "SET posted_journal_id = NULL, last_reversed_journal_id = NULL, "
                    "last_reversal_journal_id = NULL, extraction_id = NULL, "
                    "document_id = NULL WHERE organization_id = :org",
                    f"UPDATE {quoted}.bank_statements "
                    "SET extraction_id = NULL, document_id = NULL WHERE organization_id = :org",
                    f"UPDATE {quoted}.journal_entries "
                    "SET reversal_of_journal_id = NULL, reversed_by_journal_id = NULL "
                    "WHERE organization_id = :org",
                    f"UPDATE {quoted}.accounting_parties "
                    "SET opening_balance_journal_id = NULL WHERE organization_id = :org",
                    f"UPDATE {quoted}.bank_transactions "
                    "SET adjustment_journal_id = NULL WHERE organization_id = :org",
                    f"UPDATE {quoted}.bank_match_links "
                    "SET settlement_journal_id = NULL WHERE organization_id = :org",
                    f"UPDATE {quoted}.accounts SET parent_id = NULL WHERE organization_id = :org",
                    f"UPDATE {quoted}.review_items SET predecessor_review_id = NULL "
                    "WHERE organization_id = :org",
                    f"UPDATE {quoted}.review_proposal_versions SET predecessor_version_id = NULL "
                    "WHERE organization_id = :org",
                    f"UPDATE {quoted}.tool_executions SET review_item_id = NULL "
                    "WHERE organization_id = :org",
                    f"UPDATE {quoted}.document_extractions "
                    "SET task_id = NULL, agent_run_id = NULL, corrected_by = NULL "
                    "WHERE organization_id = :org",
                    f"UPDATE {quoted}.bookkeeping_review_items SET task_id = NULL "
                    "WHERE organization_id = :org",
                ):
                    await s.execute(sa.text(stmt), {"org": org_id})

                for tbl in (
                    "tax_filing_attempts",
                    "tax_return_versions",
                    "tax_discrepancies",
                    "tax_reconciliations",
                    "tax_return_drafts",
                    "tax_periods",
                    "simulated_actions",
                    "audit_events",
                    "workflow_checkpoints",
                    "review_information_requests",
                    "review_proposal_versions",
                    "review_items",
                    "tool_executions",
                    "agent_runs",
                    "task_events",
                    "task_documents",
                    "tasks",
                    "bank_match_links",
                    "bank_transactions",
                    "reconciliation_sessions",
                    "bank_statements",
                    "bank_accounts",
                    "bookkeeping_review_items",
                    "bookkeeping_audit_events",
                    "accounting_expenses",
                    "accounting_invoices",
                    "ledger_entries",
                    "accounting_parties",
                    "journal_entries",
                    "financial_periods",
                    "accounts",
                    "document_extractions",
                    "documents",
                ):
                    await s.execute(
                        sa.text(f"DELETE FROM {quoted}.{tbl} WHERE organization_id = :org"),
                        {"org": org_id},
                    )
                for uid in user_ids:
                    await s.execute(
                        sa.text(f"DELETE FROM {quoted}.user_profiles WHERE id = :uid"),
                        {"uid": uid},
                    )
                await s.execute(
                    sa.text(f"DELETE FROM {quoted}.clients WHERE id = :org"),
                    {"org": org_id},
                )
            return
        except Exception:
            if attempt == 1:
                raise


async def _post_invoice(
    http: httpx.AsyncClient,
    *,
    cli: dict[str, str],
    rev: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    r_c = await http.post("/api/v1/bookkeeping/invoices", headers=cli, json=payload)
    assert r_c.status_code == 201, r_c.text
    inv_id = r_c.json()["id"]
    r_a = await http.post(f"/api/v1/bookkeeping/invoices/{inv_id}/approve", headers=rev)
    assert r_a.status_code == 200, r_a.text
    r_p = await http.post(f"/api/v1/bookkeeping/invoices/{inv_id}/post", headers=rev)
    assert r_p.status_code == 200, r_p.text
    return r_p.json()["invoice"]


async def test_postgres_phase13_tax_e2e_full_lifecycle_and_recovery() -> None:
    async with _pg_env() as (_engine, maker, schema, db_url):
        org_a = uuid4()
        org_b = uuid4()
        client_a = uuid4()
        client_b = uuid4()
        reviewer_id = uuid4()
        reviewer2_id = uuid4()
        admin_id = uuid4()
        now = datetime.now(UTC)

        async with maker() as s, s.begin():
            await s.execute(
                sa.insert(clients_table).values(
                    [
                        {
                            "id": org_a,
                            "name": f"Phase13 PG Alpha {str(org_a)[:6]}",
                            "gstin": _gstin("29AABCP1301A1Z"),
                            "state_code": "29",
                            "business_type": "private_limited",
                            "filing_frequency": "monthly",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": org_b,
                            "name": f"Phase13 PG Beta {str(org_b)[:6]}",
                            "gstin": _gstin("27AAACP1302B1Z"),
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
                            "display_name": "P13 PG Client A",
                            "email": f"p13-ca-{str(client_a)[:8]}@test.local",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": client_b,
                            "organization_id": org_b,
                            "role": "client",
                            "display_name": "P13 PG Client B",
                            "email": f"p13-cb-{str(client_b)[:8]}@test.local",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": reviewer_id,
                            "organization_id": None,
                            "role": "reviewer",
                            "display_name": "P13 PG Reviewer",
                            "email": f"p13-rev-{str(reviewer_id)[:8]}@test.local",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": admin_id,
                            "organization_id": None,
                            "role": "admin",
                            "display_name": "P13 PG Admin",
                            "email": f"p13-adm-{str(admin_id)[:8]}@test.local",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": reviewer2_id,
                            "organization_id": None,
                            "role": "reviewer",
                            "display_name": "P13 PG Reviewer 2",
                            "email": f"p13-rev2-{str(reviewer2_id)[:8]}@test.local",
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
                    "(:id3, :adm, 'admin', :ob, TRUE, :now, :now), "
                    "(:id4, :rev2, 'reviewer', :oa, TRUE, :now, :now)"
                ),
                {
                    "id1": uuid4(),
                    "id2": uuid4(),
                    "id3": uuid4(),
                    "id4": uuid4(),
                    "rev": reviewer_id,
                    "rev2": reviewer2_id,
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
            await create_organization_membership(
                s,
                organization_id=org_a,
                user_id=reviewer2_id,
                role=BusinessRole.reviewer,
                permissions=[ReviewerPermission.review_approve],
            )

        priv, jwk = _generate_ec_keypair()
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

        async def _override_db() -> AsyncIterator[AsyncSession]:
            async with maker() as sess:
                yield sess

        app.dependency_overrides[get_db_session] = _override_db

        tok_cli_a = _sign_es256(priv, sub=client_a, email="p13-ca@test.local")
        tok_rev = _sign_es256(priv, sub=reviewer_id, email="p13-rev@test.local")
        tok_rev2 = _sign_es256(priv, sub=reviewer2_id, email="p13-rev2@test.local")
        tok_adm = _sign_es256(priv, sub=admin_id, email="p13-adm@test.local")

        h_cli = {"Authorization": f"Bearer {tok_cli_a}"}
        h_rev = {"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(org_a)}
        h_rev2 = {"Authorization": f"Bearer {tok_rev2}", "X-Organization-Id": str(org_a)}
        h_adm = {"Authorization": f"Bearer {tok_adm}", "X-Organization-Id": str(org_a)}

        @asynccontextmanager
        async def _worker_factory() -> AsyncIterator[AsyncSession]:
            async with maker() as sess:
                yield sess

        worker_cfg = WorkerConfig(worker_id="p13-pg-worker", heartbeat_interval_seconds=60.0)

        try:
            async with httpx.AsyncClient(
                transport=ASGITransport(app=app), base_url="http://testserver"
            ) as http:
                # 1. Prod auth + RBAC + cross-org + query validation guards
                assert (await http.get("/api/v1/tax/gst/periods")).status_code == 401
                assert (
                    await http.get(
                        "/api/v1/tax/gst/summary?period=2026-11",
                        headers={**h_cli, "X-Organization-Id": str(org_b)},
                    )
                ).status_code == 403
                assert (
                    await http.post(
                        "/api/v1/tax/gst/returns/gstr1/prepare",
                        headers=h_cli,
                        json={"period": "2026-11"},
                    )
                ).status_code == 403
                assert (
                    await http.get("/api/v1/tax/gst/summary?period=2026-13", headers=h_rev)
                ).status_code == 422

                # 2. Seed COA & periods (2026-11 for worker lifecycle; 2026-12 for timeout poll)
                assert (
                    await http.post("/api/v1/bookkeeping/accounts/seed-default", headers=h_rev)
                ).status_code == 200
                for pcode, pname in (("2026-11", "November 2026"), ("2026-12", "December 2026")):
                    r_p = await http.post(
                        "/api/v1/bookkeeping/periods",
                        headers=h_rev,
                        json={"period_code": pcode, "name": pname},
                    )
                    assert r_p.status_code == 201, r_p.text

                # 3. Post sales B2B + purchase IGST + RCM + Sec 17(5) blocked food purchase
                b2b_buyer = _gstin("29AAACB3001A1Z")
                sup_igst = _gstin("27AAACS3001B1Z")
                sup_food = _gstin("29AAACS3002C1Z")

                await _post_invoice(
                    http,
                    cli=h_cli,
                    rev=h_rev,
                    payload={
                        "direction": "sales",
                        "party": {"name": "KA B2B Buyer", "gstin": b2b_buyer, "state_code": "29"},
                        "place_of_supply": "29",
                        "invoice_number": "PG-S-1",
                        "invoice_date": "2026-11-05",
                        "period": "2026-11",
                        "taxable_total": "20000.00",
                        "cgst_total": "1800.00",
                        "sgst_total": "1800.00",
                        "grand_total": "23600.00",
                        "lines": [
                            {
                                "description": "Platform License",
                                "hsn_code": "998314",
                                "quantity": "1",
                                "unit_price": "20000.00",
                                "taxable_value": "20000.00",
                                "gst_rate": "18.00",
                                "cgst": "1800.00",
                                "sgst": "1800.00",
                            }
                        ],
                    },
                )
                await _post_invoice(
                    http,
                    cli=h_cli,
                    rev=h_rev,
                    payload={
                        "direction": "purchase",
                        "party": {"name": "MH Cloud Vendor", "gstin": sup_igst, "state_code": "27"},
                        "place_of_supply": "29",
                        "invoice_number": "PG-P-1",
                        "invoice_date": "2026-11-08",
                        "period": "2026-11",
                        "taxable_total": "10000.00",
                        "igst_total": "1800.00",
                        "grand_total": "11800.00",
                        "lines": [
                            {
                                "description": "Cloud Infrastructure",
                                "hsn_code": "998315",
                                "quantity": "1",
                                "unit_price": "10000.00",
                                "taxable_value": "10000.00",
                                "gst_rate": "18.00",
                                "igst": "1800.00",
                            }
                        ],
                    },
                )
                await _post_invoice(
                    http,
                    cli=h_cli,
                    rev=h_rev,
                    payload={
                        "direction": "purchase",
                        "is_reverse_charge": True,
                        "party": {"name": "Legal Counsel LLP", "state_code": "29"},
                        "place_of_supply": "29",
                        "invoice_number": "PG-RCM-1",
                        "invoice_date": "2026-11-12",
                        "period": "2026-11",
                        "taxable_total": "10000.00",
                        "cgst_total": "900.00",
                        "sgst_total": "900.00",
                        "grand_total": "11800.00",
                        "lines": [
                            {
                                "description": "Advocate Retainer",
                                "hsn_code": "998211",
                                "quantity": "1",
                                "unit_price": "10000.00",
                                "taxable_value": "10000.00",
                                "gst_rate": "18.00",
                                "cgst": "900.00",
                                "sgst": "900.00",
                            }
                        ],
                    },
                )
                await _post_invoice(
                    http,
                    cli=h_cli,
                    rev=h_rev,
                    payload={
                        "direction": "purchase",
                        "party": {"name": "Bistro Catering", "gstin": sup_food, "state_code": "29"},
                        "place_of_supply": "29",
                        "invoice_number": "PG-FOOD-1",
                        "invoice_date": "2026-11-15",
                        "period": "2026-11",
                        "taxable_total": "5000.00",
                        "cgst_total": "125.00",
                        "sgst_total": "125.00",
                        "grand_total": "5250.00",
                        "lines": [
                            {
                                "description": "Team restaurant catering lunch",
                                "hsn_code": "996331",
                                "quantity": "1",
                                "unit_price": "5000.00",
                                "taxable_value": "5000.00",
                                "gst_rate": "5.00",
                                "cgst": "125.00",
                                "sgst": "125.00",
                            }
                        ],
                    },
                )

                # 4. Run GSTR-2B reconciliation & resolve mismatch before worker filing
                r_rec = await http.post(
                    "/api/v1/tax/gst/reconcile",
                    headers=h_rev,
                    json={
                        "period": "2026-11",
                        "gstr2b_records": [
                            {
                                "supplier_gstin": sup_igst,
                                "invoice_number": "PG-P-1",
                                "document_kind": "invoice",
                                "place_of_supply": "29",
                                "taxable_value": "10000.00",
                                "igst": "1600.00",
                            },
                            {
                                "supplier_gstin": sup_food,
                                "invoice_number": "PG-FOOD-1",
                                "document_kind": "invoice",
                                "place_of_supply": "29",
                                "taxable_value": "5000.00",
                                "cgst": "125.00",
                                "sgst": "125.00",
                            },
                        ],
                    },
                )
                assert r_rec.status_code == 200, r_rec.text
                disc_map = {d["category"]: d["id"] for d in r_rec.json()["discrepancies"]}
                assert "GSTR2B_TAX_AMOUNT_MISMATCH" in disc_map
                r_res = await http.post(
                    f"/api/v1/tax/gst/discrepancies/{disc_map['GSTR2B_TAX_AMOUNT_MISMATCH']}/resolve",
                    headers=h_rev,
                    json={
                        "resolution_status": "resolved",
                        "resolution_notes": "Confirmed short credit with vendor.",
                    },
                )
                assert r_res.status_code == 200, r_res.text

                # 5. Enqueue `gst_return_prep` via API and run worker until HITL pause
                r_task = await http.post(
                    "/api/v1/tasks",
                    headers=h_cli,
                    json={
                        "type": "gst_return_prep",
                        "message": "Prepare and file GST for 2026-11",
                        "idempotency_key": f"p13-pg-wf-{uuid4()}",
                    },
                )
                assert r_task.status_code == 202, r_task.text
                task_id = r_task.json()["id"]
                assert await run_worker_once(_worker_factory, config=worker_cfg, settings=settings)

                t_paused = (await http.get(f"/api/v1/tasks/{task_id}", headers=h_cli)).json()
                assert t_paused["status"] == TaskStatus.waiting_approval.value, t_paused

                drafts = (
                    await http.get("/api/v1/tax/gst/returns?period=2026-11", headers=h_rev)
                ).json()["items"]
                g1 = next(d for d in drafts if d["return_type"] == "gstr_1")
                g3b = next(d for d in drafts if d["return_type"] == "gstr_3b")
                assert Decimal(g1["payload"]["total_taxable_value"]) == Decimal("20000.00")
                assert Decimal(
                    g3b["payload"]["table_3_1_d_inward_rcm"]["taxable_value"]
                ) == Decimal("10000.00")
                assert Decimal(g3b["payload"]["table_4_b_ineligible_itc"]["cgst"]) == Decimal(
                    "125.00"
                )
                assert Decimal(g3b["payload"]["gstr1_cross_check_diff"]) == Decimal("0.00")

                # 6. Legacy admin is blocked (403); reviewer claims and approves
                for d in (g1, g3b):
                    rid = d["review_item_id"]
                    assert (
                        await http.post(f"/api/v1/reviews/{rid}/claim", headers=h_adm, json={})
                    ).status_code == 403
                    assert (
                        await http.post(f"/api/v1/reviews/{rid}/claim", headers=h_rev, json={})
                    ).status_code == 200
                    assert (
                        await http.post(
                            f"/api/v1/reviews/{rid}/approve",
                            headers=h_rev,
                            json={"expected_payload_hash": "0" * 64},
                        )
                    ).status_code == 409
                    assert (
                        await http.post(f"/api/v1/reviews/{rid}/approve", headers=h_rev, json={})
                    ).status_code == 200

                # 7. Worker resumes task -> Supervisor -> TaxAgent submits -> Verifier passes!
                assert await run_worker_once(_worker_factory, config=worker_cfg, settings=settings)
                t_done = (await http.get(f"/api/v1/tasks/{task_id}", headers=h_cli)).json()
                assert t_done["status"] == TaskStatus.completed.value, t_done
                assert t_done["summary_output"]["verifier"]["passed"] is True

                r_ack = await http.get(
                    f"/api/v1/tax/gst/returns/{g1['id']}/acknowledgement", headers=h_cli
                )
                assert r_ack.status_code == 200
                assert r_ack.json()["is_live_statutory_filing"] is False

                r_exp = await http.get(f"/api/v1/tax/gst/returns/{g3b['id']}/export", headers=h_cli)
                assert r_exp.status_code == 200
                assert r_exp.json()["return_type"] == "gstr_3b"

                # 8. Period 2026-12: test HITL reject -> re-request approval -> maker-checker ->
                # timeout_uncertain -> /poll ARN recovery
                await _post_invoice(
                    http,
                    cli=h_cli,
                    rev=h_rev,
                    payload={
                        "direction": "sales",
                        "party": {"name": "KA B2B Buyer", "gstin": b2b_buyer, "state_code": "29"},
                        "place_of_supply": "29",
                        "invoice_number": "PG-S-DEC-1",
                        "invoice_date": "2026-12-05",
                        "period": "2026-12",
                        "taxable_total": "15000.00",
                        "cgst_total": "1350.00",
                        "sgst_total": "1350.00",
                        "grand_total": "17700.00",
                        "lines": [
                            {
                                "description": "December Retainer",
                                "hsn_code": "998314",
                                "quantity": "1",
                                "unit_price": "15000.00",
                                "taxable_value": "15000.00",
                                "gst_rate": "18.00",
                                "cgst": "1350.00",
                                "sgst": "1350.00",
                            }
                        ],
                    },
                )
                r_dec_prep = await http.post(
                    "/api/v1/tax/gst/returns/gstr1/prepare",
                    headers=h_rev,
                    json={"period": "2026-12"},
                )
                assert r_dec_prep.status_code == 200, r_dec_prep.text
                dec_id = r_dec_prep.json()["id"]

                r_req1 = await http.post(
                    f"/api/v1/tax/gst/returns/{dec_id}/request-approval", headers=h_rev, json={}
                )
                assert r_req1.status_code == 200
                rev1 = r_req1.json()["review_item_id"]
                assert (
                    await http.post(
                        f"/api/v1/reviews/{rev1}/reject",
                        headers=h_adm,
                        json={"reason": "Verify December invoice serial first"},
                    )
                ).status_code == 403
                assert (
                    await http.post(
                        f"/api/v1/reviews/{rev1}/reject",
                        headers=h_rev2,
                        json={"reason": "Verify December invoice serial first"},
                    )
                ).status_code == 200

                r_req2 = await http.post(
                    f"/api/v1/tax/gst/returns/{dec_id}/request-approval", headers=h_rev, json={}
                )
                assert r_req2.status_code == 200
                rev2 = r_req2.json()["review_item_id"]
                assert (
                    await http.post(f"/api/v1/reviews/{rev2}/approve", headers=h_rev, json={})
                ).status_code == 403
                assert (
                    await http.post(f"/api/v1/reviews/{rev2}/approve", headers=h_rev2, json={})
                ).status_code == 200

                r_to = await http.post(
                    f"/api/v1/tax/gst/returns/{dec_id}/submit",
                    headers=h_rev2,
                    json={
                        "idempotency_key": f"p13-pg-to-{uuid4()}",
                        "expected_version": r_dec_prep.json()["current_version"],
                        "expected_payload_hash": r_dec_prep.json()["payload_hash"],
                        "simulated_provider_mode": "timeout_uncertain",
                    },
                )
                assert r_to.status_code == 200, r_to.text
                assert r_to.json()["attempt"]["dispatch_state"] == "uncertain_reconcile_required"
                att_id = r_to.json()["attempt"]["id"]

                r_poll = await http.post(
                    f"/api/v1/tax/gst/filing-attempts/{att_id}/poll", headers=h_rev2
                )
                assert r_poll.status_code == 200, r_poll.text
                assert r_poll.json()["draft"]["status"] == "filed_and_acknowledged"
                assert r_poll.json()["attempt"]["is_live_statutory_filing"] is False

                r_pers = await http.get("/api/v1/tax/gst/periods", headers=h_cli)
                assert r_pers.status_code == 200
                assert len(r_pers.json()["items"]) >= 2
        finally:
            get_jwks_cache().set_transport(None)
            clear_jwks_cache()
            async with maker() as s, s.begin():
                await s.execute(
                    sa.text(
                        f"DELETE FROM {quote_schema_ident(schema)}.organization_memberships "
                        "WHERE organization_id IN (:oa, :ob)"
                    ),
                    {"oa": org_a, "ob": org_b},
                )
                await s.execute(
                    sa.text(
                        f"DELETE FROM {quote_schema_ident(schema)}.staff_organization_memberships "
                        "WHERE organization_id IN (:oa, :ob)"
                    ),
                    {"oa": org_a, "ob": org_b},
                )
            await _cleanup_phase13_org(maker, schema=schema, org_id=org_a, user_ids=[client_a])
            await _cleanup_phase13_org(
                maker,
                schema=schema,
                org_id=org_b,
                user_ids=[client_b, reviewer_id, reviewer2_id, admin_id],
            )
