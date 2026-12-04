"""Tests for health, error envelopes, dev/prod auth, and DB-backed tasks/reviews/SSE."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend.auth.dependencies import (
    DEV_ADMIN_USER_ID,
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
)
from backend.core.config import Settings, get_settings
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.runtime.reviews import create_or_get_review_item
from backend.db.runtime.tasks import record_task_event
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.shared.enums import EventType
from tests.helpers.fake_pg_session import SqliteAsyncSession


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def _seed_dev_db(session: SqliteAsyncSession) -> UUID:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    doc_id = uuid4()
    await session.execute(
        sa.insert(clients_table).values(
            id=DEV_ORGANIZATION_ID,
            name="Sharma Traders Pvt Ltd",
            gstin=_gstin("29AABCS1429B1Z"),
            state_code="29",
            business_type="pvt_ltd",
            filing_frequency="monthly",
            is_active=True,
            created_at=now,
            updated_at=now,
        )
    )
    await session.execute(
        sa.insert(user_profiles_table).values(
            [
                {
                    "id": DEV_CLIENT_USER_ID,
                    "organization_id": DEV_ORGANIZATION_ID,
                    "role": "client",
                    "display_name": "Dev Client",
                    "email": "client@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": DEV_REVIEWER_USER_ID,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Dev Reviewer",
                    "email": "reviewer@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": DEV_ADMIN_USER_ID,
                    "organization_id": None,
                    "role": "admin",
                    "display_name": "Dev Admin",
                    "email": "admin@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await session.execute(
        sa.insert(documents_table).values(
            id=doc_id,
            organization_id=DEV_ORGANIZATION_ID,
            client_uploaded_by=DEV_CLIENT_USER_ID,
            client_uploader_role="client",
            kind="invoice",
            storage_path=f"relay_sanjeet/{DEV_ORGANIZATION_ID}/{doc_id}/sample.png",
            status="uploaded",
            original_filename="sample.png",
            content_type="image/png",
            size_bytes=512,
            uploaded_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()
    return doc_id


def _db_client(session: SqliteAsyncSession) -> TestClient:
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


def test_health_endpoint(client: TestClient) -> None:
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "auth_mode": "dev", "llm_mode": "fake"}


async def test_error_envelope_for_404_and_422() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_dev_db(session)
        http = _db_client(session)

        not_found = http.get(f"/api/v1/tasks/{uuid4()}")
        assert not_found.status_code == 404
        body_404 = not_found.json()
        assert set(body_404.keys()) == {"error"}
        assert body_404["error"]["code"] == "RESOURCE_NOT_FOUND"
        assert isinstance(body_404["error"]["message"], str)
        assert isinstance(body_404["error"]["details"], dict)

        unmatched = http.get("/api/v1/does-not-exist")
        assert unmatched.status_code == 404
        assert unmatched.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

        invalid = http.post(
            "/api/v1/tasks",
            json={"type": "invalid_type", "idempotency_key": ""},
        )
        assert invalid.status_code == 422
        body_422 = invalid.json()
        assert body_422["error"]["code"] == "VALIDATION_ERROR"
        assert "errors" in body_422["error"]["details"]
    finally:
        await session.close()


def test_auth_me_dev_role_switching_and_prod_501(client: TestClient) -> None:
    default_me = client.get("/api/v1/auth/me")
    assert default_me.status_code == 200
    assert default_me.json()["role"] == "client"
    assert default_me.json()["client"]["name"] == "Sharma Traders Pvt Ltd"

    reviewer_me = client.get("/api/v1/auth/me", headers={"X-Dev-Role": "reviewer"})
    assert reviewer_me.status_code == 200
    assert reviewer_me.json()["role"] == "reviewer"

    prod_settings = Settings(AUTH_MODE="prod", LLM_MODE="fake", _env_file=None)
    prod_app = create_app(settings=prod_settings)
    prod_app.dependency_overrides[get_settings] = lambda: prod_settings
    prod_client = TestClient(prod_app)
    prod_resp = prod_client.get("/api/v1/auth/me")
    assert prod_resp.status_code == 503
    assert prod_resp.json()["error"]["code"] == "SERVICE_UNAVAILABLE"

    configured_prod_settings = Settings(
        AUTH_MODE="prod",
        SUPABASE_URL="https://projref.supabase.co",
        LLM_MODE="fake",
        _env_file=None,
    )
    configured_prod_app = create_app(settings=configured_prod_settings)
    configured_prod_app.dependency_overrides[get_settings] = lambda: configured_prod_settings
    configured_prod_client = TestClient(configured_prod_app)
    unauth_resp = configured_prod_client.get("/api/v1/auth/me")
    assert unauth_resp.status_code == 401
    assert unauth_resp.json()["error"]["code"] == "UNAUTHORIZED"


async def test_tasks_create_idempotency_list_get_cancel() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        doc_id = await _seed_dev_db(session)
        http = _db_client(session)

        payload = {
            "type": "monthly_close",
            "message": "Close Dec 2026",
            "document_ids": [str(doc_id)],
            "idempotency_key": "idem-key-001",
        }
        first = http.post("/api/v1/tasks", json=payload)
        assert first.status_code == 202
        first_body = first.json()
        assert first_body["status"] == "queued"

        second = http.post("/api/v1/tasks", json=payload)
        assert second.status_code == 202
        assert second.json()["id"] == first_body["id"]

        different_payload = {
            **payload,
            "message": "Different message with same idempotency_key",
        }
        mismatch = http.post("/api/v1/tasks", json=different_payload)
        assert mismatch.status_code == 409
        assert mismatch.json()["error"]["code"] == "CONFLICT"

        listing = http.get("/api/v1/tasks")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1

        fetched = http.get(f"/api/v1/tasks/{first_body['id']}")
        assert fetched.status_code == 200
        assert fetched.json()["id"] == first_body["id"]

        cancelled = http.post(f"/api/v1/tasks/{first_body['id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"

        conflict = http.post(f"/api/v1/tasks/{first_body['id']}/cancel")
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "CONFLICT"
    finally:
        await session.close()


def _parse_sse_frames(raw_text: str) -> list[dict[str, str]]:
    frames: list[dict[str, str]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        frame: dict[str, str] = {}
        for line in block.splitlines():
            key, _, val = line.partition(":")
            frame[key.strip()] = val.strip()
        frames.append(frame)
    return frames


async def test_sse_events_emit_ordered_ids_and_resume_with_last_event_id() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        doc_id = await _seed_dev_db(session)
        http = _db_client(session)

        created = http.post(
            "/api/v1/tasks",
            json={
                "type": "monthly_close",
                "message": "Close 2026-11",
                "document_ids": [str(doc_id)],
                "idempotency_key": "sse-test-1",
            },
        )
        assert created.status_code == 202
        task_id = UUID(created.json()["id"])

        async with session.begin():
            await record_task_event(
                session,
                organization_id=DEV_ORGANIZATION_ID,
                task_id=task_id,
                event_type=EventType.plan_created,
                event_subtype="plan.created",
                data={"steps": 6},
            )
            await record_task_event(
                session,
                organization_id=DEV_ORGANIZATION_ID,
                task_id=task_id,
                event_type=EventType.agent_started,
                event_subtype="agent.started",
                data={"agent": "bookkeeping"},
            )
            await record_task_event(
                session,
                organization_id=DEV_ORGANIZATION_ID,
                task_id=task_id,
                event_type=EventType.output_ready,
                event_subtype="output.ready",
                data={"summary": "ready"},
            )

        resp = http.get(f"/api/v1/tasks/{task_id}/events")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")

        frames = _parse_sse_frames(resp.text)
        ids = [int(frame["id"]) for frame in frames]
        events = [frame["event"] for frame in frames]
        assert ids == sorted(ids)
        assert events == [
            "task.status",
            "task.status",
            "plan.created",
            "agent.started",
            "output.ready",
        ]
        first_payload = json.loads(frames[0]["data"])
        assert first_payload["task_id"] == str(task_id)

        cutoff = str(ids[2])
        resumed = http.get(
            f"/api/v1/tasks/{task_id}/events",
            headers={"Last-Event-ID": cutoff},
        )
        assert resumed.status_code == 200
        resumed_frames = _parse_sse_frames(resumed.text)
        assert [int(frame["id"]) for frame in resumed_frames] == ids[3:]
    finally:
        await session.close()


async def test_reviews_routes_and_role_gate() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        doc_id = await _seed_dev_db(session)
        http = _db_client(session)

        task_resp = http.post(
            "/api/v1/tasks",
            json={
                "type": "monthly_close",
                "message": "Close 2026-11",
                "document_ids": [str(doc_id)],
                "idempotency_key": "rev-route-1",
            },
        )
        task_id = UUID(task_resp.json()["id"])

        async with session.begin():
            rev_row, _ = await create_or_get_review_item(
                session,
                organization_id=DEV_ORGANIZATION_ID,
                action_type="bookkeeping.override_exception",
                entity_type="client_period",
                entity_id=uuid4(),
                kind="gstin_mismatch",
                summary="Supplier GSTIN state differs from invoice text.",
                evidence={"extracted_gstin": "29ABCDE1234F1Z5"},
                suggested_action="Approve override or mark invalid.",
                proposed_payload={"invoice_no": "INV-1", "total": "1180.00"},
                requested_by=DEV_CLIENT_USER_ID,
                task_id=task_id,
            )
        review_id = str(rev_row["id"])

        listing = http.get("/api/v1/reviews")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1

        fetched = http.get(f"/api/v1/reviews/{review_id}")
        assert fetched.status_code == 200
        assert fetched.json()["status"] == "pending"

        forbidden = http.post(
            f"/api/v1/reviews/{review_id}/decide",
            json={"status": "approved", "decision": {"note": "looks good"}},
        )
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "FORBIDDEN"

        decided = http.post(
            f"/api/v1/reviews/{review_id}/decide",
            headers={"X-Dev-Role": "reviewer"},
            json={"status": "approved", "decision": {"note": "verified invoice"}},
        )
        assert decided.status_code == 200
        assert decided.json()["status"] == "approved"

        already_decided = http.post(
            f"/api/v1/reviews/{review_id}/decide",
            headers={"X-Dev-Role": "reviewer"},
            json={"status": "rejected"},
        )
        assert already_decided.status_code == 409
    finally:
        await session.close()
