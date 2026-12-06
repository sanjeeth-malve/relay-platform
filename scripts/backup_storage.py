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
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from cryptography.exceptions import InvalidTag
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
    StorageDownloadError,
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
    orphaned_objects: list[str] = field(default_factory=list)
    oversized_objects: list[str] = field(default_factory=list)
    duplicate_paths: list[str] = field(default_factory=list)

    @property
    def has_integrity_failures(self) -> bool:
        return bool(
            self.missing_objects
            or self.size_mismatches
            or self.invalid_paths
            or self.oversized_objects
            or self.duplicate_paths
        )


@dataclass(frozen=True)
class StorageVerifyReport:
    backup_dir: Path
    schema: str | None
    bucket: str | None
    manifest_object_count: int
    verified_objects: int
    missing_files: list[str] = field(default_factory=list)
    encrypted_hash_mismatches: list[str] = field(default_factory=list)
    decryption_failures: list[str] = field(default_factory=list)
    plaintext_hash_mismatches: list[str] = field(default_factory=list)
    size_mismatches: list[str] = field(default_factory=list)
    duplicate_entries: list[str] = field(default_factory=list)
    invalid_entries: list[str] = field(default_factory=list)
    unreferenced_files: list[str] = field(default_factory=list)
    manifest_errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(
            (
                self.missing_files,
                self.encrypted_hash_mismatches,
                self.decryption_failures,
                self.plaintext_hash_mismatches,
                self.size_mismatches,
                self.duplicate_entries,
                self.invalid_entries,
                self.unreferenced_files,
                self.manifest_errors,
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "backup_dir": str(self.backup_dir),
            "schema": self.schema,
            "bucket": self.bucket,
            "manifest_object_count": self.manifest_object_count,
            "verified_objects": self.verified_objects,
            "missing_files": list(self.missing_files),
            "encrypted_hash_mismatches": list(self.encrypted_hash_mismatches),
            "decryption_failures": list(self.decryption_failures),
            "plaintext_hash_mismatches": list(self.plaintext_hash_mismatches),
            "size_mismatches": list(self.size_mismatches),
            "duplicate_entries": list(self.duplicate_entries),
            "invalid_entries": list(self.invalid_entries),
            "unreferenced_files": list(self.unreferenced_files),
            "manifest_errors": list(self.manifest_errors),
        }

    def format_text(self) -> str:
        status = "PASS" if self.ok else "FAIL"
        return (
            f"STORAGE_VERIFY_{status}: schema={self.schema} bucket={self.bucket} "
            f"manifest_objects={self.manifest_object_count} verified={self.verified_objects} "
            f"missing={len(self.missing_files)} enc_hash_err={len(self.encrypted_hash_mismatches)} "
            f"decrypt_err={len(self.decryption_failures)} "
            f"plain_hash_err={len(self.plaintext_hash_mismatches)} "
            f"size_err={len(self.size_mismatches)} duplicates={len(self.duplicate_entries)} "
            f"invalid={len(self.invalid_entries)} unreferenced={len(self.unreferenced_files)} "
            f"manifest_err={len(self.manifest_errors)}"
        )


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


def _atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp_path.write_bytes(data)
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        with contextlib.suppress(OSError):
            os.chmod(path, mode)
    finally:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    encoded = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(path, encoded, mode=0o600)


def _build_manifest_payload(
    *,
    schema: str,
    bucket: str,
    objects: dict[str, dict[str, Any]],
    orphaned_objects: list[str],
) -> dict[str, Any]:
    return {
        "schema": schema,
        "bucket": bucket,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "object_count": len(objects),
        "orphaned_object_count": len(orphaned_objects),
        "orphaned_objects": list(orphaned_objects),
        "objects": objects,
    }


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
    enumerate_orphans: bool = False,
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
    oversized_objects: list[str] = []
    duplicate_paths: list[str] = []
    seen_inventory_paths: set[str] = set()
    next_manifest: dict[str, dict[str, Any]] = dict(existing_manifest)

    if dry_run:
        for item in inventory:
            try:
                clean_path = validate_tenant_scoped_storage_path(item, schema=clean_schema)
            except StoragePathError:
                invalid_paths.append(item.storage_path)
                continue
            if clean_path in seen_inventory_paths:
                duplicate_paths.append(clean_path)
                continue
            seen_inventory_paths.add(clean_path)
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
            duplicate_paths=duplicate_paths,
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

        if clean_path in seen_inventory_paths:
            duplicate_paths.append(clean_path)
            continue
        seen_inventory_paths.add(clean_path)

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
        except StorageDownloadError as exc:
            if "exceeds maximum allowed size" in exc.message.lower():
                oversized_objects.append(clean_path)
            else:
                missing_objects.append(clean_path)
            continue
        except StorageError:
            missing_objects.append(clean_path)
            continue

        if item.db_size_bytes is not None and obj.size_bytes != item.db_size_bytes:
            size_mismatches.append(clean_path)
            continue

        dest_file.parent.mkdir(parents=True, exist_ok=True)
        encrypted_blob = encrypt_bytes(obj.content, key)
        _atomic_write_bytes(dest_file, encrypted_blob, mode=0o600)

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
        _atomic_write_json(
            manifest_path,
            _build_manifest_payload(
                schema=clean_schema,
                bucket=clean_bucket,
                objects=next_manifest,
                orphaned_objects=[],
            ),
        )

    orphaned_objects: list[str] = []
    if enumerate_orphans and hasattr(storage_client, "list_objects"):
        listed = await storage_client.list_objects(prefix=f"{clean_schema}/")
        referenced_paths: set[str] = set()
        for item in inventory:
            with contextlib.suppress(StoragePathError):
                referenced_paths.add(normalize_object_path(item.storage_path))
        orphaned_objects = sorted(obj.path for obj in listed if obj.path not in referenced_paths)

    _atomic_write_json(
        manifest_path,
        _build_manifest_payload(
            schema=clean_schema,
            bucket=clean_bucket,
            objects=next_manifest,
            orphaned_objects=orphaned_objects,
        ),
    )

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
        orphaned_objects=orphaned_objects,
        oversized_objects=oversized_objects,
        duplicate_paths=duplicate_paths,
    )


