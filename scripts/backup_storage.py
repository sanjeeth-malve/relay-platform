"""Encrypted incremental Supabase Storage backup CLI for RELAY (Batch 6).

Preserves full `<db_schema>/<org_id>/<document_id>/<filename>` and
`<db_schema>/onboarding/<user_id>/...` path hierarchies, records database
linkage metadata in `manifest.json`, validates tenant prefixes to prevent
cross-tenant mixing, encrypts synced payloads at rest with AES-256-GCM, and
flags missing or size-mismatched objects without silently succeeding.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings, validate_db_schema
from backend.core.logging import redact_secrets
from backend.db.connection import collect_redaction_secrets, create_db_engine, dispose_db_engine
from backend.db.documents import documents_table
from backend.db.onboarding import business_registrations_table
from backend.db.session import create_session_factory
from backend.integrations.supabase_storage import (
    StorageConfigurationError,
    StorageError,
    StoragePathError,
    SupabaseStorageClient,
    normalize_object_path,
    validate_bucket_name,
)

MIN_ENCRYPTION_KEY_CHARS = 16
_ENCRYPTED_MAGIC = b"RLYENC01"
_SALT_LEN = 16
_NONCE_LEN = 12
_PBKDF2_ITERS = 600_000


@dataclass(frozen=True)
class StorageInventoryItem:
    storage_path: str
    source_table: str
    record_id: str
    organization_id: str | None
    user_id: str | None
    content_type: str | None
    db_size_bytes: int | None


@dataclass(frozen=True)
class StorageBackupSummary:
    schema: str
    bucket: str
    total_records: int
    downloaded: int
    skipped_existing: int
    missing_objects: list[str]
    size_mismatches: list[str]
    invalid_paths: list[str]
    manifest_path: Path | None
    dry_run: bool = False

    @property
    def has_integrity_failures(self) -> bool:
        return bool(self.missing_objects or self.size_mismatches or self.invalid_paths)


def _derive_aes_key(passphrase: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=_PBKDF2_ITERS,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_bytes(plaintext: bytes, passphrase: str) -> bytes:
    """Encrypt bytes using AES-256-GCM with a random salt and 96-bit nonce."""
    salt = os.urandom(_SALT_LEN)
    nonce = os.urandom(_NONCE_LEN)
    key = _derive_aes_key(passphrase, salt)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, _ENCRYPTED_MAGIC)
    return _ENCRYPTED_MAGIC + salt + nonce + ciphertext


def decrypt_bytes(blob: bytes, passphrase: str) -> bytes:
    """Decrypt payload created by encrypt_bytes()."""
    header_len = len(_ENCRYPTED_MAGIC) + _SALT_LEN + _NONCE_LEN
    if len(blob) <= header_len or not blob.startswith(_ENCRYPTED_MAGIC):
        raise ValueError("Invalid encrypted backup object header.")
    pos = len(_ENCRYPTED_MAGIC)
    salt = blob[pos : pos + _SALT_LEN]
    pos += _SALT_LEN
    nonce = blob[pos : pos + _NONCE_LEN]
    ciphertext = blob[pos + _NONCE_LEN :]
    key = _derive_aes_key(passphrase, salt)
    return AESGCM(key).decrypt(nonce, ciphertext, _ENCRYPTED_MAGIC)


def validate_tenant_scoped_storage_path(
    item: StorageInventoryItem,
    *,
    schema: str,
) -> str:
    """Verify object path matches DB tenant/user prefix cleanly (prevents cross-tenant mixing)."""
    clean = normalize_object_path(item.storage_path)
    parts = clean.split("/")
    if parts[0] != schema:
        raise StoragePathError(f"Object path schema prefix mismatch: expected '{schema}'.")

    if item.source_table == "documents":
        if not item.organization_id or len(parts) < 4:
            raise StoragePathError("Document storage_path must contain schema/org_id/doc_id/file.")
        expected_org = str(UUID(item.organization_id))
        expected_doc = str(UUID(item.record_id))
        if parts[1] != expected_org or parts[2] != expected_doc:
            raise StoragePathError("Document storage_path does not match record organization/id.")
    elif item.source_table == "business_registrations":
        if not item.user_id or len(parts) < 4 or parts[1] != "onboarding":
            raise StoragePathError("Onboarding logo path must match schema/onboarding/user_id/...")
        expected_user = str(UUID(item.user_id))
        if parts[2] != expected_user:
            raise StoragePathError("Onboarding logo path does not match registration user_id.")
    else:
        raise StoragePathError(f"Unsupported inventory source table: {item.source_table}")
    return clean


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def collect_storage_inventory(session: AsyncSession) -> list[StorageInventoryItem]:
    """Query active document and onboarding logo Storage paths from PostgreSQL."""
    doc_rows = (
        (
            await session.execute(
                sa.select(
                    documents_table.c.id,
                    documents_table.c.organization_id,
                    documents_table.c.storage_path,
                    documents_table.c.content_type,
                    documents_table.c.size_bytes,
                ).order_by(documents_table.c.created_at.asc(), documents_table.c.id.asc())
            )
        )
        .mappings()
        .all()
    )
    items: list[StorageInventoryItem] = [
        StorageInventoryItem(
            storage_path=str(r["storage_path"]),
            source_table="documents",
            record_id=str(r["id"]),
            organization_id=str(r["organization_id"]),
            user_id=None,
            content_type=r["content_type"],
            db_size_bytes=int(r["size_bytes"]) if r["size_bytes"] is not None else None,
        )
        for r in doc_rows
    ]

    reg_rows = (
        (
            await session.execute(
                sa.select(
                    business_registrations_table.c.id,
                    business_registrations_table.c.user_id,
                    business_registrations_table.c.organization_id,
                    business_registrations_table.c.logo_storage_path,
                )
                .where(business_registrations_table.c.logo_storage_path.is_not(None))
                .order_by(business_registrations_table.c.id.asc())
            )
        )
        .mappings()
        .all()
    )
    for r in reg_rows:
        if r["logo_storage_path"]:
            items.append(
                StorageInventoryItem(
                    storage_path=str(r["logo_storage_path"]),
                    source_table="business_registrations",
                    record_id=str(r["id"]),
                    organization_id=str(r["organization_id"]) if r["organization_id"] else None,
                    user_id=str(r["user_id"]),
                    content_type=None,
                    db_size_bytes=None,
                )
            )
    return items


async def run_storage_backup(
    *,
    inventory: Sequence[StorageInventoryItem],
    storage_client: SupabaseStorageClient | Any,
    output_dir: Path,
    bucket: str,
    schema: str,
    encryption_key: str,
    dry_run: bool = False,
) -> StorageBackupSummary:
    """Incrementally download, verify, encrypt, and manifest Supabase Storage objects."""
    clean_schema = validate_db_schema(schema)
    clean_bucket = validate_bucket_name(bucket)
    key = encryption_key.strip()
    if not dry_run and len(key) < MIN_ENCRYPTION_KEY_CHARS:
        raise StorageConfigurationError(
            f"BACKUP_ENCRYPTION_KEY must be at least {MIN_ENCRYPTION_KEY_CHARS} characters."
        )

    objects_root = output_dir / "objects"
    manifest_path = output_dir / "manifest.json"
    existing_manifest: dict[str, dict[str, Any]] = {}
    if manifest_path.exists():
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("objects"), dict):
            existing_manifest = loaded["objects"]

    downloaded = 0
    skipped_existing = 0
    missing_objects: list[str] = []
    size_mismatches: list[str] = []
    invalid_paths: list[str] = []
    next_manifest: dict[str, dict[str, Any]] = dict(existing_manifest)

    if dry_run:
        for item in inventory:
            try:
                validate_tenant_scoped_storage_path(item, schema=clean_schema)
            except StoragePathError:
                invalid_paths.append(item.storage_path)
        return StorageBackupSummary(
            schema=clean_schema,
            bucket=clean_bucket,
            total_records=len(inventory),
            downloaded=0,
            skipped_existing=0,
            missing_objects=[],
            size_mismatches=[],
            invalid_paths=invalid_paths,
            manifest_path=None,
            dry_run=True,
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    objects_root.mkdir(parents=True, exist_ok=True)
    for directory in (output_dir, objects_root):
        with contextlib.suppress(OSError):
            os.chmod(directory, 0o700)

    for item in inventory:
        try:
            clean_path = validate_tenant_scoped_storage_path(item, schema=clean_schema)
        except StoragePathError:
            invalid_paths.append(item.storage_path)
            continue

        rel_enc = Path("objects") / f"{clean_path}.enc"
        dest_file = (output_dir / rel_enc).resolve()
        if not dest_file.is_relative_to(objects_root.resolve()):
            invalid_paths.append(item.storage_path)
            continue

        prev = existing_manifest.get(clean_path)
        if (
            prev is not None
            and dest_file.exists()
            and prev.get("bucket") == clean_bucket
            and prev.get("encrypted_relpath") == rel_enc.as_posix()
            and (
                item.db_size_bytes is None
                or prev.get("downloaded_size_bytes") == item.db_size_bytes
            )
            and _sha256_file(dest_file) == prev.get("encrypted_sha256")
        ):
            skipped_existing += 1
            continue

        try:
            obj = await storage_client.download_object(clean_path)
        except StorageError:
            missing_objects.append(clean_path)
            continue

        if item.db_size_bytes is not None and obj.size_bytes != item.db_size_bytes:
            size_mismatches.append(clean_path)
            continue

        dest_file.parent.mkdir(parents=True, exist_ok=True)
        encrypted_blob = encrypt_bytes(obj.content, key)
        dest_file.write_bytes(encrypted_blob)
        with contextlib.suppress(OSError):
            os.chmod(dest_file, 0o600)

        downloaded += 1
        next_manifest[clean_path] = {
            "storage_path": clean_path,
            "bucket": clean_bucket,
            "source_table": item.source_table,
            "record_id": item.record_id,
            "organization_id": item.organization_id,
            "user_id": item.user_id,
            "content_type": obj.content_type or item.content_type,
            "db_size_bytes": item.db_size_bytes,
            "downloaded_size_bytes": obj.size_bytes,
            "plaintext_sha256": _sha256_bytes(obj.content),
            "encrypted_sha256": _sha256_bytes(encrypted_blob),
            "encrypted_relpath": rel_enc.as_posix(),
            "synced_at_utc": datetime.now(UTC).isoformat(),
        }

    manifest_payload = {
        "schema": clean_schema,
        "bucket": clean_bucket,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "object_count": len(next_manifest),
        "objects": next_manifest,
    }
    manifest_path.write_text(json.dumps(manifest_payload, indent=2) + "\n", encoding="utf-8")

    return StorageBackupSummary(
        schema=clean_schema,
        bucket=clean_bucket,
        total_records=len(inventory),
        downloaded=downloaded,
        skipped_existing=skipped_existing,
        missing_objects=missing_objects,
        size_mismatches=size_mismatches,
        invalid_paths=invalid_paths,
        manifest_path=manifest_path,
        dry_run=False,
    )


async def _run_cli(args: argparse.Namespace, settings: Settings) -> int:
    schema = validate_db_schema(args.schema or settings.DB_SCHEMA)
    enc_key = os.environ.get("BACKUP_ENCRYPTION_KEY", "").strip()
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            inventory = await collect_storage_inventory(session)
        async with SupabaseStorageClient(settings) as storage_client:
            summary = await run_storage_backup(
                inventory=inventory,
                storage_client=storage_client,
                output_dir=args.output_dir,
                bucket=settings.STORAGE_BUCKET,
                schema=schema,
                encryption_key=enc_key,
                dry_run=bool(args.dry_run),
            )
    finally:
        await dispose_db_engine(engine)

    if summary.dry_run:
        print(
            f"STORAGE_DRY_RUN_OK: schema={summary.schema} records={summary.total_records} "
            f"invalid_paths={len(summary.invalid_paths)}"
        )
        return 1 if summary.invalid_paths else 0

    print(
        f"STORAGE_BACKUP: records={summary.total_records} downloaded={summary.downloaded} "
        f"skipped={summary.skipped_existing} missing={len(summary.missing_objects)} "
        f"mismatches={len(summary.size_mismatches)} invalid={len(summary.invalid_paths)}"
    )
    return 1 if summary.has_integrity_failures else 0


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="RELAY encrypted Supabase Storage backup tool")
    parser.add_argument("--schema", default=None)
    parser.add_argument("--output-dir", type=Path, default=Path("/var/backups/relay/storage"))
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = get_settings()
    secrets = collect_redaction_secrets(settings)
    if enc_key := os.environ.get("BACKUP_ENCRYPTION_KEY", "").strip():
        secrets.append(enc_key)
    try:
        return asyncio.run(_run_cli(args, settings))
    except Exception as exc:
        print(f"FAIL: {redact_secrets(str(exc), secrets)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
