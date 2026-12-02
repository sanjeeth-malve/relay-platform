"""Tests for health, error envelopes, dev/prod auth, typed stub routes, and SSE."""

from __future__ import annotations

import json
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.stubs.fixtures import DOC_INVOICE_ID, REVIEW_SAMPLE_ID, TASK_SAMPLE_ID
from backend.core.config import Settings, get_settings
from backend.main import create_app


def test_health_endpoint(client: TestClient) -> None:
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "auth_mode": "dev", "llm_mode": "fake"}


def test_error_envelope_for_404_and_422(client: TestClient) -> None:
    not_found = client.get(f"/api/v1/tasks/{uuid4()}")
    assert not_found.status_code == 404
    body_404 = not_found.json()
    assert set(body_404.keys()) == {"error"}
    assert body_404["error"]["code"] == "RESOURCE_NOT_FOUND"
    assert isinstance(body_404["error"]["message"], str)
    assert isinstance(body_404["error"]["details"], dict)

    unmatched = client.get("/api/v1/does-not-exist")
    assert unmatched.status_code == 404
    assert unmatched.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

    invalid = client.post(
        "/api/v1/tasks",
        json={"type": "invalid_type", "idempotency_key": ""},
    )
    assert invalid.status_code == 422
    body_422 = invalid.json()
    assert body_422["error"]["code"] == "VALIDATION_ERROR"
    assert "errors" in body_422["error"]["details"]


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
    assert prod_resp.status_code == 501
    assert prod_resp.json()["error"]["code"] == "NOT_IMPLEMENTED"


def test_documents_stub_routes(client: TestClient) -> None:
    upload = client.post(
        "/api/v1/documents",
        data={"kind": "invoice"},
        files={"file": ("bill.jpg", b"fake-image-bytes", "image/jpeg")},
    )
    assert upload.status_code == 201
    doc = upload.json()
    assert doc["kind"] == "invoice"
    assert doc["status"] == "uploaded"
    assert doc["storage_path"].startswith(f"relay_dev/{doc['client_id']}/{doc['id']}/")
    assert doc["original_filename"] == "bill.jpg"
    assert doc["content_type"] == "image/jpeg"
    assert doc["size_bytes"] == len(b"fake-image-bytes")
    assert doc["uploaded_at"] is not None
    assert doc["download_url"] is None

    listing = client.get("/api/v1/documents?limit=10&offset=0")
    assert listing.status_code == 200
    assert listing.json()["total"] >= 3

    fetched = client.get(f"/api/v1/documents/{DOC_INVOICE_ID}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == str(DOC_INVOICE_ID)


def test_tasks_create_idempotency_list_get_cancel(client: TestClient) -> None:
    payload = {
        "type": "monthly_close",
        "message": "Close Dec 2026",
        "document_ids": [str(DOC_INVOICE_ID)],
        "idempotency_key": "idem-key-001",
    }
    first = client.post("/api/v1/tasks", json=payload)
    assert first.status_code == 202
    first_body = first.json()
    assert first_body["status"] == "queued"

    second = client.post("/api/v1/tasks", json=payload)
    assert second.status_code == 202
    assert second.json()["id"] == first_body["id"]

    different_payload = {
        **payload,
        "message": "Different message with same idempotency_key",
    }
    mismatch = client.post("/api/v1/tasks", json=different_payload)
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "CONFLICT"

    listing = client.get("/api/v1/tasks")
    assert listing.status_code == 200
    assert listing.json()["total"] >= 2

    fetched = client.get(f"/api/v1/tasks/{first_body['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == first_body["id"]

    cancelled = client.post(f"/api/v1/tasks/{first_body['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    conflict = client.post(f"/api/v1/tasks/{first_body['id']}/cancel")
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "CONFLICT"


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


def test_sse_events_emit_ordered_ids_and_resume_with_last_event_id(client: TestClient) -> None:
    resp = client.get(f"/api/v1/tasks/{TASK_SAMPLE_ID}/events")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    frames = _parse_sse_frames(resp.text)
    ids = [int(frame["id"]) for frame in frames]
    events = [frame["event"] for frame in frames]
    assert ids == [1, 2, 3, 4, 5, 6, 7, 8]
    assert events == [
        "task.status",
        "plan.created",
        "agent.started",
        "tool.started",
        "tool.completed",
        "review.required",
        "agent.completed",
        "output.ready",
    ]
    first_payload = json.loads(frames[0]["data"])
    assert first_payload["task_id"] == str(TASK_SAMPLE_ID)

    resumed = client.get(
        f"/api/v1/tasks/{TASK_SAMPLE_ID}/events",
        headers={"Last-Event-ID": "5"},
    )
    assert resumed.status_code == 200
    resumed_frames = _parse_sse_frames(resumed.text)
    assert [int(frame["id"]) for frame in resumed_frames] == [6, 7, 8]


def test_reviews_stub_routes_and_role_gate(client: TestClient) -> None:
    listing = client.get("/api/v1/reviews")
    assert listing.status_code == 200
    assert listing.json()["total"] == 1

    fetched = client.get(f"/api/v1/reviews/{REVIEW_SAMPLE_ID}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "pending"

    forbidden = client.post(
        f"/api/v1/reviews/{REVIEW_SAMPLE_ID}/decide",
        json={"status": "approved", "decision": {"note": "looks good"}},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"

    decided = client.post(
        f"/api/v1/reviews/{REVIEW_SAMPLE_ID}/decide",
        headers={"X-Dev-Role": "reviewer"},
        json={"status": "approved", "decision": {"note": "verified invoice"}},
    )
    assert decided.status_code == 200
    assert decided.json()["status"] == "approved"

    already_decided = client.post(
        f"/api/v1/reviews/{REVIEW_SAMPLE_ID}/decide",
        headers={"X-Dev-Role": "reviewer"},
        json={"status": "rejected"},
    )
    assert already_decided.status_code == 409