def _load_manifest_with_duplicate_check(
    manifest_path: Path,
) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    """Load manifest.json while detecting duplicate JSON object keys."""
    manifest_errors: list[str] = []
    duplicate_keys: list[str] = []
    if not manifest_path.exists():
        return None, duplicate_keys, [f"Manifest file not found: {manifest_path}"]

    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, duplicate_keys, [f"Failed to read manifest: {exc}"]

    def _pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                duplicate_keys.append(k)
            out[k] = v
        return out

    try:
        parsed = json.loads(raw_text, object_pairs_hook=_pairs_hook)
    except ValueError as exc:
        return None, duplicate_keys, [f"Manifest JSON is invalid: {exc}"]

    if not isinstance(parsed, dict):
        manifest_errors.append("Manifest root must be a JSON object.")
        return None, duplicate_keys, manifest_errors
    return parsed, duplicate_keys, manifest_errors


def verify_storage_backup(
    backup_dir: Path,
    *,
    encryption_key: str,
    expected_schema: str | None = None,
) -> StorageVerifyReport:
    """Offline verification of Storage manifest, encrypted hashes, AEAD decryption, and files."""
    key = encryption_key.strip()
    if len(key) < MIN_ENCRYPTION_KEY_CHARS:
        raise StorageConfigurationError(
            f"BACKUP_ENCRYPTION_KEY must be at least {MIN_ENCRYPTION_KEY_CHARS} characters."
        )

    manifest_path = backup_dir / "manifest.json"
    objects_root = backup_dir / "objects"
    parsed, duplicate_keys, manifest_errors = _load_manifest_with_duplicate_check(manifest_path)

    if parsed is None:
        return StorageVerifyReport(
            backup_dir=backup_dir,
            schema=expected_schema,
            bucket=None,
            manifest_object_count=0,
            verified_objects=0,
            duplicate_entries=duplicate_keys,
            manifest_errors=manifest_errors,
        )

    manifest_schema = parsed.get("schema") if isinstance(parsed.get("schema"), str) else None
    manifest_bucket = parsed.get("bucket") if isinstance(parsed.get("bucket"), str) else None
    objects_map = parsed.get("objects")

    if expected_schema is not None and manifest_schema != expected_schema:
        manifest_errors.append(
            f"Manifest schema '{manifest_schema}' does not match expected '{expected_schema}'."
        )
    if not isinstance(objects_map, dict):
        manifest_errors.append("Manifest 'objects' must be a JSON object.")
        objects_map = {}

    declared_count = parsed.get("object_count")
    if isinstance(declared_count, int) and declared_count != len(objects_map):
        manifest_errors.append(
            f"Manifest object_count ({declared_count}) does not match entries ({len(objects_map)})."
        )

    missing_files: list[str] = []
    encrypted_hash_mismatches: list[str] = []
    decryption_failures: list[str] = []
    plaintext_hash_mismatches: list[str] = []
    size_mismatches: list[str] = []
    duplicate_entries: list[str] = list(duplicate_keys)
    invalid_entries: list[str] = []
    referenced_relpaths: set[str] = set()
    seen_relpaths: set[str] = set()
    seen_records: set[tuple[str, str]] = set()
    verified_objects = 0

    for key_path, entry in objects_map.items():
        if not isinstance(entry, dict):
            invalid_entries.append(str(key_path))
            continue

        storage_path = entry.get("storage_path")
        relpath = entry.get("encrypted_relpath")
        enc_sha = entry.get("encrypted_sha256")
        plain_sha = entry.get("plaintext_sha256")
        expected_size = entry.get("downloaded_size_bytes")

        if (
            not isinstance(storage_path, str)
            or not isinstance(relpath, str)
            or not isinstance(enc_sha, str)
            or not isinstance(plain_sha, str)
            or isinstance(expected_size, bool)
            or not isinstance(expected_size, int)
            or expected_size < 1
        ):
            invalid_entries.append(str(key_path))
            continue

        try:
            clean_path = normalize_object_path(storage_path)
        except StoragePathError:
            invalid_entries.append(str(key_path))
            continue

        if clean_path != key_path or (
            manifest_schema and not clean_path.startswith(f"{manifest_schema}/")
        ):
            invalid_entries.append(str(key_path))
            continue

        if relpath in seen_relpaths:
            duplicate_entries.append(f"encrypted_relpath:{relpath}")
        seen_relpaths.add(relpath)

        source_table = entry.get("source_table")
        record_id = entry.get("record_id")
        if isinstance(source_table, str) and isinstance(record_id, str):
            rec_key = (source_table, record_id)
            if rec_key in seen_records:
                duplicate_entries.append(f"record:{source_table}:{record_id}")
            seen_records.add(rec_key)

        enc_file = (backup_dir / relpath).resolve()
        if not objects_root.exists() or not enc_file.is_relative_to(objects_root.resolve()):
            invalid_entries.append(clean_path)
            continue

        referenced_relpaths.add(enc_file.relative_to(backup_dir.resolve()).as_posix())
        if not enc_file.exists():
            missing_files.append(clean_path)
            continue

        actual_enc_sha = _sha256_file(enc_file)
        if actual_enc_sha != enc_sha:
            encrypted_hash_mismatches.append(clean_path)
            continue

        try:
            plaintext = decrypt_bytes(enc_file.read_bytes(), key)
        except (ValueError, InvalidTag):
            decryption_failures.append(clean_path)
            continue

        if len(plaintext) != expected_size:
            size_mismatches.append(clean_path)
            continue

        if _sha256_bytes(plaintext) != plain_sha:
            plaintext_hash_mismatches.append(clean_path)
            continue

        verified_objects += 1

    unreferenced_files: list[str] = []
    if objects_root.exists():
        resolved_backup_dir = backup_dir.resolve()
        for candidate in sorted(objects_root.rglob("*.enc")):
            if candidate.is_file():
                rel = candidate.resolve().relative_to(resolved_backup_dir).as_posix()
                if rel not in referenced_relpaths:
                    unreferenced_files.append(rel)

    return StorageVerifyReport(
        backup_dir=backup_dir,
        schema=manifest_schema,
        bucket=manifest_bucket,
        manifest_object_count=len(objects_map),
        verified_objects=verified_objects,
        missing_files=missing_files,
        encrypted_hash_mismatches=encrypted_hash_mismatches,
        decryption_failures=decryption_failures,
        plaintext_hash_mismatches=plaintext_hash_mismatches,
        size_mismatches=size_mismatches,
        duplicate_entries=duplicate_entries,
        invalid_entries=invalid_entries,
        unreferenced_files=unreferenced_files,
        manifest_errors=manifest_errors,
    )


