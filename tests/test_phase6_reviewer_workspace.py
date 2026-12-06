"""Phase 6 tests for Reviewer Workspace: multi-org isolation, suspended/revoked, and permissions."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from backend.db.bookkeeping.masters import (
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.memberships import (
    create_organization_membership,
    revoke_organization_membership,
    suspend_organization_membership,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountingInvoiceCreate,
    AccountingInvoiceLineInput,
    AccountingInvoiceWorkflowStatus,
    FinancialPeriodCreate,
    InvoiceDocumentKind,
)
from backend.schemas.bookkeeping import PartyInfo
from backend.schemas.membership import BusinessRole, ReviewerPermission
from backend.services.bookkeeping.accounting import create_accounting_invoice
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite
from tests.test_phase3_invitations import (
    _build_prod_client,
    _generate_ec_keypair,
    _sign_es256,
)


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _new_phase6_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
    ):
        sql = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql))
    session.conn.execute("ALTER TABLE organization_memberships ADD COLUMN permissions TEXT NULL")
    return session


async def _seed_org_and_users(session: SqliteAsyncSession):
    org_a = uuid4()
    org_b = uuid4()
    owner_a = uuid4()
    now = datetime.now(UTC)

    for org_id, name, prefix in (
        (org_a, "Org Alpha", "27AABCA1111H1Z"),
        (org_b, "Org Beta", "29AABCB2222H1Z"),
    ):
        session.conn.execute(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, "
            "filing_frequency, is_active, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (
                str(org_id),
                name,
                _gstin(prefix),
                prefix[:2],
                "pvt_ltd",
                "monthly",
                now.isoformat(),
                now.isoformat(),
            ),
        )

    session.conn.execute(
        "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
        "is_active, created_at, updated_at) VALUES (?, ?, 'client', 'Owner A', ?, 1, ?, ?)",
        (str(owner_a), str(org_a), "ownera@p6.test", now.isoformat(), now.isoformat()),
    )
    await create_organization_membership(
        session,
        user_id=owner_a,
        organization_id=org_a,
        role=BusinessRole.client,
        is_owner=True,
    )
    await seed_default_chart_of_accounts(session, organization_id=org_a)
    period_code = now.strftime("%Y-%m")
    await create_financial_period(
        session,
        organization_id=org_a,
        payload=FinancialPeriodCreate(period_code=period_code),
        actor_user_id=owner_a,
        actor_role="reviewer",
    )
    inv = await create_accounting_invoice(
        session,
        organization_id=org_a,
        payload=AccountingInvoiceCreate(
            direction="purchase",
            document_kind=InvoiceDocumentKind.invoice,
            party=PartyInfo(name="Vendor One", state_code="27"),
            place_of_supply="27",
            invoice_number="INV-P6-001",
            invoice_date=now.date(),
            period=period_code,
            taxable_total=Decimal("1000.00"),
            cgst_total=Decimal("90.00"),
            sgst_total=Decimal("90.00"),
            igst_total=Decimal("0.00"),
            grand_total=Decimal("1180.00"),
            lines=[
                AccountingInvoiceLineInput(
                    description="Consulting",
                    quantity=Decimal("1"),
                    unit_price=Decimal("1000.00"),
                    taxable_value=Decimal("1000.00"),
                    gst_rate=Decimal("18"),
                    cgst=Decimal("90.00"),
                    sgst=Decimal("90.00"),
                    igst=Decimal("0.00"),
                )
            ],
        ),
        actor_user_id=owner_a,
        actor_role="client",
    )
    session.conn.commit()
    return org_a, org_b, owner_a, inv.id


async def test_phase6_permission_separation_and_tenant_isolation() -> None:
    priv, jwk = _generate_ec_keypair()
    session = _new_phase6_session()
    org_a, org_b, owner_a, inv_id = await _seed_org_and_users(session)

    now = datetime.now(UTC)
    rev_correct = uuid4()
    rev_revalidate = uuid4()
    rev_approve = uuid4()
    rev_default = uuid4()
    rev_post = uuid4()

    for uid, email, perms in (
        (rev_correct, "correct@p6.test", [ReviewerPermission.review_correct]),
        (rev_revalidate, "reval@p6.test", [ReviewerPermission.review_revalidate]),
        (rev_approve, "approve@p6.test", [ReviewerPermission.review_approve]),
        (rev_default, "default@p6.test", None),
        (rev_post, "post@p6.test", [ReviewerPermission.accounting_post]),
    ):
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
            "is_active, created_at, updated_at) VALUES (?, NULL, 'reviewer', 'Rev', ?, 1, ?, ?)",
            (str(uid), email, now.isoformat(), now.isoformat()),
        )
        await create_organization_membership(
            session,
            user_id=uid,
            organization_id=org_a,
            role=BusinessRole.reviewer,
            permissions=perms,
            granted_by=owner_a,
        )
    session.conn.commit()

    client = _build_prod_client(session, jwk=jwk)

    try:
        def _headers(uid: UUID, email: str, org_id: UUID = org_a) -> dict[str, str]:
            tok = _sign_es256(priv, sub=uid, email=email)
            return {
                "Authorization": f"Bearer {tok}",
                "X-Organization-Id": str(org_id),
            }

        # 1. Client cannot access Reviewer correction, revalidation, approval, or posting
        for method, path, body in (
            ("PATCH", f"/api/v1/bookkeeping/invoices/{inv_id}/correct", {"reason": "x"}),
            ("POST", f"/api/v1/bookkeeping/invoices/{inv_id}/revalidate", None),
            ("POST", f"/api/v1/bookkeeping/invoices/{inv_id}/approve", None),
            ("POST", f"/api/v1/bookkeeping/invoices/{inv_id}/post", {}),
        ):
            res = client.request(
                method, path, headers=_headers(owner_a, "ownera@p6.test"), json=body
            )
            assert res.status_code == 403

        # 2. Unassigned organization (org_b) rejected for Reviewer
        res_unassigned = client.get(
            "/api/v1/bookkeeping/invoices",
            headers=_headers(rev_default, "default@p6.test", org_b),
        )
        assert res_unassigned.status_code == 403

        # 3. Correction-only Reviewer corrects (not approved); blocked from revalidate/approve/post
        r_corr = client.patch(
            f"/api/v1/bookkeeping/invoices/{inv_id}/correct",
            headers=_headers(rev_correct, "correct@p6.test"),
            json={"party_name": "Vendor One Updated", "reason": "Fix spelling"},
        )
        assert r_corr.status_code == 200
        assert (
            r_corr.json()["workflow_status"]
            != AccountingInvoiceWorkflowStatus.approved.value
        )

        assert (
            client.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/revalidate",
                headers=_headers(rev_correct, "correct@p6.test"),
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/approve",
                headers=_headers(rev_correct, "correct@p6.test"),
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/post",
                headers=_headers(rev_correct, "correct@p6.test"),
                json={},
            ).status_code
            == 403
        )

        # 4. Revalidate-only Reviewer can revalidate and is blocked from correct/approve/post
        r_reval = client.post(
            f"/api/v1/bookkeeping/invoices/{inv_id}/revalidate",
            headers=_headers(rev_revalidate, "reval@p6.test"),
        )
        assert r_reval.status_code == 200
        assert (
            r_reval.json()["workflow_status"]
            != AccountingInvoiceWorkflowStatus.approved.value
        )
        assert (
            client.patch(
                f"/api/v1/bookkeeping/invoices/{inv_id}/correct",
                headers=_headers(rev_revalidate, "reval@p6.test"),
                json={"reason": "no"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/approve",
                headers=_headers(rev_revalidate, "reval@p6.test"),
            ).status_code
            == 403
        )

        # 5. Default Reviewer (permissions=None) can approve, but CANNOT post
        r_def_approve = client.post(
            f"/api/v1/bookkeeping/invoices/{inv_id}/approve",
            headers=_headers(rev_default, "default@p6.test"),
        )
        assert r_def_approve.status_code == 200
        assert (
            r_def_approve.json()["workflow_status"]
            == AccountingInvoiceWorkflowStatus.approved.value
        )
        assert (
            client.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/post",
                headers=_headers(rev_default, "default@p6.test"),
                json={},
            ).status_code
            == 403
        )

        # 6. Approve-only Reviewer cannot post
        assert (
            client.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/post",
                headers=_headers(rev_approve, "approve@p6.test"),
                json={},
            ).status_code
            == 403
        )

        # 7. Posting-only Reviewer posts approved invoice, cannot correct/revalidate/approve
        assert (
            client.patch(
                f"/api/v1/bookkeeping/invoices/{inv_id}/correct",
                headers=_headers(rev_post, "post@p6.test"),
                json={"reason": "no"},
            ).status_code
            == 403
        )
        r_post = client.post(
            f"/api/v1/bookkeeping/invoices/{inv_id}/post",
            headers=_headers(rev_post, "post@p6.test"),
            json={},
        )
        assert r_post.status_code == 200, r_post.text
        assert (
            r_post.json()["invoice"]["workflow_status"]
            == AccountingInvoiceWorkflowStatus.posted.value
        )

        # 8. Suspended and revoked Reviewers are rejected on all endpoints
        await suspend_organization_membership(
            session, target_user_id=rev_default, organization_id=org_a
        )
        session.conn.commit()
        assert (
            client.get(
                "/api/v1/reviews/queue",
                headers=_headers(rev_default, "default@p6.test"),
            ).status_code
            == 403
        )

        await revoke_organization_membership(
            session, target_user_id=rev_approve, organization_id=org_a
        )
        session.conn.commit()
        assert (
            client.get(
                "/api/v1/reviews/queue",
                headers=_headers(rev_approve, "approve@p6.test"),
            ).status_code
            == 403
        )
    finally:
        session.conn.close()


async def test_phase6_remediation_bypasses_fail_closed_and_cross_org_isolation() -> None:
    """Verify H1, H2, M1, cross-org doc/review/evidence isolation, and queue filters."""
    priv, jwk = _generate_ec_keypair()
    session = _new_phase6_session()
    org_a, org_b, owner_a, inv_id = await _seed_org_and_users(session)
    org_c = uuid4()
    now = datetime.now(UTC)
    session.conn.execute(
        "INSERT INTO clients (id, name, gstin, state_code, business_type, "
        "filing_frequency, is_active, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (
            str(org_c),
            "Org Gamma",
            _gstin("27AABCC3333H1Z"),
            "27",
            "pvt_ltd",
            "monthly",
            now.isoformat(),
            now.isoformat(),
        ),
    )

    rev_correct = uuid4()
    rev_approve = uuid4()
    rev_post = uuid4()
    for uid, email, perms in (
        (rev_correct, "h1correct@p6.test", [ReviewerPermission.review_correct]),
        (rev_approve, "h1approve@p6.test", [ReviewerPermission.review_approve]),
        (rev_post, "h2post@p6.test", [ReviewerPermission.accounting_post]),
    ):
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
            "is_active, created_at, updated_at) VALUES (?, NULL, 'reviewer', 'Rev', ?, 1, ?, ?)",
            (str(uid), email, now.isoformat(), now.isoformat()),
        )
        await create_organization_membership(
            session,
            user_id=uid,
            organization_id=org_a,
            role=BusinessRole.reviewer,
            permissions=perms,
            granted_by=owner_a,
        )
    # Give rev_correct a Reviewer membership in org_b too (not org_c)
    await create_organization_membership(
        session,
        user_id=rev_correct,
        organization_id=org_b,
        role=BusinessRole.reviewer,
        permissions=[ReviewerPermission.review_correct],
        granted_by=owner_a,
    )

    # Seed document, party with opening balance, bookkeeping reviews, and shared reviews in org_a
    doc_a = uuid4()
    session.conn.execute(
        "INSERT INTO documents (id, organization_id, client_uploaded_by, client_uploader_role, "
        "kind, storage_path, status, original_filename, content_type, size_bytes, "
        "uploaded_at, created_at, updated_at) VALUES (?, ?, ?, 'client', 'invoice', "
        "'org_a/bill.pdf', 'uploaded', 'bill.pdf', 'application/pdf', 1024, ?, ?, ?)",
        (
            str(doc_a),
            str(org_a),
            str(owner_a),
            now.isoformat(),
            now.isoformat(),
            now.isoformat(),
        ),
    )
    party_a = uuid4()
    session.conn.execute(
        "INSERT INTO accounting_parties (id, organization_id, party_type, name, "
        "normalized_name, state_code, opening_balance, opening_balance_side, "
        "opening_balance_currency, opening_balance_date, is_active, created_at, updated_at) "
        "VALUES (?, ?, 'supplier', 'OB Vendor', 'ob vendor', '27', 500.00, 'credit', "
        "'INR', ?, 1, ?, ?)",
        (str(party_a), str(org_a), now.date().isoformat(), now.isoformat(), now.isoformat()),
    )
    bk_rev_1 = uuid4()
    bk_rev_2 = uuid4()
    for rid, rev_kind in (
        (bk_rev_1, "validation_exception"),
        (bk_rev_2, "duplicate_resolution"),
    ):
        session.conn.execute(
            "INSERT INTO bookkeeping_review_items (id, organization_id, entity_type, entity_id, "
            "kind, summary, suggested_action, status, created_at, updated_at) "
            "VALUES (?, ?, 'accounting_invoice', ?, ?, 'Check GST', "
            "'review_and_decide', 'pending', ?, ?)",
            (str(rid), str(org_a), str(inv_id), rev_kind, now.isoformat(), now.isoformat()),
        )
    sh_rev_assigned = uuid4()
    sh_rev_completed = uuid4()
    sh_rev_other_pending = uuid4()
    session.conn.execute(
        "INSERT INTO review_items (id, organization_id, kind, action_type, entity_type, "
        "entity_id, status, review_category, risk_level, title, summary, suggested_action, "
        "evidence, proposed_payload, proposed_version, proposed_payload_hash, "
        "assigned_reviewer_id, created_at, updated_at) "
        "VALUES (?, ?, 'bookkeeping', 'bookkeeping.post_invoice', 'accounting_invoice', ?, "
        "'pending', 'invoice_approval', 'high', 'Assigned Pending Review', 'Summary', 'Approve', "
        "'{}', '{}', 1, 'hash1', ?, ?, ?)",
        (
            str(sh_rev_assigned),
            str(org_a),
            str(inv_id),
            str(rev_approve),
            now.isoformat(),
            now.isoformat(),
        ),
    )
    session.conn.execute(
        "INSERT INTO review_items (id, organization_id, kind, action_type, entity_type, "
        "entity_id, status, review_category, risk_level, title, summary, suggested_action, "
        "evidence, proposed_payload, proposed_version, proposed_payload_hash, decided_by, "
        "decided_at, created_at, updated_at) "
        "VALUES (?, ?, 'bookkeeping', 'bookkeeping.post_invoice', 'accounting_invoice', ?, "
        "'approved', 'invoice_approval', 'high', 'Completed Approved Review', 'Summary', "
        "'Approve', '{}', '{}', 1, 'hash2', ?, ?, ?, ?)",
        (
            str(sh_rev_completed),
            str(org_a),
            str(inv_id),
            str(rev_approve),
            now.isoformat(),
            now.isoformat(),
            now.isoformat(),
        ),
    )
    session.conn.execute(
        "INSERT INTO review_items (id, organization_id, kind, action_type, entity_type, "
        "entity_id, status, review_category, risk_level, title, summary, suggested_action, "
        "evidence, proposed_payload, proposed_version, proposed_payload_hash, "
        "created_at, updated_at) "
        "VALUES (?, ?, 'bookkeeping', 'bookkeeping.post_invoice', 'accounting_invoice', ?, "
        "'pending', 'invoice_approval', 'high', 'Other Pending Review', 'Summary', "
        "'Approve', '{}', '{}', 1, 'hash3', ?, ?)",
        (
            str(sh_rev_other_pending),
            str(org_a),
            str(uuid4()),
            now.isoformat(),
            now.isoformat(),
        ),
    )
    session.conn.commit()

    client = _build_prod_client(session, jwk=jwk)

    try:
        def _headers(uid: UUID, email: str, org_id: UUID | None = org_a) -> dict[str, str]:
            tok = _sign_es256(priv, sub=uid, email=email)
            hdrs = {"Authorization": f"Bearer {tok}"}
            if org_id is not None:
                hdrs["X-Organization-Id"] = str(org_id)
            return hdrs

        # H1: /bookkeeping/reviews/{id}/decide requires review.approve for approved/modified
        assert (
            client.post(
                f"/api/v1/bookkeeping/reviews/{bk_rev_1}/decide",
                headers=_headers(rev_correct, "h1correct@p6.test"),
                json={"status": "approved", "notes": "bypass attempt"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/bookkeeping/reviews/{bk_rev_1}/decide",
                headers=_headers(rev_correct, "h1correct@p6.test"),
                json={"status": "modified", "notes": "bypass attempt"},
            ).status_code
            == 403
        )
        # Rejection remains permitted for Reviewer
        assert (
            client.post(
                f"/api/v1/bookkeeping/reviews/{bk_rev_1}/decide",
                headers=_headers(rev_correct, "h1correct@p6.test"),
                json={"status": "rejected", "notes": "reject ok"},
            ).status_code
            == 200
        )
        # review.approve Reviewer can approve via /bookkeeping/reviews/{id}/decide
        assert (
            client.post(
                f"/api/v1/bookkeeping/reviews/{bk_rev_2}/decide",
                headers=_headers(rev_approve, "h1approve@p6.test"),
                json={"status": "approved", "notes": "approved"},
            ).status_code
            == 200
        )
        # /reviews/{id}/decide also enforces review.approve for approved
        assert (
            client.post(
                f"/api/v1/reviews/{sh_rev_assigned}/decide",
                headers=_headers(rev_correct, "h1correct@p6.test"),
                json={"status": "approved", "decision": {"notes": "bypass"}},
            ).status_code
            == 403
        )

        # Approval does NOT automatically post accounting entries
        r_inv_approve = client.post(
            f"/api/v1/bookkeeping/invoices/{inv_id}/approve",
            headers=_headers(rev_approve, "h1approve@p6.test"),
        )
        assert r_inv_approve.status_code == 200, r_inv_approve.text
        assert r_inv_approve.json()["workflow_status"] == "approved"
        assert r_inv_approve.json()["posted_journal_id"] is None

        # H2: post-opening-balance & journal reverse require accounting.post
        assert (
            client.post(
                f"/api/v1/bookkeeping/parties/{party_a}/post-opening-balance",
                headers=_headers(rev_approve, "h1approve@p6.test"),
            ).status_code
            == 403
        )
        r_ob = client.post(
            f"/api/v1/bookkeeping/parties/{party_a}/post-opening-balance",
            headers=_headers(rev_post, "h2post@p6.test"),
        )
        assert r_ob.status_code == 200, r_ob.text
        journal_id = r_ob.json()["id"]

        assert (
            client.post(
                f"/api/v1/bookkeeping/journals/{journal_id}/reverse",
                headers=_headers(rev_approve, "h1approve@p6.test"),
                json={"reversal_date": now.date().isoformat(), "reason": "no post perm"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/bookkeeping/journals/{journal_id}/reverse",
                headers=_headers(rev_post, "h2post@p6.test"),
                json={"reversal_date": now.date().isoformat(), "reason": "valid reversal"},
            ).status_code
            == 200
        )

        # M1: Missing X-Organization-Id (active_membership is None) fails closed even with query org
        assert (
            client.post(
                f"/api/v1/bookkeeping/invoices/{inv_id}/post?organization_id={org_a}",
                headers=_headers(rev_post, "h2post@p6.test", org_id=None),
                json={},
            ).status_code
            == 403
        )

        # Cross-org document, review detail, and evidence isolation
        assert (
            client.get(
                f"/api/v1/documents/{doc_a}",
                headers=_headers(rev_correct, "h1correct@p6.test", org_id=org_b),
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/v1/reviews/{sh_rev_assigned}/detail",
                headers=_headers(rev_correct, "h1correct@p6.test", org_id=org_b),
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/v1/reviews/{sh_rev_assigned}/evidence",
                headers=_headers(rev_correct, "h1correct@p6.test", org_id=org_b),
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/v1/documents/{doc_a}",
                headers=_headers(rev_correct, "h1correct@p6.test", org_id=org_c),
            ).status_code
            == 403
        )

        # My Assignments & Completed Reviews filtering
        r_assigned = client.get(
            "/api/v1/reviews/queue?assigned_to_me=true",
            headers=_headers(rev_approve, "h1approve@p6.test"),
        )
        assert r_assigned.status_code == 200
        assert [i["id"] for i in r_assigned.json()["items"]] == [str(sh_rev_assigned)]

        r_completed = client.get(
            "/api/v1/reviews/queue?completed_only=true",
            headers=_headers(rev_approve, "h1approve@p6.test"),
        )
        assert r_completed.status_code == 200
        completed_items = r_completed.json()["items"]
        completed_ids = {i["id"] for i in completed_items}
        assert str(sh_rev_completed) in completed_ids
        assert str(sh_rev_other_pending) not in completed_ids
        assert all(
            i["status"]
            in ("approved", "modified", "rejected", "consumed", "expired", "invalidated")
            for i in completed_items
        )
    finally:
        session.conn.close()
