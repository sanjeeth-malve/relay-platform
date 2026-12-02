"""Idempotently create the private Supabase Storage bucket via REST API."""

from __future__ import annotations

import httpx

from backend.core.config import get_settings
from backend.core.logging import redact_secrets


def build_storage_headers(secret_key: str) -> dict[str, str]:
    """Build headers compatible with both sb_secret_ keys and legacy JWT service_role keys.

    Per Supabase API key documentation:
    - New `sb_secret_...` keys are NOT JWTs and must be sent in the `apikey` header only
      (passing them in `Authorization: Bearer` triggers Invalid JWT / 401 errors).
    - Legacy JWT `service_role` keys (`eyJ...`) can also be sent in `Authorization: Bearer`.
    """
    headers = {
        "apikey": secret_key,
        "Content-Type": "application/json",
    }
    if not secret_key.startswith("sb_secret_") and secret_key.count(".") == 2:
        headers["Authorization"] = f"Bearer {secret_key}"
    return headers


def ensure_bucket() -> int:
    settings = get_settings()
    supabase_url = settings.SUPABASE_URL.strip().rstrip("/")
    secret = (
        settings.SUPABASE_SECRET_KEY.get_secret_value().strip()
        if settings.SUPABASE_SECRET_KEY
        else ""
    )
    bucket = settings.STORAGE_BUCKET.strip()

    if not supabase_url or not secret:
        print("FAIL: SUPABASE_URL and SUPABASE_SECRET_KEY must be set in .env/environment.")
        return 1

    endpoint = f"{supabase_url}/storage/v1/bucket"
    headers = build_storage_headers(secret)
    payload = {"id": bucket, "name": bucket, "public": False}

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(endpoint, headers=headers, json=payload)
    except httpx.HTTPError as exc:
        print(
            f"FAIL: Network error calling Supabase Storage ({redact_secrets(str(exc), [secret])})."
        )
        return 1

    body_text = redact_secrets(resp.text, [secret])
    if resp.status_code in (200, 201):
        print(f"PASS: Created private storage bucket '{bucket}'.")
        return 0

    if (
        resp.status_code == 409
        or "already exists" in body_text.lower()
        or "duplicate" in body_text.lower()
    ):
        print(f"PASS: Private storage bucket '{bucket}' already exists.")
        return 0

    print(f"FAIL: Supabase Storage returned HTTP {resp.status_code}: {body_text}")
    return 1


if __name__ == "__main__":
    raise SystemExit(ensure_bucket())