async def _run_cli(args: argparse.Namespace, settings: Settings) -> int:
    enc_key = os.environ.get("BACKUP_ENCRYPTION_KEY", "").strip()
    if args.verify:
        report = verify_storage_backup(
            args.output_dir,
            encryption_key=enc_key,
            expected_schema=validate_db_schema(args.schema) if args.schema else None,
        )
        if args.json:
            print(json.dumps(report.to_dict(), indent=2))
        else:
            print(report.format_text())
        return 0 if report.ok else 1

    schema = validate_db_schema(args.schema or settings.DB_SCHEMA)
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
                enumerate_orphans=not bool(args.skip_orphan_scan),
            )
    finally:
        await dispose_db_engine(engine)

    if summary.dry_run:
        print(
            f"STORAGE_DRY_RUN_OK: schema={summary.schema} records={summary.total_records} "
            f"invalid_paths={len(summary.invalid_paths)} "
            f"duplicates={len(summary.duplicate_paths)}"
        )
        return 1 if (summary.invalid_paths or summary.duplicate_paths) else 0

    if args.json:
        print(
            json.dumps(
                {
                    "schema": summary.schema,
                    "bucket": summary.bucket,
                    "total_records": summary.total_records,
                    "downloaded": summary.downloaded,
                    "skipped_existing": summary.skipped_existing,
                    "missing_objects": summary.missing_objects,
                    "oversized_objects": summary.oversized_objects,
                    "size_mismatches": summary.size_mismatches,
                    "invalid_paths": summary.invalid_paths,
                    "duplicate_paths": summary.duplicate_paths,
                    "orphaned_objects": summary.orphaned_objects,
                    "manifest_path": str(summary.manifest_path) if summary.manifest_path else None,
                },
                indent=2,
            )
        )
    else:
        print(
            f"STORAGE_BACKUP: records={summary.total_records} downloaded={summary.downloaded} "
            f"skipped={summary.skipped_existing} missing={len(summary.missing_objects)} "
            f"oversized={len(summary.oversized_objects)} "
            f"mismatches={len(summary.size_mismatches)} invalid={len(summary.invalid_paths)} "
            f"duplicates={len(summary.duplicate_paths)} orphans={len(summary.orphaned_objects)}"
        )
    return 1 if summary.has_integrity_failures else 0


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="RELAY encrypted Supabase Storage backup tool")
    parser.add_argument("--schema", default=None)
    parser.add_argument("--output-dir", type=Path, default=Path("/var/backups/relay/storage"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--skip-orphan-scan", action="store_true")
    parser.add_argument("--json", action="store_true")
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
