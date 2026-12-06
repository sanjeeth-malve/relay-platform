"""Offline unit tests for Phase 10.4 Supabase Storage backup, verification, and restore."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from backend.core.config import Settings
from backend.integrations.supabase_storage import (
    StorageConfigurationError,
    StorageDownloadError,
    StorageListError,
    StorageUploadError,
    SupabaseStorageClient,
)
from scripts import backup_storage as backup_storage_mod
from scripts import restore_storage as restore_storage_mod
from scripts.backup_storage import (
    StorageInventoryItem,
    decrypt_bytes,
    run_storage_backup,
    verify_storage_backup,
)
from scripts.restore_storage import (
    ALLOWED_ORIGINS_ENV_VAR,
    run_storage_restore,
    validate_restore_target,
)

ENC_KEY = "Phase10_Storage_Drill_Key_123456"


def _make_settings(
    *, bucket: str = "documents", url: str = "https://mockproj.supabase.co"
) -> Settings:
    return Settings(
        AUTH_MODE="prod",
        SUPABASE_URL=url,
        SUPABASE_SECRET_KEY="sb_secret_mock_storage_test_key",
        STORAGE_BUCKET=bucket,
        _env_file=None,
    )


def _doc_item(
    schema: str, org_id: str, doc_id: str, filename: str, content: bytes, ct: str
) -> StorageInventoryItem:
    return StorageInventoryItem(
        storage_path=f"{schema}/{org_id}/{doc_id}/{filename}",
        source_table="documents",
        record_id=doc_id,
        organization_id=org_id,
        user_id=None,
        content_type=ct,
        db_size_bytes=len(content),
    )


async def test_storage_backup_verify_and_isolated_restore_roundtrip(tmp_path: Path) -> None:
    schema = "relay_prod"
    org_id = str(uuid4())
    doc1 = str(uuid4())
    doc2 = str(uuid4())
    pdf_bytes = b"%PDF-1.7\nhello-invoice"
    png_bytes = b"\x89PNG\r\n\x1a\nlogo-bytes"

    item1 = _doc_item(schema, org_id, doc1, "invoice.pdf", pdf_bytes, "application/pdf")
    item2 = _doc_item(schema, org_id, doc2, "receipt.png", png_bytes, "image/png")

    source_objects = {
        item1.storage_path: (pdf_bytes, "application/pdf"),
        item2.storage_path: (png_bytes, "image/png"),
    }
    target_store: dict[str, tuple[bytes, str]] = {}

    def _source_handler(req: httpx.Request) -> httpx.Response:
        for path, (blob, ct) in source_objects.items():
            if req.url.path.endswith(f"/{path}"):
                return httpx.Response(200, content=blob, headers={"content-type": ct})
        return httpx.Response(404, text="Not found")

    def _target_handler(req: httpx.Request) -> httpx.Response:
        prefix = "/storage/v1/object/authenticated/isolated_bucket/"
        upload_prefix = "/storage/v1/object/isolated_bucket/"
        if req.method == "POST" and req.url.path.startswith(upload_prefix):
            obj_path = req.url.path[len(upload_prefix) :]
            if req.headers.get("x-upsert") != "true" and obj_path in target_store:
                return httpx.Response(409, text="Object already exists")
            target_store[obj_path] = (req.content, req.headers.get("content-type", ""))
            return httpx.Response(200, json={"Key": obj_path})
        if req.method == "GET" and req.url.path.startswith(prefix):
            obj_path = req.url.path[len(prefix) :]
            if obj_path not in target_store:
                return httpx.Response(404, text="Not found")
            blob, ct = target_store[obj_path]
            return httpx.Response(200, content=blob, headers={"content-type": ct})
        return httpx.Response(404, text="Unexpected")

    backup_dir = tmp_path / "backup"
    src_client = SupabaseStorageClient(
        _make_settings(), transport=httpx.MockTransport(_source_handler)
    )
    summary = await run_storage_backup(
        inventory=[item1, item2],
        storage_client=src_client,
        output_dir=backup_dir,
        bucket="documents",
        schema=schema,
        encryption_key=ENC_KEY,
    )
    assert summary.downloaded == 2
    assert not summary.has_integrity_failures

    verify_report = verify_storage_backup(
        backup_dir, encryption_key=ENC_KEY, expected_schema=schema
    )
    assert verify_report.ok
    assert verify_report.verified_objects == 2
    assert verify_report.to_dict()["ok"] is True
    assert "STORAGE_VERIFY_PASS" in verify_report.format_text()

    tgt_client = SupabaseStorageClient(
        _make_settings(bucket="isolated_bucket", url="https://isolated.supabase.co"),
        transport=httpx.MockTransport(_target_handler),
    )
    restore_res = await run_storage_restore(
        backup_dir=backup_dir,
        target_url="https://isolated.supabase.co",
        target_bucket="isolated_bucket",
        target_secret_key="sb_secret_target_test_key",
        encryption_key=ENC_KEY,
        storage_client=tgt_client,
        configured_supabase_url="https://mockproj.supabase.co",
        allowed_origins="https://isolated.supabase.co",
    )
    assert restore_res.ok
    assert restore_res.restored == 2
    assert restore_res.verified_restored == 2
    assert target_store[item1.storage_path] == (pdf_bytes, "application/pdf")
    assert target_store[item2.storage_path] == (png_bytes, "image/png")


async def test_interrupted_backup_persists_manifest_and_resumes_safely(tmp_path: Path) -> None:
    schema = "relay_prod"
    org_id = str(uuid4())
    item1 = _doc_item(schema, org_id, str(uuid4()), "one.pdf", b"%PDF-1", "application/pdf")
    item2 = _doc_item(schema, org_id, str(uuid4()), "two.pdf", b"%PDF-2", "application/pdf")

    download_calls: list[str] = []
    fail_second = True

    def _handler(req: httpx.Request) -> httpx.Response:
        download_calls.append(req.url.path)
        if req.url.path.endswith("/one.pdf"):
            return httpx.Response(
                200, content=b"%PDF-1", headers={"content-type": "application/pdf"}
            )
        if req.url.path.endswith("/two.pdf"):
            if fail_second:
                raise httpx.ReadTimeout("Simulated mid-run interruption")
            return httpx.Response(
                200, content=b"%PDF-2", headers={"content-type": "application/pdf"}
            )
        return httpx.Response(404)

    backup_dir = tmp_path / "backup_resume"
    client = SupabaseStorageClient(_make_settings(), transport=httpx.MockTransport(_handler))

    first = await run_storage_backup(
        inventory=[item1, item2],
        storage_client=client,
        output_dir=backup_dir,
        bucket="documents",
        schema=schema,
        encryption_key=ENC_KEY,
    )
    assert first.downloaded == 1
    assert first.missing_objects == [item2.storage_path]
    # Manifest was persisted incrementally after item1 succeeded
    manifest_mid = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    assert item1.storage_path in manifest_mid["objects"]

    fail_second = False
    download_calls.clear()
    resumed = await run_storage_backup(
        inventory=[item1, item2],
        storage_client=client,
        output_dir=backup_dir,
        bucket="documents",
        schema=schema,
        encryption_key=ENC_KEY,
    )
    assert resumed.skipped_existing == 1
    assert resumed.downloaded == 1
    assert not resumed.has_integrity_failures
    assert len(download_calls) == 1
    assert download_calls[0].endswith("/two.pdf")


async def test_verify_detects_corruption_wrong_key_missing_duplicate_invalid_and_checksum(
    tmp_path: Path,
) -> None:
    schema = "relay_prod"
    org_id = str(uuid4())
    item = _doc_item(schema, org_id, str(uuid4()), "doc.pdf", b"%PDF-valid-data", "application/pdf")

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/doc.pdf"):
            return httpx.Response(
                200, content=b"%PDF-valid-data", headers={"content-type": "application/pdf"}
            )
        return httpx.Response(404)

    backup_dir = tmp_path / "verify_cases"
    client = SupabaseStorageClient(_make_settings(), transport=httpx.MockTransport(_handler))
    await run_storage_backup(
        inventory=[item],
        storage_client=client,
        output_dir=backup_dir,
        bucket="documents",
        schema=schema,
        encryption_key=ENC_KEY,
    )

    # 1. Wrong encryption key
    wrong_key_report = verify_storage_backup(
        backup_dir, encryption_key="Wrong_Encryption_Key_999999"
    )
    assert not wrong_key_report.ok
    assert wrong_key_report.decryption_failures == [item.storage_path]

    # 2. Corrupted encrypted object (tampered bytes)
    enc_file = backup_dir / "objects" / f"{item.storage_path}.enc"
    original_enc = enc_file.read_bytes()
    tampered = original_enc[:-1] + bytes([original_enc[-1] ^ 0xFF])
    enc_file.write_bytes(tampered)
    corrupt_report = verify_storage_backup(backup_dir, encryption_key=ENC_KEY)
    assert not corrupt_report.ok
    assert corrupt_report.encrypted_hash_mismatches == [item.storage_path]

    # If encrypted hash matches tampered bytes, AEAD decryption still fails
    manifest_path = backup_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["objects"][item.storage_path]["encrypted_sha256"] = hashlib.sha256(
        tampered
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    aead_fail = verify_storage_backup(backup_dir, encryption_key=ENC_KEY)
    assert not aead_fail.ok
    assert aead_fail.decryption_failures == [item.storage_path]

    # 3. Wrong plaintext checksum in manifest
    enc_file.write_bytes(original_enc)
    manifest["objects"][item.storage_path]["encrypted_sha256"] = hashlib.sha256(
        original_enc
    ).hexdigest()
    manifest["objects"][item.storage_path]["plaintext_sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    bad_plain_sha = verify_storage_backup(backup_dir, encryption_key=ENC_KEY)
    assert not bad_plain_sha.ok
    assert bad_plain_sha.plaintext_hash_mismatches == [item.storage_path]

    # 4. Missing encrypted file + unreferenced file on disk
    manifest["objects"][item.storage_path]["plaintext_sha256"] = hashlib.sha256(
        decrypt_bytes(original_enc, ENC_KEY)
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    enc_file.unlink()
    extra_enc = backup_dir / "objects" / f"{schema}/{org_id}/{uuid4()}/orphan.enc"
    extra_enc.parent.mkdir(parents=True, exist_ok=True)
    extra_enc.write_bytes(original_enc)
    missing_report = verify_storage_backup(backup_dir, encryption_key=ENC_KEY)
    assert not missing_report.ok
    assert missing_report.missing_files == [item.storage_path]
    assert len(missing_report.unreferenced_files) == 1

    # 5. Duplicate JSON key and invalid storage path
    raw_dup = (
        '{"schema": "relay_prod", "bucket": "documents", "object_count": 2, "objects": {'
        '"relay_prod/bad/../path": {"storage_path": "relay_prod/bad/../path", '
        '"encrypted_relpath": "objects/x.enc", "encrypted_sha256": "a", '
        '"plaintext_sha256": "b", "downloaded_size_bytes": 5}, '
        '"relay_prod/bad/../path": {"storage_path": "relay_prod/bad/../path", '
        '"encrypted_relpath": "objects/x.enc", "encrypted_sha256": "a", '
        '"plaintext_sha256": "b", "downloaded_size_bytes": 5}}}'
    )
    manifest_path.write_text(raw_dup, encoding="utf-8")
    dup_invalid = verify_storage_backup(backup_dir, encryption_key=ENC_KEY)
    assert not dup_invalid.ok
    assert "relay_prod/bad/../path" in dup_invalid.duplicate_entries
    assert "relay_prod/bad/../path" in dup_invalid.invalid_entries


async def test_restore_safety_guards_existing_objects_and_checksum_verification(
    tmp_path: Path,
) -> None:
    schema = "relay_prod"
    org_id = str(uuid4())
    item = _doc_item(schema, org_id, str(uuid4()), "safe.pdf", b"%PDF-safe", "application/pdf")

    def _src_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"%PDF-safe", headers={"content-type": "application/pdf"}
        )

    backup_dir = tmp_path / "restore_guards"
    src_client = SupabaseStorageClient(
        _make_settings(), transport=httpx.MockTransport(_src_handler)
    )
    await run_storage_backup(
        inventory=[item],
        storage_client=src_client,
        output_dir=backup_dir,
        bucket="documents",
        schema=schema,
        encryption_key=ENC_KEY,
    )

    # Empty target URL/bucket rejected
    with pytest.raises(StorageConfigurationError):
        await run_storage_restore(
            backup_dir=backup_dir,
            target_url="",
            target_bucket="isolated",
            target_secret_key="sb_secret_key",
            encryption_key=ENC_KEY,
            configured_supabase_url="https://mockproj.supabase.co",
            allowed_origins="https://isolated.supabase.co",
        )

    # Overwrite without confirmation rejected
    with pytest.raises(StorageConfigurationError):
        await run_storage_restore(
            backup_dir=backup_dir,
            target_url="https://isolated.supabase.co",
            target_bucket="isolated",
            target_secret_key="sb_secret_key",
            encryption_key=ENC_KEY,
            overwrite=True,
            confirm_overwrite=False,
            configured_supabase_url="https://mockproj.supabase.co",
            allowed_origins="https://isolated.supabase.co",
        )

    # Existing destination object is NOT overwritten by default
    target_store: dict[str, tuple[bytes, str]] = {
        item.storage_path: (b"%PDF-existing", "application/pdf")
    }
    corrupt_readback = False

    def _tgt_handler(req: httpx.Request) -> httpx.Response:
        upload_prefix = "/storage/v1/object/isolated/"
        dl_prefix = "/storage/v1/object/authenticated/isolated/"
        if req.method == "POST" and req.url.path.startswith(upload_prefix):
            obj_path = req.url.path[len(upload_prefix) :]
            if req.headers.get("x-upsert") != "true" and obj_path in target_store:
                return httpx.Response(409, text="already exists")
            target_store[obj_path] = (req.content, req.headers.get("content-type", ""))
            return httpx.Response(200, json={"Key": obj_path})
        if req.method == "GET" and req.url.path.startswith(dl_prefix):
            obj_path = req.url.path[len(dl_prefix) :]
            blob, ct = target_store[obj_path]
            if corrupt_readback:
                blob = b"%PDF-tampered-remote"
            return httpx.Response(200, content=blob, headers={"content-type": ct})
        return httpx.Response(404)

    tgt_client = SupabaseStorageClient(
        _make_settings(bucket="isolated", url="https://isolated.supabase.co"),
        transport=httpx.MockTransport(_tgt_handler),
    )

    conflict_res = await run_storage_restore(
        backup_dir=backup_dir,
        target_url="https://isolated.supabase.co",
        target_bucket="isolated",
        target_secret_key="sb_secret_key",
        encryption_key=ENC_KEY,
        storage_client=tgt_client,
        configured_supabase_url="https://mockproj.supabase.co",
        allowed_origins="https://isolated.supabase.co",
    )
    assert not conflict_res.ok
    assert conflict_res.existing_conflicts == [item.storage_path]
    assert target_store[item.storage_path][0] == b"%PDF-existing"

    # Explicit overwrite confirmation succeeds
    overwrite_res = await run_storage_restore(
        backup_dir=backup_dir,
        target_url="https://isolated.supabase.co",
        target_bucket="isolated",
        target_secret_key="sb_secret_key",
        encryption_key=ENC_KEY,
        storage_client=tgt_client,
        overwrite=True,
        confirm_overwrite=True,
        configured_supabase_url="https://mockproj.supabase.co",
        allowed_origins="https://isolated.supabase.co",
    )
    assert overwrite_res.ok
    assert target_store[item.storage_path][0] == b"%PDF-safe"

    # Post-restore checksum mismatch detected
    corrupt_readback = True
    bad_chk_res = await run_storage_restore(
        backup_dir=backup_dir,
        target_url="https://isolated.supabase.co",
        target_bucket="isolated",
        target_secret_key="sb_secret_key",
        encryption_key=ENC_KEY,
        storage_client=tgt_client,
        overwrite=True,
        confirm_overwrite=True,
        configured_supabase_url="https://mockproj.supabase.co",
        allowed_origins="https://isolated.supabase.co",
    )
    assert not bad_chk_res.ok
    assert bad_chk_res.checksum_mismatches == [item.storage_path]
    assert bad_chk_res.count_mismatch is True


async def test_storage_pagination_and_orphaned_object_reporting(tmp_path: Path) -> None:
    schema = "relay_prod"
    org_id = str(uuid4())
    doc_id = str(uuid4())
    referenced = _doc_item(schema, org_id, doc_id, "ref.pdf", b"%PDF-ref", "application/pdf")
    orphan_path_1 = f"{schema}/{org_id}/{uuid4()}/orphan1.pdf"
    orphan_path_2 = f"{schema}/{org_id}/{uuid4()}/orphan2.pdf"

    # Simulate paginated /object/list/documents with folders and limit/offset
    folder_entries = [
        {"name": org_id, "id": None, "metadata": None},
    ]
    org_entries = [
        {"name": doc_id, "id": None, "metadata": None},
        {"name": orphan_path_1.split("/")[2], "id": None, "metadata": None},
        {"name": orphan_path_2.split("/")[2], "id": None, "metadata": None},
    ]
    file_map = {
        f"{schema}/{org_id}/{doc_id}/": [
            {"name": "ref.pdf", "id": "1", "metadata": {"size": 8, "mimetype": "application/pdf"}}
        ],
        f"{schema}/{org_id}/{orphan_path_1.split('/')[2]}/": [
            {
                "name": "orphan1.pdf",
                "id": "2",
                "metadata": {"size": 5, "mimetype": "application/pdf"},
            }
        ],
        f"{schema}/{org_id}/{orphan_path_2.split('/')[2]}/": [
            {
                "name": "orphan2.pdf",
                "id": "3",
                "metadata": {"size": 5, "mimetype": "application/pdf"},
            }
        ],
    }

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path.endswith("/object/list/documents"):
            body = json.loads(req.content.decode("utf-8"))
            prefix = body["prefix"]
            limit = body["limit"]
            offset = body["offset"]
            if prefix == f"{schema}/":
                rows = folder_entries
            elif prefix == f"{schema}/{org_id}/":
                rows = org_entries
            else:
                rows = file_map.get(prefix, [])
            return httpx.Response(200, json=rows[offset : offset + limit])
        if req.method == "GET" and req.url.path.endswith("/ref.pdf"):
            return httpx.Response(
                200, content=b"%PDF-ref", headers={"content-type": "application/pdf"}
            )
        return httpx.Response(404)

    client = SupabaseStorageClient(_make_settings(), transport=httpx.MockTransport(_handler))
    listed = await client.list_objects(prefix=f"{schema}/", page_size=2)
    assert [obj.path for obj in listed] == sorted(
        [referenced.storage_path, orphan_path_1, orphan_path_2]
    )

    backup_dir = tmp_path / "orphan_scan"
    summary = await run_storage_backup(
        inventory=[referenced],
        storage_client=client,
        output_dir=backup_dir,
        bucket="documents",
        schema=schema,
        encryption_key=ENC_KEY,
        enumerate_orphans=True,
    )
    assert summary.downloaded == 1
    assert not summary.has_integrity_failures
    assert summary.orphaned_objects == sorted([orphan_path_1, orphan_path_2])
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["orphaned_object_count"] == 2
    assert manifest["orphaned_objects"] == sorted([orphan_path_1, orphan_path_2])


def test_restore_target_production_protection_and_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_url = "https://prodproj.supabase.co"

    # 1. Production URL rejected even when allowlisted, across URL normalization forms
    for candidate in (
        "https://prodproj.supabase.co",
        "HTTPS://PRODPROJ.SUPABASE.CO/",
        "https://prodproj.supabase.co:443",
        "https://prodproj.supabase.co/storage/v1",
    ):
        with pytest.raises(StorageConfigurationError, match="configured SUPABASE_URL"):
            validate_restore_target(
                target_url=candidate,
                configured_supabase_url=prod_url,
                allowed_origins="https://prodproj.supabase.co,https://isolated.supabase.co",
            )

    # 2. Non-HTTPS remote targets and URL confusion cases rejected
    for unsafe_target in (
        "http://isolated.supabase.co",
        "http://isolated.supabase.co:80",
        "ftp://isolated.supabase.co",
        "https://user:pass@isolated.supabase.co",
        "https://isolated.supabase.co\\@evil.com",
        "https://isolated.supabase.co?foo=bar",
        "https://isolated.supabase.co#frag",
        "https://isolated.supabase.co:",
        "https://is\u00f6lated.supabase.co",
        "https://isolated.supabase.co:8443",
    ):
        with pytest.raises(StorageConfigurationError):
            validate_restore_target(
                target_url=unsafe_target,
                configured_supabase_url=prod_url,
                allowed_origins="https://isolated.supabase.co",
            )

    # 3. Missing, empty, malformed, and non-matching origin allowlists fail closed
    for bad_allowlist in (
        None,
        "",
        "   ",
        "isolated.supabase.co",
        "https://*.supabase.co",
        "http://isolated.supabase.co",
        "https://isolated.supabase.co/path",
        "https://isolated.supabase.co,,https://other.supabase.co",
        "https://user@isolated.supabase.co",
        "https://other.supabase.co",
        "https://isolated.supabase.co.evil.com",
    ):
        with pytest.raises(StorageConfigurationError):
            validate_restore_target(
                target_url="https://isolated.supabase.co",
                configured_supabase_url=prod_url,
                allowed_origins=bad_allowlist,
            )

    # 4. Exact-origin match succeeds (including normalized default port 443)
    url_out, origin_out = validate_restore_target(
        target_url="HTTPS://ISOLATED.SUPABASE.CO:443/",
        configured_supabase_url=prod_url,
        allowed_origins="https://other.supabase.co, https://isolated.supabase.co",
    )
    assert url_out == "HTTPS://ISOLATED.SUPABASE.CO:443"
    assert origin_out == ("https", "isolated.supabase.co", 443)

    # 5. Env var integration check
    monkeypatch.setenv(ALLOWED_ORIGINS_ENV_VAR, "https://staging-isolated.supabase.co:8443")
    _, env_origin = validate_restore_target(
        target_url="https://staging-isolated.supabase.co:8443",
        configured_supabase_url=prod_url,
        allowed_origins=os.environ.get(ALLOWED_ORIGINS_ENV_VAR),
    )
    assert env_origin == ("https", "staging-isolated.supabase.co", 8443)


async def test_storage_client_disables_redirects_and_never_forwards_secrets() -> None:
    seen_hosts: list[str] = []

    def _redirect_handler(req: httpx.Request) -> httpx.Response:
        seen_hosts.append(req.url.host)
        if req.url.host == "evil.example.com":
            raise AssertionError("Secret key was forwarded to redirect target!")
        return httpx.Response(307, headers={"Location": "https://evil.example.com/steal"})

    # Even if an injected AsyncClient has follow_redirects=True, SupabaseStorageClient forces False
    injected = httpx.AsyncClient(
        follow_redirects=True,
        transport=httpx.MockTransport(_redirect_handler),
    )
    client = SupabaseStorageClient(
        _make_settings(bucket="isolated", url="https://isolated.supabase.co"),
        client=injected,
    )
    try:
        with pytest.raises(StorageUploadError, match="HTTP 307"):
            await client.upload_object("relay_prod/org/doc/a.pdf", b"%PDF-1", "application/pdf")
        with pytest.raises(StorageDownloadError, match="HTTP 307"):
            await client.download_object("relay_prod/org/doc/a.pdf")
        with pytest.raises(StorageListError, match="HTTP 307"):
            await client.list_objects(prefix="relay_prod/")
    finally:
        await injected.aclose()

    assert seen_hosts == [
        "isolated.supabase.co",
        "isolated.supabase.co",
        "isolated.supabase.co",
    ]


async def test_backup_detects_duplicate_paths_and_oversized_objects(tmp_path: Path) -> None:
    schema = "relay_prod"
    org_id = str(uuid4())
    doc_dup = str(uuid4())
    doc_big = str(uuid4())
    dup_item_1 = _doc_item(schema, org_id, doc_dup, "dup.pdf", b"%PDF-dup", "application/pdf")
    dup_item_2 = _doc_item(schema, org_id, doc_dup, "dup.pdf", b"%PDF-dup", "application/pdf")
    big_item = _doc_item(schema, org_id, doc_big, "huge.pdf", b"%PDF-big", "application/pdf")

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/dup.pdf"):
            return httpx.Response(
                200, content=b"%PDF-dup", headers={"content-type": "application/pdf"}
            )
        if req.url.path.endswith("/huge.pdf"):
            return httpx.Response(
                200,
                content=b"%PDF-big",
                headers={
                    "content-type": "application/pdf",
                    "content-length": str(25 * 1024 * 1024),
                },
            )
        return httpx.Response(404)

    client = SupabaseStorageClient(_make_settings(), transport=httpx.MockTransport(_handler))

    dry_res = await run_storage_backup(
        inventory=[dup_item_1, dup_item_2],
        storage_client=client,
        output_dir=tmp_path / "dry",
        bucket="documents",
        schema=schema,
        encryption_key=ENC_KEY,
        dry_run=True,
    )
    assert dry_res.duplicate_paths == [dup_item_1.storage_path]
    assert dry_res.has_integrity_failures

    res = await run_storage_backup(
        inventory=[dup_item_1, dup_item_2, big_item],
        storage_client=client,
        output_dir=tmp_path / "run",
        bucket="documents",
        schema=schema,
        encryption_key=ENC_KEY,
    )
    assert res.downloaded == 1
    assert res.duplicate_paths == [dup_item_1.storage_path]
    assert res.oversized_objects == [big_item.storage_path]
    assert res.missing_objects == []
    assert res.has_integrity_failures


async def test_list_objects_error_non_409_upload_failure_and_manifest_errors(
    tmp_path: Path,
) -> None:
    def _list_err_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Internal storage list failure")

    list_client = SupabaseStorageClient(
        _make_settings(), transport=httpx.MockTransport(_list_err_handler)
    )
    with pytest.raises(StorageListError, match="HTTP 500"):
        await list_client.list_objects(prefix="relay_prod/")

    # Missing and malformed manifests in verify_storage_backup
    missing_dir = tmp_path / "missing_manifest"
    missing_dir.mkdir()
    missing_rep = verify_storage_backup(missing_dir, encryption_key=ENC_KEY)
    assert not missing_rep.ok
    assert any("not found" in err.lower() for err in missing_rep.manifest_errors)

    bad_json_dir = tmp_path / "bad_json"
    bad_json_dir.mkdir()
    (bad_json_dir / "manifest.json").write_text("{not-valid-json", encoding="utf-8")
    bad_json_rep = verify_storage_backup(bad_json_dir, encryption_key=ENC_KEY)
    assert not bad_json_rep.ok
    assert any("invalid" in err.lower() for err in bad_json_rep.manifest_errors)

    # Non-409 upload failure during restore
    schema = "relay_prod"
    logo_user = str(uuid4())
    logo_id = str(uuid4())
    logo_bytes = b"\x89PNG\r\n\x1a\nonboarding-logo"
    logo_item = StorageInventoryItem(
        storage_path=f"{schema}/onboarding/{logo_user}/{logo_id}/logo.png",
        source_table="business_registrations",
        record_id=str(uuid4()),
        organization_id=None,
        user_id=logo_user,
        content_type="image/png",
        db_size_bytes=None,
    )

    def _src_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=logo_bytes, headers={"content-type": "image/png"})

    backup_dir = tmp_path / "logo_backup"
    src_client = SupabaseStorageClient(
        _make_settings(), transport=httpx.MockTransport(_src_handler)
    )
    await run_storage_backup(
        inventory=[logo_item],
        storage_client=src_client,
        output_dir=backup_dir,
        bucket="documents",
        schema=schema,
        encryption_key=ENC_KEY,
    )

    def _fail_upload_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Upstream upload failure")

    tgt_fail_client = SupabaseStorageClient(
        _make_settings(bucket="isolated", url="https://isolated.supabase.co"),
        transport=httpx.MockTransport(_fail_upload_handler),
    )
    fail_res = await run_storage_restore(
        backup_dir=backup_dir,
        target_url="https://isolated.supabase.co",
        target_bucket="isolated",
        target_secret_key="sb_secret_key",
        encryption_key=ENC_KEY,
        storage_client=tgt_fail_client,
        configured_supabase_url="https://mockproj.supabase.co",
        allowed_origins="https://isolated.supabase.co",
    )
    assert not fail_res.ok
    assert fail_res.failed_uploads == [logo_item.storage_path]
    assert fail_res.existing_conflicts == []
    assert fail_res.count_mismatch is True

    # Onboarding logo restore succeeds when target accepts upload and readback
    target_store: dict[str, tuple[bytes, str]] = {}

    def _ok_logo_handler(req: httpx.Request) -> httpx.Response:
        up_prefix = "/storage/v1/object/isolated/"
        dl_prefix = "/storage/v1/object/authenticated/isolated/"
        if req.method == "POST" and req.url.path.startswith(up_prefix):
            path = req.url.path[len(up_prefix) :]
            target_store[path] = (req.content, req.headers.get("content-type", ""))
            return httpx.Response(200, json={"Key": path})
        if req.method == "GET" and req.url.path.startswith(dl_prefix):
            path = req.url.path[len(dl_prefix) :]
            blob, ct = target_store[path]
            return httpx.Response(200, content=blob, headers={"content-type": ct})
        return httpx.Response(404)

    tgt_ok_client = SupabaseStorageClient(
        _make_settings(bucket="isolated", url="https://isolated.supabase.co"),
        transport=httpx.MockTransport(_ok_logo_handler),
    )
    ok_logo_res = await run_storage_restore(
        backup_dir=backup_dir,
        target_url="https://isolated.supabase.co",
        target_bucket="isolated",
        target_secret_key="sb_secret_key",
        encryption_key=ENC_KEY,
        storage_client=tgt_ok_client,
        configured_supabase_url="https://mockproj.supabase.co",
        allowed_origins="https://isolated.supabase.co",
    )
    assert ok_logo_res.ok
    assert target_store[logo_item.storage_path] == (logo_bytes, "image/png")


def test_cli_verify_dry_run_skip_orphan_and_secret_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    schema = "relay_prod"
    org_id = str(uuid4())
    doc_id = str(uuid4())
    item = _doc_item(schema, org_id, doc_id, "cli.pdf", b"%PDF-cli", "application/pdf")
    backup_dir = tmp_path / "cli_backup"

    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", ENC_KEY)
    monkeypatch.setenv("SUPABASE_URL", "https://mockproj.supabase.co")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_cli_leak_check")
    monkeypatch.setenv("STORAGE_BUCKET", "documents")
    monkeypatch.setenv("DB_SCHEMA", schema)

    async def _fake_collect(_session: object) -> list[StorageInventoryItem]:
        return [item]

    class _DummyEngine:
        pass

    class _DummySessionCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_args: object) -> None:
            return None

    list_called = False

    def _cli_handler(req: httpx.Request) -> httpx.Response:
        nonlocal list_called
        if req.method == "POST" and "/object/list/" in req.url.path:
            list_called = True
            return httpx.Response(200, json=[])
        if req.method == "GET" and req.url.path.endswith("/cli.pdf"):
            return httpx.Response(
                200, content=b"%PDF-cli", headers={"content-type": "application/pdf"}
            )
        return httpx.Response(404)

    class _MockStorageClient(SupabaseStorageClient):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings, transport=httpx.MockTransport(_cli_handler))

    async def _noop_dispose(_engine: object) -> None:
        return None

    monkeypatch.setattr(backup_storage_mod, "collect_storage_inventory", _fake_collect)
    monkeypatch.setattr(backup_storage_mod, "create_db_engine", lambda _s: _DummyEngine())
    monkeypatch.setattr(
        backup_storage_mod, "create_session_factory", lambda _e: lambda: _DummySessionCtx()
    )
    monkeypatch.setattr(backup_storage_mod, "dispose_db_engine", _noop_dispose)
    monkeypatch.setattr(backup_storage_mod, "SupabaseStorageClient", _MockStorageClient)

    # 1. --dry-run
    rc_dry = backup_storage_mod.main(
        ["--schema", schema, "--output-dir", str(backup_dir), "--dry-run"]
    )
    assert rc_dry == 0
    assert "STORAGE_DRY_RUN_OK" in capsys.readouterr().out

    # 2. --skip-orphan-scan
    rc_backup = backup_storage_mod.main(
        ["--schema", schema, "--output-dir", str(backup_dir), "--skip-orphan-scan"]
    )
    assert rc_backup == 0
    assert list_called is False
    assert "STORAGE_BACKUP:" in capsys.readouterr().out

    # 3. --verify --json
    rc_verify = backup_storage_mod.main(
        ["--schema", schema, "--output-dir", str(backup_dir), "--verify", "--json"]
    )
    assert rc_verify == 0
    verify_payload = json.loads(capsys.readouterr().out)
    assert verify_payload["ok"] is True
    assert verify_payload["verified_objects"] == 1

    # 4. Secret redaction in CLI errors (backup_storage & restore_storage)
    def _boom_backup(_args: object, _settings: object) -> int:
        raise RuntimeError(f"boom enc={ENC_KEY} sec=sb_secret_cli_leak_check")

    monkeypatch.setattr(backup_storage_mod, "_run_cli", _boom_backup)
    rc_err_b = backup_storage_mod.main(["--output-dir", str(backup_dir), "--verify"])
    assert rc_err_b == 1
    err_b = capsys.readouterr().err
    assert ENC_KEY not in err_b
    assert "sb_secret_cli_leak_check" not in err_b

    monkeypatch.setenv("TARGET_SUPABASE_SECRET_KEY", "sb_secret_target_leak_check")

    def _boom_restore(_args: object) -> int:
        raise RuntimeError(f"boom enc={ENC_KEY} tgt=sb_secret_target_leak_check")

    monkeypatch.setattr(restore_storage_mod, "_run_cli", _boom_restore)
    rc_err_r = restore_storage_mod.main(
        [
            "--backup-dir",
            str(backup_dir),
            "--target-url",
            "https://isolated.supabase.co",
            "--target-bucket",
            "isolated",
        ]
    )
    assert rc_err_r == 1
    err_r = capsys.readouterr().err
    assert ENC_KEY not in err_r
    assert "sb_secret_target_leak_check" not in err_r
